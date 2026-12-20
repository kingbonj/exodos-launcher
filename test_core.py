# SPDX-License-Identifier: GPL-3.0-or-later
"""Sound-selection, preservation and lifecycle regressions for the native app."""
from pathlib import Path
import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch

import core


BATCH = """@echo off
:start
if not exist DUKE3D\\*.sel goto menu
choice
if errorlevel = 2 goto N
:N
choice /C:12 /N Choose addon:
if errorlevel = 2 goto DZ2
if errorlevel = 1 goto DZ1
:menu
choice /C:123
:GUS
cd DUKE3D
del *.SEL
copy .\\gus\\*.* .\\
type .>GUS.SEL
cd ..
goto start
:SB16
cd DUKE3D
del *.SEL
copy .\\sb16\\*.* .\\
type .>SB16.SEL
cd ..
goto start
:DZ1
cd DUKE3D
DUKE3D /gFIRST.GRP
goto quit
:DZ2
cd DUKE3D
DUKE3D /gSECOND.GRP
:quit
exit
"""
CURRENT = b'[Setup]\r\nVersion=1\r\n[Screen Setup]\r\nScreenWidth=800\r\n[Sound Setup]\r\nFXDevice=0\r\nMusicDevice=0\r\n[KeyDefinitions]\r\nFire="F"\r\n'
PROFILE = b'[Setup]\r\r\nVersion=2\r\r\n[Screen Setup]\r\r\nScreenWidth=1024\r\r\n[Sound Setup]\r\r\nFXDevice=9\r\r\nMusicDevice=9\r\r\n[KeyDefinitions]\r\r\nFire="LCtrl"\r\r\n'


class Process:
    def __init__(self): self.code=None; self.pid=12345
    def poll(self): return self.code
    def terminate(self): self.code=0


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.directory=self.root/'Games/eXoDOS/eXoDOS/Example'
        self.directory.mkdir(parents=True)
        self.config=self.root/'Games/eXoDOS/launchers/Example/dosbox.conf'
        self.config.parent.mkdir(parents=True)
        self.config.write_text('[sdl]\npriority=higher,higher\nfullscreen=false\n[dosbox]\nmemsize=32\n[cpu]\ncycles=125000\n[gus]\ngus=true\n[autoexec]\nmount c "'+str(self.directory)+'"\nimgmount d "disc one.iso" "disc two.iso" -t cdrom\nc:\ncall run\nexit\n')
        (self.directory/'run.bat').write_text(BATCH)
        for folder in ('GUS','SB16'):
            path=self.directory/'DUKE3D'/folder
            path.mkdir(parents=True)
            (path/'DUKE3D.CFG').write_bytes(PROFILE if folder=='GUS' else PROFILE.replace(b'=9',b'=0'))
        (self.directory/'DUKE3D/DUKE3D.CFG').write_bytes(CURRENT)
        (self.directory/'DUKE3D/SC55.SEL').write_bytes(b'')
        self.game=core.Game('Example','Example game',self.directory,self.config,self.root/'Games/eXoDOS',('original','creative','gravis'))

    def tearDown(self): self.temp.cleanup()

    def test_card_wrapper_keeps_addon_selector_and_owner_emulator_settings(self):
        original=self.config.read_bytes()
        plan=core.build_plan(self.game,'gravis',True,self.root/'runtime drive')
        self.assertTrue(plan.batch_text.startswith('@echo off\ngoto GUS\n'))
        self.assertIn('choice /C:12 /N Choose addon:',plan.batch_text)
        self.assertIn('goto N',plan.batch_text)
        self.assertIn('DUKE3D /gSECOND.GRP',plan.batch_text)
        self.assertNotIn('copy .\\gus\\*.*',plan.batch_text)
        self.assertIn('priority=higher,higher',plan.config_text)
        self.assertIn('cycles=125000',plan.config_text)
        self.assertIn('"disc one.iso" "disc two.iso"',plan.config_text)
        self.assertIn('fullscreen=true',plan.config_text)
        self.assertIn('@call Y:\\START.BAT',plan.config_text)
        self.assertEqual(self.config.read_bytes(),original)
        self.assertEqual(len(plan.copies),1)

    def test_crcrlf_duke_profile_preserves_custom_bindings_and_video(self):
        result=core._merge_duke_sound(CURRENT,PROFILE)
        self.assertIn(b'FXDevice=9\r\nMusicDevice=9',result)
        self.assertIn(b'Fire="F"',result)
        self.assertIn(b'ScreenWidth=800',result)
        self.assertIn(b'Version=1',result)
        self.assertNotIn(b'Fire="LCtrl"',result)

    def test_bad_sound_profile_cannot_replace_entire_config(self):
        with self.assertRaisesRegex(ValueError,'Sound Setup'):
            core._merge_duke_sound(CURRENT,b'[KeyDefinitions]\nFire="LCtrl"\n')

    def test_missing_profile_is_not_advertised(self):
        (self.directory/'DUKE3D/GUS/DUKE3D.CFG').unlink()
        self.assertEqual(core._supported(self.game),('original','creative'))

    def test_unsupported_gravis_rejected_without_guessing(self):
        restricted=core.Game('early','Early platformer',self.directory,self.config,self.root,('original',))
        with self.assertRaisesRegex(ValueError,'no supplied'):
            core.build_plan(restricted,'gravis')

    def test_generic_preset_discloses_settings_reset(self):
        (self.directory/'DUKE3D/SB16/TYRIAN.CFG').write_bytes(b'\x00\x01\x02')
        self.assertIn('may reset its controls',core._sound_note(self.game,self.game.sounds))
        self.assertIn('current setup',core._sound_note(self.game,self.game.sounds))

    def test_launch_merges_only_duke_audio_and_retains_backup(self):
        manager=core.LaunchManager(self.root/'state')
        process=Process()
        with patch('core.subprocess.Popen',return_value=process) as spawn:
            self.assertIs(manager.launch(self.game,'gravis'),process)
        current=(self.directory/'DUKE3D/DUKE3D.CFG').read_bytes()
        self.assertIn(b'FXDevice=9',current)
        self.assertIn(b'Fire="F"',current)
        self.assertEqual((self.root/'state/backups/Example/DUKE3D/DUKE3D.CFG').read_bytes(),CURRENT)
        self.assertFalse((self.directory/'DUKE3D/SC55.SEL').exists())
        self.assertIn(self.game.id,manager.running)
        self.assertEqual(spawn.call_args.args[0][0],'/usr/bin/dosbox')
        with self.assertRaisesRegex(RuntimeError,'already running'):
            manager.launch(self.game,'creative')
        manager.stop(self.game.id)
        self.assertEqual(manager.poll(),[(self.game.id,0)])

    def test_spawn_failure_restores_prior_config_and_deleted_marker(self):
        manager=core.LaunchManager(self.root/'state')
        with patch('core.subprocess.Popen',side_effect=OSError('not executable')):
            with self.assertRaisesRegex(OSError,'not executable'):
                manager.launch(self.game,'gravis')
        self.assertEqual((self.directory/'DUKE3D/DUKE3D.CFG').read_bytes(),CURRENT)
        self.assertTrue((self.directory/'DUKE3D/SC55.SEL').exists())
        self.assertEqual(manager.running,{})

    def test_preferences_round_trip(self):
        core.save_preferences({'Example':{'sound':'gravis','fullscreen':True}},self.root/'state')
        self.assertEqual(core.load_preferences(self.root/'state')['Example']['sound'],'gravis')

    def test_original_launch_does_not_prepare_card_or_write_base_config(self):
        original=self.config.read_bytes()
        plan=core.build_plan(self.game,'original',False)
        self.assertEqual(plan.copies,[])
        self.assertIsNone(plan.batch_text)
        self.assertEqual(self.config.read_bytes(),original)

    def test_shutdown_leaves_dosbox_running(self):
        manager=core.LaunchManager(self.root/'state')
        process=Process()
        with patch('core.subprocess.Popen',return_value=process): manager.launch(self.game)
        manager.shutdown()
        self.assertIsNone(process.poll())

    def test_last_log_survives_launcher_restart_and_records_exit(self):
        state=self.root/'state'
        manager=core.LaunchManager(state)
        process=Process()
        with patch('core.subprocess.Popen',return_value=process): manager.launch(self.game)
        expected=manager.last_log(self.game.id)
        self.assertTrue(expected.is_file())
        process.code=0
        manager.poll()
        reopened=core.LaunchManager(state)
        self.assertEqual(reopened.last_log(self.game.id),expected)
        record=json.loads(reopened._record_path(self.game.id).read_text(encoding='utf-8'))
        self.assertEqual(record['returncode'],0)
        self.assertGreaterEqual(record['ended_at'],record['started_at'])

    def test_last_log_rejects_outside_paths_and_corrupt_record(self):
        manager=core.LaunchManager(self.root/'state')
        unrelated=self.root/'unrelated.txt'
        unrelated.write_text('not a game log')
        record=manager._record_path(self.game.id)
        record.parent.mkdir(parents=True)
        for value in [[], {'game_id':'other-game','log_path':str(unrelated)}, {'game_id':self.game.id,'log_path':str(unrelated)}, {'game_id':self.game.id,'log_path':None}]:
            record.write_text(json.dumps(value),encoding='utf-8')
            self.assertIsNone(manager.last_log(self.game.id))
        self.assertEqual(unrelated.read_text(),'not a game log')

    def test_malformed_applied_card_state_does_not_prevent_launch(self):
        state=self.root/'state'
        key=hashlib.sha256(str(self.game.directory.resolve()).encode()).hexdigest()
        path=state/'applied-sound'/(key+'.json')
        path.parent.mkdir(parents=True)
        for text in ['[]','"unexpected string"','null','{truncated']:
            path.write_text(text,encoding='utf-8')
            manager=core.LaunchManager(state)
            process=Process()
            with patch('core.subprocess.Popen',return_value=process): manager.launch(self.game)
            manager.stop(self.game.id);manager.poll()

    def test_stop_tolerates_process_exiting_between_poll_and_signal(self):
        class ExitsAtSignal(Process):
            def terminate(self):
                self.code=0
                raise ProcessLookupError('process already exited')
        process=ExitsAtSignal()
        manager=core.LaunchManager(self.root/'state')
        with patch('core.subprocess.Popen',return_value=process): manager.launch(self.game)
        manager.stop(self.game.id)
        self.assertEqual(manager.poll(),[(self.game.id,0)])

    def test_launch_does_not_discard_previous_games_exit_event(self):
        manager=core.LaunchManager(self.root/'state')
        first=Process()
        with patch('core.subprocess.Popen',return_value=first):manager.launch(self.game)
        first.code=7
        next_game=core.Game('Next','Next game',self.directory,self.config,self.game.working_directory,('original',))
        second=Process()
        with patch('core.subprocess.Popen',return_value=second):manager.launch(next_game)
        self.assertNotIn(self.game.id,manager.running)
        self.assertEqual(manager.poll(),[(self.game.id,7)])
        self.assertEqual(manager.poll(),[])
        self.assertIn(next_game.id,manager.running)
        manager.stop(next_game.id)
        self.assertEqual(manager.poll(),[(next_game.id,0)])

    def test_relative_external_config_path_is_recognised(self):
        cwd=self.config.parent.parent
        self.assertTrue(core.LaunchManager._uses_config(['/usr/bin/dosbox','-conf','Example/dosbox.conf'],cwd,self.config))
        self.assertTrue(core.LaunchManager._uses_config(['/usr/bin/dosbox','-conf','other.conf','-conf',str(self.config)],cwd,self.config))
        self.assertFalse(core.LaunchManager._uses_config(['/bin/echo','-conf',str(self.config)],cwd,self.config))

    def test_missing_game_configuration_has_actionable_error(self):
        self.config.unlink()
        manager=core.LaunchManager(self.root/'state')
        with self.assertRaisesRegex(FileNotFoundError,'DOSBox configuration is missing'):
            manager.launch(self.game)
        self.assertEqual(manager.running,{})

    def test_latest_backup_keeps_customisations_from_later_card_switch(self):
        state=self.root/'state'
        manager=core.LaunchManager(state)
        first=Process()
        with patch('core.subprocess.Popen',return_value=first):manager.launch(self.game,'gravis')
        first.code=0;manager.poll()
        target=self.directory/'DUKE3D/DUKE3D.CFG'
        customised=target.read_bytes().replace(b'Fire="F"',b'Fire="J"')
        target.write_bytes(customised)
        second=Process()
        with patch('core.subprocess.Popen',return_value=second):manager.launch(self.game,'creative')
        self.assertEqual((state/'backups/Example/DUKE3D/DUKE3D.CFG').read_bytes(),CURRENT)
        self.assertEqual((state/'backups/Example/Latest sound switch/DUKE3D/DUKE3D.CFG').read_bytes(),customised)
        self.assertIn(b'Fire="J"',target.read_bytes())
        manager.stop(self.game.id);manager.poll()

    def test_rollback_failure_releases_lock_and_restores_other_files(self):
        manager=core.LaunchManager(self.root/'state')
        target=self.directory/'DUKE3D/DUKE3D.CFG'
        opened=[]
        original_open=Path.open
        original_atomic=core._atomic
        def observe_open(path,*args,**kwargs):
            handle=original_open(path,*args,**kwargs)
            if path.suffix=='.lock':opened.append(handle)
            return handle
        def limited_restore(path,data):
            if path==target and data==CURRENT:raise PermissionError('restore denied')
            return original_atomic(path,data)
        with patch('core.Path.open',new=observe_open),patch('core._atomic',side_effect=limited_restore),patch('core.subprocess.Popen',side_effect=OSError('spawn failed')):
            with self.assertRaisesRegex(RuntimeError,'Some settings could not be restored'):
                manager.launch(self.game,'gravis')
        self.assertTrue(opened and all(handle.closed for handle in opened))
        self.assertTrue((self.directory/'DUKE3D/SC55.SEL').exists())
        self.assertEqual(manager.running,{})

    def test_utf8_preferences_and_invalid_encoding_are_handled(self):
        state=self.root/'state'
        values={'Café':{'note':'日本語'}}
        core.save_preferences(values,state)
        self.assertEqual(core.load_preferences(state),values)
        (state/'preferences.json').write_bytes(b'\xff\xfe broken UTF-8')
        self.assertEqual(core.load_preferences(state),{})


if __name__=='__main__': unittest.main()
