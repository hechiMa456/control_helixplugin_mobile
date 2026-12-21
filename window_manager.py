"""Facade coordinating SAVIHost launch/alignment, capture, tuner/browser control, and Win32 input."""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional, Tuple

import win32con
import win32gui
import win32process
from PIL import Image

import config
from window_ops.image_recognition import (
    detect_plugin_bounds,
    detect_tuner_popover,
    find_left_edge_reveal_bar,
    find_resize_handle,
    find_tuner_button,
)
from window_ops.screen_capture import ScreenCapturer, encode_jpeg
from window_ops.win32_input import (
    HARDWAREINPUT,
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYBDINPUT,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    MONITORINFO,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEINPUT,
    NAMED_VIRTUAL_KEYS,
    POINT,
    PW_CLIENTONLY,
    PW_RENDERFULLCONTENT,
    RECT,
    SM_CXVIRTUALSCREEN,
    SM_CYVIRTUALSCREEN,
    SM_XVIRTUALSCREEN,
    SM_YVIRTUALSCREEN,
    SPI_GETWORKAREA,
    VK_BACK,
    VK_RETURN,
    VK_SHIFT,
    _INPUT_UNION,
    compute_positioned_rect,
    compute_resize_target,
    enable_dpi_awareness,
    get_virtual_screen,
    get_work_area,
    normalized_to_virtual_desktop,
    send_key_input,
    send_mouse_input,
    send_named_key,
    send_unicode_text,
)
from window_ops.window_locator import (
    activate_window,
    find_stadium_hwnd,
    find_target_info,
    get_main_target_rect,
    get_pids_by_names,
    is_audio_device_present,
    is_process_running,
    launch_stadium_process,
    start_loopmidi,
    stop_stadium_processes,
    union_rects,
)


def _send_mouse_input(abs_x: int, abs_y: int, flags: int) -> None:
    """Module-level SendInput mouse hook (kept here for unittest patching compatibility)."""
    send_mouse_input(abs_x, abs_y, flags)


def _send_key_input(vk: int, key_up: bool = False) -> None:
    """Module-level SendInput keyboard hook (kept here for unittest patching compatibility)."""
    send_key_input(vk, key_up=key_up)


def _send_unicode_text(text: str) -> int:
    """Module-level Unicode text SendInput hook."""
    return send_unicode_text(text)


def _send_named_key(key: str) -> bool:
    """Module-level named key SendInput hook."""
    return send_named_key(key)


class WindowManager:
    """Manages SAVIHost launch/alignment, client-area capture, tuner overlay, and SendInput mouse actions."""

    def __init__(self) -> None:
        self._input_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._audio_lock = threading.Lock()
        self._capturer = ScreenCapturer()

        self._is_dragging = False
        self._last_abs_pos: Tuple[int, int] = (0, 0)
        self._drag_target_rect: Optional[Tuple[int, int, int, int]] = None
        self._last_target_label: str = ""

        self._tuner_rel_pos: Optional[Tuple[float, float]] = None
        self._is_aligned: bool = False
        self._aligned_hwnd: Optional[int] = None
        self._aligned_client_size: Optional[Tuple[int, int]] = None

        self._tuner_open: bool = False
        self._tuner_rect: Optional[Tuple[int, int, int, int]] = None
        self._tuner_miss_count: int = 0
        self._tuner_grace_until: float = 0.0
        self._tuner_last_detect_at: float = 0.0
        self._on_tuner_state_change: Optional[Callable[[], None]] = None

        self._audio_ok_cache: Optional[bool] = None
        self._audio_checked_at: float = 0.0

    def set_tuner_state_callback(self, callback: Optional[Callable[[], None]]) -> None:
        with self._state_lock:
            self._on_tuner_state_change = callback

    def _notify_tuner_state_change(self) -> None:
        with self._state_lock:
            cb = self._on_tuner_state_change
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def _clear_tuner_state(self, *, clear_rel_pos: bool = False) -> bool:
        """Reset tuner popover state; returns True if open state transitioned from True to False."""
        with self._state_lock:
            was_open = self._tuner_open
            self._tuner_open = False
            self._tuner_rect = None
            self._tuner_miss_count = 0
            self._tuner_grace_until = 0.0
            if clear_rel_pos:
                self._tuner_rel_pos = None
            return was_open

    def is_tuner_open(self) -> bool:
        with self._state_lock:
            return self._tuner_open

    def get_tuner_rect_size(self) -> Optional[dict]:
        with self._state_lock:
            rect = self._tuner_rect
        if not rect:
            return None
        return {"width": rect[2], "height": rect[3]}

    def _reset_aligned_state(self) -> None:
        with self._state_lock:
            self._is_aligned = False
            self._aligned_hwnd = None
            self._aligned_client_size = None

    def is_aligned(self, hwnd: Optional[int] = None) -> bool:
        """Return True if SAVIHost has been aligned and its window geometry has not drifted."""
        with self._state_lock:
            if not self._is_aligned:
                return False
            aligned_hwnd = self._aligned_hwnd
            aligned_size = self._aligned_client_size

        if hwnd is None:
            hwnd = self.find_stadium_hwnd()
        if not hwnd or hwnd != aligned_hwnd or win32gui.IsIconic(hwnd):
            self._reset_aligned_state()
            return False
        if aligned_size is not None:
            try:
                cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
                cw, ch = cr - cl, cb - ct
                aw, ah = aligned_size
                if abs(cw - aw) > 4 or abs(ch - ah) > 4:
                    self._reset_aligned_state()
                    return False
            except Exception:
                self._reset_aligned_state()
                return False
        return True

    def get_audio_status(self, force_refresh: bool = False, cache_ttl: float = 5.0) -> bool:
        """Return cached status of the configured audio interface."""
        now = time.monotonic()
        with self._state_lock:
            if not force_refresh and self._audio_ok_cache is not None and (now - self._audio_checked_at) < cache_ttl:
                return self._audio_ok_cache
        with self._audio_lock:
            now = time.monotonic()
            with self._state_lock:
                if not force_refresh and self._audio_ok_cache is not None and (now - self._audio_checked_at) < cache_ttl:
                    return self._audio_ok_cache
            ok = is_audio_device_present(config.AUDIO_DEVICE_KEYWORD)
            with self._state_lock:
                self._audio_ok_cache = ok
                self._audio_checked_at = time.monotonic()
            return ok

    def is_stadium_running(self) -> bool:
        return is_process_running(config.STADIUM_EXE_NAME)

    def _get_pids_by_names(self, exe_names: Tuple[str, ...]) -> set[int]:
        return get_pids_by_names(exe_names)

    def _get_stadium_pids(self) -> set[int]:
        return get_pids_by_names((config.STADIUM_EXE_NAME,))

    @staticmethod
    def _union_rects(rects: list[Tuple[int, int, int, int]]) -> Tuple[int, int, int, int]:
        return union_rects(rects)

    def _get_main_target_rect(self, hwnd: Optional[int] = None) -> Optional[Tuple[int, int, int, int]]:
        if hwnd is None:
            hwnd = self.find_stadium_hwnd()
        return get_main_target_rect(hwnd)

    def _find_target_info(self) -> Optional[Tuple[str, Optional[int], Tuple[int, int, int, int]]]:
        return find_target_info(self.find_stadium_hwnd())

    def _log_target_change(self, label: str, rect: Tuple[int, int, int, int]) -> None:
        with self._state_lock:
            prev = self._last_target_label
            if label == prev:
                return
            self._last_target_label = label
        if prev:
            print(f"[Window] target switched: {prev} -> {label} ({rect[2]}x{rect[3]})")
        else:
            print(f"[Window] target active: {label} ({rect[2]}x{rect[3]})")

    def start_loopmidi(self) -> bool:
        return start_loopmidi()

    def find_stadium_hwnd(self) -> Optional[int]:
        return find_stadium_hwnd()

    def _capture_client_image(self, hwnd: int) -> Optional[Image.Image]:
        return self._capturer.capture_client_image(hwnd)

    def _capture_mss_pil(self, rect: Tuple[int, int, int, int]) -> Optional[Image.Image]:
        return self._capturer.capture_mss_pil(rect)

    def _drag_screen_points(self, start_xy: Tuple[int, int], end_xy: Tuple[int, int], steps: int = 12) -> None:
        """Drag smoothly between two physical screen coordinates using SendInput."""
        vx, vy, vw, vh = get_virtual_screen()
        sx, sy = start_xy
        ex, ey = end_xy

        def _to_abs(px: float, py: float) -> Tuple[int, int]:
            ax = max(0, min(65535, int(round(((px - vx) * 65535.0) / max(1, vw - 1)))))
            ay = max(0, min(65535, int(round(((py - vy) * 65535.0) / max(1, vh - 1)))))
            return (ax, ay)

        with self._input_lock:
            a_sx, a_sy = _to_abs(sx, sy)
            _send_mouse_input(a_sx, a_sy, MOUSEEVENTF_MOVE)
            time.sleep(0.03)
            _send_mouse_input(a_sx, a_sy, MOUSEEVENTF_LEFTDOWN)
            for i in range(1, steps + 1):
                t = i / steps
                ix = sx + (ex - sx) * t
                iy = sy + (ey - sy) * t
                ax, ay = _to_abs(ix, iy)
                _send_mouse_input(ax, ay, MOUSEEVENTF_MOVE)
                time.sleep(0.015)
            a_ex, a_ey = _to_abs(ex, ey)
            _send_mouse_input(a_ex, a_ey, MOUSEEVENTF_LEFTUP)

    def align_stadium_window(self, hwnd: Optional[int] = None) -> bool:
        """Restore, auto-resize via plugin bottom-right handle (if enabled), and align SAVIHost tightly."""
        if hwnd is None:
            hwnd = self.find_stadium_hwnd()
        if not hwnd:
            self._reset_aligned_state()
            return False

        self._reset_aligned_state()
        resize_skipped = False
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                time.sleep(0.15)

            wa = get_work_area(hwnd)
            wx, wy, wr, wb = wa
            wa_w = max(400, wr - wx)
            wa_h = max(400, wb - wy)

            if config.WINDOW_AUTO_RESIZE:
                # Expand SAVIHost up to work area so scrollbars clear and CheckMaxSize wraps plugin cleanly
                win32gui.SetWindowPos(
                    hwnd,
                    win32con.HWND_TOP,
                    wx,
                    wy,
                    wa_w,
                    wa_h,
                    win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
                )
                time.sleep(0.25)

                wl, wt, wr_cur, wb_cur = win32gui.GetWindowRect(hwnd)
                cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
                chrome_w = max(0, (wr_cur - wl) - (cr - cl))
                chrome_h = max(0, (wb_cur - wt) - (cb - ct))

                img = self._capture_client_image(hwnd)
                handle = find_resize_handle(img) if img is not None else None
                if handle is not None:
                    hx, hy, plug_w, plug_h = handle
                    target_w, target_h = compute_resize_target(
                        wa,
                        (chrome_w, chrome_h),
                        max_portrait=config.WINDOW_MAX_PORTRAIT,
                        target_client_size=config.WINDOW_TARGET_CLIENT_SIZE,
                        min_width_target=config.WINDOW_MIN_WIDTH_TARGET,
                    )

                    if abs(plug_w - target_w) > 16 or abs(plug_h - target_h) > 16:
                        if not self._activate_stadium():
                            resize_skipped = True
                            print("[Window] skipped resize drag because SAVIHost could not be brought to foreground")
                        else:
                            time.sleep(0.08)
                            c_sx, c_sy = win32gui.ClientToScreen(hwnd, (0, 0))
                            start_pt = (c_sx + hx, c_sy + hy)
                            offset_x = plug_w - hx
                            offset_y = plug_h - hy
                            end_pt = (c_sx + target_w - offset_x, c_sy + target_h - offset_y)
                            self._drag_screen_points(start_pt, end_pt)
                            time.sleep(0.25)

                            # Trim excess SAVIHost window margin if plugin stopped at its own min width
                            img_after = self._capture_client_image(hwnd)
                            if img_after is not None:
                                final_w, final_h = detect_plugin_bounds(img_after)
                                cl2, ct2, cr2, cb2 = win32gui.GetClientRect(hwnd)
                                cur_cw, cur_ch = cr2 - cl2, cb2 - ct2
                                if final_w >= 200 and final_h >= 200 and (
                                    cur_cw - final_w > 4 or cur_ch - final_h > 4
                                ):
                                    win32gui.SetWindowPos(
                                        hwnd,
                                        win32con.HWND_TOP,
                                        wx,
                                        wy,
                                        final_w + chrome_w,
                                        final_h + chrome_h,
                                        win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
                                    )
                                    time.sleep(0.15)

            wl, wt, wr_cur, wb_cur = win32gui.GetWindowRect(hwnd)
            cur_w = max(1, wr_cur - wl)
            cur_h = max(1, wb_cur - wt)
            rel_tx, rel_ty = config.WINDOW_TARGET_POS
            x, y = compute_positioned_rect((cur_w, cur_h), (wx + rel_tx, wy + rel_ty), wa)
            win32gui.SetWindowPos(
                hwnd,
                win32con.HWND_TOP,
                x,
                y,
                0,
                0,
                win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
            )
            cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
            client_size = (cr - cl, cb - ct)
            print(f"[Window] aligned SAVIHost at ({x}, {y}), client={client_size[0]}x{client_size[1]}")
            self.detect_and_cache_tuner_pos(hwnd)
            if not resize_skipped and client_size[0] > 0 and client_size[1] > 0:
                with self._state_lock:
                    self._is_aligned = True
                    self._aligned_hwnd = hwnd
                    self._aligned_client_size = client_size
            return True
        except Exception as exc:
            self._reset_aligned_state()
            print(f"[Window] align error: {exc}")
            return False

    def start_and_align_stadium(self, timeout: float = config.STADIUM_WAIT_TIMEOUT) -> bool:
        """Launch Helix Stadium Native if needed, wait for its window, and align it."""
        hwnd = self.find_stadium_hwnd()
        if not hwnd:
            if not launch_stadium_process():
                return False
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                hwnd = self.find_stadium_hwnd()
                if hwnd:
                    time.sleep(0.5)
                    break
                time.sleep(0.25)

        if not hwnd:
            print("[SAVIHost] window did not appear within timeout")
            return False
        return self.align_stadium_window(hwnd)

    def get_remote_target_kind(self) -> str:
        """Return simplified active target kind ('main', 'menu', 'dialog', 'aux', or '')."""
        with self._state_lock:
            label = self._last_target_label
        if not label:
            return ""
        return label.split(":", 1)[0]

    def get_target_rect(self) -> Optional[Tuple[int, int, int, int]]:
        """Return (left, top, width, height) of the active target (main, menu, dialog, or aux panel)."""
        info = self._find_target_info()
        if not info:
            return None
        label, _hwnd, rect = info
        self._log_target_change(label, rect)
        return rect

    def get_window_size(self) -> Optional[dict]:
        """Return current capture rect size for UI aspect ratio synchronization."""
        rect = self.get_target_rect()
        if not rect:
            return None
        return {"width": rect[2], "height": rect[3]}

    def refresh_tuner_state(self) -> bool:
        """Detect whether the tuner popover is currently open and cache its screen rect."""
        hwnd = self.find_stadium_hwnd()
        main_rect = self._get_main_target_rect(hwnd)
        if not hwnd or not main_rect:
            if self._clear_tuner_state():
                self._notify_tuner_state_change()
            return False

        img = self._capture_mss_pil(main_rect)
        if img is None:
            return self.is_tuner_open()

        with self._state_lock:
            rel_pos = self._tuner_rel_pos
        found = detect_tuner_popover(img, icon_rel_pos=rel_pos)
        now = time.monotonic()

        with self._state_lock:
            self._tuner_last_detect_at = now
            was_open = self._tuner_open
            if found is not None:
                fl, ft, fw, fh = found
                self._tuner_rect = (main_rect[0] + fl, main_rect[1] + ft, fw, fh)
                self._tuner_open = True
                self._tuner_miss_count = 0
            else:
                self._tuner_open = False
                self._tuner_rect = None
                self._tuner_miss_count = 0
            is_open = self._tuner_open

        if was_open != is_open:
            print(f"[Tuner] state changed: {was_open} -> {is_open}")
            self._notify_tuner_state_change()
        return is_open

    def capture_tuner_jpeg(self, quality: int = config.STREAM_JPEG_QUALITY) -> Optional[bytes]:
        """Capture only the cropped tuner popover region; auto-closes if popover disappears."""
        hwnd = self.find_stadium_hwnd()
        main_rect = self._get_main_target_rect(hwnd)
        if not hwnd or not main_rect:
            if self._clear_tuner_state():
                self._notify_tuner_state_change()
            return None

        now = time.monotonic()
        with self._state_lock:
            cached_rect = self._tuner_rect
            last_detect_at = self._tuner_last_detect_at
            rel_pos = self._tuner_rel_pos
        need_detect = cached_rect is None or (now - last_detect_at) >= 0.45

        if not need_detect and cached_rect is not None:
            return self._capturer.capture_mss(cached_rect, quality)

        img = self._capture_mss_pil(main_rect)
        if img is None:
            return None

        found = detect_tuner_popover(img, icon_rel_pos=rel_pos)
        closed_externally = False
        fallback_rect: Optional[Tuple[int, int, int, int]] = None

        with self._state_lock:
            self._tuner_last_detect_at = now
            if found is not None:
                fl, ft, fw, fh = found
                self._tuner_rect = (main_rect[0] + fl, main_rect[1] + ft, fw, fh)
                self._tuner_miss_count = 0
            else:
                if now >= self._tuner_grace_until:
                    self._tuner_miss_count += 1
                    if self._tuner_miss_count >= 3 and self._tuner_open:
                        self._tuner_open = False
                        self._tuner_rect = None
                        self._tuner_miss_count = 0
                        closed_externally = True
                fallback_rect = self._tuner_rect

        if found is not None:
            fl, ft, fw, fh = found
            return encode_jpeg(img.crop((fl, ft, fl + fw, ft + fh)), quality)

        if closed_externally:
            print("[Tuner] popover closed externally")
            self._notify_tuner_state_change()
            return None

        if fallback_rect is not None:
            return self._capturer.capture_mss(fallback_rect, quality)
        return None

    def capture_jpeg(self, quality: int = config.STREAM_JPEG_QUALITY) -> Optional[bytes]:
        """Capture the active target region (main window, popup menu, or aux dialog)."""
        info = self._find_target_info()
        if not info:
            return None
        label, hwnd, rect = info
        self._log_target_change(label, rect)

        if config.CAPTURE_USE_PRINT_WINDOW and label == "main" and hwnd:
            data = self._capturer.capture_print_window(hwnd, quality)
            if data is not None:
                return data

        return self._capturer.capture_mss(rect, quality)

    def stop_stadium(self, timeout: float = 5.0) -> bool:
        """Terminate running Helix Stadium Native (SAVIHost) processes."""
        stop_stadium_processes(timeout=timeout)
        was_open = self._clear_tuner_state(clear_rel_pos=True)
        self._reset_aligned_state()
        if was_open:
            self._notify_tuner_state_change()
        return True

    def restart_stadium(self, timeout: float = config.STADIUM_WAIT_TIMEOUT) -> bool:
        """Stop SAVIHost, ensure loopMIDI/audio device readiness, relaunch, and align."""
        print("[SAVIHost] restarting...")
        self.stop_stadium()
        self.start_loopmidi()
        deadline = time.monotonic() + min(5.0, config.DEVICE_WAIT_TIMEOUT)
        while time.monotonic() < deadline:
            if self.get_audio_status(force_refresh=True):
                break
            time.sleep(0.5)
        time.sleep(0.4)
        return self.start_and_align_stadium(timeout=timeout)

    def _activate_stadium(self, target_hwnd: Optional[int] = None) -> bool:
        hwnd = target_hwnd if target_hwnd is not None else self.find_stadium_hwnd()
        return activate_window(hwnd, respect_aux_focus=(target_hwnd is None))

    def activate_stadium(self) -> bool:
        """Public wrapper to bring SAVIHost forward when entering remote view."""
        return self._activate_stadium()

    def pointer_down(self, nx: float, ny: float, target: str = "remote") -> bool:
        """Move cursor to normalized position and press left mouse button."""
        with self._input_lock:
            if target == "tuner":
                focus_hwnd = self.find_stadium_hwnd()
                with self._state_lock:
                    rect = self._tuner_rect
                if rect is None and self.refresh_tuner_state():
                    with self._state_lock:
                        rect = self._tuner_rect
                if not focus_hwnd or not rect:
                    return False
                self._activate_stadium(target_hwnd=focus_hwnd)
            else:
                info = self._find_target_info()
                if not info:
                    return False
                label, focus_hwnd, rect = info
                self._log_target_change(label, rect)
                self._activate_stadium(target_hwnd=focus_hwnd)
            abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTDOWN)
            self._is_dragging = True
            self._drag_target_rect = rect
            self._last_abs_pos = (abs_x, abs_y)
            return True

    def pointer_move(self, nx: float, ny: float) -> bool:
        """Move cursor during an active drag."""
        with self._input_lock:
            rect = self._drag_target_rect or self.get_target_rect()
            if not rect:
                return False
            abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
            self._last_abs_pos = (abs_x, abs_y)
            return True

    def pointer_up(self, nx: float, ny: float) -> bool:
        """Move cursor to final normalized position and release left mouse button."""
        with self._input_lock:
            rect = self._drag_target_rect or self.get_target_rect()
            if rect:
                abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
                _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
            else:
                abs_x, abs_y = self._last_abs_pos
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTUP)
            self._is_dragging = False
            self._drag_target_rect = None
            self._last_abs_pos = (abs_x, abs_y)
            return True

    def release_if_pressed(self) -> None:
        """Safety release if a client disconnects mid-drag."""
        with self._input_lock:
            if self._is_dragging:
                abs_x, abs_y = self._last_abs_pos
                _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTUP)
                self._is_dragging = False
                self._drag_target_rect = None

    def send_text(self, text: str) -> int:
        """Send printable ASCII text to the currently focused PC input without stealing focus."""
        if not text:
            return 0
        with self._input_lock:
            return _send_unicode_text(text)

    def send_key(self, key: str) -> bool:
        """Send a supported named key (backspace/enter) to the currently focused PC window."""
        with self._input_lock:
            return _send_named_key(key)

    def detect_and_cache_tuner_pos(self, hwnd: Optional[int] = None) -> Optional[Tuple[float, float]]:
        """Capture client area after resize/align and cache normalized tuner button coordinates."""
        if hwnd is None:
            hwnd = self.find_stadium_hwnd()
        if not hwnd or win32gui.IsIconic(hwnd):
            return None

        img = self._capture_client_image(hwnd)
        if img is None:
            return None

        w, h = img.size
        if w <= 0 or h <= 0:
            return None

        found = find_tuner_button(img)
        if found is None:
            print("[Window] tuner button not matched; using fallback coordinates")
            return None

        cx, cy, score = found
        nx = max(0.0, min(1.0, cx / max(1, w - 1)))
        ny = max(0.0, min(1.0, cy / max(1, h - 1)))
        with self._state_lock:
            self._tuner_rel_pos = (nx, ny)
        print(f"[Window] tuner button detected at ({cx}, {cy}) -> norm=({nx:.4f}, {ny:.4f}) score={score:.3f}")
        return (nx, ny)

    def _perform_click(
        self,
        nx: float,
        ny: float,
        down_flag: int,
        up_flag: int,
        *,
        hold_sec: float,
        main_only: bool = False,
        use_shift: bool = False,
    ) -> bool:
        with self._input_lock:
            if main_only:
                focus_hwnd = self.find_stadium_hwnd()
                rect = self._get_main_target_rect(focus_hwnd)
            else:
                info = self._find_target_info()
                if not info:
                    return False
                label, focus_hwnd, rect = info
                self._log_target_change(label, rect)
            if not rect:
                return False
            self._activate_stadium(target_hwnd=focus_hwnd)
            time.sleep(0.05)
            abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
            if use_shift:
                _send_key_input(VK_SHIFT, key_up=False)
                try:
                    time.sleep(0.02)
                    _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
                    _send_mouse_input(abs_x, abs_y, down_flag)
                    time.sleep(hold_sec)
                    _send_mouse_input(abs_x, abs_y, up_flag)
                    time.sleep(0.02)
                finally:
                    _send_key_input(VK_SHIFT, key_up=True)
            else:
                _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
                _send_mouse_input(abs_x, abs_y, down_flag)
                time.sleep(hold_sec)
                _send_mouse_input(abs_x, abs_y, up_flag)
            self._is_dragging = False
            self._drag_target_rect = None
            self._last_abs_pos = (abs_x, abs_y)
            return True

    def click_normalized(self, nx: float, ny: float, hold_sec: float = 0.03, main_only: bool = False) -> bool:
        """Perform a left-click at normalized target coordinates."""
        return self._perform_click(
            nx,
            ny,
            MOUSEEVENTF_LEFTDOWN,
            MOUSEEVENTF_LEFTUP,
            hold_sec=hold_sec,
            main_only=main_only,
        )

    def right_click_normalized(self, nx: float, ny: float, hold_sec: float = 0.04) -> bool:
        """Perform a right-click at normalized target coordinates (opens SAVIHost popup menu)."""
        return self._perform_click(
            nx,
            ny,
            MOUSEEVENTF_RIGHTDOWN,
            MOUSEEVENTF_RIGHTUP,
            hold_sec=hold_sec,
        )

    def shift_click_normalized(self, nx: float, ny: float, hold_sec: float = 0.04) -> bool:
        """Perform a Shift+left-click at normalized target coordinates (e.g., snapshot assignment)."""
        return self._perform_click(
            nx,
            ny,
            MOUSEEVENTF_LEFTDOWN,
            MOUSEEVENTF_LEFTUP,
            hold_sec=hold_sec,
            use_shift=True,
        )

    def click_tuner(self) -> bool:
        """Click the tuner button using the detected position (or fallback to config)."""
        with self._state_lock:
            pos = self._tuner_rel_pos
        if pos is None:
            pos = self.detect_and_cache_tuner_pos()
        nx, ny = pos if pos is not None else config.TUNER_ICON_REL_POS
        return self.click_normalized(nx, ny, main_only=True)

    def toggle_tuner(self) -> bool:
        """Ensure SAVIHost is aligned, toggle the PC tuner popover, and detect its open/closed state."""
        hwnd = self.find_stadium_hwnd()
        if not hwnd:
            self._reset_aligned_state()
            if self._clear_tuner_state():
                self._notify_tuner_state_change()
            return False

        if not self.is_aligned(hwnd):
            print("[Tuner] window not aligned; aligning before tuner toggle")
            self.align_stadium_window(hwnd)
            hwnd = self.find_stadium_hwnd()

        main_rect = self._get_main_target_rect(hwnd)
        if not hwnd or not main_rect:
            if self._clear_tuner_state():
                self._notify_tuner_state_change()
            return False

        with self._state_lock:
            was_open = self._tuner_open
            rel_pos = self._tuner_rel_pos
        before_img = self._capture_mss_pil(main_rect)
        if before_img is not None:
            was_open = detect_tuner_popover(before_img, icon_rel_pos=rel_pos) is not None

        if not self.click_tuner():
            return self.is_tuner_open()

        # Poll briefly until UI reflects the toggled popover state
        desired_open = not was_open
        detected: Optional[Tuple[int, int, int, int]] = None
        for _ in range(4):
            time.sleep(0.14)
            img = self._capture_mss_pil(main_rect)
            if img is None:
                continue
            detected = detect_tuner_popover(img, icon_rel_pos=rel_pos)
            if (detected is not None) == desired_open:
                break

        now = time.monotonic()
        with self._state_lock:
            self._tuner_last_detect_at = now
            self._tuner_miss_count = 0
            if detected is not None:
                fl, ft, fw, fh = detected
                self._tuner_rect = (main_rect[0] + fl, main_rect[1] + ft, fw, fh)
                self._tuner_open = True
                self._tuner_grace_until = now + 0.5
                is_open = True
                size_info = f" ({fw}x{fh})"
            else:
                self._tuner_rect = None
                self._tuner_open = False
                self._tuner_grace_until = 0.0
                is_open = False
                size_info = ""

        print(f"[Tuner] toggled: {was_open} -> {is_open}{size_info}")
        self._notify_tuner_state_change()
        return is_open

    def open_effect_browser(self, hover_offsets: Tuple[int, ...] = (2, 5, 8, 12)) -> bool:
        """Hover SAVIHost's lower-left edge to reveal the white handle bar, then click it."""
        with self._input_lock:
            info = self._find_target_info()
            if not info:
                return False
            label, focus_hwnd, _rect = info
            if label != "main" or not focus_hwnd:
                print(f"[Window] skipped open_effect_browser while target={label}")
                return False

            main_rect = self._get_main_target_rect(focus_hwnd)
            if not main_rect:
                return False

            self._activate_stadium(target_hwnd=focus_hwnd)
            time.sleep(0.06)

            ml, mt, mw, mh = main_rect
            strip_w = min(28, max(8, mw))
            strip_rect = (ml, mt, strip_w, mh)
            hover_y = mt + int(mh * 0.70)
            vs = get_virtual_screen()

            def _click_bar(bar_xy: Tuple[int, int]) -> bool:
                bx = ml + bar_xy[0]
                by = mt + bar_xy[1]
                nx = (bx - ml) / max(1, mw - 1)
                ny = (by - mt) / max(1, mh - 1)
                ax, ay = normalized_to_virtual_desktop(nx, ny, main_rect, vs)
                _send_mouse_input(ax, ay, MOUSEEVENTF_MOVE)
                time.sleep(0.02)
                _send_mouse_input(ax, ay, MOUSEEVENTF_LEFTDOWN)
                time.sleep(0.04)
                _send_mouse_input(ax, ay, MOUSEEVENTF_LEFTUP)
                self._is_dragging = False
                self._drag_target_rect = None
                self._last_abs_pos = (ax, ay)
                print(f"[Window] effect browser opened via reveal bar at ({bar_xy[0]}, {bar_xy[1]})")
                return True

            # Check if reveal bar is already visible before moving cursor
            initial_strip = self._capture_mss_pil(strip_rect)
            if initial_strip is not None:
                bar = find_left_edge_reveal_bar(initial_strip)
                if bar is not None:
                    return _click_bar(bar)

            for dx in hover_offsets:
                hx = ml + min(mw - 1, max(0, dx))
                nx = (hx - ml) / max(1, mw - 1)
                ny = (hover_y - mt) / max(1, mh - 1)
                ax, ay = normalized_to_virtual_desktop(nx, ny, main_rect, vs)
                _send_mouse_input(ax, ay, MOUSEEVENTF_MOVE)
                time.sleep(0.14)
                strip_img = self._capture_mss_pil(strip_rect)
                if strip_img is None:
                    continue
                bar = find_left_edge_reveal_bar(strip_img)
                if bar is not None:
                    return _click_bar(bar)

            print("[Window] effect browser reveal bar not detected")
            return False


__all__ = [
    "HARDWAREINPUT",
    "INPUT",
    "INPUT_KEYBOARD",
    "INPUT_MOUSE",
    "KEYBDINPUT",
    "KEYEVENTF_KEYUP",
    "KEYEVENTF_UNICODE",
    "MONITORINFO",
    "MOUSEEVENTF_ABSOLUTE",
    "MOUSEEVENTF_LEFTDOWN",
    "MOUSEEVENTF_LEFTUP",
    "MOUSEEVENTF_MOVE",
    "MOUSEEVENTF_RIGHTDOWN",
    "MOUSEEVENTF_RIGHTUP",
    "MOUSEEVENTF_VIRTUALDESK",
    "MOUSEINPUT",
    "NAMED_VIRTUAL_KEYS",
    "POINT",
    "PW_CLIENTONLY",
    "PW_RENDERFULLCONTENT",
    "RECT",
    "SM_CXVIRTUALSCREEN",
    "SM_CYVIRTUALSCREEN",
    "SM_XVIRTUALSCREEN",
    "SM_YVIRTUALSCREEN",
    "SPI_GETWORKAREA",
    "VK_BACK",
    "VK_RETURN",
    "VK_SHIFT",
    "WindowManager",
    "_INPUT_UNION",
    "_send_key_input",
    "_send_mouse_input",
    "_send_named_key",
    "_send_unicode_text",
    "compute_positioned_rect",
    "compute_resize_target",
    "detect_plugin_bounds",
    "detect_tuner_popover",
    "enable_dpi_awareness",
    "find_left_edge_reveal_bar",
    "find_resize_handle",
    "find_tuner_button",
    "get_virtual_screen",
    "get_work_area",
    "is_audio_device_present",
    "is_process_running",
    "normalized_to_virtual_desktop",
    "win32gui",
    "win32process",
]
