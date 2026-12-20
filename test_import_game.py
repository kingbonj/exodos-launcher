# SPDX-License-Identifier: GPL-3.0-or-later
"""Import and recovery checks. The fixture files contain no executable code."""

import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
import zipfile

import core
import game_manager as gm
import import_game
import storage


@unittest.skipUnless(os.name == "posix", "The launcher imports games on Linux")
class ImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "Home with spaces"
        self.home.mkdir()
        self.root = self.home / "Games/eXoDOS"
        self.source = self.base / "Source"
        self.source.mkdir()
        self.archive = self.base / "files.zip"
        self.args = ["--id", "Demo", "--name", "Disk test"]
        env = patch.dict(os.environ, HOME=str(self.home), PATH="/usr/bin:/bin", clear=True)
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *args, error=None):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            if error is None:
                import_game.main(list(map(str, args)))
            else:
                with self.assertRaises(SystemExit) as result:
                    import_game.main(list(map(str, args)))
                self.assertEqual(result.exception.code, 2)
                self.assertIn(error, out.getvalue())
        return out.getvalue()

    def make_zip(self, *paths):
        with zipfile.ZipFile(self.archive, "w", zipfile.ZIP_DEFLATED) as z:
            for path in paths:
                z.writestr(path, b"fixture")

    def test_directory_listing_preview_and_import(self):
        (self.source / "Bin").mkdir()
        (self.source / "Bin/Go.com").write_bytes(b"fixture")
        (self.source / "Empty").mkdir()
        (self.source / "Data.txt").write_text("preserved")
        self.assertEqual(self.cli(self.source, "--list"), "Bin/Go.com\n")
        args = [self.source, *self.args, "--entry", r"BIN\GO.COM"]
        preview = self.cli(*args, "--dry-run")
        self.assertIn("cd Bin\nGo.com\nexit", preview)
        self.assertFalse(list(self.home.iterdir()))
        self.cli(*args)
        game, = core.discover_games()
        self.assertEqual(game.directory, self.root / "eXoDOS/Demo")
        self.assertTrue((game.directory / "Empty").is_dir())
        self.assertTrue((game.config.parent / "launch.sh").stat().st_mode & stat.S_IXUSR)
        self.assertIn(f'mount c "{game.directory}"', core.build_plan(game).config_text)
        (game.directory / "Data.txt").write_text("changed")
        self.assertEqual((self.source / "Data.txt").read_text(), "preserved")
        self.assertEqual(storage.status(game), "Local install")
        self.assertEqual(storage.snapshot(game)["count"], 1)
        self.assertEqual(storage.verify(game), {"errors": [], "files": 1, "bytes": 0})

    def test_zip_removal_and_restore_keeps_saves_and_archive(self):
        self.make_zip("DEMO/", "DEMO/BIN/RUN.BAT", r"DEMO\DATA\TEXT.TXT")
        original = self.archive.read_bytes()
        args = [self.archive, *self.args, "--entry", "demo/bin/run.bat"]
        self.cli(*args)
        game, = core.discover_games()
        self.assertTrue((game.directory / "DATA/TEXT.TXT").is_file())
        self.assertIn("cd BIN\ncall RUN.BAT\n", game.config.read_text())
        save = game.directory / "SAVE.01"
        save.write_text("progress")
        manager = gm.GameManager()
        view = manager.preview(game)
        record = manager.remove(game, expected_token=view["token"])
        self.assertFalse(core.discover_games())
        self.cli(*args, error="Removed games")
        manager.restore(record["token"])
        self.assertEqual(save.read_text(), "progress")
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertEqual(core.discover_games(), [game])
        self.assertFalse(storage.verify(game)["errors"])

    def test_zip_with_custom_config_and_images(self):
        self.make_zip("Disk 1/media.iso")
        config = self.base / "DOSBox.conf"
        config.write_text('[autoexec]\nmount c "{game_dir}"\nimgmount d "{game_dir}/Disk 1/media.iso" -t iso\nc:\n')
        self.cli(self.archive, *self.args, "--config", config)
        game, = core.discover_games()
        self.assertIn(f'imgmount d "{game.directory}/Disk 1/media.iso"', game.config.read_text())
        self.assertIn("{game_dir}", config.read_text())
        self.assertTrue(gm.GameManager().preview(game)["paths"])

    def test_library_override_is_shared_by_import_discovery_and_shortcuts(self):
        folder = self.home / "Custom location"
        os.environ["EXODOS_LIBRARY"] = str(folder)
        self.make_zip("START.EXE")
        self.cli(self.archive, *self.args, "--entry", "start.exe")
        game, = core.discover_games()
        self.assertEqual(game.working_directory, folder)
        self.assertFalse(self.root.exists())
        self.assertIn(f"export EXODOS_LIBRARY='{folder}'", (game.config.parent / "launch.sh").read_text())

    def test_second_import_preserves_existing_titles_and_index(self):
        self.make_zip("RUN.EXE")
        args = [self.archive, *self.args, "--entry", "run.exe"]
        self.cli(*args)
        self.cli(self.archive, "--id", "Other", "--name", "Another title", "--entry", "RUN.EXE")
        index = self.root / "storage/index.json"
        data = index.read_bytes()
        self.assertEqual(set(json.loads(data)["games"]), {"Demo", "Other"})
        self.cli(*args, error="Already installed")
        self.cli(self.archive, "--id", "demo", "--name", "Different", "--entry", "run.exe",
                 error="Already installed")
        self.assertEqual(index.read_bytes(), data)
        self.assertEqual(len(core.discover_games()), 2)

    def test_failed_index_write_rolls_back_only_new_game(self):
        self.make_zip("RUN.EXE")
        self.cli(self.archive, *self.args, "--entry", "run.exe")
        index = self.root / "storage/index.json"
        data = index.read_bytes()
        with patch.object(gm, "_atomic", side_effect=OSError("Disk full")):
            self.cli(self.archive, "--id", "Next", "--name", "Other", "--entry", "RUN.EXE",
                     error="Disk full")
        self.assertFalse((self.root / "eXoDOS/Next").exists())
        self.assertFalse((self.root / "launchers/Next").exists())
        self.assertFalse(list(self.root.glob(".import-*")))
        self.assertEqual(index.read_bytes(), data)
        self.assertTrue((self.root / "eXoDOS/Demo/RUN.EXE").is_file())

    def test_archive_traversal_collisions_links_and_size_limit(self):
        for name in ("../outside", "/outside", "C:/DOS", r"..\fail", "a//b", "a/./b"):
            with self.subTest(name=name):
                self.make_zip(name)
                self.cli(self.archive, "--list", error="Unsafe")
        for paths in (("DOS/Go.BAT", "DOS/go.bat"), ("DOS", "DOS/RUN.COM")):
            with self.subTest(paths=paths):
                self.make_zip(*paths)
                self.cli(self.archive, "--list", error="Conflicting")
        link = zipfile.ZipInfo("link")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.make_zip(link)
        self.cli(self.archive, "--list", error="Links")
        self.make_zip("GO.BAT")
        with patch.object(import_game, "MAX_BYTES", 1):
            self.cli(self.archive, *self.args, "--entry", "go.bat", error="16 GiB")
        self.assertFalse(self.root.exists())

    def test_damaged_zip_cannot_publish_a_partial_game(self):
        with zipfile.ZipFile(self.archive, "w", zipfile.ZIP_STORED) as z:
            z.writestr("GO.COM", b"fixture")
            z.writestr("data.txt", b"original")
        self.archive.write_bytes(self.archive.read_bytes().replace(b"original", b"modified"))
        self.cli(self.archive, *self.args, "--entry", "GO.COM", error="CRC")
        self.assertFalse(core.discover_games())
        self.assertFalse(list(self.root.glob(".import-*")))
        self.assertFalse((self.root / "storage/index.json").exists())

    def test_unusable_custom_config_rejected_before_publication(self):
        self.make_zip("RUN.BAT")
        config = self.base / "broken.conf"
        config.write_text('[autoexec]\nmount c "{game_dir}"\nc:\ncd ..\nRUN.BAT\n')
        self.cli(self.archive, *self.args, "--config", config, error="leaves")
        self.assertFalse(core.discover_games())
        self.assertFalse((self.root / "eXoDOS/Demo").exists())

    def test_links_and_unsafe_destination_stay_untouched(self):
        (self.source / "run.exe").symlink_to(self.base)
        self.cli(self.source, "--list", error="Links")
        self.root.mkdir(parents=True)
        (self.root / "launchers").symlink_to(self.base, target_is_directory=True)
        self.make_zip("run.exe")
        self.cli(self.archive, *self.args, "--entry", "run.exe", error="Linked library")
        self.assertFalse((self.base / "Demo").exists())

    def test_invalid_identifiers_entries_and_configs(self):
        self.make_zip("LONG FOLDER/RUN.BAT", "GO.EXE")
        self.cli(self.archive, "--id", "../outside", "--name", "X", "--entry", "GO.EXE",
                 error="unsafe library identifier")
        self.cli(self.archive, *self.args, "--entry", "MISSING.COM", error="--list")
        self.cli(self.archive, *self.args, "--entry", "LONG FOLDER/RUN.BAT", error="8.3")
        cfg = self.base / "bad.conf"
        for c in ('mount c "/"', 'mount c "{game_dir}"\nmount c "/tmp"'):
            cfg.write_text("[autoexec]\n" + c)
            self.cli(self.archive, *self.args, "--config", cfg, error="one C mount")
        self.assertFalse(self.root.exists())


if __name__ == "__main__":
    unittest.main()
