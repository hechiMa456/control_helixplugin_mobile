"""Windows window management, mss screen capture, and Win32 SendInput mouse control."""

from __future__ import annotations

import ctypes
import io
import os
import subprocess
import threading
import time
from ctypes import Structure, Union, c_int, c_long, c_size_t, c_uint, c_ulong, c_ushort, sizeof
from typing import Callable, Optional, Tuple

import mss
import numpy as np
import psutil
import win32con
import win32gui
import win32process
import win32ui
from numpy.lib.stride_tricks import sliding_window_view
from PIL import Image

import config

# Win32 SendInput constants and structures
INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
SPI_GETWORKAREA = 0x0030


class RECT(Structure):
    _fields_ = [
        ("left", c_long),
        ("top", c_long),
        ("right", c_long),
        ("bottom", c_long),
    ]


class POINT(Structure):
    _fields_ = [("x", c_long), ("y", c_long)]


class MOUSEINPUT(Structure):
    _fields_ = [
        ("dx", c_long),
        ("dy", c_long),
        ("mouseData", c_ulong),
        ("dwFlags", c_ulong),
        ("time", c_ulong),
        ("dwExtraInfo", c_size_t),
    ]


class KEYBDINPUT(Structure):
    _fields_ = [
        ("wVk", c_ushort),
        ("wScan", c_ushort),
        ("dwFlags", c_ulong),
        ("time", c_ulong),
        ("dwExtraInfo", c_size_t),
    ]


class HARDWAREINPUT(Structure):
    _fields_ = [
        ("uMsg", c_ulong),
        ("wParamL", c_ushort),
        ("wParamH", c_ushort),
    ]


class _INPUT_UNION(Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(Structure):
    _anonymous_ = ("_u",)
    _fields_ = [
        ("type", c_ulong),
        ("_u", _INPUT_UNION),
    ]


def enable_dpi_awareness() -> None:
    """Enable per-monitor DPI awareness so Win32 rects, mss, and SendInput share physical pixels."""
    user32 = ctypes.windll.user32
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def get_work_area() -> Tuple[int, int, int, int]:
    """Return primary monitor work area (left, top, right, bottom) excluding taskbar."""
    rect = RECT()
    if ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return (rect.left, rect.top, rect.right, rect.bottom)
    return (0, 0, 1920, 1040)


def get_virtual_screen() -> Tuple[int, int, int, int]:
    """Return virtual desktop bounds (x, y, width, height)."""
    user32 = ctypes.windll.user32
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return (vx, vy, max(1, vw), max(1, vh))


def detect_plugin_bounds(img: Image.Image) -> Tuple[int, int]:
    """Detect (width, height) of the dark Helix Stadium Native UI inside a client-area image."""
    gray = img.convert("L")
    w, h = gray.size
    px = gray.load()

    plug_w = w
    for x in range(w - 1, w // 2, -1):
        samples = [px[x, y] for y in range(max(0, h // 4), max(1, h - 20), max(1, h // 20))]
        if samples and sum(1 for v in samples if v < 100) >= len(samples) * 0.6:
            plug_w = x + 1
            break

    plug_h = h
    for y in range(h - 1, h // 2, -1):
        samples = [px[x, y] for x in range(20, max(21, min(plug_w, w) - 20), max(1, plug_w // 20))]
        if samples and sum(1 for v in samples if v < 100) >= len(samples) * 0.6:
            plug_h = y + 1
            break

    return (plug_w, plug_h)


def find_resize_handle(img: Image.Image) -> Optional[Tuple[int, int, int, int]]:
    """Locate Helix Stadium Native's bottom-right ':::' resize handle.

    Returns (handle_x, handle_y, plugin_w, plugin_h) in image coordinates, or None if not found.
    """
    plug_w, plug_h = detect_plugin_bounds(img)
    if plug_w < 100 or plug_h < 100:
        return None

    gray = img.convert("L")
    px = gray.load()
    x0 = max(0, plug_w - 28)
    y0 = max(0, plug_h - 28)
    vals = sorted(px[x, y] for y in range(y0, plug_h) for x in range(x0, plug_w))
    if not vals:
        return None

    bg = vals[len(vals) // 3]
    if bg > 90:
        return None

    dots = [
        (x, y)
        for y in range(y0, max(y0, plug_h - 2))
        for x in range(x0, max(x0, plug_w - 2))
        if bg + 35 <= px[x, y] <= 210
    ]
    if len(dots) < 4:
        return None

    max_x = max(p[0] for p in dots)
    max_y = max(p[1] for p in dots)
    cluster = [p for p in dots if max_x - p[0] <= 16 and max_y - p[1] <= 16]
    if len(cluster) < 4:
        return None

    cx = int(round(sum(p[0] for p in cluster) / len(cluster)))
    cy = int(round(sum(p[1] for p in cluster) / len(cluster)))
    return (cx, cy, plug_w, plug_h)


def find_tuner_button(
    img: Image.Image,
    template_img: Optional[Image.Image] = None,
    threshold: float = config.TUNER_MATCH_THRESHOLD,
    search_roi: Tuple[float, float, float, float] = config.TUNER_SEARCH_ROI,
    scales: Tuple[float, ...] = (0.8, 0.9, 1.0, 1.1, 1.2),
) -> Optional[Tuple[int, int, float]]:
    """Locate the tuner button center (x, y, score) via multi-scale NCC template matching."""
    if template_img is None:
        if not os.path.isfile(config.TUNER_TEMPLATE_PATH):
            return None
        try:
            with Image.open(config.TUNER_TEMPLATE_PATH) as tmpl_file:
                template_img = tmpl_file.convert("L")
        except Exception:
            return None
    else:
        template_img = template_img.convert("L")

    plug_w, plug_h = detect_plugin_bounds(img)
    if plug_w < 100 or plug_h < 100:
        return None

    rx0 = max(0, min(plug_w - 1, int(plug_w * search_roi[0])))
    ry0 = max(0, min(plug_h - 1, int(plug_h * search_roi[1])))
    rx1 = max(rx0 + 1, min(plug_w, int(plug_w * search_roi[2])))
    ry1 = max(ry0 + 1, min(plug_h, int(plug_h * search_roi[3])))

    roi_gray = img.crop((rx0, ry0, rx1, ry1)).convert("L")
    roi_arr = np.asarray(roi_gray, dtype=np.float32)
    roi_h, roi_w = roi_arr.shape

    base_tw, base_th = template_img.size
    best_score = -1.0
    best_center: Optional[Tuple[int, int]] = None

    for scale in scales:
        tw = max(8, int(round(base_tw * scale)))
        th = max(8, int(round(base_th * scale)))
        if tw >= roi_w or th >= roi_h:
            continue

        resized = template_img.resize((tw, th), Image.Resampling.BILINEAR)
        tmpl_arr = np.asarray(resized, dtype=np.float32)
        tmpl_norm = tmpl_arr - tmpl_arr.mean()
        tmpl_denom = float(np.sqrt(np.sum(tmpl_norm * tmpl_norm)))
        if tmpl_denom < 1e-6:
            continue

        windows = sliding_window_view(roi_arr, (th, tw))
        win_means = windows.mean(axis=(2, 3), keepdims=True)
        win_centered = windows - win_means
        numer = np.sum(win_centered * tmpl_norm, axis=(2, 3))
        win_denom = np.sqrt(np.sum(win_centered * win_centered, axis=(2, 3)))

        valid = win_denom > 1e-6
        scores = np.zeros_like(numer, dtype=np.float32)
        scores[valid] = numer[valid] / (win_denom[valid] * tmpl_denom)

        idx = int(np.argmax(scores))
        py, px = np.unravel_index(idx, scores.shape)
        score = float(scores[py, px])
        if score > best_score:
            best_score = score
            best_center = (rx0 + int(px) + tw // 2, ry0 + int(py) + th // 2)

    if best_center is None or best_score < threshold:
        return None
    return (best_center[0], best_center[1], best_score)


def compute_positioned_rect(
    current_size: Tuple[int, int],
    target_pos: Tuple[int, int],
    work_area: Tuple[int, int, int, int],
) -> Tuple[int, int]:
    """Clamp target (x, y) so a window of current_size stays visible inside work_area."""
    cur_w, cur_h = max(1, int(current_size[0])), max(1, int(current_size[1]))
    tx, ty = int(target_pos[0]), int(target_pos[1])
    wx, wy, wr, wb = work_area

    max_x = max(wx, wr - cur_w)
    max_y = max(wy, wb - cur_h)
    x = max(wx, min(tx, max_x))
    y = max(wy, min(ty, max_y))
    return (x, y)


def normalized_to_virtual_desktop(
    nx: float,
    ny: float,
    target_rect: Tuple[int, int, int, int],
    virtual_screen: Tuple[int, int, int, int],
) -> Tuple[int, int]:
    """Convert normalized [0..1] coords in target_rect to Win32 absolute virtual desktop coords [0..65535]."""
    cx = max(0.0, min(1.0, float(nx)))
    cy = max(0.0, min(1.0, float(ny)))
    rx, ry, rw, rh = target_rect
    vx, vy, vw, vh = virtual_screen

    px = rx + cx * max(1, rw - 1)
    py = ry + cy * max(1, rh - 1)

    abs_x = int(round(((px - vx) * 65535.0) / max(1, vw - 1)))
    abs_y = int(round(((py - vy) * 65535.0) / max(1, vh - 1)))
    abs_x = max(0, min(65535, abs_x))
    abs_y = max(0, min(65535, abs_y))
    return (abs_x, abs_y)


def is_process_running(exe_name: str) -> bool:
    """Return True if a process with the given executable name is running."""
    target = exe_name.lower()
    for proc in psutil.process_iter(["name"]):
        try:
            name = proc.info.get("name")
            if name and name.lower() == target:
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def _send_mouse_input(abs_x: int, abs_y: int, flags: int) -> None:
    """Dispatch a single Win32 SendInput mouse event."""
    inp = INPUT(
        type=INPUT_MOUSE,
        mi=MOUSEINPUT(
            dx=abs_x,
            dy=abs_y,
            mouseData=0,
            dwFlags=flags | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
            time=0,
            dwExtraInfo=0,
        ),
    )
    ctypes.windll.user32.SendInput(1, ctypes.byref(inp), sizeof(INPUT))


class WindowManager:
    """Manages SAVIHost launch/alignment, client-area capture, and SendInput mouse actions."""

    def __init__(self) -> None:
        self._input_lock = threading.Lock()
        self._is_dragging = False
        self._last_abs_pos: Tuple[int, int] = (0, 0)
        self._tls = threading.local()
        self._tuner_rel_pos: Optional[Tuple[float, float]] = None

    def _get_sct(self) -> mss.mss:
        sct = getattr(self._tls, "sct", None)
        if sct is None:
            sct = mss.mss()
            self._tls.sct = sct
        return sct

    def start_loopmidi(self) -> bool:
        """Start loopMIDI if not already running."""
        if is_process_running(config.LOOPMIDI_EXE_NAME):
            print("[loopMIDI] already running")
            return True
        if not os.path.exists(config.LOOPMIDI_PATH):
            print(f"[loopMIDI] executable not found: {config.LOOPMIDI_PATH}")
            return False
        try:
            subprocess.Popen([config.LOOPMIDI_PATH])
            print("[loopMIDI] launched")
            return True
        except Exception as exc:
            print(f"[loopMIDI] launch error: {exc}")
            return False

    def find_stadium_hwnd(self) -> Optional[int]:
        """Locate the main visible window handle of Helix Stadium Native (SAVIHost)."""
        target_exe = config.STADIUM_EXE_NAME.lower()
        pids = set()
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                name = proc.info.get("name")
                if name and name.lower() == target_exe:
                    pids.add(proc.info["pid"])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        candidates: list[Tuple[int, int, str]] = []

        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if win32gui.GetWindow(hwnd, win32con.GW_OWNER) != 0:
                return True
            title = win32gui.GetWindowText(hwnd) or ""
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pids and pid in pids:
                rect = win32gui.GetWindowRect(hwnd)
                area = max(0, rect[2] - rect[0]) * max(0, rect[3] - rect[1])
                candidates.append((area, hwnd, title))
            elif not pids and any(kw in title for kw in config.STADIUM_TITLE_KEYWORDS):
                rect = win32gui.GetWindowRect(hwnd)
                area = max(0, rect[2] - rect[0]) * max(0, rect[3] - rect[1])
                candidates.append((area, hwnd, title))
            return True

        win32gui.EnumWindows(_enum_cb, 0)
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    def _capture_client_image(self, hwnd: int) -> Optional[Image.Image]:
        """Capture the full client area of hwnd as a PIL Image via PrintWindow."""
        cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
        width, height = cr - cl, cb - ct
        if width <= 0 or height <= 0:
            return None

        hwnd_dc = None
        mfc_dc = None
        save_dc = None
        bmp = None
        try:
            hwnd_dc = win32gui.GetWindowDC(hwnd)
            if not hwnd_dc:
                return None
            mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
            save_dc = mfc_dc.CreateCompatibleDC()
            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(mfc_dc, width, height)
            save_dc.SelectObject(bmp)

            flags = PW_RENDERFULLCONTENT | (PW_CLIENTONLY if config.CAPTURE_CLIENT_AREA_ONLY else 0)
            ok = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), flags)
            if not ok:
                return None

            bmp_bits = bmp.GetBitmapBits(True)
            return Image.frombuffer("RGB", (width, height), bmp_bits, "raw", "BGRX", 0, 1).copy()
        except Exception as exc:
            if config.DEBUG_MODE:
                print(f"[PrintWindow] error: {exc}")
            return None
        finally:
            if bmp is not None:
                try:
                    win32gui.DeleteObject(bmp.GetHandle())
                except Exception:
                    pass
            if save_dc is not None:
                try:
                    save_dc.DeleteDC()
                except Exception:
                    pass
            if mfc_dc is not None:
                try:
                    mfc_dc.DeleteDC()
                except Exception:
                    pass
            if hwnd_dc:
                try:
                    win32gui.ReleaseDC(hwnd, hwnd_dc)
                except Exception:
                    pass

    def _drag_screen_points(self, start_xy: Tuple[int, int], end_xy: Tuple[int, int], steps: int = 12) -> None:
        """Drag smoothly between two physical screen coordinates using SendInput."""
        vs = get_virtual_screen()
        vx, vy, vw, vh = vs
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
            return False

        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                time.sleep(0.15)

            wa = get_work_area()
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
                    req_w, req_h = config.WINDOW_TARGET_CLIENT_SIZE
                    target_w = min(req_w, max(400, wa_w - chrome_w - 12))
                    target_h = min(req_h, max(400, wa_h - chrome_h - 8))

                    if abs(plug_w - target_w) > 16 or abs(plug_h - target_h) > 16:
                        self._activate_stadium()
                        time.sleep(0.08)
                        c_sx, c_sy = win32gui.ClientToScreen(hwnd, (0, 0))
                        start_pt = (c_sx + hx, c_sy + hy)
                        offset_x = plug_w - hx
                        offset_y = plug_h - hy
                        end_pt = (c_sx + target_w - offset_x, c_sy + target_h - offset_y)
                        self._drag_screen_points(start_pt, end_pt)
                        time.sleep(0.25)

            wl, wt, wr_cur, wb_cur = win32gui.GetWindowRect(hwnd)
            cur_w = max(1, wr_cur - wl)
            cur_h = max(1, wb_cur - wt)
            x, y = compute_positioned_rect((cur_w, cur_h), config.WINDOW_TARGET_POS, wa)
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
            print(f"[Window] aligned SAVIHost at ({x}, {y}), client={cr - cl}x{cb - ct}")
            self.detect_and_cache_tuner_pos(hwnd)
            return True
        except Exception as exc:
            print(f"[Window] align error: {exc}")
            return False

    def start_and_align_stadium(self, timeout: float = config.STADIUM_WAIT_TIMEOUT) -> bool:
        """Launch Helix Stadium Native if needed, wait for its window, and align it."""
        hwnd = self.find_stadium_hwnd()
        if not hwnd:
            if not os.path.exists(config.STADIUM_EXE_PATH):
                print(f"[SAVIHost] executable not found: {config.STADIUM_EXE_PATH}")
                return False
            try:
                cwd = os.path.dirname(config.STADIUM_EXE_PATH)
                subprocess.Popen([config.STADIUM_EXE_PATH], cwd=cwd)
                print("[SAVIHost] launched Helix Stadium Native (x64).exe")
            except Exception as exc:
                print(f"[SAVIHost] launch error: {exc}")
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

    def get_target_rect(self) -> Optional[Tuple[int, int, int, int]]:
        """Return (left, top, width, height) of the target capture/input region in physical screen coords."""
        hwnd = self.find_stadium_hwnd()
        if not hwnd or win32gui.IsIconic(hwnd):
            return None

        try:
            if config.CAPTURE_CLIENT_AREA_ONLY:
                cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
                cw = cr - cl
                ch = cb - ct
                if cw <= 0 or ch <= 0:
                    return None
                sx, sy = win32gui.ClientToScreen(hwnd, (0, 0))
                return (sx, sy, cw, ch)

            wl, wt, wr, wb = win32gui.GetWindowRect(hwnd)
            ww = wr - wl
            wh = wb - wt
            if ww <= 0 or wh <= 0:
                return None
            return (wl, wt, ww, wh)
        except Exception:
            return None

    def get_window_size(self) -> Optional[dict]:
        """Return current capture rect size for UI aspect ratio synchronization."""
        rect = self.get_target_rect()
        if not rect:
            return None
        return {"width": rect[2], "height": rect[3]}

    def _capture_print_window(self, hwnd: int, width: int, height: int, quality: int) -> Optional[bytes]:
        """Capture window buffer directly via Win32 PrintWindow (works even when covered by other windows)."""
        img = self._capture_client_image(hwnd)
        if img is None:
            return None
        try:
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=False)
            return buf.getvalue()
        except Exception as exc:
            if config.DEBUG_MODE:
                print(f"[PrintWindow] encode error: {exc}")
            return None

    def _capture_mss(self, rect: Tuple[int, int, int, int], quality: int) -> Optional[bytes]:
        """Fallback screen-rect capture via mss."""
        left, top, width, height = rect
        monitor = {"left": left, "top": top, "width": width, "height": height}
        try:
            sct = self._get_sct()
            raw = sct.grab(monitor)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=False)
            return buf.getvalue()
        except Exception as exc:
            if config.DEBUG_MODE:
                print(f"[Capture] error: {exc}")
            return None

    def capture_jpeg(self, quality: int = config.STREAM_JPEG_QUALITY) -> Optional[bytes]:
        """Capture the target window client area directly (occlusion-safe via PrintWindow, mss fallback)."""
        hwnd = self.find_stadium_hwnd()
        if not hwnd or win32gui.IsIconic(hwnd):
            return None

        rect = self.get_target_rect()
        if not rect:
            return None

        if config.CAPTURE_USE_PRINT_WINDOW:
            data = self._capture_print_window(hwnd, rect[2], rect[3], quality)
            if data is not None:
                return data

        return self._capture_mss(rect, quality)

    def _activate_stadium(self) -> bool:
        """Bring SAVIHost window to the foreground if not already active."""
        hwnd = self.find_stadium_hwnd()
        if not hwnd:
            return False
        try:
            if win32gui.GetForegroundWindow() == hwnd:
                return True
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                time.sleep(0.1)
            win32gui.SetForegroundWindow(hwnd)
            return True
        except Exception:
            return False

    def pointer_down(self, nx: float, ny: float) -> bool:
        """Move cursor to normalized position and press left mouse button."""
        with self._input_lock:
            rect = self.get_target_rect()
            if not rect:
                return False
            self._activate_stadium()
            abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTDOWN)
            self._is_dragging = True
            self._last_abs_pos = (abs_x, abs_y)
            return True

    def pointer_move(self, nx: float, ny: float) -> bool:
        """Move cursor during an active drag."""
        with self._input_lock:
            rect = self.get_target_rect()
            if not rect:
                return False
            abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
            self._last_abs_pos = (abs_x, abs_y)
            return True

    def pointer_up(self, nx: float, ny: float) -> bool:
        """Move cursor to final normalized position and release left mouse button."""
        with self._input_lock:
            rect = self.get_target_rect()
            if rect:
                abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
                _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
            else:
                abs_x, abs_y = self._last_abs_pos
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTUP)
            self._is_dragging = False
            self._last_abs_pos = (abs_x, abs_y)
            return True

    def release_if_pressed(self) -> None:
        """Safety release if a client disconnects mid-drag."""
        with self._input_lock:
            if self._is_dragging:
                abs_x, abs_y = self._last_abs_pos
                _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTUP)
                self._is_dragging = False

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
        self._tuner_rel_pos = (nx, ny)
        print(f"[Window] tuner button detected at ({cx}, {cy}) -> norm=({nx:.4f}, {ny:.4f}) score={score:.3f}")
        return self._tuner_rel_pos

    def click_tuner(self) -> bool:
        """Click the tuner button using the detected position (or fallback to config)."""
        pos = self._tuner_rel_pos
        if pos is None:
            pos = self.detect_and_cache_tuner_pos()
        nx, ny = pos if pos is not None else config.TUNER_ICON_REL_POS
        return self.click_normalized(nx, ny)

    def click_normalized(self, nx: float, ny: float, hold_sec: float = 0.03) -> bool:
        """Perform a left-click at normalized client-area coordinates."""
        with self._input_lock:
            rect = self.get_target_rect()
            if not rect:
                return False
            self._activate_stadium()
            time.sleep(0.05)
            abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTDOWN)
            time.sleep(hold_sec)
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTUP)
            self._is_dragging = False
            self._last_abs_pos = (abs_x, abs_y)
            return True
