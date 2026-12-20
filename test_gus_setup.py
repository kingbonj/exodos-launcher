# SPDX-License-Identifier: GPL-3.0-or-later
"""Supplemental native GUS routes preserve files and persisted sound choices."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import gus_setup


CONFIG = '[sdl]\noutput=opengl\n[sblaster]\nsbtype=sb16\n[gus]\ngus=true\ngusbase=240\ngusirq=5\ngusdma=3\n[autoexec]\nmount c "/installed/game"\nmount y "/media"\nimgmount d "Y:\\SOURCE.CUE" -t cdrom\nc:\ncall run\nexit\n'


class GusSetupTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def game(self, ident, files):
        for name,data in files.items():
            path = self.root/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(data)
        return SimpleNamespace(id=ident,directory=self.root)

    def test_supported_scope_and_unknown_ids(self):
        self.assertEqual(len(gus_setup.SUPPORTED),12)
        self.assertNotIn('soltys',gus_setup.SUPPORTED)
        self.assertEqual(gus_setup.note('unknown'),'')
        with self.assertRaises(ValueError):
            gus_setup.build(SimpleNamespace(id='unknown'),CONFIG)

    def test_supplied_alien_route_preserves_mounts_card_io_and_all_files(self):
        files={name:b'original' for name in ['SETGUS.BAT','ALNALLEY.EXE','GF166.COM','GF1MIDI.ADV','SAVEGAME.DAT']}
        game=self.game('AlienAly',files)
        config=CONFIG.replace('gusbase=240','gusbase=220').replace('gusirq=5','gusirq=7').replace('gusdma=3','gusdma=1')
        result=gus_setup.build(game,config)
        self.assertIn('set ULTRASND=220,1,1,7,7',result)
        self.assertIn('ULTRAMID\ncall SETGUS.BAT\nALNALLEY',result)
        self.assertEqual(result.split('[autoexec]')[0],config.split('[autoexec]')[0]+'\n')
        for line in ['mount c "/installed/game"','mount y "/media"','imgmount d "Y:\\SOURCE.CUE" -t cdrom']:
            self.assertIn(line,result)
        self.assertEqual({str(path.relative_to(self.root)):path.read_bytes() for path in self.root.rglob('*') if path.is_file()},files)

    def test_ssi_setup_is_skipped_after_native_driver_is_saved(self):
        game=self.game('gnb3fp',{'run.bat':b'', 'SOUND.BAT':b'', 'LOADPATS.EXE':b'',
                                'SOUND.CFG':b'header\0A32SP2FM.DLL\0A32SBPDG.DLL'})
        self.assertIn('call SOUND.BAT',gus_setup.build(game,CONFIG))
        (self.root/'SOUND.CFG').write_bytes(b'header\0GUSMID32.DLL\0GUSDIG32.DLL')
        result=gus_setup.build(game,CONFIG)
        self.assertNotIn('call SOUND.BAT',result)
        self.assertIn('LOADPATS\ncall RUN',result)

    def test_seventh_guest_retains_saved_native_music_and_hybrid_effects(self):
        files={'T7G/T7G.BAT':b'', 'T7G/GF1MIDI.ADV':b'', 'ULTRASND/ULTRAMID.EXE':b'',
               'T7G/GROOVIE.INI':b'[MAIN]\nmidi=GeneralMidi\npcm=SoundBlasterASP16\n[GeneralMidi]\nxmi=GF1MIDI.ADV\n'}
        game=self.game('7thguest',files)
        result=gus_setup.build(game,CONFIG)
        self.assertNotIn('\nINSTALL\n',result)
        self.assertNotIn('copy /Y',result)
        self.assertIn('sbtype=sb16',result)
        self.assertIn('C:\\ULTRASND\\ULTRAMID\ncall T7G',result)
        self.assertEqual((self.root/'T7G/GROOVIE.INI').read_bytes(),files['T7G/GROOVIE.INI'])

    def test_seventh_guest_switches_only_to_a_verified_native_ini_without_installing(self):
        files={'T7G/T7G.BAT':b'', 'T7G/GF1MIDI.ADV':b'', 'ULTRASND/ULTRAMID.EXE':b'',
               'T7G/GROOVIE.INI':b'[main]\nmidi=SoundBlaster\n[SoundBlaster]\nxmi=sbp2fm.adv\n',
               'T7G/GUS/GROOVIE.INI':b'[main]\nmidi=GeneralMidi\n[GeneralMidi]\nxmi=gf1midi.adv\n',
               'T7G/SAVEGAME.DAT':b'preserve-save'}
        game=self.game('7thguest',files)
        result=gus_setup.build(game,CONFIG)
        self.assertIn('copy /Y GUS\\GROOVIE.INI GROOVIE.INI >NUL',result)
        self.assertNotIn('INSTALL',result)
        self.assertEqual({str(path.relative_to(self.root)).replace('\\','/'):path.read_bytes() for path in self.root.rglob('*') if path.is_file()},files)

    def test_seventh_guest_missing_native_preset_never_falls_back_to_reinstallation(self):
        game=self.game('7thguest',{'T7G/T7G.BAT':b'', 'T7G/GF1MIDI.ADV':b'', 'ULTRASND/ULTRAMID.EXE':b'',
                                 'T7G/GROOVIE.INI':b'[main]\nmidi=Gravis\n[Gravis]\nxmi=mt32mpu.adv\n'})
        with self.assertRaisesRegex(ValueError,'verified native GF1MIDI'):
            gus_setup.build(game,CONFIG)

    def test_compilation_uses_volume_three_and_the_staged_media_drive(self):
        game=self.game('gnb5dd',{'GNB3/SOUND.BAT':b'', 'GNB3/LOADPATS.EXE':b'',
                                'GNB3/SOUND.CFG':b'GUSMID32.DLL'})
        result=gus_setup.build(game,CONFIG)
        self.assertIn('imgmount d "Y:\\GNB3.CUE" -t cdrom',result)
        self.assertIn('cd \\GNB3\nLOADPATS\ncall START2',result)
        self.assertIn('Volume III',gus_setup.note('gnb5dd'))

    def test_hmi_native_ids_avoid_repeated_sf2_setup(self):
        folder='GAMETEK/SSF2T/'
        game=self.game('SSF2T',{folder+name:b'' for name in ['SETUP.BAT','SSF2T.BAT','LOADPATS.EXE']})
        self.assertIn('call SETUP.BAT',gus_setup.build(game,CONFIG))
        (self.root/folder/'HMISET.CFG').write_text('[Digital]\nDeviceID=0xE023\n[Midi]\nDeviceID=0xA00A\n')
        result=gus_setup.build(game,CONFIG)
        self.assertNotIn('call SETUP.BAT',result)
        self.assertIn('LOADPATS\ncall SSF2T MIDI',result)

    def test_normality_has_independent_saved_region_settings(self):
        files={folder+'/'+name:b'' for folder in ['NORMAL','INTRPLAY/NORMAL'] for name in ['INSTALL.EXE','NORMAL.BAT','LOADPATS.EXE']}
        files['NORMAL/CONFIG.INI']=b'SoundCard=0xe023\nMusicCard=0xa00a\n'
        files['INTRPLAY/NORMAL/CONFIG.INI']=b'SoundCard=0xe018\nMusicCard=0xa009\n'
        game=self.game('NORMAL',files)
        result=gus_setup.build(game,CONFIG)
        self.assertEqual(result.count('\nINSTALL\n'),1)
        self.assertIn('Y:\\NORMUS.CUE',result)
        self.assertIn('Y:\\NORMUK.ISO',result)
        self.assertEqual(result.count('LOADPATS -Q -IINSTGRAV.INI'),2)

    def test_serf_city_keeps_a_genuine_saved_native_profile(self):
        files={name:b'' for name in ['SETTLERS/INSTALL.EXE','SETTLERS/SETTLERS.BAT','SETTLERS/LOADPATS.EXE']}
        files['SETTLERS/SNDSTUP.DAT']=b'A32GUSFM.ADV\0A32GUSDG.ADV'
        game=self.game('SerfCity',files)
        result=gus_setup.build(game,CONFIG)
        self.assertNotIn('\nINSTALL\n',result)
        self.assertIn('ULTRAMID -m100\nLOADPATS',result)
        self.assertEqual((self.root/'SETTLERS/SNDSTUP.DAT').read_bytes(),files['SETTLERS/SNDSTUP.DAT'])

    def test_opaque_lords_configuration_is_never_rewritten_or_forced_through_setup(self):
        files={name:b'original' for name in ['SETUP.EXE','LOD.EXE','PLAYMIDI.EXE','cfgdat.ld1','SAVE.DAT']}
        game=self.game('LODP196',files)
        result=gus_setup.build(game,CONFIG)
        self.assertIn('if errorlevel 2 SETUP\nLOD',result)
        self.assertNotIn('\nSETUP\n',result)
        self.assertNotIn('ULTRAMID\n',result)
        self.assertEqual((self.root/'cfgdat.ld1').read_bytes(),b'original')

    def test_missing_supplied_program_and_invalid_io_are_rejected(self):
        game=self.game('Dstroy',{'DS.EXE':b''})
        with self.assertRaises(ValueError):gus_setup.build(game,CONFIG)
        (self.root/'DATA').mkdir()
        (self.root/'DATA/GUS.DLL').touch()
        with self.assertRaises(ValueError):gus_setup.build(game,CONFIG.replace('gusirq=5','gusirq=bad'))


if __name__=='__main__':unittest.main()
