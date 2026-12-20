# SPDX-License-Identifier: GPL-3.0-or-later
"""Edition routing and preference checks with temporary games only."""
import ast
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

import app
import core
import storage


class Editions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.base = folder / "dosbox.conf"
        self.base.write_text("[dosbox]\nmachine=svga_s3\n")
        self.original = folder / "dosbox_cga.conf"
        self.original.write_text("[dosbox]\nmachine=cga\n")
        self.game = core.Game("ultima0", "Akalabeth", folder, self.base, folder, ("original", "creative"))

    def test_exact_ids_and_companion_file_required(self):
        for ident in ("ultima0", "Ultima1", "Ultima2", "Ultima3"):
            self.assertTrue(app.has_cga_edition(replace(self.game, id=ident)))
        for ident in ("Ultima0", "ultima1", "ultima4", "other"):
            other = replace(self.game, id=ident)
            self.assertFalse(app.has_cga_edition(other))
            self.assertIs(app.game_for_edition(other, "cga"), other)
        self.original.unlink()
        self.assertFalse(app.has_cga_edition(self.game))
        with self.assertRaises(FileNotFoundError):
            app.game_for_edition(self.game, "cga")

    def test_default_and_unknown_settings_preserve_base_config(self):
        for edition in (None, "enhanced", "unrecognised"):
            self.assertIs(app.game_for_edition(self.game, edition), self.game)

    def test_same_game_and_local_storage_with_correct_rendering(self):
        cga = app.game_for_edition(self.game, "cga")
        self.assertEqual(cga.config, self.original)
        self.assertEqual(cga.id, self.game.id)
        self.assertEqual(cga.directory, self.game.directory)
        self.assertEqual(cga.sounds, ("original",))
        self.assertFalse(storage.needs_preparation(cga))
        self.assertIn("machine=cga", core.build_plan(cga, fullscreen=True).config_text)
        self.assertIn("machine=svga_s3", core.build_plan(self.game).config_text)

    def test_cga_preference_preserves_enhanced_audio_and_other_titles(self):
        # Run the same local GTK handlers used by both the Play button and tray.
        tree = ast.parse(Path(app.__file__).read_text(encoding="utf-8"))
        launcher = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "Launcher")
        handlers = [n for n in launcher.body if isinstance(n, ast.FunctionDef)
                    and n.name in ("preferences_changed", "save_game_settings", "launch_selected")]
        namespace = {"args": SimpleNamespace(smoke=True), "game_for_edition": app.game_for_edition}
        exec(compile(ast.Module(body=handlers, type_ignores=[]), app.__file__, "exec"), namespace)
        calls = []
        context = SimpleNamespace(selected=self.game, loading_selection=False, preparing=set(),
            prefs={"ultima0": {"sound": "creative", "artwork": "nightfall"}, "other": {"sound": "gravis"}},
            edition_row=SimpleNamespace(get_visible=lambda: True),
            edition_combo=SimpleNamespace(get_active_id=lambda: "cga"),
            fullscreen=SimpleNamespace(get_active=lambda: True),
            sound_combo=SimpleNamespace(get_active_id=lambda: "original"),
            update_side_art=lambda *_: None, poll_games=lambda: None,
            footer=SimpleNamespace(set_text=lambda *_: None),
            launch_button=SimpleNamespace(set_sensitive=lambda *_: None),
            start_prepared=lambda *values: calls.append(values))
        context.preferences_changed = lambda: namespace["preferences_changed"](context)
        context.save_game_settings = lambda *values: namespace["save_game_settings"](context, *values)
        namespace["launch_selected"](context)
        self.assertEqual(calls, [(app.game_for_edition(self.game, "cga"), "original", True)])
        self.assertEqual(context.prefs["ultima0"],
                         {"sound": "creative", "artwork": "nightfall", "edition": "cga", "fullscreen": True})
        self.assertEqual(context.prefs["other"], {"sound": "gravis"})
        context.selected = replace(self.game, id="other")
        context.edition_row.get_visible = lambda: False
        context.preferences_changed()
        self.assertNotIn("edition", context.prefs["other"])


if __name__ == "__main__":
    unittest.main()
