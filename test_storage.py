# SPDX-License-Identifier: GPL-3.0-or-later
"""Small media fixtures for the lossless launch and recovery paths."""
import hashlib, json, os, tempfile, unittest, zipfile
from pathlib import Path
from unittest.mock import patch
import core
import storage

def digest(b):
    return hashlib.sha256(b).hexdigest()

class MediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.lib = Path(self.temp.name)
        self.db = self.lib/'storage'
        self.db.mkdir()
        self.play = self.lib/'eXoDOS'/'Demo'
        self.play.mkdir(parents=True)
        self.save = self.play/'SAVE.001'
        self.save.write_bytes(b'my progress')
        self.conf = self.lib/'launchers'/'Demo'/'dosbox.conf'
        self.conf.parent.mkdir(parents=True)
        self.game = core.Game('Demo','Demo',self.play,self.conf,self.lib,('original',))
        self.mount = 'imgmount d "'+str(self.play/'cd'/'track.cue')+'" -t cdrom'
        self.conf.write_text(f'[autoexec]\nmount c "{self.play}"\n{self.mount}\nc:\n')
        self.work = self.lib/'work'
        self.data = b'a'*2048+b'b'*73
        def sector(b):return b'H'*16+b.ljust(2048,b'_')+b'T'*288
        self.raw = sector(b'not selected')+sector(self.data[:2048])+sector(self.data[2048:])
        self.package = self.db/'shared.zip'
        files={'track.bin':self.raw, 'track.cue':b'FILE "track.bin" BINARY\nTRACK 01 MODE1/2352\n'}
        with zipfile.ZipFile(self.package,'w',zipfile.ZIP_DEFLATED) as z:
            for name, value in files.items():z.writestr(name,value)
        self.entry = dict(profile='folder',package='Shared',media_dir='cd',mount=self.mount)
        self.pack = dict(file='shared.zip',size=self.package.stat().st_size,sha256=digest(self.package.read_bytes()),
            entries={k:dict(sha256=digest(v),size=len(v)) for k,v in files.items()},
            users=['Demo','Other'],folder=dict(label='DEMO',sector=2352,skip=16,image='track.bin',
            files=[dict(path='DOS/VOICE.DAT',size=len(self.data),offset=2352,sha256=digest(self.data))]))
        self.index = dict(version=1,before=123456,games={'Demo':self.entry},packages={'Shared':self.pack})
        self.dbfile=self.db/'index.json'
        self.write_index()

    def write_index(self):self.dbfile.write_text(json.dumps(self.index))

    def test_gravis_receipt_and_explicit_choices(self):
        from dataclasses import replace
        game=replace(self.game,sounds=("original","creative","gravis"))
        receipt=game.config.parent/"installation.json"
        self.assertEqual(storage.preferred_sound(game),"original")
        receipt.write_text(json.dumps(dict(id="Demo",default_sound="gravis")))
        self.assertEqual(storage.preferred_sound(game),"gravis")
        self.assertEqual(storage.preferred_sound(game,{"sound":"original"}),"original")
        self.assertEqual(storage.preferred_sound(game,{"sound":"creative"}),"creative")
        self.assertEqual(storage.preferred_sound(self.game),"original")
        receipt.write_text(json.dumps(dict(id="Other",default_sound="gravis")))
        self.assertEqual(storage.preferred_sound(game),"original")

    def test_menu_driven_disc_switches(self):
        self.entry.update(profile="disc",menu_disc="menu")
        self.write_index()
        text=storage.prepare(self.game,self.work)
        self.assertIn('mount y "'+str(self.work/'disc')+'"',text)
        self.assertNotIn('imgmount d',text)
        self.entry.update(menu_disc="swap")
        self.write_index()
        swap=storage.prepare(self.game,self.lib/'other')
        self.assertIn('imgmount d "',swap)
        self.assertIn('mount y "',swap)
        self.conf.write_text(self.conf.read_text()+'mount y "other"\n')
        with self.assertRaisesRegex(ValueError,"menu disc"):
            storage.prepare(self.game,self.lib/'overlap')

    def test_selected_sectors_and_original_round_trip(self):
        before = self.conf.read_bytes()
        conf = storage.prepare(self.game,self.work)
        self.assertIn('-t cdrom -label DEMO',conf)
        self.assertEqual((self.work/'disc/DOS/VOICE.DAT').read_bytes(),self.data)
        self.assertFalse((self.work/'disc/track.bin').exists())
        storage.set_original(self.game,True)
        self.assertTrue(storage.uses_original(self.game))
        conf = storage.prepare(self.game,self.lib/'original')
        self.assertIn('imgmount d ',conf)
        self.assertEqual((self.lib/'original/disc/track.bin').read_bytes(),self.raw)
        storage.set_original(self.game,False)
        self.assertFalse(storage.uses_original(self.game))
        self.assertEqual(before,self.conf.read_bytes())
        self.assertEqual(self.save.read_bytes(),b'my progress')

    def test_installed_and_unmanaged(self):
        self.entry['profile']='installed'
        self.write_index()
        self.assertNotIn('imgmount',storage.prepare(self.game,None))
        self.dbfile.unlink()
        self.assertEqual(storage.prepare(self.game,None),self.conf.read_text())
        (self.conf.parent/'managed-media').touch()
        with self.assertRaises(RuntimeError):storage.prepare(self.game,None)

    def test_corruption_and_changed_config_are_reported(self):
        self.assertEqual(storage.verify(self.game)['errors'],[])
        self.package.write_bytes(b'incomplete')
        self.assertTrue(storage.verify(self.game)['errors'])
        with self.assertRaises(RuntimeError):storage.prepare(self.game,self.work)
        self.conf.write_text('[autoexec]\n')
        with self.assertRaises(ValueError):storage.prepare(self.game,self.work)
        self.assertEqual(self.save.read_bytes(),b'my progress')

    def test_no_escape_or_user_data_overwrite(self):
        self.pack['folder']['files'][0]['path']='../../eXoDOS/Demo/SAVE.001'
        self.write_index()
        with self.assertRaises(ValueError):storage.prepare(self.game,self.work)
        self.assertEqual(self.save.read_bytes(),b'my progress')

    def test_shared_accounting(self):
        r=storage.snapshot(self.game)
        self.assertEqual(r['shared_count'],2)
        self.assertGreater(r['shared_bytes'],0)
        self.assertEqual(r['mode'],'Shared CD folder')

    @unittest.skipUnless(os.name=='posix','Linux session locks')
    def test_session_cleanup_and_locks(self):
        base = self.lib/'private'
        base.mkdir()
        with patch.object(storage,'_session_parent',return_value=base):
            a=storage.Session(self.game)
            b=storage.Session(self.game)
            self.assertTrue((a.path/'disc/DOS/VOICE.DAT').is_file())
            pa,pb=a.path,b.path
            a.close()
            self.assertFalse(pa.exists())
            self.assertTrue(pb.exists())
            b.close()
            self.assertFalse(pb.exists())
        self.assertEqual(self.save.read_bytes(),b'my progress')

    @unittest.skipUnless(os.name=='posix','Linux session locks')
    def test_failed_prepare_and_start_do_not_touch_saves(self):
        base=self.lib/'private'
        base.mkdir()
        with patch.object(storage,'_session_parent',return_value=base):
            with patch.object(core.subprocess,'Popen',side_effect=OSError('test')):
                with self.assertRaises(OSError):core.LaunchManager(self.lib/'state').launch(self.game)
            self.assertEqual(list(base.iterdir()),[])
            self.pack['folder']['files'][0]['sha256']='0'*64
            self.write_index()
            with self.assertRaises(ValueError):storage.Session(self.game)
            self.assertEqual(list(base.iterdir()),[])
        self.assertEqual(self.save.read_bytes(),b'my progress')
