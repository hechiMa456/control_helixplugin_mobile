"""Facade coordinating SAVIHost launch/alignment, capture, tuner/browser control, and Win32 input."""

from __future__ import annotations

import ctypes
import os
import threading
import time
import winreg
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
    find_tap_tempo_button,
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
    get_plugin_child_size,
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
        self._align_lock = threading.Lock()
        self._align_gen = 0
        self._shutdown_event = threading.Event()
        self._capturer = ScreenCapturer()

        self._is_dragging = False
        self._last_abs_pos: Tuple[int, int] = (0, 0)
        self._drag_target_rect: Optional[Tuple[int, int, int, int]] = None
        self._last_target_label: str = ""
        self._last_target_rect: Optional[Tuple[int, int, int, int]] = None
        self._remote_mode: str = "app"  # "app" | "desktop"

        self._tuner_rel_pos: Optional[Tuple[float, float]] = None
        self._tap_tempo_rel_pos: Optional[Tuple[float, float]] = None
        self._is_aligned: bool = False
        self._aligned_hwnd: Optional[int] = None
        self._aligned_client_size: Optional[Tuple[int, int]] = None

        self._tuner_open: bool = False
        self._tuner_rect: Optional[Tuple[int, int, int, int]] = None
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
            self._last_target_rect = rect
            prev = self._last_target_label
            if label == prev:
                return
            self._last_target_label = label
        if prev:
            print(f"[Window] target switched: {prev} -> {label} ({rect[2]}x{rect[3]})")
        else:
            print(f"[Window] target active: {label} ({rect[2]}x{rect[3]})")

    def get_cached_target_size(self) -> Optional[dict]:
        """Return last resolved target capture rect size without triggering EnumWindows/psutil."""
        with self._state_lock:
            rect = self._last_target_rect
        if not rect:
            return None
        return {"width": rect[2], "height": rect[3]}

    def start_loopmidi(self) -> bool:
        return start_loopmidi()

    def find_stadium_hwnd(self) -> Optional[int]:
        return find_stadium_hwnd()

    def cancel_pending_align(self) -> None:
        """Cancel any in-flight startup window wait or alignment retry loop."""
        self._shutdown_event.set()
        with self._state_lock:
            self._align_gen += 1

    def _is_align_cancelled(self, gen: Optional[int]) -> bool:
        if self._shutdown_event.is_set():
            return True
        if gen is not None:
            with self._state_lock:
                return self._align_gen != gen
        return False

    def _sleep_interruptible(self, seconds: float, gen: Optional[int] = None) -> bool:
        """Sleep up to seconds while reacting promptly to alignment cancellation."""
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            if self._is_align_cancelled(gen):
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(0.1, remaining))

    def _capture_client_image(self, hwnd: int) -> Optional[Image.Image]:
        return self._capturer.capture_client_image(hwnd)

    def _capture_client_image_with_fallback(
        self,
        hwnd: int,
        *,
        activate_for_mss: bool = False,
        prefer_mss: bool = False,
    ) -> Optional[Image.Image]:
        """Capture SAVIHost client area via PrintWindow, falling back to mss if unavailable."""
        if not prefer_mss:
            img = self._capture_client_image(hwnd)
            if img is not None:
                return img
        rect = get_main_target_rect(hwnd)
        if not rect:
            return None
        if activate_for_mss:
            self._activate_stadium(target_hwnd=hwnd)
            time.sleep(0.05)
        return self._capture_mss_pil(rect)

    def _capture_mss_pil(self, rect: Tuple[int, int, int, int]) -> Optional[Image.Image]:
        return self._capturer.capture_mss_pil(rect)

    @staticmethod
    def _set_window_bounds(hwnd: int, x: int, y: int, width: int, height: int) -> None:
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOP,
            x,
            y,
            width,
            height,
            win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
        )

    @staticmethod
    def _restore_if_needed(hwnd: int) -> None:
        is_zoomed = False
        try:
            is_zoomed = bool(ctypes.windll.user32.IsZoomed(int(hwnd)))
        except Exception:
            pass
        if win32gui.IsIconic(hwnd) or is_zoomed:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            time.sleep(0.15)

    def _wait_for_resize_handle(
        self,
        hwnd: int,
        timeout: float,
        *,
        expand_rect: Optional[Tuple[int, int, int, int]] = None,
        gen: Optional[int] = None,
    ) -> Tuple[Optional[Image.Image], Optional[Tuple[int, int, int, int]]]:
        """Poll until SAVIHost unclips the plugin and Helix Stadium Native renders its ':::' resize handle."""
        if not self._sleep_interruptible(0.25, gen=gen):
            return (None, None)
        deadline = time.monotonic() + max(0.0, timeout)
        last_img: Optional[Image.Image] = None
        miss_count = 0
        while True:
            if self._is_align_cancelled(gen):
                return (last_img, None)
            use_mss_probe = miss_count >= 2 and miss_count % 4 == 2
            img = self._capture_client_image_with_fallback(
                hwnd,
                activate_for_mss=True,
                prefer_mss=use_mss_probe,
            )
            if img is not None:
                last_img = img
                child_bounds = get_plugin_child_size(hwnd)
                # Only re-expand when the client area is genuinely clipping the embedded plugin
                # (SAVIHost's CheckMaxSize may cap its own client size to the current plugin size).
                is_clipped = child_bounds is not None and (
                    img.size[0] < child_bounds[0] - 4 or img.size[1] < child_bounds[1] - 4
                )
                if is_clipped:
                    if expand_rect is not None:
                        self._set_window_bounds(hwnd, *expand_rect)
                else:
                    handle = find_resize_handle(img, plugin_bounds=child_bounds)
                    if handle is None and child_bounds is not None:
                        handle = find_resize_handle(img)
                    if handle is not None:
                        return (img, handle)
            miss_count += 1
            if time.monotonic() >= deadline:
                return (last_img, None)
            if not self._sleep_interruptible(0.25, gen=gen):
                return (last_img, None)

    def _wait_for_settled_bounds(
        self,
        hwnd: int,
        *,
        max_wait: float = 0.85,
        gen: Optional[int] = None,
    ) -> Tuple[Optional[Image.Image], Tuple[int, int]]:
        """Wait briefly after a resize drag for plugin bounds to finish redrawing and stabilize."""
        if not self._sleep_interruptible(0.25, gen=gen):
            return (None, (0, 0))
        deadline = time.monotonic() + max(0.0, max_wait)
        prev_bounds: Optional[Tuple[int, int]] = None
        last_img: Optional[Image.Image] = None
        while True:
            if self._is_align_cancelled(gen):
                return (last_img, prev_bounds or (0, 0))
            img = self._capture_client_image_with_fallback(hwnd, activate_for_mss=False)
            if img is not None:
                last_img = img
                child_bounds = get_plugin_child_size(hwnd)
                bounds = child_bounds if child_bounds is not None else detect_plugin_bounds(img)
                if prev_bounds is not None and abs(bounds[0] - prev_bounds[0]) <= 4 and abs(bounds[1] - prev_bounds[1]) <= 4:
                    return (img, bounds)
                prev_bounds = bounds
            if time.monotonic() >= deadline:
                return (last_img, prev_bounds or (0, 0))
            if not self._sleep_interruptible(0.15, gen=gen):
                return (last_img, prev_bounds or (0, 0))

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
            time.sleep(0.04)
            for i in range(1, steps + 1):
                t = i / steps
                ix = sx + (ex - sx) * t
                iy = sy + (ey - sy) * t
                ax, ay = _to_abs(ix, iy)
                _send_mouse_input(ax, ay, MOUSEEVENTF_MOVE)
                time.sleep(0.015)
            time.sleep(0.03)
            a_ex, a_ey = _to_abs(ex, ey)
            _send_mouse_input(a_ex, a_ey, MOUSEEVENTF_LEFTUP)

    def _activate_for_resize(self, hwnd: int, attempts: int = 2, gen: Optional[int] = None) -> bool:
        for idx in range(max(1, attempts)):
            if self._is_align_cancelled(gen):
                return False
            if self._activate_stadium(target_hwnd=hwnd):
                return True
            if idx + 1 < attempts and not self._sleep_interruptible(0.15, gen=gen):
                return False
        return False

    def _resolve_missing_handle_size(
        self,
        hwnd: int,
        img: Optional[Image.Image],
        orig_size: Tuple[int, int],
        cur_client: Tuple[int, int],
        chrome_size: Tuple[int, int],
    ) -> Tuple[int, int]:
        cap_state = "ok" if img is not None else "none"
        child_bounds = get_plugin_child_size(hwnd)
        det_bounds = detect_plugin_bounds(img) if img is not None else None
        print(
            f"[Window] resize handle not found (capture={cap_state}, client={cur_client[0]}x{cur_client[1]}, "
            f"child={child_bounds}, detected={det_bounds})"
        )
        chrome_w, chrome_h = chrome_size
        if child_bounds is not None:
            return (child_bounds[0] + chrome_w, child_bounds[1] + chrome_h)
        if det_bounds is not None:
            bw, bh = det_bounds
            if bw >= 200 and bh >= 200 and (bw < cur_client[0] - 16 or bh < cur_client[1] - 16):
                return (bw + chrome_w, bh + chrome_h)
        return orig_size

    def _perform_resize_drag(
        self,
        hwnd: int,
        handle: Tuple[int, int, int, int],
        target_size: Tuple[int, int],
        wa: Tuple[int, int, int, int],
        orig_size: Tuple[int, int],
        gen: Optional[int],
    ) -> Tuple[str, bool, Tuple[int, int]]:
        """Drag plugin resize handle toward target_size with retry and post-drag verification."""
        hx, hy, plug_w, plug_h = handle
        target_w, target_h = target_size
        wx, wy, wr, _wb = wa
        wa_w = max(400, wr - wx)

        if abs(plug_w - target_w) <= 16 and abs(plug_h - target_h) <= 16:
            return ("ok", True, (plug_w, plug_h))

        cur_hx, cur_hy, cur_pw, cur_ph = hx, hy, plug_w, plug_h
        final_w, final_h = plug_w, plug_h
        has_img_after = False
        max_drag_attempts = 2

        for attempt in range(1, max_drag_attempts + 1):
            if not self._activate_for_resize(hwnd, attempts=2, gen=gen):
                print("[Window] skipped resize drag because SAVIHost could not be brought to foreground")
                self._set_window_bounds(hwnd, wx, wy, orig_size[0], orig_size[1])
                return ("skipped", False, (final_w, final_h))

            time.sleep(0.08)
            if attempt > 1:
                retry_img, retry_handle = self._wait_for_resize_handle(hwnd, 2.0, gen=gen)
                if retry_handle is not None:
                    cur_hx, cur_hy, cur_pw, cur_ph = retry_handle
                    has_img_after = retry_img is not None
                elif self._is_align_cancelled(gen):
                    return ("cancelled", False, (final_w, final_h))

            c_sx, c_sy = win32gui.ClientToScreen(hwnd, (0, 0))
            start_pt = (c_sx + cur_hx, c_sy + cur_hy)
            end_pt = (c_sx + target_w - (cur_pw - cur_hx), c_sy + target_h - (cur_ph - cur_hy))
            self._drag_screen_points(start_pt, end_pt, steps=12 if attempt == 1 else 16)

            img_after, (final_w, final_h) = self._wait_for_settled_bounds(hwnd, gen=gen)
            if self._is_align_cancelled(gen):
                return ("cancelled", False, (final_w, final_h))
            has_img_after = img_after is not None
            if not has_img_after:
                final_w, final_h = cur_pw, cur_ph
            print(
                f"[Window] resize drag #{attempt}: wa={wa} before={cur_pw}x{cur_ph} "
                f"target={target_w}x{target_h} drag={start_pt}->{end_pt} after={final_w}x{final_h}"
            )

            changed = has_img_after and (abs(final_w - cur_pw) > 8 or abs(final_h - cur_ph) > 8)
            height_ok = has_img_after and abs(final_h - target_h) <= 8
            wide_suspect = config.WINDOW_MAX_PORTRAIT and final_w >= max(int(wa_w * 0.55), target_w + 32)
            if changed or (height_ok and not wide_suspect):
                return ("ok", has_img_after, (final_w, final_h))

            if attempt < max_drag_attempts:
                print(f"[Window] resize drag did not change plugin size ({cur_pw}x{cur_ph}); retrying drag...")
            else:
                print(
                    f"[Window] warning: resize drag did not reach target "
                    f"(before={plug_w}x{plug_h}, after={final_w}x{final_h}, target={target_w}x{target_h})"
                )

        return ("failed", has_img_after, (final_w, final_h))

    def _trim_window_margin(
        self,
        hwnd: int,
        final_size: Tuple[int, int],
        chrome_size: Tuple[int, int],
        origin: Tuple[int, int],
    ) -> None:
        final_w, final_h = final_size
        if final_w < 200 or final_h < 200:
            return
        cl2, ct2, cr2, cb2 = win32gui.GetClientRect(hwnd)
        cur_cw2, cur_ch2 = cr2 - cl2, cb2 - ct2
        if cur_cw2 - final_w > 4 or cur_ch2 - final_h > 4:
            self._set_window_bounds(hwnd, origin[0], origin[1], final_w + chrome_size[0], final_h + chrome_size[1])
            time.sleep(0.15)

    def _wait_for_stadium_window(self, timeout: float, gen: Optional[int]) -> Optional[int]:
        wait_start = time.monotonic()
        deadline = wait_start + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            if self._is_align_cancelled(gen):
                return None
            candidate = self.find_stadium_hwnd()
            if candidate:
                try:
                    l, t, r, b = win32gui.GetWindowRect(candidate)
                    if (r - l) >= 100 and (b - t) >= 100:
                        print(f"[SAVIHost] window detected after {time.monotonic() - wait_start:.1f}s")
                        return candidate
                except Exception:
                    pass
            if not self._sleep_interruptible(0.25, gen=gen):
                return None
        return None

    def align_stadium_window(
        self,
        hwnd: Optional[int] = None,
        *,
        wait_for_handle: Optional[float] = None,
        _gen: Optional[int] = None,
    ) -> bool:
        """Restore, auto-resize via plugin bottom-right handle (if enabled), and align SAVIHost tightly."""
        if self._is_align_cancelled(_gen):
            return False

        with self._align_lock:
            if self._is_align_cancelled(_gen):
                return False
            if hwnd is None:
                hwnd = self.find_stadium_hwnd()
            if not hwnd:
                self._reset_aligned_state()
                return False

            self._reset_aligned_state()
            resize_skipped = False
            resize_failed = False
            handle_timeout = (
                config.RESIZE_HANDLE_WAIT_TIMEOUT if wait_for_handle is None else max(0.0, float(wait_for_handle))
            )
            try:
                self._restore_if_needed(hwnd)

                wl0, wt0, wr0, wb0 = win32gui.GetWindowRect(hwnd)
                orig_size = (max(1, wr0 - wl0), max(1, wb0 - wt0))

                wa = get_work_area(hwnd)
                wx, wy, wr, wb = wa
                wa_w = max(400, wr - wx)
                wa_h = max(400, wb - wy)

                if config.WINDOW_AUTO_RESIZE:
                    # Expand SAVIHost up to work area so scrollbars clear and CheckMaxSize wraps plugin cleanly
                    self._set_window_bounds(hwnd, wx, wy, wa_w, wa_h)

                    wl, wt, wr_cur, wb_cur = win32gui.GetWindowRect(hwnd)
                    cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
                    cur_client = (cr - cl, cb - ct)
                    chrome_size = (max(0, (wr_cur - wl) - cur_client[0]), max(0, (wb_cur - wt) - cur_client[1]))

                    img, handle = self._wait_for_resize_handle(
                        hwnd,
                        handle_timeout,
                        expand_rect=(wx, wy, wa_w, wa_h),
                        gen=_gen,
                    )
                    if self._is_align_cancelled(_gen):
                        return False

                    if handle is None:
                        resize_failed = True
                        restore_w, restore_h = self._resolve_missing_handle_size(
                            hwnd, img, orig_size, cur_client, chrome_size
                        )
                        self._set_window_bounds(hwnd, wx, wy, restore_w, restore_h)
                    else:
                        target_size = compute_resize_target(
                            wa,
                            chrome_size,
                            max_portrait=config.WINDOW_MAX_PORTRAIT,
                            target_client_size=config.WINDOW_TARGET_CLIENT_SIZE,
                            min_width_target=config.WINDOW_MIN_WIDTH_TARGET,
                        )
                        status, has_img_after, final_size = self._perform_resize_drag(
                            hwnd, handle, target_size, wa, orig_size, _gen
                        )
                        if status == "cancelled":
                            return False
                        resize_skipped = status == "skipped"
                        resize_failed = status == "failed"

                        if status == "ok" and has_img_after:
                            self._trim_window_margin(hwnd, final_size, chrome_size, (wx, wy))
                        elif resize_failed:
                            self._set_window_bounds(hwnd, wx, wy, orig_size[0], orig_size[1])

                wl, wt, wr_cur, wb_cur = win32gui.GetWindowRect(hwnd)
                rel_tx, rel_ty = config.WINDOW_TARGET_POS
                x, y = compute_positioned_rect((max(1, wr_cur - wl), max(1, wb_cur - wt)), (wx + rel_tx, wy + rel_ty), wa)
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
                if resize_skipped or resize_failed:
                    print(
                        f"[Window] align incomplete at ({x}, {y}), client={client_size[0]}x{client_size[1]} "
                        f"(skipped={resize_skipped}, failed={resize_failed})"
                    )
                    return False

                print(f"[Window] aligned SAVIHost at ({x}, {y}), client={client_size[0]}x{client_size[1]}")
                self.detect_and_cache_tuner_pos(hwnd)
                self.detect_and_cache_tap_tempo_pos(hwnd)
                if client_size[0] > 0 and client_size[1] > 0:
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
        """Launch Helix Stadium Native if needed, wait for its window, and align it with retries."""
        with self._state_lock:
            my_gen = self._align_gen
        if self._is_align_cancelled(my_gen):
            return False

        hwnd = self.find_stadium_hwnd()
        if not hwnd:
            if not self.is_stadium_running():
                if not launch_stadium_process():
                    return False
            else:
                print("[SAVIHost] process already running; waiting for window...")
            hwnd = self._wait_for_stadium_window(timeout, gen=my_gen)
            if self._is_align_cancelled(my_gen):
                return False

        if not hwnd:
            print(f"[SAVIHost] window did not appear within {timeout:.0f}s timeout")
            return False

        max_attempts = max(1, int(config.ALIGN_MAX_ATTEMPTS))
        for attempt in range(1, max_attempts + 1):
            if self._is_align_cancelled(my_gen):
                return False
            hwnd = self.find_stadium_hwnd()
            if not hwnd:
                print("[SAVIHost] window disappeared before alignment completed")
                self._notify_tuner_state_change()
                return False
            if self.align_stadium_window(hwnd, wait_for_handle=config.RESIZE_HANDLE_WAIT_TIMEOUT, _gen=my_gen):
                if attempt > 1:
                    print(f"[Window] alignment succeeded on attempt {attempt}/{max_attempts}")
                self._notify_tuner_state_change()
                return True
            if attempt < max_attempts:
                print(
                    f"[Window] alignment attempt {attempt}/{max_attempts} failed; "
                    f"retrying in {config.ALIGN_RETRY_INTERVAL:.1f}s..."
                )
                if not self._sleep_interruptible(config.ALIGN_RETRY_INTERVAL, gen=my_gen):
                    return False

        self._notify_tuner_state_change()
        return False

    def get_remote_mode(self) -> str:
        with self._state_lock:
            return self._remote_mode

    def set_remote_mode(self, mode: str) -> str:
        normalized = "desktop" if str(mode).lower() == "desktop" else "app"
        with self._state_lock:
            changed = normalized != self._remote_mode
            self._remote_mode = normalized
        if changed:
            self.release_if_pressed()
            print(f"[Window] remote mode switched -> {normalized}")
        return normalized

    def get_remote_target_kind(self) -> str:
        """Return simplified active target kind ('desktop', 'main', 'menu', 'dialog', 'aux', or '')."""
        with self._state_lock:
            if self._remote_mode == "desktop":
                return "desktop"
            label = self._last_target_label
        if not label:
            return ""
        return label.split(":", 1)[0]

    def get_target_rect(self) -> Optional[Tuple[int, int, int, int]]:
        """Return (left, top, width, height) of the active target (desktop, main, menu, dialog, or aux panel)."""
        if self.get_remote_mode() == "desktop":
            rect = get_virtual_screen()
            self._log_target_change("desktop", rect)
            return rect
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

        with self._state_lock:
            was_open = self._tuner_open
            if found is not None:
                fl, ft, fw, fh = found
                self._tuner_rect = (main_rect[0] + fl, main_rect[1] + ft, fw, fh)
                self._tuner_open = True
            else:
                self._tuner_open = False
                self._tuner_rect = None
            is_open = self._tuner_open

        if was_open != is_open:
            print(f"[Tuner] state changed: {was_open} -> {is_open}")
            self._notify_tuner_state_change()
        return is_open

    def capture_tuner_jpeg(self, quality: int = config.STREAM_JPEG_QUALITY) -> Optional[bytes]:
        """Capture the locked tuner popover region without periodic re-detection."""
        with self._state_lock:
            is_open = self._tuner_open
            cached_rect = self._tuner_rect
        if not is_open or cached_rect is None:
            return None
        return self._capturer.capture_mss(cached_rect, quality)

    def capture_jpeg(self, quality: int = config.STREAM_JPEG_QUALITY) -> Optional[bytes]:
        """Capture the active target region (full desktop, main window, popup menu, or aux dialog)."""
        if self.get_remote_mode() == "desktop":
            rect = get_virtual_screen()
            self._log_target_change("desktop", rect)
            return self._capturer.capture_mss(rect, quality, draw_cursor=True)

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
        with self._state_lock:
            self._align_gen += 1
        stop_stadium_processes(timeout=timeout)
        was_open = self._clear_tuner_state(clear_rel_pos=True)
        with self._state_lock:
            self._tap_tempo_rel_pos = None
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

    def get_fx_bank_path(self) -> Optional[str]:
        """Read SAVIHost's active FX_Bank (.vstpreset) path from HKCU registry."""
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, config.SAVIHOST_LOAD_REG_PATH) as key:
                value, _ = winreg.QueryValueEx(key, "FX_Bank")
                if isinstance(value, str) and value.strip():
                    return os.path.abspath(value.strip())
        except OSError:
            pass
        return None

    def save_bank(self, timeout: float = config.SAVE_BANK_TIMEOUT_SEC) -> dict:
        """Invoke SAVIHost PlugIn -> Save Bank via WM_COMMAND and verify FX_Bank mtime update."""
        hwnd = self.find_stadium_hwnd()
        if not hwnd:
            return {"ok": False, "path": None, "error": "Helix Stadium Native が起動していません"}
        bank_path = self.get_fx_bank_path()
        if not bank_path:
            return {"ok": False, "path": None, "error": "SAVIHost の FX_Bank パスを取得できませんでした"}

        before_sig: Optional[Tuple[int, int]] = None
        if os.path.isfile(bank_path):
            try:
                st = os.stat(bank_path)
                before_sig = (st.st_mtime_ns, st.st_size)
            except OSError:
                before_sig = None

        try:
            win32gui.PostMessage(hwnd, win32con.WM_COMMAND, int(config.SAVIHOST_CMD_SAVE_BANK), 0)
        except Exception as exc:
            return {"ok": False, "path": bank_path, "error": f"Save Bank コマンドの送信に失敗しました: {exc}"}

        deadline = time.perf_counter() + max(0.2, float(timeout))
        while time.perf_counter() < deadline:
            if os.path.isfile(bank_path):
                try:
                    st = os.stat(bank_path)
                    after_sig = (st.st_mtime_ns, st.st_size)
                    if before_sig is None or after_sig != before_sig:
                        print(f"[Preset] Save Bank succeeded: {bank_path} ({st.st_size}B)")
                        return {"ok": True, "path": bank_path, "size": st.st_size, "method": "wm_command"}
                except OSError:
                    pass
            time.sleep(0.05)

        return {
            "ok": False,
            "path": bank_path,
            "error": "Save Bank の完了を確認できませんでした（ファイル更新なし）",
        }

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
                if self.get_remote_mode() == "desktop":
                    rect = get_virtual_screen()
                    self._log_target_change("desktop", rect)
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

    def detect_and_cache_tuner_pos(
        self,
        hwnd: Optional[int] = None,
        *,
        img: Optional[Image.Image] = None,
    ) -> Optional[Tuple[float, float]]:
        """Capture client area after resize/align and cache normalized tuner button coordinates."""
        if img is None:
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

    def detect_and_cache_tap_tempo_pos(
        self,
        hwnd: Optional[int] = None,
        *,
        img: Optional[Image.Image] = None,
    ) -> Optional[Tuple[float, float]]:
        """Capture client area after resize/align and cache normalized TAP tempo button coordinates."""
        if hwnd is None:
            hwnd = self.find_stadium_hwnd()
        if img is None:
            if not hwnd or win32gui.IsIconic(hwnd):
                return None
            img = self._capture_client_image(hwnd)
        if img is None:
            return None

        found = find_tap_tempo_button(img)
        if found is None and hwnd and not win32gui.IsIconic(hwnd):
            # Retry once briefly in case the first frame caught a TAP LED flash
            time.sleep(0.12)
            retry_img = self._capture_client_image(hwnd)
            if retry_img is not None:
                img = retry_img
                found = find_tap_tempo_button(img)

        if found is None:
            print("[Window] tap tempo button not matched; using fallback coordinates")
            return None

        w, h = img.size
        if w <= 0 or h <= 0:
            return None

        cx, cy, score = found
        nx = max(0.0, min(1.0, cx / max(1, w - 1)))
        ny = max(0.0, min(1.0, cy / max(1, h - 1)))
        with self._state_lock:
            self._tap_tempo_rel_pos = (nx, ny)
        print(f"[Window] tap tempo button detected at ({cx}, {cy}) -> norm=({nx:.4f}, {ny:.4f}) score={score:.3f}")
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
                if self.get_remote_mode() == "desktop":
                    focus_hwnd = None
                    rect = get_virtual_screen()
                    self._log_target_change("desktop", rect)
                else:
                    info = self._find_target_info()
                    if not info:
                        return False
                    label, focus_hwnd, rect = info
                    self._log_target_change(label, rect)
            if not rect:
                return False
            if focus_hwnd is not None:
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

    def double_click_normalized(
        self,
        nx: float,
        ny: float,
        hold_sec: float = 0.025,
        gap_sec: float = 0.045,
    ) -> bool:
        """Perform a crisp double left-click at normalized target coordinates."""
        with self._input_lock:
            if self.get_remote_mode() == "desktop":
                focus_hwnd = None
                rect = get_virtual_screen()
                self._log_target_change("desktop", rect)
            else:
                info = self._find_target_info()
                if not info:
                    return False
                label, focus_hwnd, rect = info
                self._log_target_change(label, rect)
            if not rect:
                return False
            if focus_hwnd is not None:
                self._activate_stadium(target_hwnd=focus_hwnd)
                time.sleep(0.05)
            abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
            for idx in range(2):
                _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTDOWN)
                time.sleep(hold_sec)
                _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTUP)
                if idx == 0:
                    time.sleep(gap_sec)
            self._is_dragging = False
            self._drag_target_rect = None
            self._last_abs_pos = (abs_x, abs_y)
            return True

    def click_tuner(self) -> bool:
        """Click the tuner button using the detected position (or fallback to config)."""
        with self._state_lock:
            pos = self._tuner_rel_pos
        if pos is None:
            pos = self.detect_and_cache_tuner_pos()
        nx, ny = pos if pos is not None else config.TUNER_ICON_REL_POS
        return self.click_normalized(nx, ny, main_only=True)

    @staticmethod
    def _is_stadium_foreground(hwnd: int) -> bool:
        """Return True if hwnd (or one of its child windows) is currently the foreground window."""
        try:
            fg = win32gui.GetForegroundWindow()
            if not fg:
                return False
            if fg == hwnd:
                return True
            root = win32gui.GetAncestor(fg, win32con.GA_ROOT)
            return root == hwnd
        except Exception:
            return False

    def click_tap_tempo(self, hold_sec: float = 0.015) -> bool:
        """Click the TAP tempo button with low latency and safety guards against unintended clicks."""
        if self.get_remote_mode() == "desktop":
            return False
        if self.is_tuner_open():
            return False

        with self._input_lock:
            if self._is_dragging:
                return False

            info = self._find_target_info()
            if not info:
                return False
            label, focus_hwnd, rect = info
            if label != "main" or not focus_hwnd or not rect:
                return False
            try:
                if win32gui.IsIconic(focus_hwnd):
                    return False
            except Exception:
                return False

            with self._state_lock:
                pos = self._tap_tempo_rel_pos
            if pos is None:
                pos = self.detect_and_cache_tap_tempo_pos(focus_hwnd)
            nx, ny = pos if pos is not None else config.TAP_TEMPO_ICON_REL_POS

            if not self._is_stadium_foreground(focus_hwnd):
                self._activate_stadium(target_hwnd=focus_hwnd)
                time.sleep(0.03)

            abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTDOWN)
            time.sleep(hold_sec)
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTUP)
            self._last_abs_pos = (abs_x, abs_y)
            return True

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

        with self._state_lock:
            if detected is not None:
                fl, ft, fw, fh = detected
                self._tuner_rect = (main_rect[0] + fl, main_rect[1] + ft, fw, fh)
                self._tuner_open = True
                is_open = True
                size_info = f" ({fw}x{fh})"
            else:
                self._tuner_rect = None
                self._tuner_open = False
                is_open = False
                size_info = ""

        print(f"[Tuner] toggled: {was_open} -> {is_open}{size_info}")
        self._notify_tuner_state_change()
        return is_open

    def open_effect_browser(self, hover_offsets: Tuple[int, ...] = (2, 5, 8, 12)) -> bool:
        """Hover SAVIHost's lower-left edge to reveal the white handle bar, then click it."""
        if self.get_remote_mode() == "desktop":
            return False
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
    "find_tap_tempo_button",
    "find_tuner_button",
    "get_virtual_screen",
    "get_work_area",
    "is_audio_device_present",
    "is_process_running",
    "normalized_to_virtual_desktop",
    "win32gui",
    "win32process",
]
