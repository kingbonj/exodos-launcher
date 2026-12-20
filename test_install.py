# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise source installation in temporary homes without touching a desktop."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import install


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux installer")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.home = base / "desktop user"
        self.root = self.home / ".local/share/exodos-launcher"
        self.source = base / "checkout"
        for name in install.FILES:
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        shutil.copyfile(install.SOURCE / "exodos-launcher.desktop", self.source / "exodos-launcher.desktop")
        (self.source / "app.py").write_text("import sys\nprint('app', *sys.argv[1:])\n")
        (self.source / "import_game.py").write_text("import sys\nprint('import', *sys.argv[1:])\n")
        (self.source / "extra.zip").write_bytes(b"unrelated local file")
        (self.source / "media/unrelated.png").write_bytes(b"unrelated image")
        # A normal installation uses desktop-file-validate. Allow the tests to
        # run on bare CI workers that lack desktop-file-utils.
        validator = shutil.which("desktop-file-validate") or "/usr/bin/true"
        tools = mock.patch.object(install.shutil, "which",
                                  side_effect=lambda name: validator if name == "desktop-file-validate" else None)
        tools.start()
        self.addCleanup(tools.stop)

    def deploy(self):
        return install.install(self.home, self.source, "no")

    def test_wrappers_allowlist_and_updates(self):
        record = self.deploy()
        current = self.root / "current"
        self.assertEqual(set(record["files"]), set(install.FILES))
        self.assertFalse((current / "extra.zip").exists())
        self.assertFalse((current / "media/unrelated.png").exists())
        self.assertFalse((self.home / "Games").exists())
        self.assertFalse((self.home / ".local/state").exists())
        self.assertEqual(os.readlink(current), "releases/" + record["release"])
        for role, word in [("command", "app"), ("importer", "import")]:
            out = subprocess.check_output([record[role], "a b", "$HOME"], text=True)
            self.assertEqual(out.strip(), word + " a b $HOME")
        self.assertIn('Exec="' + record["command"] + '"', Path(record["desktop"]).read_text())
        previous = current.resolve()
        (self.source / "app.py").write_text("print('updated')\n")
        update = self.deploy()
        self.assertEqual(previous, self.root / update["previous_release"])
        self.assertNotEqual(previous, current.resolve())
        self.assertTrue(previous.exists())
        self.assertEqual(self.deploy(), update)

    def test_unmanaged_command_preserved(self):
        command = self.home / ".local/bin/exodos-import"
        command.parent.mkdir(parents=True)
        command.write_text("personal")
        with self.assertRaisesRegex(ValueError, "unrelated"):
            self.deploy()
        self.assertEqual(command.read_text(), "personal")
        self.assertFalse((self.root / "current").is_symlink())

    def test_release_and_source_links_rejected(self):
        entry = self.source / "media/exodos-panels.png"
        entry.unlink()
        entry.symlink_to(self.source / "extra.zip")
        with self.assertRaisesRegex(ValueError, "regular file"):
            self.deploy()
        entry.unlink()
        entry.write_bytes(b"image")
        self.deploy()
        (self.root / "current/core.py").write_text("modified")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.deploy()

    def test_failed_switch_restores_commands_receipt_and_release(self):
        original = self.deploy()
        old_target = os.readlink(self.root / "current")
        (self.source / "exodos-launcher.png").write_bytes(b"new")
        with mock.patch.object(install, "switch", side_effect=OSError("simulated failure")):
            with self.assertRaisesRegex(OSError, "simulated failure"):
                self.deploy()
        self.assertEqual(os.readlink(self.root / "current"), old_target)
        self.assertEqual(json.loads((self.root / "installation.json").read_text()), original)
        self.assertEqual(Path(original["icon"]).read_bytes(), b"exodos-launcher.png")

    def test_native_helper_is_optional(self):
        with mock.patch.object(subprocess, "check_output", side_effect=FileNotFoundError("compiler")):
            log = io.StringIO()
            with contextlib.redirect_stderr(log):
                install.compile_panels(self.source, "auto")
            self.assertIn("without fullscreen side art", log.getvalue())
            with self.assertRaisesRegex(RuntimeError, "side art"):
                install.compile_panels(self.source, "yes")
        self.assertFalse((self.source / "side_art.so").exists())

    def test_native_helper_is_built_in_release_only(self):
        def build(command, **kwargs):
            if command[0] == "pkg-config":
                return "-lGL -lSDL"
            self.assertIn("-lSDL", command)
            self.assertEqual(command[0], "cc")
            (kwargs["cwd"] / "side_art.so").write_bytes(b"compiled")
            return ""
        with mock.patch.object(subprocess, "check_output", side_effect=build):
            record = install.install(self.home.with_name("desktop"), self.source, "yes")
        self.assertEqual(record["files"]["side_art.so"], install.sha(b"compiled"))
        self.assertFalse((self.source / "side_art.so").exists())


if __name__ == "__main__":
    unittest.main()
