# SPDX-License-Identifier: GPL-3.0-or-later
"""Public library discovery, preference and catalogue integration."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

import app
import core
import game_manager
import library_catalogue
import storage


class PublicLibraryTests(TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name).resolve()
        env = mock.patch.dict(os.environ, {"HOME":str(self.home)}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.root = self.home / "Games/eXoDOS"
        self.root.mkdir(parents=True)
        self.assets = self.home / "assets"
        self.assets.mkdir()

    def test_root_precedence_and_shared_discovery(self):
        self.assertEqual(core.library_root(), self.root)
        cfg = self.home / ".config/exodos-launcher/library-path"
        cfg.parent.mkdir(parents=True)
        cfg.write_text("~/Archive/My DOS\n")
        self.assertEqual(game_manager.GameManager().library, self.home/"Archive/My DOS")
        os.environ["EXODOS_LIBRARY"] = str(self.home/"Custom")
        self.assertEqual(core.library_root(), self.home/"Custom")
        self.assertEqual(core.library_root(self.home), self.root)
        self.assertEqual(game_manager.GameManager().library, core.library_root())

    def test_rejects_unsafe_roots(self):
        (self.home/"link").symlink_to(self.root)
        for path in ["relative", self.home, self.home/"link", self.home.parent, self.home/"a/../b"]:
            os.environ["EXODOS_LIBRARY"] = str(path)
            with self.subTest(path=path), self.assertRaises(ValueError):
                core.library_root()

    def test_discovery_checks_receipt_and_directory(self):
        folder = self.root/"eXoDOS/Example"
        launcher = self.root/"launchers/Example"
        folder.mkdir(parents=True)
        launcher.mkdir(parents=True)
        (launcher/"dosbox.conf").write_text("[autoexec]\n")
        receipt = launcher/"installation.json"
        for ident, directory in [("../x",folder), ("Other",folder), ("Example",self.home), ("Example",folder)]:
            receipt.write_text(json.dumps(dict(id=ident,name="Example",game_directory=str(directory))))
            self.assertEqual(len(core.discover_games()), int(ident=="Example" and directory==folder))
        receipt.write_text("{")
        self.assertFalse(core.discover_games())

    def test_metadata_and_shared_chart_ranks(self):
        game = SimpleNamespace(id="Example")
        (self.assets/"top100.json").write_text(json.dumps([
            {"id":"Example","title":"Expansion","rank":53},
            {"id":"Example","title":"Base","rank":3,"year":1994},
            {"id":"Missing","title":"Other","rank":2}]))
        (self.root/"catalogue.json").write_text(json.dumps({
            "Example":{"year":1997,"description":"Own notes","screenshots":None}}))
        data = library_catalogue.read(self.root, self.assets, [game])
        self.assertEqual(list(data), ["Example"])
        self.assertEqual(app.top100_ranks(data["Example"]), (3,53))
        self.assertEqual(app.top100_titles(data["Example"]), ["Base","Expansion"])
        self.assertEqual(data["Example"]["year"], 1997)
        self.assertNotIn("screenshots", data["Example"])
        (self.root/"catalogue.json").write_text("{")
        with mock.patch("sys.stderr"):
            data = library_catalogue.read(self.root, self.assets, [game])
        self.assertEqual(data["Example"]["year"], 1994)

    def test_media_is_rooted_in_library(self):
        outside = self.home/"external.png"
        outside.touch()
        (self.root/"link.png").symlink_to(outside)
        (self.root/"picture.PNG").touch()
        for name in ["../external.png", "link.png", str(outside), "bad.txt", None, "missing.png", "bad\0.png"]:
            self.assertIsNone(library_catalogue.image(name, self.root))
        self.assertEqual(library_catalogue.image("picture.PNG", self.root), self.root/"picture.PNG")

    def test_chart_has_no_personal_notes_or_game_downloads(self):
        rows = json.loads((app.ASSET_DIR/"top100.json").read_text())
        self.assertEqual(len(app.top100_entries(rows)), 100)
        self.assertTrue(all(set(r) <= {"title", "id", "year", "rank"} for r in rows))
        self.assertEqual(json.loads((app.ASSET_DIR/"catalogue.json").read_text()), {})

    def test_direct_entry_honours_edition_and_fullscreen(self):
        base = self.root/"dosbox.conf"
        base.write_text("[sdl]\nfullscreen=false\n")
        cga = self.root/"dosbox_cga.conf"
        cga.write_text(base.read_text())
        game = core.Game("Ultima1","Example",self.root,base,self.root,("original","creative"))
        core.save_preferences({"Ultima1":{"fullscreen":True,"sound":"creative","edition":"cga"}})
        with mock.patch("core.discover_games", return_value=[game]), mock.patch("core.LaunchManager") as factory:
            storage._direct("Ultima1", [])
            call = factory.return_value.launch.call_args
            self.assertEqual(call.args[0].config, cga)
            self.assertEqual(call.args[1:], ("original", True))
