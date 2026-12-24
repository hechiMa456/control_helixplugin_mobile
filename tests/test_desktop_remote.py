import os
import sys
import unittest
from unittest import mock

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import window_manager
from window_ops import screen_capture, win32_input


class TestSpecialKeys(unittest.TestCase):
    def test_single_and_combo_keys(self) -> None:
        events = []
        with mock.patch.object(win32_input, "send_key_input", side_effect=lambda vk, key_up=False: events.append((vk, key_up))):
            self.assertTrue(win32_input.send_named_key("win"))
            self.assertEqual(events, [(win32_input.VK_LWIN, False), (win32_input.VK_LWIN, True)])

            events.clear()
            self.assertTrue(win32_input.send_named_key("alt+tab"))
            self.assertEqual(
                events,
                [
                    (win32_input.VK_MENU, False),
                    (win32_input.VK_TAB, False),
                    (win32_input.VK_TAB, True),
                    (win32_input.VK_MENU, True),
                ],
            )

            events.clear()
            self.assertTrue(win32_input.send_named_key("ctrl+c"))
            self.assertEqual(
                events,
                [
                    (win32_input.VK_CONTROL, False),
                    (win32_input.VK_C, False),
                    (win32_input.VK_C, True),
                    (win32_input.VK_CONTROL, True),
                ],
            )

            events.clear()
            self.assertFalse(win32_input.send_named_key("unknown_key"))
            self.assertEqual(events, [])

    def test_combo_releases_modifier_even_on_error(self) -> None:
        calls = []

        def flaky_send(vk, key_up=False):
            calls.append((vk, key_up))
            if vk == win32_input.VK_V and not key_up:
                raise RuntimeError("boom")

        with mock.patch.object(win32_input, "send_key_input", side_effect=flaky_send):
            with self.assertRaises(RuntimeError):
                win32_input.send_named_key("ctrl+v")

        self.assertEqual(calls[-1], (win32_input.VK_CONTROL, True))


class TestDesktopModeWindowManager(unittest.TestCase):
    def test_desktop_capture_and_clicks_skip_activate_stadium(self) -> None:
        wm = window_manager.WindowManager()
        wm.set_remote_mode("desktop")
        self.assertEqual(wm.get_remote_mode(), "desktop")
        self.assertEqual(wm.get_remote_target_kind(), "desktop")
        self.assertFalse(wm.open_effect_browser())

        mouse_events = []
        with mock.patch.object(window_manager, "get_virtual_screen", return_value=(0, 0, 1440, 1920)), \
             mock.patch.object(wm, "_activate_stadium") as mock_act, \
             mock.patch.object(wm._capturer, "capture_mss", return_value=b"JPG") as mock_cap, \
             mock.patch.object(window_manager, "_send_mouse_input", side_effect=lambda x, y, f: mouse_events.append((x, y, f))):
            self.assertEqual(wm.capture_jpeg(), b"JPG")
            mock_cap.assert_called_once()
            self.assertTrue(mock_cap.call_args.kwargs.get("draw_cursor"))

            self.assertTrue(wm.pointer_down(0.5, 0.5))
            self.assertTrue(wm.pointer_up(0.5, 0.5))
            self.assertTrue(wm.right_click_normalized(0.25, 0.25, hold_sec=0.0))
            self.assertTrue(wm.double_click_normalized(0.75, 0.75, hold_sec=0.0, gap_sec=0.0))
            mock_act.assert_not_called()

        # Verify double_click emitted MOVE + 2*(LEFTDOWN, LEFTUP)
        tail = mouse_events[-5:]
        self.assertEqual(
            [e[2] for e in tail],
            [
                window_manager.MOUSEEVENTF_MOVE,
                window_manager.MOUSEEVENTF_LEFTDOWN,
                window_manager.MOUSEEVENTF_LEFTUP,
                window_manager.MOUSEEVENTF_LEFTDOWN,
                window_manager.MOUSEEVENTF_LEFTUP,
            ],
        )

    def test_draw_cursor_overlay_changes_pixel_inside_rect(self) -> None:
        img = Image.new("RGB", (200, 200), (0, 0, 0))
        with mock.patch.object(screen_capture.win32gui, "GetCursorPos", return_value=(50, 60)):
            screen_capture._draw_cursor_overlay(img, (0, 0, 200, 200))
        self.assertNotEqual(img.getpixel((52, 65)), (0, 0, 0))

    def test_draw_cursor_overlay_noop_outside_rect(self) -> None:
        img = Image.new("RGB", (200, 200), (0, 0, 0))
        with mock.patch.object(screen_capture.win32gui, "GetCursorPos", return_value=(500, 500)):
            screen_capture._draw_cursor_overlay(img, (0, 0, 200, 200))
        self.assertIsNone(img.getbbox())


if __name__ == "__main__":
    unittest.main()
