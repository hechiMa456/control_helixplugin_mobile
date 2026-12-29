import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw

import config
from window_manager import WindowManager
from window_ops.image_recognition import (
    _template_cache,
    detect_plugin_bounds,
    detect_tuner_popover,
    find_resize_handle,
    find_tap_tempo_button,
    find_tuner_button,
)
from window_ops.screen_capture import encode_jpeg
from window_ops.window_locator import find_target_info


class TestWindowOps(unittest.TestCase):
    def test_encode_jpeg_returns_valid_header(self) -> None:
        img = Image.new("RGB", (32, 24), (10, 20, 30))
        data = encode_jpeg(img, quality=70)
        self.assertIsNotNone(data)
        self.assertTrue(data.startswith(b"\xff\xd8\xff"))

    def test_detect_tuner_popover_rejects_tiny_or_incomplete(self) -> None:
        tiny = Image.new("RGB", (100, 100), (25, 25, 25))
        self.assertIsNone(detect_tuner_popover(tiny))

        no_left = Image.new("RGB", (987, 1033), (25, 25, 25))
        draw = ImageDraw.Draw(no_left)
        draw.line([(347, 58), (984, 58)], fill=(102, 102, 102))
        draw.line([(347, 456), (984, 456)], fill=(102, 102, 102))
        self.assertIsNone(detect_tuner_popover(no_left, icon_rel_pos=(0.816, 0.028)))

    def test_find_tuner_button_caches_template_by_mtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpl_path = os.path.join(tmpdir, "tmpl.png")
            tmpl = Image.new("L", (24, 24), 20)
            ImageDraw.Draw(tmpl).rectangle([6, 6, 18, 18], fill=220)
            tmpl.save(tmpl_path)

            img = Image.new("RGB", (900, 900), (20, 20, 20))
            img.paste(tmpl.convert("RGB"), (720, 40))

            _template_cache.pop(tmpl_path, None)
            with (
                patch("window_ops.image_recognition.config.TUNER_TEMPLATE_PATH", tmpl_path),
                patch("window_ops.image_recognition.Image.open", wraps=Image.open) as mock_open,
            ):
                res1 = find_tuner_button(img, threshold=0.8)
                res2 = find_tuner_button(img, threshold=0.8)
                self.assertIsNotNone(res1)
                self.assertIsNotNone(res2)
                self.assertEqual(mock_open.call_count, 1)
            _template_cache.pop(tmpl_path, None)

    def test_find_target_info_priority_aux_dialog_menu_main(self) -> None:
        windows = {
            10: (100, "Main", (0, 0, 900, 900)),
            20: (100, "#32768", (700, 100, 980, 400)),
            30: (100, "#32770", (100, 100, 500, 400)),
            40: (200, "AuxCls", (50, 50, 450, 350)),
        }

        def fake_enum(cb, _lp):
            for h in windows:
                cb(h, 0)

        with (
            patch("window_ops.window_locator.get_pids_by_names", side_effect=lambda names: {200} if "zmuac2audiocp.exe" in names else {100}),
            patch("window_ops.window_locator.win32gui.EnumWindows", side_effect=fake_enum),
            patch("window_ops.window_locator.win32gui.IsWindowVisible", return_value=True),
            patch("window_ops.window_locator.win32gui.IsIconic", return_value=False),
            patch("window_ops.window_locator.win32process.GetWindowThreadProcessId", side_effect=lambda h: (1, windows[h][0])),
            patch("window_ops.window_locator.win32gui.GetClassName", side_effect=lambda h: windows[h][1]),
            patch("window_ops.window_locator.win32gui.GetWindowRect", side_effect=lambda h: windows[h][2]),
            patch("window_ops.window_locator.win32gui.GetWindowText", side_effect=lambda h: f"Title{h}"),
            patch("window_ops.window_locator.get_main_target_rect", return_value=(0, 0, 900, 900)),
        ):
            # 1. Aux wins over everything
            info = find_target_info(stadium_hwnd=10)
            self.assertEqual(info[0], "aux:Title40")

            # 2. Remove aux -> dialog wins
            windows.pop(40)
            info = find_target_info(stadium_hwnd=10)
            self.assertEqual(info[0], "dialog:Title30")

            # 3. Remove dialog -> menu union wins
            windows.pop(30)
            info = find_target_info(stadium_hwnd=10)
            self.assertEqual(info[0], "menu")
            self.assertEqual(info[2], (0, 0, 980, 900))

            # 4. Remove menu -> main wins
            windows.pop(20)
            info = find_target_info(stadium_hwnd=10)
            self.assertEqual(info[0], "main")

    def test_capture_tuner_jpeg_thread_safe_when_rect_cleared(self) -> None:
        wm = WindowManager()
        wm._tuner_open = True
        wm._tuner_rect = (10, 20, 200, 150)

        errors = []
        stop = threading.Event()

        def toggler():
            while not stop.is_set():
                wm._clear_tuner_state()
                with wm._state_lock:
                    wm._tuner_open = True
                    wm._tuner_rect = (10, 20, 200, 150)

        t = threading.Thread(target=toggler, daemon=True)
        t.start()
        try:
            with patch.object(wm._capturer, "capture_mss", return_value=b"\xff\xd8OK"):
                for _ in range(100):
                    try:
                        wm.capture_tuner_jpeg()
                    except Exception as exc:
                        errors.append(exc)
        finally:
            stop.set()
            t.join(timeout=1.0)

        self.assertEqual(errors, [])

    def test_capture_tuner_jpeg_uses_locked_rect_without_redetect(self) -> None:
        wm = WindowManager()
        wm._tuner_open = True
        wm._tuner_rect = (350, 60, 634, 395)

        with (
            patch("window_manager.detect_tuner_popover") as mock_detect,
            patch.object(wm, "find_stadium_hwnd") as mock_find,
            patch.object(wm, "_capture_mss_pil") as mock_full_cap,
            patch.object(wm._capturer, "capture_mss", return_value=b"\xff\xd8TUNER") as mock_crop_cap,
        ):
            data = wm.capture_tuner_jpeg(quality=65)

        self.assertEqual(data, b"\xff\xd8TUNER")
        mock_crop_cap.assert_called_once_with((350, 60, 634, 395), 65)
        mock_detect.assert_not_called()
        mock_find.assert_not_called()
        mock_full_cap.assert_not_called()

        wm._tuner_open = False
        with patch.object(wm._capturer, "capture_mss") as mock_crop_cap2:
            self.assertIsNone(wm.capture_tuner_jpeg())
            mock_crop_cap2.assert_not_called()

    def test_get_pids_by_names_caches_and_clears(self) -> None:
        from unittest.mock import MagicMock

        from window_ops import window_locator

        fake_proc = MagicMock()
        fake_proc.info = {"pid": 1234, "name": "Helix Stadium Native (x64).exe"}
        window_locator.clear_pid_cache()
        try:
            with patch("window_ops.window_locator.psutil.process_iter", return_value=[fake_proc]) as mock_iter:
                self.assertEqual(window_locator.get_pids_by_names(("Helix Stadium Native (x64).exe",), cache_ttl=10.0), {1234})
                self.assertEqual(window_locator.get_pids_by_names(("Helix Stadium Native (x64).exe",), cache_ttl=10.0), {1234})
                self.assertEqual(mock_iter.call_count, 1)

                window_locator.clear_pid_cache()
                self.assertEqual(window_locator.get_pids_by_names(("Helix Stadium Native (x64).exe",), cache_ttl=10.0), {1234})
                self.assertEqual(mock_iter.call_count, 2)
        finally:
            window_locator.clear_pid_cache()

    def test_find_target_info_passes_resolved_stadium_pids(self) -> None:
        from window_ops import window_locator

        with (
            patch(
                "window_ops.window_locator.get_pids_by_names",
                side_effect=lambda names: {200} if "zmuac2audiocp.exe" in names else {100},
            ),
            patch("window_ops.window_locator.find_stadium_hwnd", return_value=10) as mock_find_hwnd,
            patch("window_ops.window_locator.win32gui.EnumWindows"),
            patch("window_ops.window_locator.get_main_target_rect", return_value=(0, 0, 1080, 1580)),
        ):
            info = window_locator.find_target_info()

        self.assertEqual(info, ("main", 10, (0, 0, 1080, 1580)))
        mock_find_hwnd.assert_called_once_with(pids={100})

    def test_stop_stadium_notifies_when_tuner_was_open(self) -> None:
        wm = WindowManager()
        wm._tuner_open = True
        wm._tuner_rect = (10, 20, 300, 200)
        notified = []
        wm.set_tuner_state_callback(lambda: notified.append(wm.is_tuner_open()))

        with patch("window_manager.stop_stadium_processes"):
            wm.stop_stadium()

        self.assertFalse(wm.is_tuner_open())
        self.assertEqual(notified, [False])

    def test_send_unicode_text_filters_to_printable_ascii(self) -> None:
        from window_ops import win32_input

        captured = []

        def fake_send_input(count, arr, _size):
            for i in range(count):
                ki = arr[i].ki
                captured.append((ki.wVk, ki.wScan, ki.dwFlags))
            return count

        with patch("window_ops.win32_input.ctypes.windll.user32.SendInput", side_effect=fake_send_input):
            sent = win32_input.send_unicode_text("Ab! あ\n")

        self.assertEqual(sent, 4)  # 'A', 'b', '!', ' '
        expected_codes = [ord("A"), ord("b"), ord("!"), ord(" ")]
        for idx, code in enumerate(expected_codes):
            self.assertEqual(captured[idx * 2], (0, code, win32_input.KEYEVENTF_UNICODE))
            self.assertEqual(
                captured[idx * 2 + 1],
                (0, code, win32_input.KEYEVENTF_UNICODE | win32_input.KEYEVENTF_KEYUP),
            )

    def test_send_named_key_and_window_manager_no_focus_steal(self) -> None:
        from window_ops import win32_input

        key_events = []
        with patch("window_ops.win32_input.send_key_input", side_effect=lambda vk, key_up=False: key_events.append((vk, key_up))):
            self.assertTrue(win32_input.send_named_key("backspace"))
            self.assertTrue(win32_input.send_named_key("enter"))
            self.assertFalse(win32_input.send_named_key("unknown"))

        self.assertEqual(
            key_events,
            [
                (win32_input.VK_BACK, False),
                (win32_input.VK_BACK, True),
                (win32_input.VK_RETURN, False),
                (win32_input.VK_RETURN, True),
            ],
        )

        wm = WindowManager()
        with (
            patch.object(wm, "_activate_stadium") as mock_activate,
            patch("window_manager._send_unicode_text", return_value=2) as mock_txt,
            patch("window_manager._send_named_key", return_value=True) as mock_key,
        ):
            self.assertEqual(wm.send_text("Hi"), 2)
            self.assertTrue(wm.send_key("enter"))
            mock_txt.assert_called_once_with("Hi")
            mock_key.assert_called_once_with("enter")
            mock_activate.assert_not_called()

    def test_detect_plugin_bounds_on_wide_canvas(self) -> None:
        # 2560x1400 client area containing a 985x1033 dark plugin UI (width < canvas/2)
        img = Image.new("RGB", (2560, 1400), (240, 240, 240))
        ImageDraw.Draw(img).rectangle([0, 0, 984, 1032], fill=(24, 24, 24))
        self.assertEqual(detect_plugin_bounds(img), (985, 1033))

    def test_detect_plugin_bounds_and_handle_on_tall_portrait_canvas(self) -> None:
        # 1424x1881 portrait virtual display client area containing a 1265x1020 plugin UI
        img = Image.new("RGB", (1424, 1881), (240, 240, 240))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, 1264, 1019], fill=(24, 24, 24))
        for dx, dy in [(1249, 1012), (1254, 1012), (1259, 1012), (1254, 1007), (1259, 1007), (1259, 1002)]:
            draw.rectangle([dx, dy, dx + 2, dy + 2], fill=(170, 170, 170))

        self.assertEqual(detect_plugin_bounds(img), (1265, 1020))
        found = find_resize_handle(img)
        self.assertIsNotNone(found)
        hx, hy, pw, ph = found
        self.assertEqual((pw, ph), (1265, 1020))
        self.assertAlmostEqual(hx, 1257, delta=4)
        self.assertAlmostEqual(hy, 1009, delta=4)

        # Even if PrintWindow leaves empty SAVIHost area dark/black, explicit plugin_bounds finds handle
        dark_bg = Image.new("RGB", (1424, 1881), (0, 0, 0))
        ddraw = ImageDraw.Draw(dark_bg)
        ddraw.rectangle([0, 0, 984, 1011], fill=(24, 24, 24))
        for dx, dy in [(969, 1004), (974, 1004), (979, 1004), (974, 999), (979, 999), (979, 994)]:
            ddraw.rectangle([dx, dy, dx + 2, dy + 2], fill=(170, 170, 170))
        found_exact = find_resize_handle(dark_bg, plugin_bounds=(985, 1012))
        self.assertIsNotNone(found_exact)
        self.assertEqual((found_exact[2], found_exact[3]), (985, 1012))

    def test_find_tap_tempo_button_matches_template_and_rejects_blank(self) -> None:
        self.assertTrue(os.path.isfile(config.TAP_TEMPO_TEMPLATE_PATH))
        with Image.open(config.TAP_TEMPO_TEMPLATE_PATH) as tmpl_file:
            tmpl = tmpl_file.convert("RGB").copy()

        canvas = Image.new("RGB", (1080, 1580), (16, 16, 16))
        paste_x, paste_y = 985, 76
        canvas.paste(tmpl, (paste_x, paste_y))

        found = find_tap_tempo_button(canvas)
        self.assertIsNotNone(found)
        cx, cy, score = found
        self.assertAlmostEqual(cx, paste_x + tmpl.width // 2, delta=2)
        self.assertAlmostEqual(cy, paste_y + tmpl.height // 2, delta=2)
        self.assertGreaterEqual(score, 0.90)

        blank = Image.new("RGB", (1080, 1580), (16, 16, 16))
        self.assertIsNone(find_tap_tempo_button(blank))


if __name__ == "__main__":
    unittest.main()
