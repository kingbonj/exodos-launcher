# SPDX-License-Identifier: GPL-3.0-or-later
"""Fullscreen artwork stays opt-out, local, per-game and isolated to DOSBox."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import artwork
import core


class ArtworkTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        self.built_in = self.base / "media" / "nightfall-panels.png"
        self.built_in.parent.mkdir()
        for theme in artwork.THEMES:
            (self.built_in.parent/(theme+"-panels.png")).touch()
        self.driver = self.base / "side_art.so"
        self.driver.touch()
        env = patch.dict(os.environ, {"DISPLAY": ":62", "LD_PRELOAD": "previous.so"})
        env.start()
        self.addCleanup(env.stop)

    def test_choices(self):
        for entry in [None, [], 2, {"artwork": {}}, {"artwork": "x.jpg"}, {"artwork": "/tmp/name\x00.png"}]:
            self.assertEqual(artwork.choice(entry), "nightfall")
        self.assertEqual(artwork.choice({"artwork":"off"}), "#000000")
        self.assertEqual(artwork.image_path(str(self.base/"missing.png"), self.base), self.built_in)
        self.assertIsNone(artwork.image_path("off", self.base))

    def test_all_built_in_themes_resolve_their_own_image(self):
        self.assertEqual(artwork.DEFAULT, "nightfall")
        for theme in ["nightfall", "exodos", "gruvbox", "srcery"]:
            self.assertEqual(artwork.choice({"artwork":theme}), theme)
            self.assertEqual(artwork.image_path(theme, self.base), self.base/"media"/(theme+"-panels.png"))

    def test_hex_is_strict_canonical_and_has_no_image(self):
        for color in ["#000000", "#FFFFFF", "#12aBcF", "#282828"]:
            self.assertEqual(artwork.choice({"artwork":color}), color.upper())
            self.assertIsNone(artwork.image_path(color, self.base))
        for invalid in ["#123", "#12345678", " #123456", "#123456\n", "#abcdef ", "#12345g", "rgb(1,2,3)", "black"]:
            self.assertEqual(artwork.choice({"artwork":invalid}), artwork.DEFAULT)

    def test_custom_paths_stay_external_and_missing_files_fall_back(self):
        custom = self.base/"your image.JPEG"
        custom.touch()
        self.assertEqual(artwork.choice({"artwork":str(custom)}), str(custom))
        self.assertEqual(artwork.image_path(str(custom), self.base), custom)
        self.assertEqual(artwork.image_path(str(self.base/"missing.png"), self.base), self.built_in)
        self.assertEqual(artwork.image_path(None, self.base), self.built_in)
        with patch('artwork.os.access', return_value=False):
            self.assertEqual(artwork.image_path(str(custom), self.base), self.built_in)

    def test_plain_or_unsupported_leaves_process_alone(self):
        self.assertIsNone(artwork.environment("output=opengl", {"artwork":"off"}, self.base))
        self.assertIsNone(artwork.environment("output=opengl", {"artwork":"#000000"}, self.base))
        self.assertIsNone(artwork.environment("output=surface", {}, self.base))
        self.assertIsNone(artwork.environment("output=opengl2", {}, self.base))
        self.driver.unlink()
        self.assertIsNone(artwork.environment("output=opengl", {}, self.base))

    @unittest.skipUnless(os.name == "posix", "Requires POSIX dynamic loading")
    def test_only_child_gets_panels_and_preserves_previous_environment(self):
        custom = self.base/"your image.JPEG"
        custom.touch()
        before = os.environ.copy()
        env = artwork.environment("[sdl]\nfullscreen=false\noutput = OpenGLnb\n", {"artwork":str(custom)}, self.base)
        self.assertEqual(env["EXODOS_PANEL_IMAGE"], str(custom))
        self.assertEqual(env["LD_PRELOAD"], str(self.driver)+":previous.so")
        self.assertEqual(os.environ.copy(), before)
        env = artwork.environment("output=opengl", None, self.base)
        self.assertEqual(env["EXODOS_PANEL_IMAGE"], str(self.built_in))
        with patch.dict(os.environ, {"DISPLAY":""}):
            self.assertIsNone(artwork.environment("output=opengl", {}, self.base))

    @unittest.skipUnless(os.name == "posix", "Requires POSIX dynamic loading")
    def test_solid_colour_needs_no_image_and_cannot_inherit_an_old_image(self):
        before = os.environ.copy()
        with patch.dict(os.environ, {"EXODOS_PANEL_IMAGE":"/old/image.png", "EXODOS_PANEL_COLOR":"#FF0000"}), \
             patch('artwork.image_path', side_effect=AssertionError('colour looked for an image')):
            env = artwork.environment("output=opengl", {"artwork":"#12aBcF"}, self.base)
        self.assertEqual(env['EXODOS_PANEL_COLOR'], '#12ABCF')
        self.assertNotIn('EXODOS_PANEL_IMAGE',env)
        self.assertEqual(env['LD_PRELOAD'],str(self.driver)+':previous.so')
        self.assertEqual(os.environ.copy(),before)

    @unittest.skipUnless(os.name == "posix", "Requires POSIX dynamic loading")
    def test_theme_image_cannot_inherit_an_old_colour_or_image(self):
        for theme in artwork.THEMES:
            with patch.dict(os.environ, {"EXODOS_PANEL_COLOR":"#FF0000", "EXODOS_PANEL_IMAGE":"/old/image.png"}):
                env = artwork.environment("output=opengl", {"artwork":theme}, self.base)
            self.assertNotIn('EXODOS_PANEL_COLOR',env)
            self.assertEqual(env['EXODOS_PANEL_IMAGE'],str(self.base/'media'/(theme+'-panels.png')))

    def test_black_and_legacy_off_skip_all_driver_and_image_work(self):
        with patch('artwork.image_path', side_effect=AssertionError('black looked for an image')), \
             patch.object(Path, 'is_file', side_effect=AssertionError('black looked for the driver')):
            for value in ['off','#000000']:
                self.assertIsNone(artwork.environment('output=opengl',{'artwork':value},self.base))

    @unittest.skipUnless(os.name == "posix", "Requires POSIX dynamic loading")
    def test_missing_theme_art_falls_back_to_plain_bars_without_preload(self):
        (self.base/'media'/'gruvbox-panels.png').unlink()
        self.assertIsNone(artwork.environment('output=opengl',{'artwork':'gruvbox'},self.base))

    def test_preference_update_does_not_restore_another_games_state(self):
        core.save_preferences({"first":{"artwork":"off"}, "second":{"sound":"gravis"}}, self.base)
        core.save_preferences({"second":{"sound":"creative"}}, self.base, merge=True)
        self.assertEqual(core.load_preferences(self.base),
                         {"first":{"artwork":"off"}, "second":{"sound":"creative"}})
        core.save_preferences({"first":{"artwork":"off"}}, self.base)
        core.save_preferences({"first":{"artwork":"nightfall"}}, self.base, merge=True)
        self.assertNotIn("second", core.load_preferences(self.base))
