import ctypes
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw

from window_manager import INPUT, compute_positioned_rect, find_resize_handle, normalized_to_virtual_desktop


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


if __name__ == "__main__":
    unittest.main()
