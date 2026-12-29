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
    KEYEVENTF_KEYUP,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    VK_SHIFT,
    WindowManager,
    compute_positioned_rect,
    compute_resize_target,
    detect_tuner_popover,
    find_left_edge_reveal_bar,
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
            mock_click.assert_called_once_with(0.81, 0.08, main_only=True)

        wm._tuner_rel_pos = None
        with (
            patch.object(wm, "detect_and_cache_tuner_pos", return_value=None),
            patch.object(wm, "click_normalized", return_value=True) as mock_click,
        ):
            self.assertTrue(wm.click_tuner())
            mock_click.assert_called_once_with(*config.TUNER_ICON_REL_POS, main_only=True)

    def test_right_click_normalized_sends_right_button(self) -> None:
        wm = WindowManager()
        with (
            patch.object(wm, "_find_target_info", return_value=("main", 100, (0, 0, 1000, 1000))),
            patch.object(wm, "_activate_stadium", return_value=True),
            patch("window_manager._send_mouse_input") as mock_send,
        ):
            self.assertTrue(wm.right_click_normalized(0.5, 0.5, hold_sec=0.0))
            flags = [call.args[2] for call in mock_send.call_args_list]
            self.assertIn(MOUSEEVENTF_RIGHTDOWN, flags)
            self.assertIn(MOUSEEVENTF_RIGHTUP, flags)

    def test_union_rects_combines_main_and_popup_menu(self) -> None:
        rect = WindowManager._union_rects([(0, 0, 985, 1033), (850, 200, 1180, 520)])
        self.assertEqual(rect, (0, 0, 1180, 1033))

    def test_compute_resize_target_max_portrait(self) -> None:
        # 1920x1040 work area, chrome=(16, 40): targets min_width_target & full work height
        self.assertEqual(
            compute_resize_target((0, 0, 1920, 1040), (16, 40), max_portrait=True, min_width_target=300),
            (300, 992),
        )
        # 1366x728 laptop screen, chrome=(16, 40)
        self.assertEqual(
            compute_resize_target((0, 0, 1366, 728), (16, 40), max_portrait=True, min_width_target=300),
            (300, 680),
        )
        # 2560x1400 secondary monitor at x=1920
        self.assertEqual(
            compute_resize_target((1920, 0, 4480, 1400), (16, 40), max_portrait=True, min_width_target=300),
            (300, 1352),
        )
        # Fixed mode keeps target_client_size clamped to work area
        self.assertEqual(
            compute_resize_target(
                (0, 0, 1920, 1040),
                (16, 40),
                max_portrait=False,
                target_client_size=(980, 1080),
            ),
            (980, 992),
        )

    def test_activate_stadium_skips_when_same_pid_popup_is_foreground(self) -> None:
        wm = WindowManager()
        with (
            patch.object(wm, "find_stadium_hwnd", return_value=100),
            patch("window_manager.win32gui.GetForegroundWindow", return_value=200),
            patch(
                "window_manager.win32process.GetWindowThreadProcessId",
                side_effect=[(1, 555), (2, 555)],
            ),
            patch("window_manager.win32gui.SetForegroundWindow") as mock_fg,
        ):
            self.assertTrue(wm.activate_stadium())
            mock_fg.assert_not_called()

    def test_detect_tuner_popover_open_and_closed(self) -> None:
        img = Image.new("RGB", (987, 1033), (25, 25, 25))
        draw = ImageDraw.Draw(img)
        # Closed image returns None
        self.assertIsNone(detect_tuner_popover(img, icon_rel_pos=(0.816, 0.028)))

        # Draw popover border matching Helix Stadium Native style (102 gray border, 15 dark interior)
        draw.rectangle([347, 58, 984, 456], fill=(15, 15, 15), outline=(102, 102, 102), width=1)
        # Small black drop shadow outside
        draw.line([(347, 457), (984, 457)], fill=(0, 0, 0))
        draw.line([(346, 58), (346, 456)], fill=(0, 0, 0))

        rect = detect_tuner_popover(img, icon_rel_pos=(0.816, 0.028))
        self.assertIsNotNone(rect)
        l, t, w, h = rect
        # inset=2 strictly inside border (347, 58, 984, 456)
        self.assertAlmostEqual(l, 349, delta=2)
        self.assertAlmostEqual(t, 60, delta=2)
        self.assertAlmostEqual(w, 634, delta=4)
        self.assertAlmostEqual(h, 395, delta=4)

    def test_shift_click_normalized_sends_shift_around_left_click(self) -> None:
        wm = WindowManager()
        events = []
        with (
            patch.object(wm, "_find_target_info", return_value=("main", 100, (0, 0, 1000, 1000))),
            patch.object(wm, "_activate_stadium", return_value=True),
            patch("window_manager._send_key_input", side_effect=lambda vk, key_up=False: events.append(("key", vk, key_up))),
            patch("window_manager._send_mouse_input", side_effect=lambda _x, _y, flags: events.append(("mouse", flags))),
        ):
            self.assertTrue(wm.shift_click_normalized(0.5, 0.5, hold_sec=0.0))
        self.assertEqual(events[0], ("key", VK_SHIFT, False))
        mouse_flags = [e[1] for e in events if e[0] == "mouse"]
        self.assertIn(MOUSEEVENTF_LEFTDOWN, mouse_flags)
        self.assertIn(MOUSEEVENTF_LEFTUP, mouse_flags)
        self.assertEqual(events[-1], ("key", VK_SHIFT, True))

    def test_toggle_tuner_updates_state_and_notifies(self) -> None:
        wm = WindowManager()
        notified = []
        wm.set_tuner_state_callback(lambda: notified.append(wm.is_tuner_open()))

        closed_img = Image.new("RGB", (987, 1033), (25, 25, 25))
        open_img = closed_img.copy()
        draw = ImageDraw.Draw(open_img)
        draw.rectangle([347, 58, 984, 456], fill=(15, 15, 15), outline=(102, 102, 102), width=1)
        draw.line([(347, 457), (984, 457)], fill=(0, 0, 0))
        draw.line([(346, 58), (346, 456)], fill=(0, 0, 0))

        with (
            patch.object(wm, "find_stadium_hwnd", return_value=100),
            patch.object(wm, "is_aligned", return_value=True),
            patch.object(wm, "align_stadium_window") as mock_align,
            patch.object(wm, "_get_main_target_rect", return_value=(10, 20, 987, 1033)),
            patch.object(wm, "click_tuner", return_value=True),
            patch.object(wm, "_capture_mss_pil", side_effect=[closed_img, open_img]),
        ):
            wm._tuner_rel_pos = (0.816, 0.028)
            self.assertTrue(wm.toggle_tuner())
            mock_align.assert_not_called()
            self.assertTrue(wm.is_tuner_open())
            self.assertEqual(notified, [True])
            self.assertIsNotNone(wm._tuner_rect)
            self.assertGreaterEqual(wm._tuner_rect[0], 10)

    def test_toggle_tuner_aligns_when_not_aligned(self) -> None:
        wm = WindowManager()
        closed_img = Image.new("RGB", (987, 1033), (25, 25, 25))
        open_img = closed_img.copy()
        draw = ImageDraw.Draw(open_img)
        draw.rectangle([347, 58, 984, 456], fill=(15, 15, 15), outline=(102, 102, 102), width=1)
        draw.line([(347, 457), (984, 457)], fill=(0, 0, 0))
        draw.line([(346, 58), (346, 456)], fill=(0, 0, 0))

        call_order = []

        def _fake_align(hwnd=None):
            call_order.append(("align", hwnd))
            wm._is_aligned = True
            wm._aligned_hwnd = 100
            wm._aligned_client_size = (987, 1033)
            return True

        def _fake_click():
            call_order.append(("click",))
            return True

        with (
            patch.object(wm, "find_stadium_hwnd", return_value=100),
            patch.object(wm, "align_stadium_window", side_effect=_fake_align) as mock_align,
            patch.object(wm, "_get_main_target_rect", return_value=(0, 0, 987, 1033)),
            patch.object(wm, "click_tuner", side_effect=_fake_click),
            patch.object(wm, "_capture_mss_pil", side_effect=[closed_img, open_img]),
        ):
            wm._tuner_rel_pos = (0.816, 0.028)
            self.assertFalse(wm.is_aligned(100))
            self.assertTrue(wm.toggle_tuner())
            mock_align.assert_called_once_with(100)
            self.assertEqual(call_order, [("align", 100), ("click",)])

    def test_is_aligned_invalidates_on_resize_or_hwnd_change(self) -> None:
        wm = WindowManager()
        wm._is_aligned = True
        wm._aligned_hwnd = 100
        wm._aligned_client_size = (985, 1033)

        with (
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch("window_manager.win32gui.GetClientRect", return_value=(0, 0, 985, 1033)),
        ):
            self.assertTrue(wm.is_aligned(100))

        # Client size changed manually -> invalidates flag
        with (
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch("window_manager.win32gui.GetClientRect", return_value=(0, 0, 1100, 1033)),
        ):
            self.assertFalse(wm.is_aligned(100))
            self.assertFalse(wm._is_aligned)

        # Window handle changed (e.g., restarted externally) -> invalidates flag
        wm._is_aligned = True
        wm._aligned_hwnd = 100
        wm._aligned_client_size = (985, 1033)
        self.assertFalse(wm.is_aligned(200))
        self.assertFalse(wm._is_aligned)

    def test_find_left_edge_reveal_bar(self) -> None:
        dark = Image.new("RGB", (28, 1000), (15, 15, 15))
        self.assertIsNone(find_left_edge_reveal_bar(dark))

        with_bar = dark.copy()
        draw = ImageDraw.Draw(with_bar)
        draw.line([(4, 420), (4, 980)], fill=(255, 255, 255), width=1)
        bar = find_left_edge_reveal_bar(with_bar)
        self.assertIsNotNone(bar)
        self.assertEqual(bar[0], 4)
        self.assertGreaterEqual(bar[1], 450)
        self.assertLessEqual(bar[1], 960)

    def test_open_effect_browser_hovers_and_clicks_bar(self) -> None:
        wm = WindowManager()
        dark = Image.new("RGB", (28, 1000), (15, 15, 15))
        with_bar = dark.copy()
        ImageDraw.Draw(with_bar).line([(5, 420), (5, 980)], fill=(255, 255, 255), width=1)
        events = []

        with (
            patch.object(wm, "_find_target_info", return_value=("main", 100, (0, 0, 985, 1000))),
            patch.object(wm, "_get_main_target_rect", return_value=(0, 0, 985, 1000)),
            patch.object(wm, "_activate_stadium", return_value=True),
            patch.object(wm, "_capture_mss_pil", side_effect=[dark, dark, with_bar]),
            patch("window_manager._send_mouse_input", side_effect=lambda x, y, flags: events.append((x, y, flags))),
            patch("window_manager.time.sleep"),
        ):
            self.assertTrue(wm.open_effect_browser(hover_offsets=(2, 5)))
        flags = [e[2] for e in events]
        self.assertIn(MOUSEEVENTF_MOVE, flags)
        self.assertIn(MOUSEEVENTF_LEFTDOWN, flags)
        self.assertIn(MOUSEEVENTF_LEFTUP, flags)

    def test_open_effect_browser_skips_when_aux_or_no_bar(self) -> None:
        wm = WindowManager()
        with (
            patch.object(wm, "_find_target_info", return_value=("aux:ZOOM UAC-2 Control Panel", 200, (0, 0, 500, 260))),
            patch("window_manager._send_mouse_input") as mock_send,
        ):
            self.assertFalse(wm.open_effect_browser())
            mock_send.assert_not_called()

        dark = Image.new("RGB", (28, 1000), (15, 15, 15))
        with (
            patch.object(wm, "_find_target_info", return_value=("main", 100, (0, 0, 985, 1000))),
            patch.object(wm, "_get_main_target_rect", return_value=(0, 0, 985, 1000)),
            patch.object(wm, "_activate_stadium", return_value=True),
            patch.object(wm, "_capture_mss_pil", return_value=dark),
            patch("window_manager._send_mouse_input") as mock_send,
            patch("window_manager.time.sleep"),
        ):
            self.assertFalse(wm.open_effect_browser(hover_offsets=(2, 5)))
            flags = [call.args[2] for call in mock_send.call_args_list]
            self.assertNotIn(MOUSEEVENTF_LEFTDOWN, flags)

    def test_align_waits_for_resize_handle_and_marks_aligned(self) -> None:
        wm = WindowManager()
        blank = Image.new("RGB", (1904, 1041), (240, 240, 240))
        with_plugin = Image.new("RGB", (1904, 1041), (240, 240, 240))
        draw = ImageDraw.Draw(with_plugin)
        draw.rectangle([0, 0, 1264, 1019], fill=(24, 24, 24))
        for dx, dy in [(1249, 1012), (1254, 1012), (1259, 1012), (1254, 1007), (1259, 1007), (1259, 1002)]:
            draw.rectangle([dx, dy, dx + 2, dy + 2], fill=(170, 170, 170))

        resized = Image.new("RGB", (1904, 1041), (240, 240, 240))
        ImageDraw.Draw(resized).rectangle([0, 0, 984, 1032], fill=(24, 24, 24))

        set_pos_calls = []
        with (
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch("window_manager.ctypes.windll.user32.IsZoomed", return_value=0),
            patch("window_manager.win32gui.GetWindowRect", side_effect=[(0, 0, 1001, 1072), (0, 0, 1920, 1080), (0, 0, 1001, 1072)]),
            patch("window_manager.win32gui.GetClientRect", side_effect=[(0, 0, 1904, 1041), (0, 0, 1904, 1041), (0, 0, 985, 1033)]),
            patch("window_manager.win32gui.ClientToScreen", return_value=(8, 31)),
            patch("window_manager.win32gui.SetWindowPos", side_effect=lambda *args: set_pos_calls.append(args)),
            patch("window_manager.get_work_area", return_value=(0, 0, 1920, 1080)),
            patch.object(wm, "_capture_client_image", side_effect=[blank, with_plugin, resized, resized]),
            patch.object(wm, "_activate_stadium", return_value=True),
            patch.object(wm, "_drag_screen_points") as mock_drag,
            patch.object(wm, "detect_and_cache_tuner_pos", return_value=(0.818, 0.028)),
            patch.object(wm, "detect_and_cache_tap_tempo_pos", return_value=(0.930, 0.054)),
            patch.object(wm, "_sleep_interruptible", return_value=True),
            patch("window_manager.time.sleep"),
        ):
            ok = wm.align_stadium_window(100, wait_for_handle=2.0)

        self.assertTrue(ok)
        self.assertTrue(wm._is_aligned)
        self.assertEqual(wm._aligned_client_size, (985, 1033))
        mock_drag.assert_called_once()
        # Trim call should shrink SAVIHost to final plugin + chrome (985+16, 1033+39)
        self.assertIn((1001, 1072), [(c[4], c[5]) for c in set_pos_calls])

    def test_align_returns_false_and_restores_when_handle_missing(self) -> None:
        wm = WindowManager()
        blank = Image.new("RGB", (1904, 1041), (240, 240, 240))
        set_pos_calls = []

        with (
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch("window_manager.ctypes.windll.user32.IsZoomed", return_value=0),
            patch("window_manager.win32gui.GetWindowRect", side_effect=[(0, 0, 1001, 1072), (0, 0, 1920, 1080), (0, 0, 1001, 1072)]),
            patch("window_manager.win32gui.GetClientRect", side_effect=[(0, 0, 1904, 1041), (0, 0, 985, 1033)]),
            patch("window_manager.win32gui.SetWindowPos", side_effect=lambda *args: set_pos_calls.append(args)),
            patch("window_manager.get_work_area", return_value=(0, 0, 1920, 1080)),
            patch.object(wm, "_capture_client_image", return_value=blank),
            patch.object(wm, "_capture_mss_pil", return_value=blank),
            patch.object(wm, "_activate_stadium", return_value=True),
            patch.object(wm, "detect_and_cache_tuner_pos") as mock_tuner,
            patch.object(wm, "detect_and_cache_tap_tempo_pos") as mock_tap,
            patch.object(wm, "_sleep_interruptible", return_value=True),
            patch("window_manager.time.sleep"),
        ):
            ok = wm.align_stadium_window(100, wait_for_handle=0.0)

        self.assertFalse(ok)
        self.assertFalse(wm._is_aligned)
        mock_tuner.assert_not_called()
        mock_tap.assert_not_called()
        self.assertIn((1001, 1072), [(c[4], c[5]) for c in set_pos_calls])

    def test_align_retries_drag_when_bounds_unchanged(self) -> None:
        wm = WindowManager()
        before = Image.new("RGB", (1904, 1041), (240, 240, 240))
        draw = ImageDraw.Draw(before)
        draw.rectangle([0, 0, 1264, 1019], fill=(24, 24, 24))
        for dx, dy in [(1249, 1012), (1254, 1012), (1259, 1012), (1254, 1007), (1259, 1007), (1259, 1002)]:
            draw.rectangle([dx, dy, dx + 2, dy + 2], fill=(170, 170, 170))

        after = Image.new("RGB", (1904, 1041), (240, 240, 240))
        ImageDraw.Draw(after).rectangle([0, 0, 984, 1032], fill=(24, 24, 24))

        with (
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch("window_manager.ctypes.windll.user32.IsZoomed", return_value=0),
            patch("window_manager.win32gui.GetWindowRect", side_effect=[(0, 0, 1001, 1072), (0, 0, 1920, 1080), (0, 0, 1001, 1072)]),
            patch("window_manager.win32gui.GetClientRect", side_effect=[(0, 0, 1904, 1041), (0, 0, 1904, 1041), (0, 0, 985, 1033)]),
            patch("window_manager.win32gui.ClientToScreen", return_value=(8, 31)),
            patch("window_manager.win32gui.SetWindowPos"),
            patch("window_manager.get_work_area", return_value=(0, 0, 1920, 1080)),
            # initial handle, attempt 1 unchanged (x2), retry handle, attempt 2 resized (x2)
            patch.object(wm, "_capture_client_image", side_effect=[before, before, before, before, after, after]),
            patch.object(wm, "_activate_stadium", return_value=True),
            patch.object(wm, "_drag_screen_points") as mock_drag,
            patch.object(wm, "detect_and_cache_tuner_pos", return_value=(0.818, 0.028)),
            patch.object(wm, "detect_and_cache_tap_tempo_pos", return_value=(0.930, 0.054)),
            patch.object(wm, "_sleep_interruptible", return_value=True),
            patch("window_manager.time.sleep"),
        ):
            ok = wm.align_stadium_window(100, wait_for_handle=1.0)

        self.assertTrue(ok)
        self.assertEqual(mock_drag.call_count, 2)
        self.assertEqual(mock_drag.call_args_list[0].kwargs.get("steps"), 12)
        self.assertEqual(mock_drag.call_args_list[1].kwargs.get("steps"), 16)

    def test_align_falls_back_to_mss_when_printwindow_returns_none(self) -> None:
        wm = WindowManager()
        before = Image.new("RGB", (1904, 1041), (240, 240, 240))
        draw = ImageDraw.Draw(before)
        draw.rectangle([0, 0, 1264, 1019], fill=(24, 24, 24))
        for dx, dy in [(1249, 1012), (1254, 1012), (1259, 1012), (1254, 1007), (1259, 1007), (1259, 1002)]:
            draw.rectangle([dx, dy, dx + 2, dy + 2], fill=(170, 170, 170))

        after = Image.new("RGB", (1904, 1041), (240, 240, 240))
        ImageDraw.Draw(after).rectangle([0, 0, 984, 1032], fill=(24, 24, 24))

        with (
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch("window_manager.ctypes.windll.user32.IsZoomed", return_value=0),
            patch("window_manager.win32gui.GetWindowRect", side_effect=[(0, 0, 1001, 1072), (0, 0, 1920, 1080), (0, 0, 1001, 1072)]),
            patch("window_manager.win32gui.GetClientRect", side_effect=[(0, 0, 1904, 1041), (0, 0, 1904, 1041), (0, 0, 985, 1033)]),
            patch("window_manager.win32gui.ClientToScreen", return_value=(8, 31)),
            patch("window_manager.win32gui.SetWindowPos"),
            patch("window_manager.get_work_area", return_value=(0, 0, 1920, 1080)),
            patch("window_manager.get_main_target_rect", return_value=(8, 31, 1904, 1041)),
            patch.object(wm, "_capture_client_image", return_value=None),
            patch.object(wm, "_capture_mss_pil", side_effect=[before, after, after]),
            patch.object(wm, "_activate_stadium", return_value=True),
            patch.object(wm, "_drag_screen_points") as mock_drag,
            patch.object(wm, "detect_and_cache_tuner_pos", return_value=(0.818, 0.028)),
            patch.object(wm, "detect_and_cache_tap_tempo_pos", return_value=(0.930, 0.054)),
            patch.object(wm, "_sleep_interruptible", return_value=True),
            patch("window_manager.time.sleep"),
        ):
            ok = wm.align_stadium_window(100, wait_for_handle=1.0)

        self.assertTrue(ok)
        mock_drag.assert_called_once()

    def test_start_and_align_no_double_launch_and_retries_align(self) -> None:
        wm = WindowManager()
        notified = []
        wm.set_tuner_state_callback(lambda: notified.append(True))

        with (
            patch.object(wm, "find_stadium_hwnd", side_effect=[None, None, 100, 100, 100]),
            patch.object(wm, "is_stadium_running", return_value=True),
            patch("window_manager.launch_stadium_process") as mock_launch,
            patch("window_manager.win32gui.GetWindowRect", return_value=(0, 0, 1001, 1072)),
            patch.object(wm, "align_stadium_window", side_effect=[False, True]) as mock_align,
            patch.object(wm, "_sleep_interruptible", return_value=True),
        ):
            ok = wm.start_and_align_stadium(timeout=5.0)

        self.assertTrue(ok)
        mock_launch.assert_not_called()
        self.assertEqual(mock_align.call_count, 2)
        self.assertEqual(notified, [True])

    def test_start_and_align_stops_when_cancelled(self) -> None:
        wm = WindowManager()
        wm.cancel_pending_align()
        with patch("window_manager.launch_stadium_process") as mock_launch:
            self.assertFalse(wm.start_and_align_stadium(timeout=5.0))
        mock_launch.assert_not_called()

    def test_async_main_schedules_background_align_task(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock, MagicMock

        import main as app_main

        align_ran = []

        class _FakeWM:
            def set_tuner_state_callback(self, _cb):
                pass

            def start_loopmidi(self):
                return True

            def get_audio_status(self, force_refresh=False):
                return True

            def start_and_align_stadium(self):
                align_ran.append(True)
                return True

            def cancel_pending_align(self):
                pass

            def get_fx_bank_path(self):
                return None

        class _FakeMidi:
            def __init__(self, **_kwargs):
                pass

            def wait_for_ports(self, timeout=0.5):
                return (True, True)

            def start(self):
                pass

            def stop(self):
                pass

        class _FakeWeb:
            def __init__(self, **_kwargs):
                self.start = AsyncMock(return_value=8080)
                self.stop = AsyncMock()
                self.broadcast_state = AsyncMock()

        async def _run():
            orig_event_cls = asyncio.Event

            class _AutoStopEvent(orig_event_cls):
                async def wait(self):
                    await asyncio.sleep(0.05)
                    return True

            with (
                patch.object(app_main, "enable_dpi_awareness"),
                patch.object(app_main, "WindowManager", _FakeWM),
                patch.object(app_main, "MidiHandler", _FakeMidi),
                patch.object(app_main, "WebServer", _FakeWeb),
                patch.object(app_main, "SongsManager", MagicMock()),
                patch.object(app_main.asyncio, "Event", _AutoStopEvent),
            ):
                await app_main.async_main()

        asyncio.run(_run())
        self.assertEqual(align_ran, [True])

    def test_align_reexpands_when_savihost_snaps_back_during_startup(self) -> None:
        wm = WindowManager()
        # First capture is still clipped at SAVIHost's saved 985x1033 size (with scrollbar margin)
        clipped = Image.new("RGB", (985, 1033), (240, 240, 240))
        cdraw = ImageDraw.Draw(clipped)
        cdraw.rectangle([0, 0, 967, 1015], fill=(24, 24, 24))
        for dx, dy in [(952, 1008), (957, 1008), (962, 1008), (957, 1003), (962, 1003), (962, 998)]:
            cdraw.rectangle([dx, dy, dx + 2, dy + 2], fill=(170, 170, 170))

        # After re-expand, capture is full 1904x1041 showing the real 1265x1020 plugin
        expanded = Image.new("RGB", (1904, 1041), (240, 240, 240))
        edraw = ImageDraw.Draw(expanded)
        edraw.rectangle([0, 0, 1264, 1019], fill=(24, 24, 24))
        for dx, dy in [(1249, 1012), (1254, 1012), (1259, 1012), (1254, 1007), (1259, 1007), (1259, 1002)]:
            edraw.rectangle([dx, dy, dx + 2, dy + 2], fill=(170, 170, 170))

        resized = Image.new("RGB", (1904, 1041), (240, 240, 240))
        ImageDraw.Draw(resized).rectangle([0, 0, 984, 1032], fill=(24, 24, 24))

        set_pos_calls = []
        with (
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch("window_manager.ctypes.windll.user32.IsZoomed", return_value=0),
            patch("window_manager.win32gui.GetWindowRect", side_effect=[(0, 0, 1001, 1072), (0, 0, 1920, 1080), (0, 0, 1001, 1072)]),
            patch("window_manager.win32gui.GetClientRect", side_effect=[(0, 0, 1904, 1041), (0, 0, 1904, 1041), (0, 0, 985, 1033)]),
            patch("window_manager.win32gui.ClientToScreen", return_value=(8, 31)),
            patch("window_manager.win32gui.SetWindowPos", side_effect=lambda *args: set_pos_calls.append(args)),
            patch("window_manager.get_work_area", return_value=(0, 0, 1920, 1080)),
            patch("window_manager.get_plugin_child_size", side_effect=[(1265, 1020), (1265, 1020), (985, 1033), (985, 1033)]),
            patch.object(wm, "_capture_client_image", side_effect=[clipped, expanded, resized, resized]),
            patch.object(wm, "_activate_stadium", return_value=True),
            patch.object(wm, "_drag_screen_points") as mock_drag,
            patch.object(wm, "detect_and_cache_tuner_pos", return_value=(0.818, 0.028)),
            patch.object(wm, "detect_and_cache_tap_tempo_pos", return_value=(0.930, 0.054)),
            patch.object(wm, "_sleep_interruptible", return_value=True),
            patch("window_manager.time.sleep"),
        ):
            ok = wm.align_stadium_window(100, wait_for_handle=2.0)

        self.assertTrue(ok)
        mock_drag.assert_called_once()
        # Should have expanded twice (initial + re-expand after seeing clipped 985x1033 capture)
        expand_calls = [c for c in set_pos_calls if (c[4], c[5]) == (1920, 1080)]
        self.assertEqual(len(expand_calls), 2)

    def test_align_accepts_savihost_capped_to_plugin_size_on_portrait_monitor(self) -> None:
        wm = WindowManager()
        # On a 1440x1920 portrait monitor, SAVIHost CheckMaxSize caps client to 1265x1020
        before = Image.new("RGB", (1265, 1020), (24, 24, 24))
        bdraw = ImageDraw.Draw(before)
        for dx, dy in [(1249, 1012), (1254, 1012), (1259, 1012), (1254, 1007), (1259, 1007), (1259, 1002)]:
            bdraw.rectangle([dx, dy, dx + 2, dy + 2], fill=(170, 170, 170))

        after = Image.new("RGB", (985, 1873), (24, 24, 24))

        with (
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch("window_manager.ctypes.windll.user32.IsZoomed", return_value=0),
            patch("window_manager.win32gui.GetWindowRect", side_effect=[(0, 0, 1281, 1059), (0, 0, 1281, 1059), (0, 0, 1001, 1912)]),
            patch("window_manager.win32gui.GetClientRect", side_effect=[(0, 0, 1265, 1020), (0, 0, 985, 1873), (0, 0, 985, 1873)]),
            patch("window_manager.win32gui.ClientToScreen", return_value=(8, 31)),
            patch("window_manager.win32gui.SetWindowPos"),
            patch("window_manager.get_work_area", return_value=(0, 0, 1440, 1920)),
            patch("window_manager.get_plugin_child_size", side_effect=[(1265, 1020), (985, 1873), (985, 1873)]),
            patch.object(wm, "_capture_client_image", side_effect=[before, after, after]),
            patch.object(wm, "_activate_stadium", return_value=True),
            patch.object(wm, "_drag_screen_points") as mock_drag,
            patch.object(wm, "detect_and_cache_tuner_pos", return_value=(0.818, 0.015)),
            patch.object(wm, "detect_and_cache_tap_tempo_pos", return_value=(0.930, 0.054)),
            patch.object(wm, "_sleep_interruptible", return_value=True),
            patch("window_manager.time.sleep"),
        ):
            ok = wm.align_stadium_window(100, wait_for_handle=1.0)

        self.assertTrue(ok)
        self.assertEqual(wm._aligned_client_size, (985, 1873))
        mock_drag.assert_called_once()

    def test_align_skips_drag_when_already_at_portrait_min_width(self) -> None:
        wm = WindowManager()
        already = Image.new("RGB", (985, 1873), (24, 24, 24))
        adraw = ImageDraw.Draw(already)
        for dx, dy in [(969, 1865), (974, 1865), (979, 1865), (974, 1860), (979, 1860), (979, 1855)]:
            adraw.rectangle([dx, dy, dx + 2, dy + 2], fill=(170, 170, 170))

        with (
            patch("window_manager.config.WINDOW_MAX_PORTRAIT", True),
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch("window_manager.ctypes.windll.user32.IsZoomed", return_value=0),
            patch("window_manager.win32gui.GetWindowRect", side_effect=[(0, 0, 1001, 1912), (0, 0, 1001, 1912), (0, 0, 1001, 1912)]),
            patch("window_manager.win32gui.GetClientRect", side_effect=[(0, 0, 985, 1873), (0, 0, 985, 1873), (0, 0, 985, 1873)]),
            patch("window_manager.win32gui.SetWindowPos"),
            patch("window_manager.get_work_area", return_value=(0, 0, 1440, 1920)),
            patch("window_manager.get_plugin_child_size", return_value=(985, 1873)),
            patch.object(wm, "_capture_client_image", return_value=already),
            patch.object(wm, "_drag_screen_points") as mock_drag,
            patch.object(wm, "detect_and_cache_tuner_pos", return_value=(0.818, 0.015)),
            patch.object(wm, "detect_and_cache_tap_tempo_pos", return_value=(0.930, 0.054)),
            patch.object(wm, "_sleep_interruptible", return_value=True),
            patch("window_manager.time.sleep"),
        ):
            ok = wm.align_stadium_window(100, wait_for_handle=1.0)

        self.assertTrue(ok)
        self.assertEqual(wm._aligned_client_size, (985, 1873))
        mock_drag.assert_not_called()

    def test_align_skips_drag_when_already_at_target_client_size(self) -> None:
        wm = WindowManager()
        already = Image.new("RGB", (1080, 1580), (24, 24, 24))
        adraw = ImageDraw.Draw(already)
        for dx, dy in [(1064, 1572), (1069, 1572), (1074, 1572), (1069, 1567), (1074, 1567), (1074, 1562)]:
            adraw.rectangle([dx, dy, dx + 2, dy + 2], fill=(170, 170, 170))

        with (
            patch("window_manager.config.WINDOW_MAX_PORTRAIT", False),
            patch("window_manager.config.WINDOW_TARGET_CLIENT_SIZE", (1080, 1580)),
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch("window_manager.ctypes.windll.user32.IsZoomed", return_value=0),
            patch("window_manager.win32gui.GetWindowRect", side_effect=[(0, 0, 1096, 1619), (0, 0, 1096, 1619), (0, 0, 1096, 1619)]),
            patch("window_manager.win32gui.GetClientRect", side_effect=[(0, 0, 1080, 1580), (0, 0, 1080, 1580), (0, 0, 1080, 1580)]),
            patch("window_manager.win32gui.SetWindowPos"),
            patch("window_manager.get_work_area", return_value=(0, 0, 1440, 1920)),
            patch("window_manager.get_plugin_child_size", return_value=(1080, 1580)),
            patch.object(wm, "_capture_client_image", return_value=already),
            patch.object(wm, "_drag_screen_points") as mock_drag,
            patch.object(wm, "detect_and_cache_tuner_pos", return_value=(0.818, 0.018)),
            patch.object(wm, "detect_and_cache_tap_tempo_pos", return_value=(0.930, 0.054)),
            patch.object(wm, "_sleep_interruptible", return_value=True),
            patch("window_manager.time.sleep"),
        ):
            ok = wm.align_stadium_window(100, wait_for_handle=1.0)

        self.assertTrue(ok)
        self.assertEqual(wm._aligned_client_size, (1080, 1580))
        mock_drag.assert_not_called()

    def test_click_tap_tempo_fast_path_and_fallback(self) -> None:
        wm = WindowManager()
        wm._tap_tempo_rel_pos = (0.93, 0.05)
        mouse_events = []

        with (
            patch.object(wm, "_find_target_info", return_value=("main", 100, (0, 0, 1080, 1580))),
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch.object(wm, "_is_stadium_foreground", return_value=True),
            patch.object(wm, "_activate_stadium") as mock_activate,
            patch("window_manager.get_virtual_screen", return_value=(0, 0, 1440, 1920)),
            patch("window_manager._send_mouse_input", side_effect=lambda x, y, f: mouse_events.append((x, y, f))),
            patch("window_manager.time.sleep"),
        ):
            self.assertTrue(wm.click_tap_tempo())
            mock_activate.assert_not_called()
            self.assertEqual(len(mouse_events), 3)

        # Uncached position triggers detection once, falls back to config, and activates if not foreground
        wm._tap_tempo_rel_pos = None
        mouse_events.clear()
        with (
            patch.object(wm, "_find_target_info", return_value=("main", 100, (0, 0, 1080, 1580))),
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch.object(wm, "detect_and_cache_tap_tempo_pos", return_value=None) as mock_detect,
            patch.object(wm, "_is_stadium_foreground", return_value=False),
            patch.object(wm, "_activate_stadium", return_value=True) as mock_activate,
            patch("window_manager.get_virtual_screen", return_value=(0, 0, 1440, 1920)),
            patch("window_manager._send_mouse_input", side_effect=lambda x, y, f: mouse_events.append((x, y, f))),
            patch("window_manager.time.sleep"),
        ):
            self.assertTrue(wm.click_tap_tempo())
            mock_detect.assert_called_once_with(100)
            mock_activate.assert_called_once_with(target_hwnd=100)
            self.assertEqual(len(mouse_events), 3)

    def test_click_tap_tempo_safety_guards(self) -> None:
        wm = WindowManager()
        wm._tap_tempo_rel_pos = (0.93, 0.05)

        # Blocked in desktop remote mode
        wm.set_remote_mode("desktop")
        self.assertFalse(wm.click_tap_tempo())
        wm.set_remote_mode("app")

        # Blocked while tuner overlay is open
        wm._tuner_open = True
        self.assertFalse(wm.click_tap_tempo())
        wm._tuner_open = False

        # Blocked while dragging
        wm._is_dragging = True
        self.assertFalse(wm.click_tap_tempo())
        wm._is_dragging = False

        # Blocked when active target is a popup menu / dialog / aux window
        with patch.object(wm, "_find_target_info", return_value=("dialog:Save", 200, (0, 0, 600, 400))):
            self.assertFalse(wm.click_tap_tempo())

        # Blocked when minimized
        with (
            patch.object(wm, "_find_target_info", return_value=("main", 100, (0, 0, 1080, 1580))),
            patch("window_manager.win32gui.IsIconic", return_value=True),
        ):
            self.assertFalse(wm.click_tap_tempo())

    def test_detect_and_cache_tap_tempo_pos_retries_once_on_miss(self) -> None:
        wm = WindowManager()
        img = Image.new("RGB", (1080, 1580), (24, 24, 24))
        with (
            patch("window_manager.win32gui.IsIconic", return_value=False),
            patch.object(wm, "_capture_client_image", side_effect=[img, img]) as mock_cap,
            patch("window_manager.find_tap_tempo_button", side_effect=[None, (1004, 86, 0.95)]),
            patch("window_manager.time.sleep"),
        ):
            pos = wm.detect_and_cache_tap_tempo_pos(100)

        self.assertIsNotNone(pos)
        self.assertEqual(mock_cap.call_count, 2)
        self.assertAlmostEqual(pos[0], 1004 / 1079, places=4)
        self.assertAlmostEqual(pos[1], 86 / 1579, places=4)
        self.assertEqual(wm._tap_tempo_rel_pos, pos)

    def test_save_bank_handles_not_running_and_success(self) -> None:
        import tempfile

        wm = WindowManager()
        with patch.object(wm, "find_stadium_hwnd", return_value=None):
            res = wm.save_bank(timeout=0.2)
            self.assertFalse(res["ok"])

        with tempfile.TemporaryDirectory() as tmp:
            bank_path = os.path.join(tmp, "Default.vstpreset")
            with open(bank_path, "wb") as f:
                f.write(b"v1")

            def _fake_post(hwnd, msg, wparam, lparam):
                with open(bank_path, "wb") as wf:
                    wf.write(b"v2_saved")
                return None  # pywin32 PostMessage returns None on success

            with (
                patch.object(wm, "find_stadium_hwnd", return_value=12345),
                patch.object(wm, "get_fx_bank_path", return_value=bank_path),
                patch("window_manager.win32gui.PostMessage", side_effect=_fake_post) as mock_post,
            ):
                res = wm.save_bank(timeout=0.5)

            self.assertTrue(res["ok"])
            self.assertEqual(res["path"], bank_path)
            self.assertEqual(mock_post.call_args[0][2], config.SAVIHOST_CMD_SAVE_BANK)


if __name__ == "__main__":
    unittest.main()
