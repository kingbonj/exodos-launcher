# SPDX-License-Identifier: GPL-3.0-or-later
"""Inspected native-card routes and lossless preset-difference regressions."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import core
import native_sound


class NativeSoundTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.directory=self.root/'game'
        self.directory.mkdir()
        self.config=self.root/'dosbox.conf'
        self.config.write_text('[sdl]\npriority=higher,higher\n[gus]\ngus=true\ngusbase=240\ngusirq=5\ngusdma=2\n[sblaster]\nsbtype=sb16\nsbbase=220\n[autoexec]\nmount c "'+str(self.directory)+'"\nc:\ncall run\nexit\n',encoding='utf-8')

    def tearDown(self):self.temp.cleanup()

    def game(self,ident='Example'):
        return core.Game(ident,ident,self.directory,self.config,self.root,('original','creative','gravis'))

    def write(self,name,data):
        path=self.directory/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(data.encode('cp437') if isinstance(data,str) else data)
        return path

    def test_alias_and_flat_profiles_keep_native_io_and_original_files(self):
        batch=self.write('run.bat',':GRAVIS\nconfig -set "gusbase=220"\nconfig -set "sbbase=240"\ncopy SETUP.GUS SETUP.SPD\ngame\ngoto quit\n:SB\ncopy SETUP.SB SETUP.SPD\ngame\n:quit\nexit\n')
        self.write('SETUP.GUS',b'\x00\x05');self.write('SETUP.SB',b'\x00\x01')
        before=batch.read_bytes()
        self.assertEqual(core._supported(self.game()),('original','creative','gravis'))
        plan=core.build_plan(self.game(),'gravis')
        self.assertIn('goto GRAVIS',plan.batch_text)
        self.assertIn('gusbase=220',plan.config_text)
        self.assertIn('gusdma=2',plan.config_text)
        self.assertIn('sbbase=240',plan.config_text)
        self.assertEqual(plan.copies[0][1],self.directory/'SETUP.SPD')
        self.assertEqual(batch.read_bytes(),before)

    def test_zone66_uses_verified_native_switch_without_preset_folder(self):
        self.write('run.bat',':MT32\nZONE66 /u\ngoto quit\n:SB16\nZONE66 /s\n:quit\nexit\n')
        self.assertIn('gravis',core._supported(self.game('Zone66')))
        plan=core.build_plan(self.game('Zone66'),'gravis')
        self.assertIn('goto MT32',plan.batch_text)
        self.assertIn('ZONE66 /u',plan.batch_text)

    def test_zone66_label_alone_is_not_evidence_of_gravis(self):
        self.write('run.bat',':MT32\nZONE66 /m\n:SB16\nZONE66 /s\n')
        self.assertNotIn('gravis',core._supported(self.game('Zone66')))

    def test_original_outer_network_menu_survives_nested_sound_selection(self):
        self.write('run.bat',':menu\nchoice /C:12 /N Single or network\nif errorlevel 2 goto network\ncd OMF\ncall run\ngoto quit\n:network\nnetwork\n:quit\nexit\n')
        self.write('OMF/run.bat',':GUS\ncopy GUS/SETUP.CFG .\nomf\ngoto quit\n:SB16\ncopy SB16/SETUP.CFG .\nomf\n:quit\nexit\n')
        self.write('OMF/GUS/SETUP.CFG',b'\0\x02')
        self.write('OMF/SB16/SETUP.CFG',b'\0\x01')
        plan=core.build_plan(self.game('OneMustF'),'gravis')
        self.assertIn('Single or network',plan.batch_text)
        self.assertIn('@call Y:\\SOUND1.BAT',plan.batch_text)
        self.assertIn('goto GUS',plan.batch_files['SOUND1.BAT'])
        self.assertNotIn('copy GUS/',plan.batch_files['SOUND1.BAT'])

    def test_reserved_media_drive_and_genuine_bank_path(self):
        self.write('run.bat',':GUS\ngame\n:quit\nexit\n')
        (self.directory/'ULTRASND').mkdir()
        self.config.write_text(self.config.read_text().replace('[autoexec]','[autoexec]\nmount y "media"'))
        plan=core.build_plan(self.game(),'gravis')
        self.assertEqual(plan.wrapper_drive,'X')
        self.assertIn('mount y "media"',plan.config_text)
        self.assertIn('ultradir=C:\\ULTRASND',plan.config_text)
        self.assertIn('set PATH=%PATH%;C:\\ULTRASND',plan.batch_text)

    def test_ironcross_uses_supplied_gus_music_and_keeps_sb_effects(self):
        batch=self.write('run.bat',':GUS\ncopy .\\sb16\\*.* .\\\ncall GRAVIS.BAT\n:quit\nexit\n')
        self.write('GUS/IC.PRF',b'\0\x03');self.write('SB16/IC.PRF',b'\0\x01')
        plan=core.build_plan(self.game('ironcros'),'gravis')
        self.assertEqual(plan.copies[0][0].parent.name,'GUS')
        self.assertIn('sbtype=sb16',plan.config_text)
        self.assertIn('copy .\\sb16\\',batch.read_text())

    def test_front_lines_generated_native_profile_is_available(self):
        self.write('run.bat',':GUS\ncd FLINESCD\ncopy .\\gus\\*.* .\\\nC:\\ULTRASND\\ULTRAMID\n@call FLINES\ngoto quit\n:quit\nexit\n')
        self.write('FLINESCD/gus/SOUND.CFG',b'\0\x02')
        self.write('FLINESCD/gus/SETUP.CFG',b'\0\x02')
        plan=core.build_plan(self.game('fronline'),'gravis')
        self.assertEqual(len(plan.copies),2)
        self.assertIn('C:\\ULTRASND\\ULTRAMID',plan.batch_text)

    def test_battle_wrath_native_midi_keeps_existing_sb_digital(self):
        self.write('run.bat',':GUS\ncopy GUS/*.* .\ncall WRATH\n:quit\nexit\n')
        self.write('GUS/MIDPAK.ADV',b'GUS native MIDI')
        plan=core.build_plan(self.game('BattleWr'),'gravis')
        self.assertIn('sbtype=sb16',plan.config_text)
        self.assertIn('gus=true',plan.config_text)

    def test_black_knight_selects_actual_native_driver_without_modifying_preset(self):
        self.write('run.bat',':GUS\ncopy GUS/*.* .\nC:\\ULTRASND\\ULTRAMID\nbk\n:quit\nexit\n')
        preset=self.write('GUS/MIDPAK.ADV',b'MPU driver')
        driver=self.write('GF1MIDI.ADV',b'Advanced Gravis UltraSound native driver')
        plan=core.build_plan(self.game('BlackKni'),'gravis')
        self.assertEqual(plan.copies,[(driver,self.directory/'MIDPAK.ADV')])
        self.assertEqual(preset.read_bytes(),b'MPU driver')
        self.assertIn('sbtype=sb16',plan.config_text)

    def test_compilation_preserves_menu_without_forcing_gus_on_other_mods(self):
        original=':menu\nchoice /C:123\n:other\nothermod\n:GUS\ndoom\n'
        self.write('run.bat',original)
        plan=core.build_plan(self.game('eXoWAD'),'gravis')
        self.assertIn('choice /C:123',plan.batch_text)
        self.assertFalse(plan.batch_text.startswith('@echo off\ngoto GUS'))
        self.assertIn('sbtype=sb16',plan.config_text)

    def test_confirmed_direct_switch_and_id_do_not_guess_missing_command(self):
        self.config.write_text(self.config.read_text().replace('call run','BL'))
        game=self.game('Breaklin')
        self.assertEqual(core._supported(game),('original','gravis'))
        self.assertIn('\nBL /SOUND GUS\n',core.build_plan(game,'gravis').config_text)
        self.config.write_text(self.config.read_text().replace('BL','different'))
        self.assertNotIn('gravis',core._supported(game))

    def test_lemmings_floppy_route_and_scope_note(self):
        self.write('run.bat',':EPI1\ncd l3\nl3\ngoto quit\n:EPI2\ncd L3GUS\nl3\n:quit\nexit\n')
        (self.directory/'L3GUS').mkdir();(self.directory/'l3').mkdir()
        plan=core.build_plan(self.game('lemm3'),'gravis')
        self.assertIn('goto EPI2',plan.batch_text)
        self.assertIn('floppy',native_sound.note('lemm3'))

    def test_delete_copy_selector_preserves_custom_settings_at_actual_launch(self):
        self.write('run.bat',':GUS\ndel SETTINGS.CFG\ndel SC55.SEL\ncopy GUS/SETTINGS.CFG SETTINGS.CFG\ngame\n:quit\nexit\n')
        sb=b'[sound]\nCard=sb\n[controls]\nFire=Ctrl\n'
        self.write('GUS/SETTINGS.CFG',sb.replace(b'Card=sb',b'Card=gus'))
        self.write('SB16/SETTINGS.CFG',sb)
        current=sb.replace(b'Fire=Ctrl',b'Fire=J')+b'[video]\nWidth=1280\n'
        target=self.write('SETTINGS.CFG',current)
        marker=self.write('SC55.SEL',b'previous card')
        plan=core.build_plan(self.game(),'gravis')
        self.assertIn(marker,plan.deletes)
        manager=core.LaunchManager(self.root/'state')
        class Process:
            pid=12345678
            def poll(self):return None
        with patch('core.subprocess.Popen',return_value=Process()):manager.launch(self.game(),'gravis')
        try:
            self.assertEqual(target.read_bytes(),current.replace(b'Card=sb',b'Card=gus'))
            self.assertFalse(marker.exists())
            self.assertEqual((self.root/'state/backups/Example/SETTINGS.CFG').read_bytes(),current)
        finally:manager.shutdown()

    def test_delete_copy_launch_failure_restores_settings_and_old_card_marker(self):
        self.write('run.bat',':GUS\ndel SETTINGS.CFG\ndel SC55.SEL\ncopy GUS/SETTINGS.CFG SETTINGS.CFG\ngame\n:quit\nexit\n')
        sb=b'[sound]\nCard=sb\n[controls]\nFire=Ctrl\n'
        self.write('GUS/SETTINGS.CFG',sb.replace(b'Card=sb',b'Card=gus'))
        self.write('SB16/SETTINGS.CFG',sb)
        current=sb.replace(b'Fire=Ctrl',b'Fire=J')
        target=self.write('SETTINGS.CFG',current)
        marker=self.write('SC55.SEL',b'previous card')
        manager=core.LaunchManager(self.root/'state')
        with patch('core.subprocess.Popen',side_effect=OSError('spawn failed')):
            with self.assertRaisesRegex(OSError,'spawn failed'):manager.launch(self.game(),'gravis')
        self.assertEqual(target.read_bytes(),current)
        self.assertEqual(marker.read_bytes(),b'previous card')
        self.assertEqual(manager.running,{})


class NativePresetMergeTests(unittest.TestCase):
    def test_save_and_custom_binary_fields_survive_audio_delta(self):
        sb=bytes(range(100));gus=bytearray(sb);gus[90]=4;gus[95]=8
        current=bytearray(sb+b'new save tail');current[3]=201;current[80]=202
        result=native_sound.merge(bytes(current),bytes(gus),[sb],'HOCUS.SAV')
        expected=bytearray(current);expected[90]=4;expected[95]=8
        self.assertEqual(result,bytes(expected))

    def test_identical_supplied_presets_preserve_current_customisation(self):
        self.assertEqual(native_sound.merge(b'custom episode path',b'profile',[b'profile'],'BLOOD.INI'),b'custom episode path')

    def test_text_merge_preserves_controls_video_paths_and_line_endings(self):
        sb=b'[setup]\r\nMusic=sb\r\nPath=D:\\GAME\r\n[controls]\r\nFire=Ctrl\r\n'
        gus=sb.replace(b'Music=sb',b'Music=gus').replace(b'Fire=Ctrl',b'Fire=Space')
        current=sb.replace(b'D:\\GAME',b'Y:\\CUSTOM').replace(b'Fire=Ctrl',b'Fire=J')
        result=native_sound.merge(current,gus,[sb],'RESOURCE.CFG')
        self.assertEqual(result,current.replace(b'Music=sb',b'Music=gus'))

    def test_scripts_are_whole_variants_not_configuration_fields(self):
        selected=b'call ULTRAMID\r\ncall GAME\r\n'
        other=b'call SOUNDBLASTER\r\ncall GAME\r\n'
        self.assertEqual(native_sound.merge(b'call CUSTOM\r\n',selected,[other],'SOUND.BAT'),selected)

    def test_orion_command_options_preserve_media_language_and_custom_switches(self):
        current=b'/dY /l2 /m+ /j+ /s+ /a+ /$c3 /$a220 /$i7 /$d1 /$h5 /@c0\r\n'
        selected=b'/dD /l0 /m+ /j- /s+ /a+ /$c7 /$a240 /$i5 /@c8 /@a240 /@i5\r\n'
        sb=b'/dD /l0 /m+ /j- /s+ /a+ /$c3 /$a220 /$i7 /$d1 /$h5 /@c6 /@a220 /@i7 /@d1 /@h5\r\n'
        result=native_sound.merge(current,selected,[sb],'ORION.INI')
        self.assertTrue(result.startswith(b'/dY /l2 /m+ /j+ /s+ /a+ '))
        self.assertIn(b'/$c7 /$a240 /$i5 /@c8 /@a240 /@i5',result)
        self.assertNotIn(b'/@c0',result)

    def test_variable_length_pinball_profile_keeps_existing_save_tail(self):
        selected=b'\0\x04\x02\0\x03\0'+bytes(104)
        other=b'\0\x01\x01\0\x01\0'+bytes(4)
        current=other+b'PLAYER HIGH SCORES'
        result=native_sound.merge(current,selected,[other],'CONFIG.PIN')
        self.assertEqual(result[10:len(current)],b'PLAYER HIGH SCORES')
        self.assertEqual(result[1:3],b'\x04\x02')

    def test_truncated_current_binary_preset_fails_instead_of_resetting_save(self):
        with self.assertRaisesRegex(ValueError,'shorter'):
            native_sound.merge(b'\0',b'\0\x01\0',[b'\0\x02\0'],'SAVE.DAT')

    def test_missing_section_cannot_append_sound_setting_under_controls(self):
        with self.assertRaisesRegex(ValueError,'required section'):
            native_sound.merge(b'[controls]\nFire=J\n',b'[sound]\nCard=gus\n',[b'[sound]\nCard=sb\n'],'GAME.CFG')


if __name__=='__main__':unittest.main()
