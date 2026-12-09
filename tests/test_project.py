from __future__ import annotations

import struct
import unittest
from pathlib import Path

import desktop_cat


class DesktopCatProjectTests(unittest.TestCase):
    def test_default_cat_pack_is_complete(self) -> None:
        cats = desktop_cat.discover_cats()
        self.assertIn(desktop_cat.DEFAULT_CAT, cats)
        folder, config = cats[desktop_cat.DEFAULT_CAT]
        self.assertEqual([], desktop_cat.validate_cat_pack(folder, config))
        self.assertEqual(22, len(config["frames"]))
        self.assertIn("chin_scratch", config["animations"])

    def test_all_bundled_cat_options_are_complete(self) -> None:
        cats = desktop_cat.discover_cats()
        self.assertEqual(
            {"orange_white", "silver_tabby", "tuxedo", "calico"},
            set(cats),
        )
        for cat_id, (folder, config) in cats.items():
            with self.subTest(cat_id=cat_id):
                self.assertEqual([], desktop_cat.validate_cat_pack(folder, config))
                self.assertEqual(22, len(config["frames"]))
                self.assertIn("petted", config["animations"])
                self.assertIn("chin_scratch", config["animations"])

    def test_hidden_cat_does_not_start_audio(self) -> None:
        class Enabled:
            @staticmethod
            def get() -> bool:
                return True

        app = desktop_cat.DesktopCatApp.__new__(desktop_cat.DesktopCatApp)
        app.visible = False
        app.sound_enabled_var = Enabled()
        app.last_meow = 123.0
        app.play_meow("short", force=True)
        app.play_purr()
        self.assertEqual(123.0, app.last_meow)

    def test_frames_are_rgba_pngs_of_consistent_size(self) -> None:
        folder, config = desktop_cat.discover_cats()[desktop_cat.DEFAULT_CAT]
        dimensions = set()
        for relative in config["frames"]:
            data = (folder / relative).read_bytes()
            self.assertEqual(b"\x89PNG\r\n\x1a\n", data[:8])
            width, height, depth, color_type = struct.unpack(">IIBB", data[16:26])
            self.assertEqual(8, depth)
            self.assertEqual(6, color_type, "影格必須保留 RGBA 透明度")
            dimensions.add((width, height))
        widths = {width for width, _ in dimensions}
        heights = {height for _, height in dimensions}
        self.assertLessEqual(max(widths) - min(widths), 1)
        self.assertLessEqual(max(heights) - min(heights), 1)

    def test_every_animation_references_an_existing_frame(self) -> None:
        _, config = desktop_cat.discover_cats()[desktop_cat.DEFAULT_CAT]
        frame_count = len(config["frames"])
        for animation in config["animations"].values():
            self.assertGreater(len(animation["frames"]), 0)
            self.assertGreater(float(animation["fps"]), 0)
            for index in animation["frames"]:
                self.assertIn(index, range(frame_count))

    def test_tray_icon_is_a_valid_icon_container(self) -> None:
        data = desktop_cat.TRAY_ICON_PATH.read_bytes()
        reserved, image_type, count = struct.unpack("<HHH", data[:6])
        self.assertEqual((0, 1, 1), (reserved, image_type, count))
        self.assertGreater(len(data), 1000)

    def test_startup_command_is_windowless_and_points_to_the_app(self) -> None:
        command = desktop_cat.startup_command().lower()
        self.assertIn("pythonw.exe", command)
        self.assertIn("desktop_cat.py", command)

    def test_cat_sound_assets_are_valid_wave_files(self) -> None:
        import wave

        for name in (
            "meow_clean_short.wav",
            "meow_clean_happy.wav",
            "meow_clean_food.wav",
            "purr_real.wav",
        ):
            path = desktop_cat.SOUNDS_DIR / name
            with wave.open(str(path), "rb") as sound:
                self.assertEqual(1, sound.getnchannels())
                self.assertEqual(2, sound.getsampwidth())
                self.assertGreater(sound.getnframes(), 20_000)

    def test_real_sound_mapping_covers_meows_and_purr(self) -> None:
        self.assertEqual("meow_clean_short.wav", desktop_cat.REAL_SOUND_FILES["short"])
        self.assertEqual("meow_clean_happy.wav", desktop_cat.REAL_SOUND_FILES["happy"])
        self.assertEqual("meow_clean_food.wav", desktop_cat.REAL_SOUND_FILES["food"])
        self.assertEqual("purr_real.wav", desktop_cat.REAL_SOUND_FILES["purr"])

    def test_purr_has_its_own_audible_gain(self) -> None:
        self.assertAlmostEqual(0.7, desktop_cat.adjusted_sound_gain("short", 70))
        self.assertGreater(desktop_cat.adjusted_sound_gain("purr", 70), 5.0)
        self.assertLess(desktop_cat.adjusted_sound_gain("purr", 100), 8.0)

    def test_realistic_hand_assets_are_valid_rgba_pngs(self) -> None:
        for path in desktop_cat.HAND_FILES.values():
            data = path.read_bytes()
            self.assertEqual(b"\x89PNG\r\n\x1a\n", data[:8])
            _width, _height, depth, color_type = struct.unpack(">IIBB", data[16:26])
            self.assertEqual((8, 6), (depth, color_type))


if __name__ == "__main__":
    unittest.main()
