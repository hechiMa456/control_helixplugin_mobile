import ctypes
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw

import config
from window_manager import (
    INPUT,
    WindowManager,
    compute_positioned_rect,
    find_resize_handle,
    find_tuner_button,
    normalized_to_virtual_desktop,
)


class TestWindowManager(unittest.TestCase):
    def test_find_resize_handle_on_synthetic_plugin_image(self) -> None:
        # Simulate 1200x1000 SAVIHost client area containing a 900x800 dark plugin UI with ':::' dots
        img = Image.new("RGB", (1200, 1000), (240, 240, 240))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, 899, 799], fill=(24, 24, 24))
        for dx, dy in [(884, 792), (889, 792), (894, 792), (889, 787), (894, 787), (894, 782)]:
            draw.rectangle([dx, dy, dx + 2, dy + 2], fill=(170, 170, 170))

        found = find_resize_handle(img)
        self.assertIsNotNone(found)
        hx, hy, pw, ph = found
        self.assertEqual((pw, ph), (900, 800))
        self.assertAlmostEqual(hx, 892, delta=4)
        self.assertAlmostEqual(hy, 789, delta=4)

    def test_input_struct_size(self) -> None:
        expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        self.assertEqual(ctypes.sizeof(INPUT), expected)

    def test_compute_positioned_rect_clamps_to_work_area(self) -> None:
        self.assertEqual(
            compute_positioned_rect((1000, 900), (0, 0), (0, 0, 1920, 1040)),
            (0, 0),
        )
        self.assertEqual(
            compute_positioned_rect((1000, 900), (1500, 500), (0, 0, 1920, 1040)),
            (920, 140),
        )

    def test_normalized_to_virtual_desktop(self) -> None:
        # Single 1920x1080 screen, target rect (100, 200, 800, 600)
        self.assertEqual(
            normalized_to_virtual_desktop(0.0, 0.0, (0, 0, 1920, 1080), (0, 0, 1920, 1080)),
            (0, 0),
        )
        self.assertEqual(
            normalized_to_virtual_desktop(1.0, 1.0, (0, 0, 1920, 1080), (0, 0, 1920, 1080)),
            (65535, 65535),
        )
        # Secondary monitor placed to the left (-1920..0)
        ax, ay = normalized_to_virtual_desktop(0.5, 0.5, (-960, 0, 960, 1080), (-1920, 0, 3840, 1080))
        self.assertGreater(ax, 16000)
        self.assertLess(ax, 49000)
        self.assertAlmostEqual(ay, 32768, delta=60)

    def test_find_tuner_button_matches_template_and_rejects_blank(self) -> None:
        # Build a synthetic 32x28 tuning-fork-like template
        tmpl = Image.new("L", (32, 28), 30)
        tdraw = ImageDraw.Draw(tmpl)
        tdraw.line([(20, 4), (12, 16)], fill=200, width=2)
        tdraw.line([(25, 8), (16, 19)], fill=200, width=2)
        tdraw.line([(14, 17), (7, 24)], fill=200, width=2)

        # Place it in the top-right toolbar of a 1000x1000 dark plugin image
        img = Image.new("RGB", (1000, 1000), (24, 24, 24))
        img.paste(tmpl.convert("RGB"), (790, 60))

        found = find_tuner_button(img, template_img=tmpl, threshold=0.8)
        self.assertIsNotNone(found)
        cx, cy, score = found
        self.assertAlmostEqual(cx, 806, delta=2)
        self.assertAlmostEqual(cy, 74, delta=2)
        self.assertGreaterEqual(score, 0.9)

        # Blank image should return None
        blank = Image.new("RGB", (1000, 1000), (24, 24, 24))
        self.assertIsNone(find_tuner_button(blank, template_img=tmpl, threshold=0.8))

    def test_click_tuner_uses_cached_pos_or_fallback(self) -> None:
        wm = WindowManager()
        wm._tuner_rel_pos = (0.81, 0.08)
        with patch.object(wm, "click_normalized", return_value=True) as mock_click:
            self.assertTrue(wm.click_tuner())
            mock_click.assert_called_once_with(0.81, 0.08)

        wm._tuner_rel_pos = None
        with (
            patch.object(wm, "detect_and_cache_tuner_pos", return_value=None),
            patch.object(wm, "click_normalized", return_value=True) as mock_click,
        ):
            self.assertTrue(wm.click_tuner())
            mock_click.assert_called_once_with(*config.TUNER_ICON_REL_POS)


if __name__ == "__main__":
    unittest.main()
