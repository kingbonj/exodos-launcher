# SPDX-License-Identifier: GPL-3.0-or-later
"""Disposable-library removal/restore, scope, shared-package and rollback tests."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from core import Game
import game_manager as gm


class ManagementTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.home=Path(self.temp.name)
        self.library=self.home/"Games/eXoDOS"
        self.state=self.home/".local/state/exodos-launcher"
        self.state.mkdir(parents=True)
        self.manager=gm.GameManager(self.home,self.state)
        self.games={}
        package=b"a shared read-only disc package"
        self.package=self.library/"storage/Shared.zip"
        self.package.parent.mkdir(parents=True)
        self.package.write_bytes(package)
        self.index={"version":1,"before":1000,"games":{},"packages":{"Shared":{
            "file":"Shared.zip","size":len(package),"sha256":hashlib.sha256(package).hexdigest(),
            "users":["A","B"],"entries":{}}}}
        self.preferences={"A":{"sound":"gravis","artwork":"a.png"},"B":{"sound":"creative","artwork":"b.png"}}
        self.history={"version":1,"favorites":["A","B"],"ui":{"last_selected":"A","view":"details"},
            "totals":{"A":{"launches":2},"B":{"launches":3}},
            "history":[{"token":"sessionA","game_id":"A","started_at":1,"status":"finished"},
                       {"token":"sessionB","game_id":"B","started_at":2,"status":"finished"}]}
        for ident in ("A","B"):
            directory=self.library/"eXoDOS"/ident; directory.mkdir(parents=True)
            (directory/"RUN.EXE").write_bytes(b"game")
            (directory/"unknown.937").write_bytes(("personal save "+ident).encode())
            launcher=self.library/"launchers"/ident; launcher.mkdir(parents=True)
            (launcher/"dosbox.conf").write_text('mount c "'+str(directory)+'"\n',encoding="utf-8")
            (launcher/"launch.sh").write_text("#!/bin/sh\n",encoding="utf-8")
            (launcher/"managed-media").touch()
            name="Game "+ident
            desktop=self.library/(name+".desktop")
            desktop.write_text('Exec="'+str(launcher/"launch.sh")+'"\n',encoding="utf-8")
            receipt={"id":ident,"name":name,"game_directory":str(directory),"launcher":str(launcher/"launch.sh"),
                "desktop_launcher":str(desktop),"sha256":"a"*64,"archive":str(self.library/"archives"/(name+".zip"))}
            self.write(launcher/"installation.json",receipt)
            self.games[ident]=Game(ident,name,directory,launcher/"dosbox.conf",self.library,("original",))
            self.index["games"][ident]={"title":name,"profile":"disc","package":"Shared","source_sha":"a"*64,
                "archive_name":name+".zip","entrypoints":["RUN.EXE"]}
            backup=self.state/"backups"/ident; backup.mkdir(parents=True)
            (backup/"controls.cfg").write_text("custom controls "+ident)
            applied=self.state/"applied-sound"/(self.manager._key(directory)+".json")
            self.write(applied,{"sound":"original"})
            run=self.state/"runs"/("20261220-"+ident); run.mkdir(parents=True)
            (run/"dosbox.conf").write_text('mount c "'+str(directory)+'"\n',encoding="utf-8")
            (run/"dosbox.log").write_text("private log "+ident)
            last=self.state/"last-runs"/(hashlib.sha256(ident.encode()).hexdigest()+".json")
            self.write(last,{"game_id":ident,"log_path":str(run/"dosbox.log"),"config_path":str(run/"dosbox.conf")})
            option=self.library/"storage/options"/(ident+".original"); option.parent.mkdir(exist_ok=True)
            option.touch()
        self.write(self.manager.index_path,self.index)
        self.write(self.state/"preferences.json",self.preferences)
        self.write(self.state/"library.json",self.history)
        self.external=patch("core.LaunchManager._externally_running",return_value=False)
        self.external.start()

    def tearDown(self):
        self.external.stop(); self.temp.cleanup()

    def write(self,path,value):
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(value,indent=2)+"\n",encoding="utf-8")

    def read(self,path): return json.loads(path.read_text(encoding="utf-8"))

    def remove(self,ident="A",keep=True):
        preview=self.manager.preview(self.games[ident])
        return self.manager.remove(self.games[ident],keep_settings=keep,expected_token=preview["token"])

    def test_preview_is_read_only_and_explains_shared_usage(self):
        before={str(p):p.stat().st_mtime_ns for p in self.home.rglob("*")}
        preview=self.manager.preview(self.games["A"])
        self.assertEqual(before,{str(p):p.stat().st_mtime_ns for p in self.home.rglob("*")})
        self.assertEqual(preview["package_users"],["A","B"])
        self.assertGreater(preview["shared_bytes"],0)
        self.assertNotIn(str(self.package),preview["paths"])
        self.assertEqual(preview["reclaimed_bytes"],0)

    def test_default_removal_retains_unknown_saves_and_shared_package(self):
        receipt=self.remove()
        self.assertFalse(self.games["A"].directory.exists())
        self.assertTrue(self.package.exists())
        self.assertEqual(self.read(self.manager.index_path)["packages"]["Shared"]["users"],["B"])
        self.assertEqual(self.read(self.state/"preferences.json"),self.preferences)
        retained=Path(receipt["retained_path"])
        self.assertEqual(next(retained.rglob("unknown.937")).read_bytes(),b"personal save A")
        self.assertTrue(receipt["restore_available"])
        self.assertTrue((self.manager.trash/"info"/("exodos-A-"+receipt["token"]+".trashinfo")).is_file())

    def test_all_data_removal_clears_only_selected_state_and_logs(self):
        receipt=self.remove(keep=False)
        self.assertEqual(self.read(self.state/"preferences.json"),{"B":self.preferences["B"]})
        history=self.read(self.state/"library.json")
        self.assertEqual(history["favorites"],["B"])
        self.assertNotIn("A",history["totals"])
        self.assertEqual([r["game_id"] for r in history["history"]],["B"])
        self.assertNotIn("last_selected",history["ui"])
        self.assertFalse((self.state/"backups/A").exists())
        self.assertFalse((self.state/"runs/20261220-A").exists())
        self.assertTrue((self.state/"runs/20261220-B/dosbox.log").is_file())
        self.assertFalse((self.library/"storage/options/A.original").exists())
        self.assertTrue((self.library/"storage/options/B.original").exists())
        self.assertEqual(receipt["retained_bytes"],0)

    def test_restore_all_data_merges_other_games_new_state(self):
        receipt=self.remove(keep=False)
        prefs=self.read(self.state/"preferences.json"); prefs["B"]["artwork"]="new.png"; self.write(self.state/"preferences.json",prefs)
        result=self.manager.restore(receipt["token"])
        self.assertEqual(result["status"],"restored")
        self.assertEqual(self.games["A"].directory.joinpath("unknown.937").read_bytes(),b"personal save A")
        self.assertEqual(self.read(self.state/"preferences.json")["A"],self.preferences["A"])
        self.assertEqual(self.read(self.state/"preferences.json")["B"]["artwork"],"new.png")
        self.assertTrue((self.state/"backups/A/controls.cfg").is_file())
        self.assertTrue((self.state/"runs/20261220-A/dosbox.log").is_file())
        self.assertEqual(set(self.read(self.manager.index_path)["packages"]["Shared"]["users"]),{"A","B"})
        self.assertFalse(Path(receipt["trash_path"]).exists())
        self.assertFalse((self.manager.trash/"info"/("exodos-A-"+receipt["token"]+".trashinfo")).exists())

    def test_default_restore_removes_only_its_empty_trash_bundle(self):
        receipt=self.remove()
        self.manager.restore(receipt["token"])
        self.assertTrue(self.games["A"].directory.is_dir())
        self.assertFalse(Path(receipt["trash_path"]).exists())
        self.assertEqual(self.manager.list_removed(),[])

    def test_stale_preview_is_rejected_without_moving_files(self):
        preview=self.manager.preview(self.games["A"])
        (self.games["A"].directory/"unknown.937").write_text("newer save")
        with self.assertRaises(gm.ConflictError): self.manager.remove(self.games["A"],expected_token=preview["token"])
        self.assertTrue(self.games["A"].directory.is_dir())

    def test_external_dosbox_blocks_removal(self):
        preview=self.manager.preview(self.games["A"])
        with patch("core.LaunchManager._externally_running",return_value=True):
            with self.assertRaises(gm.BusyError): self.manager.remove(self.games["A"],expected_token=preview["token"])
        self.assertTrue(self.games["A"].directory.is_dir())

    @unittest.skipUnless(__import__('os').name=="posix","Native shared flock check")
    def test_live_core_game_flock_blocks_removal(self):
        preview=self.manager.preview(self.games["A"])
        (self.state/"locks").mkdir()
        with gm._flock(self.manager._game_lock(self.games["A"].directory),nonblocking=True):
            self.assertTrue(self.manager.preview(self.games["A"])["running"])
            with self.assertRaises(gm.BusyError): self.manager.remove(self.games["A"],expected_token=preview["token"])

    def test_tampered_external_receipt_path_is_rejected(self):
        path=self.games["A"].config.parent/"installation.json"
        receipt=self.read(path); receipt["game_directory"]=str(self.home/"personal")
        self.write(path,receipt)
        with self.assertRaises(gm.ManagementError): self.manager.preview(self.games["A"])

    def test_symlink_in_game_is_rejected(self):
        target=self.home/"personal.txt"; target.write_text("private")
        try: (self.games["A"].directory/"linked.txt").symlink_to(target)
        except OSError: self.skipTest("Symlinks unavailable")
        with self.assertRaises(gm.ManagementError): self.manager.preview(self.games["A"])
        self.assertEqual(target.read_text(),"private")

    def test_different_game_archive_is_not_removed(self):
        archive=self.library/"archives/Game A.zip"; archive.parent.mkdir()
        with zipfile.ZipFile(archive,"w") as bundle: bundle.writestr("B/owner.sav",b"B save")
        with self.assertRaises(gm.ManagementError): self.manager.preview(self.games["A"])
        self.assertTrue(archive.is_file())

    def test_last_user_removal_and_first_user_restore_preserves_other_recovery(self):
        first=self.remove("A"); second=self.remove("B")
        self.assertFalse(self.package.exists())
        second_record=self.manager._load_record(second["token"])
        media=next(row for row in second_record["moves"] if row["kind"]=="media")
        borrowed=self.manager._payload(second_record,media)
        original=borrowed.read_bytes()
        self.manager.restore(first["token"])
        self.assertEqual(borrowed.read_bytes(),original)
        self.assertEqual(self.read(self.manager.index_path)["packages"]["Shared"]["users"],["A"])
        self.manager.restore(second["token"])
        self.assertEqual(set(self.read(self.manager.index_path)["packages"]["Shared"]["users"]),{"A","B"})
        self.assertFalse(borrowed.exists())
        self.assertFalse(Path(second["trash_path"]).exists())

    def test_shared_restore_in_reverse_order_merges_both_users(self):
        first=self.remove("A"); second=self.remove("B")
        self.manager.restore(second["token"]); self.manager.restore(first["token"])
        self.assertEqual(set(self.read(self.manager.index_path)["packages"]["Shared"]["users"]),{"A","B"})

    def test_empty_trash_reports_missing_media_without_touching_retained_saves(self):
        first=self.remove("A"); second=self.remove("B")
        shutil.rmtree(second["trash_path"])
        rows={r["id"]:r for r in self.manager.list_removed()}
        self.assertFalse(rows["A"]["restore_available"])
        with self.assertRaises(gm.ManagementError): self.manager.restore(first["token"])
        self.assertEqual(next(Path(first["retained_path"]).rglob("unknown.937")).read_bytes(),b"personal save A")

    def test_empty_shortcut_trash_does_not_destroy_retained_game_restore(self):
        receipt=self.remove(); shutil.rmtree(receipt["trash_path"])
        restored=self.manager.restore(receipt["token"])
        self.assertTrue(self.games["A"].directory.is_dir())
        self.assertIn("desktop",restored["warning"])

    def test_reinstalled_game_blocks_stale_restore(self):
        receipt=self.remove(); self.games["A"].directory.mkdir()
        (self.games["A"].directory/"new.sav").write_text("new install")
        with self.assertRaises(gm.ConflictError): self.manager.restore(receipt["token"])
        self.assertEqual((self.games["A"].directory/"new.sav").read_text(),"new install")
        self.assertTrue(next(Path(receipt["retained_path"]).rglob("unknown.937")).is_file())

    def test_recovery_record_parent_traversal_is_rejected(self):
        receipt=self.remove(); path=self.manager._record_dir(receipt["token"])/"record.json"
        record=self.read(path); record["archive_name"]="../../personal.zip"; self.write(path,record)
        with self.assertRaises(gm.ManagementError): self.manager.restore(receipt["token"])

    def test_index_package_parent_traversal_is_rejected(self):
        self.index["packages"]["Shared"]["file"]="../personal.zip"; self.write(self.manager.index_path,self.index)
        with self.assertRaises(gm.ManagementError): self.manager.preview(self.games["A"])

    def fail_once(self,path):
        original=gm._atomic; state={"raised":False}
        def failure(target,data):
            if target==path and not state["raised"]:
                state["raised"]=True; raise OSError("injected write failure")
            return original(target,data)
        return failure

    def test_index_write_failure_rolls_back_every_game_move(self):
        preview=self.manager.preview(self.games["A"])
        with patch("game_manager._atomic",side_effect=self.fail_once(self.manager.index_path)):
            with self.assertRaises(gm.ManagementError): self.manager.remove(self.games["A"],expected_token=preview["token"])
        self.assertTrue(self.games["A"].directory.is_dir())
        self.assertTrue(self.games["A"].config.is_file())
        self.assertEqual(self.read(self.manager.index_path),self.index)
        self.assertEqual(self.manager.list_removed(),[])

    def test_shared_json_failure_rolls_back_index_state_and_files(self):
        preview=self.manager.preview(self.games["A"])
        with patch("game_manager._atomic",side_effect=self.fail_once(self.state/"library.json")):
            with self.assertRaises(gm.ManagementError): self.manager.remove(self.games["A"],False,preview["token"])
        self.assertEqual(self.read(self.state/"preferences.json"),self.preferences)
        self.assertEqual(self.read(self.state/"library.json"),self.history)
        self.assertEqual(self.read(self.manager.index_path),self.index)
        self.assertTrue((self.state/"backups/A/controls.cfg").is_file())

    def test_restore_failure_rolls_back_to_removal(self):
        receipt=self.remove(keep=False)
        with patch("game_manager._atomic",side_effect=self.fail_once(self.state/"library.json")):
            with self.assertRaises(gm.ManagementError): self.manager.restore(receipt["token"])
        self.assertFalse(self.games["A"].directory.exists())
        self.assertNotIn("A",self.read(self.manager.index_path)["games"])
        self.assertNotIn("A",self.read(self.state/"preferences.json"))
        self.assertTrue(self.manager.list_removed()[0]["restore_available"])

    def test_failed_borrowed_package_copy_removes_own_partial_file(self):
        first=self.remove("A"); second=self.remove("B")
        def broken(source,output,*args): output.write(b"partial"); raise OSError("copy failed")
        with patch("shutil.copyfileobj",side_effect=broken):
            with self.assertRaises(gm.ManagementError): self.manager.restore(first["token"])
        self.assertFalse(self.package.exists())
        self.assertFalse(self.games["A"].directory.exists())
        self.assertTrue(self.manager._bundle(self.manager._load_record(second["token"])).is_dir())

    def test_restore_preserves_unexpected_trash_files(self):
        receipt=self.remove(); extra=Path(receipt["trash_path"])/"owner-note.txt"; extra.write_text("keep")
        result=self.manager.restore(receipt["token"])
        self.assertEqual(extra.read_text(),"keep")
        self.assertIn("preserved",result["warning"])

    def test_interrupted_removal_recovers_original_locations_and_state(self):
        receipt=self.remove(keep=False)
        path=self.manager._record_dir(receipt["token"])/"record.json"
        record=self.read(path); record["status"]="preparing"; self.write(path,record)
        result=self.manager.restore(receipt["token"])
        self.assertEqual(result["status"],"rolled_back")
        self.assertTrue(self.games["A"].directory.is_dir())
        self.assertEqual(self.read(self.state/"preferences.json"),self.preferences)
        self.assertEqual(self.read(self.manager.index_path),self.index)

    def test_recovery_refuses_newer_original_location(self):
        receipt=self.remove()
        path=self.manager._record_dir(receipt["token"])/"record.json"
        record=self.read(path); record["status"]="recovery_required"; self.write(path,record)
        self.games["A"].directory.mkdir(); (self.games["A"].directory/"new.sav").write_text("new")
        with self.assertRaises(gm.ConflictError): self.manager.restore(receipt["token"])
        self.assertEqual((self.games["A"].directory/"new.sav").read_text(),"new")

    def test_tampered_log_identity_does_not_remove_another_games_logs(self):
        path=self.state/"last-runs"/(hashlib.sha256(b"A").hexdigest()+".json")
        record=self.read(path); record["game_id"]="B"; self.write(path,record)
        with self.assertRaises(gm.ManagementError): self.manager.preview(self.games["A"])
        self.assertTrue((self.state/"runs/20261220-B/dosbox.log").is_file())

    def test_legacy_original_duke_path_is_outside_automatic_scope(self):
        game=Game("Duke3D","Original Duke",self.home/"Games/Duke Nukem 3D/Duke3D",self.home/"Games/Duke Nukem 3D/dosbox.conf",self.home/"Games/Duke Nukem 3D",("original",))
        with self.assertRaises(gm.ManagementError): self.manager.preview(game)

    def test_parent_traversal_is_rejected_before_resolution(self):
        with self.assertRaises(gm.ManagementError): self.manager._check(self.library/"storage/../../../personal.txt")

    def test_shortcut_comment_cannot_disguise_another_target(self):
        path=self.library/"Game A.desktop"
        path.write_text("# "+str(self.games["A"].config.parent/"launch.sh")+"\nExec=\""+str(self.games["B"].config.parent/"launch.sh")+"\"\n",encoding="utf-8")
        with self.assertRaises(gm.ManagementError): self.manager.preview(self.games["A"])

    def test_tampered_non_string_package_users_are_rejected(self):
        self.index["packages"]["Shared"]["users"]=[{"id":"A"}]
        self.write(self.manager.index_path,self.index)
        with self.assertRaises(gm.ManagementError): self.manager.preview(self.games["A"])


if __name__=="__main__": unittest.main()
