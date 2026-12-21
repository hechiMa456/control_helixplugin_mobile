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
INPUT_KEYBOARD = 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
KEYEVENTF_KEYUP = 0x0002
VK_SHIFT = 0x10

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


class MONITORINFO(Structure):
    _fields_ = [
        ("cbSize", c_ulong),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", c_ulong),
    ]


def get_work_area(hwnd: Optional[int] = None) -> Tuple[int, int, int, int]:
    """Return work area (left, top, right, bottom) of hwnd's monitor (or primary monitor)."""
    if hwnd:
        try:
            MONITOR_DEFAULTTONEAREST = 2
            hmon = ctypes.windll.user32.MonitorFromWindow(int(hwnd), MONITOR_DEFAULTTONEAREST)
            if hmon:
                mi = MONITORINFO()
                mi.cbSize = sizeof(MONITORINFO)
                if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    r = mi.rcWork
                    if r.right > r.left and r.bottom > r.top:
                        return (r.left, r.top, r.right, r.bottom)
        except Exception:
            pass
    rect = RECT()
    if ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return (rect.left, rect.top, rect.right, rect.bottom)
    return (0, 0, 1920, 1040)


def compute_resize_target(
    work_area: Tuple[int, int, int, int],
    chrome_size: Tuple[int, int],
    max_portrait: bool = True,
    target_client_size: Tuple[int, int] = (980, 1080),
    min_width_target: int = 300,
) -> Tuple[int, int]:
    """Compute desired plugin (width, height) inside work_area.

    When max_portrait is True, targets the monitor's maximum usable height and a small
    width so the plugin clamps itself to its narrowest (most vertical) aspect ratio.
    """
    wx, wy, wr, wb = work_area
    wa_w = max(400, wr - wx)
    wa_h = max(400, wb - wy)
    chrome_w = max(0, int(chrome_size[0]))
    chrome_h = max(0, int(chrome_size[1]))

    max_w = max(400, wa_w - chrome_w - 12)
    max_h = max(400, wa_h - chrome_h - 8)
    if max_portrait:
        return (min(max(100, int(min_width_target)), max_w), max_h)
    req_w, req_h = target_client_size
    return (min(int(req_w), max_w), min(int(req_h), max_h))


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


def detect_tuner_popover(
    img: Image.Image,
    icon_rel_pos: Optional[Tuple[float, float]] = None,
) -> Optional[Tuple[int, int, int, int]]:
    """Detect the open Helix Stadium Native tuner popover rect (left, top, width, height).

    Looks for the popover's uniform crisp gray horizontal/vertical borders directly below
    the tuning-fork icon. Returns None when the tuner popover is closed.
    """
    arr = np.asarray(img.convert("L"), dtype=np.float32)
    h, w = arr.shape
    if w < 300 or h < 250:
        return None

    rel_x, rel_y = icon_rel_pos if icon_rel_pos is not None else config.TUNER_ICON_REL_POS
    icon_x = int(round(max(0.0, min(1.0, rel_x)) * (w - 1)))
    icon_y = int(round(max(0.0, min(1.0, rel_y)) * (h - 1)))

    # Horizontal span left of the upward triangle notch pointing at the tuning-fork icon
    hx1 = max(20, min(w - 20, icon_x - 50))
    hx0 = max(10, min(hx1 - 80, icon_x - 320))
    if hx1 - hx0 < 80:
        return None

    top_min = max(10, icon_y + 12)
    top_max = min(h - 150, icon_y + max(90, int(0.10 * h)))
    top_y: Optional[int] = None
    best_top_contrast = -1.0
    for y in range(top_min, top_max + 1):
        seg = arr[y, hx0:hx1]
        med = float(np.median(seg))
        if not (65.0 <= med <= 150.0):
            continue
        if float((np.abs(seg - med) <= 12.0).mean()) < 0.85:
            continue
        above = float(np.median(arr[max(0, y - 2), hx0:hx1]))
        below = float(np.median(arr[min(h - 1, y + 2), hx0:hx1]))
        if below <= 50.0 and (med - below) >= 40.0 and (med - above) >= 25.0:
            contrast = (med - below) + (med - above)
            if contrast > best_top_contrast:
                best_top_contrast = contrast
                top_y = y

    if top_y is None:
        return None

    bot_min = top_y + 140
    bot_max = min(h - 2, top_y + int(h * 0.75))
    bottom_y: Optional[int] = None
    best_bot_contrast = -1.0
    for y in range(bot_min, bot_max + 1):
        seg = arr[y, hx0:hx1]
        med = float(np.median(seg))
        if not (65.0 <= med <= 150.0):
            continue
        if float((np.abs(seg - med) <= 12.0).mean()) < 0.85:
            continue
        above = float(np.median(arr[max(0, y - 2), hx0:hx1]))
        below = float(np.median(arr[min(h - 1, y + 2), hx0:hx1]))
        if above <= 50.0 and (med - above) >= 40.0 and (med - below) >= 25.0:
            contrast = (med - above) + (med - below)
            if contrast > best_bot_contrast:
                best_bot_contrast = contrast
                bottom_y = y

    if bottom_y is None:
        return None

    vy0 = min(h - 2, top_y + 20)
    vy1 = max(vy0 + 20, bottom_y - 20)
    if vy1 - vy0 < 40:
        return None

    left_x: Optional[int] = None
    for x in range(max(0, hx0), -1, -1):
        col = arr[vy0:vy1, x]
        med = float(np.median(col))
        if not (65.0 <= med <= 150.0):
            continue
        if float((np.abs(col - med) <= 12.0).mean()) < 0.80:
            continue
        right_v = float(np.median(arr[vy0:vy1, min(w - 1, x + 2)]))
        left_v = float(np.median(arr[vy0:vy1, max(0, x - 2)]))
        if right_v <= 55.0 and (med - right_v) >= 35.0 and (med - left_v) >= 25.0:
            left_x = x
            break

    if left_x is None:
        return None

    right_x = w - 1
    rx_start = max(left_x + 100, min(w - 1, icon_x + 40))
    for x in range(rx_start, w):
        col = arr[vy0:vy1, x]
        med = float(np.median(col))
        if med < 45.0 or med > 160.0:
            continue
        left_v = float(np.median(arr[vy0:vy1, max(0, x - 2)]))
        if left_v <= 45.0 and (med - left_v) >= 25.0 and float((col >= 40.0).mean()) >= 0.60:
            right_x = x
            break

    # Crop strictly inside the 1px popover border to exclude border lines and speech-bubble notch
    inset = 2
    l = max(0, left_x + inset)
    t = max(0, top_y + inset)
    r = min(w, right_x + 1 - inset)
    b = min(h, bottom_y + 1 - inset)
    rw = r - l
    rh = b - t
    if rw < 200 or rh < 150:
        return None
    return (l, t, rw, rh)


def find_left_edge_reveal_bar(img: Image.Image) -> Optional[Tuple[int, int]]:
    """Detect the white vertical reveal bar shown when hovering SAVIHost's bottom-left edge.

    Returns (bar_x, click_y) in image coordinates, or None if not visible.
    """
    arr = np.asarray(img.convert("L"))
    h, w = arr.shape
    if h < 100 or w < 4:
        return None

    y0 = int(h * 0.45)
    y1 = max(y0 + 1, int(h * 0.96))
    x_max = min(24, w)
    strip = arr[y0:y1, :x_max]
    if strip.size == 0:
        return None

    # Solid white vertical handle (luminance >= 200 over >= 60% of lower pane height)
    ratios = (strip >= 200).mean(axis=0)
    best_x = int(np.argmax(ratios))
    if float(ratios[best_x]) < 0.60:
        return None

    ys = np.where(strip[:, best_x] >= 200)[0]
    click_y = y0 + int(np.median(ys)) if ys.size else int(h * 0.70)
    return (best_x, click_y)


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


def is_audio_device_present(keyword: str = config.AUDIO_DEVICE_KEYWORD) -> bool:
    """Return True if an active (Status=OK) Windows AudioEndpoint matches keyword."""
    safe_kw = str(keyword).replace("'", "''")
    ps_cmd = (
        f"if (Get-PnpDevice -Class AudioEndpoint -Status OK -ErrorAction SilentlyContinue | "
        f"Where-Object {{ $_.FriendlyName -like '*{safe_kw}*' }}) {{ 'OK' }}"
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=4.0,
            creationflags=creationflags,
        )
        return "OK" in (res.stdout or "")
    except Exception:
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


def _send_key_input(vk: int, key_up: bool = False) -> None:
    """Dispatch a single Win32 SendInput keyboard event."""
    inp = INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(
            wVk=vk,
            wScan=0,
            dwFlags=KEYEVENTF_KEYUP if key_up else 0,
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
        self._drag_target_rect: Optional[Tuple[int, int, int, int]] = None
        self._last_target_label: str = ""
        self._tls = threading.local()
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
        self._on_tuner_state_change = callback

    def _notify_tuner_state_change(self) -> None:
        if self._on_tuner_state_change is not None:
            try:
                self._on_tuner_state_change()
            except Exception:
                pass

    def is_tuner_open(self) -> bool:
        return self._tuner_open

    def get_tuner_rect_size(self) -> Optional[dict]:
        if not self._tuner_rect:
            return None
        return {"width": self._tuner_rect[2], "height": self._tuner_rect[3]}

    def _reset_aligned_state(self) -> None:
        self._is_aligned = False
        self._aligned_hwnd = None
        self._aligned_client_size = None

    def is_aligned(self, hwnd: Optional[int] = None) -> bool:
        """Return True if SAVIHost has been aligned and its window geometry has not drifted."""
        if not self._is_aligned:
            return False
        if hwnd is None:
            hwnd = self.find_stadium_hwnd()
        if not hwnd or hwnd != self._aligned_hwnd or win32gui.IsIconic(hwnd):
            self._reset_aligned_state()
            return False
        if self._aligned_client_size is not None:
            try:
                cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
                cw, ch = cr - cl, cb - ct
                aw, ah = self._aligned_client_size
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
        if not force_refresh and self._audio_ok_cache is not None and (now - self._audio_checked_at) < cache_ttl:
            return self._audio_ok_cache
        ok = is_audio_device_present(config.AUDIO_DEVICE_KEYWORD)
        self._audio_ok_cache = ok
        self._audio_checked_at = now
        return ok

    def is_stadium_running(self) -> bool:
        return is_process_running(config.STADIUM_EXE_NAME)

    def _get_pids_by_names(self, exe_names: Tuple[str, ...]) -> set[int]:
        targets = {n.lower() for n in exe_names}
        pids: set[int] = set()
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                name = proc.info.get("name")
                if name and name.lower() in targets:
                    pids.add(proc.info["pid"])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return pids

    def _get_stadium_pids(self) -> set[int]:
        return self._get_pids_by_names((config.STADIUM_EXE_NAME,))

    @staticmethod
    def _union_rects(rects: list[Tuple[int, int, int, int]]) -> Tuple[int, int, int, int]:
        """Compute union bounding rect in (left, top, width, height) from (l, t, r, b) rects."""
        left = min(r[0] for r in rects)
        top = min(r[1] for r in rects)
        right = max(r[2] for r in rects)
        bottom = max(r[3] for r in rects)
        return (left, top, max(1, right - left), max(1, bottom - top))

    def _get_main_target_rect(self, hwnd: Optional[int] = None) -> Optional[Tuple[int, int, int, int]]:
        """Return (left, top, width, height) of the main SAVIHost window client/frame region."""
        if hwnd is None:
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

    def _find_target_info(self) -> Optional[Tuple[str, Optional[int], Tuple[int, int, int, int]]]:
        """Resolve active remote capture/input target: (label, focus_hwnd, (l, t, w, h)).

        Priority:
        1. External control panel dialogs (e.g., zmuac2audiocp.exe / ZOOM UAC-2 Control Panel)
        2. SAVIHost modal/auxiliary dialogs (#32770, e.g., Devices -> Wave / MIDI) + popups
        3. SAVIHost main window unioned with any open popup menus (#32768)
        4. SAVIHost main window client area
        """
        aux_pids = self._get_pids_by_names(config.AUX_DIALOG_EXE_NAMES)
        stadium_hwnd = self.find_stadium_hwnd()
        stadium_pids = self._get_stadium_pids()

        aux_rects: list[Tuple[int, int, int, int]] = []
        aux_hwnd: Optional[int] = None
        stadium_dialogs: list[Tuple[int, Tuple[int, int, int, int]]] = []
        stadium_menus: list[Tuple[int, int, int, int]] = []
        stadium_popups: list[Tuple[int, int, int, int]] = []

        if aux_pids or stadium_pids:
            def _enum_cb(h: int, _lp: int) -> bool:
                if not win32gui.IsWindowVisible(h) or win32gui.IsIconic(h):
                    return True
                try:
                    _, pid = win32process.GetWindowThreadProcessId(h)
                    if pid not in aux_pids and pid not in stadium_pids:
                        return True
                    cls = win32gui.GetClassName(h) or ""
                    r = win32gui.GetWindowRect(h)
                    w, ht = r[2] - r[0], r[3] - r[1]
                    if w < 16 or ht < 16:
                        return True
                    if pid in aux_pids:
                        if w >= 60 and ht >= 40 and aux_hwnd is None:
                            nonlocal_aux.append(h)
                        aux_rects.append(r)
                    elif pid in stadium_pids and h != stadium_hwnd:
                        if cls == "#32770" and w >= 60 and ht >= 40:
                            stadium_dialogs.append((h, r))
                        elif cls == "#32768":
                            stadium_menus.append(r)
                            stadium_popups.append(r)
                        elif cls in ("ComboLBox", "#32770"):
                            stadium_popups.append(r)
                except Exception:
                    pass
                return True

            nonlocal_aux: list[int] = []
            win32gui.EnumWindows(_enum_cb, 0)
            if nonlocal_aux:
                aux_hwnd = nonlocal_aux[0]

        if aux_hwnd is not None and aux_rects:
            rect = self._union_rects(aux_rects)
            return (f"aux:{win32gui.GetWindowText(aux_hwnd) or 'control_panel'}", aux_hwnd, rect)

        if stadium_dialogs:
            dlg_hwnd = stadium_dialogs[0][0]
            rects = [r for (_h, r) in stadium_dialogs] + stadium_popups
            rect = self._union_rects(rects)
            return (f"dialog:{win32gui.GetWindowText(dlg_hwnd) or 'dialog'}", dlg_hwnd, rect)

        main_rect = self._get_main_target_rect(stadium_hwnd)
        if not main_rect:
            return None

        if stadium_menus:
            ml, mt, mw, mh = main_rect
            rect = self._union_rects([(ml, mt, ml + mw, mt + mh)] + stadium_menus)
            return ("menu", stadium_hwnd, rect)

        return ("main", stadium_hwnd, main_rect)

    def _log_target_change(self, label: str, rect: Tuple[int, int, int, int]) -> None:
        if label != self._last_target_label:
            if self._last_target_label:
                print(f"[Window] target switched: {self._last_target_label} -> {label} ({rect[2]}x{rect[3]})")
            else:
                print(f"[Window] target active: {label} ({rect[2]}x{rect[3]})")
            self._last_target_label = label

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
        pids = self._get_stadium_pids()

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
            # Anchor target position relative to the window's own monitor work area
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

    def get_remote_target_kind(self) -> str:
        """Return simplified active target kind ('main', 'menu', 'dialog', 'aux', or '')."""
        if not self._last_target_label:
            return ""
        return self._last_target_label.split(":", 1)[0]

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

    def _capture_mss_pil(self, rect: Tuple[int, int, int, int]) -> Optional[Image.Image]:
        """Capture a screen rect as a PIL RGB Image via mss."""
        left, top, width, height = rect
        monitor = {"left": left, "top": top, "width": width, "height": height}
        try:
            sct = self._get_sct()
            raw = sct.grab(monitor)
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception as exc:
            if config.DEBUG_MODE:
                print(f"[Capture] error: {exc}")
            return None

    def _capture_mss(self, rect: Tuple[int, int, int, int], quality: int) -> Optional[bytes]:
        """Capture a screen rect as JPEG bytes via mss."""
        img = self._capture_mss_pil(rect)
        if img is None:
            return None
        try:
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=False)
            return buf.getvalue()
        except Exception as exc:
            if config.DEBUG_MODE:
                print(f"[Capture] error: {exc}")
            return None

    def refresh_tuner_state(self) -> bool:
        """Detect whether the tuner popover is currently open and cache its screen rect."""
        hwnd = self.find_stadium_hwnd()
        main_rect = self._get_main_target_rect(hwnd)
        if not hwnd or not main_rect:
            changed = self._tuner_open
            self._tuner_open = False
            self._tuner_rect = None
            if changed:
                self._notify_tuner_state_change()
            return False

        img = self._capture_mss_pil(main_rect)
        if img is None:
            return self._tuner_open

        found = detect_tuner_popover(img, icon_rel_pos=self._tuner_rel_pos)
        self._tuner_last_detect_at = time.monotonic()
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
        if was_open != self._tuner_open:
            print(f"[Tuner] state changed: {was_open} -> {self._tuner_open}")
            self._notify_tuner_state_change()
        return self._tuner_open

    def capture_tuner_jpeg(self, quality: int = config.STREAM_JPEG_QUALITY) -> Optional[bytes]:
        """Capture only the cropped tuner popover region; auto-closes if popover disappears."""
        hwnd = self.find_stadium_hwnd()
        main_rect = self._get_main_target_rect(hwnd)
        if not hwnd or not main_rect:
            if self._tuner_open:
                self._tuner_open = False
                self._tuner_rect = None
                self._notify_tuner_state_change()
            return None

        now = time.monotonic()
        need_detect = self._tuner_rect is None or (now - self._tuner_last_detect_at) >= 0.45
        if need_detect:
            img = self._capture_mss_pil(main_rect)
            if img is None:
                return None
            self._tuner_last_detect_at = now
            found = detect_tuner_popover(img, icon_rel_pos=self._tuner_rel_pos)
            if found is not None:
                fl, ft, fw, fh = found
                self._tuner_rect = (main_rect[0] + fl, main_rect[1] + ft, fw, fh)
                self._tuner_miss_count = 0
                crop = img.crop((fl, ft, fl + fw, ft + fh))
                buf = io.BytesIO()
                crop.save(buf, format="JPEG", quality=quality, optimize=False)
                return buf.getvalue()

            if now >= self._tuner_grace_until:
                self._tuner_miss_count += 1
                if self._tuner_miss_count >= 3 and self._tuner_open:
                    self._tuner_open = False
                    self._tuner_rect = None
                    self._tuner_miss_count = 0
                    print("[Tuner] popover closed externally")
                    self._notify_tuner_state_change()
                    return None
            if self._tuner_rect is not None:
                return self._capture_mss(self._tuner_rect, quality)
            return None

        return self._capture_mss(self._tuner_rect, quality)

    def capture_jpeg(self, quality: int = config.STREAM_JPEG_QUALITY) -> Optional[bytes]:
        """Capture the active target region (main window, popup menu, or aux dialog)."""
        info = self._find_target_info()
        if not info:
            return None
        label, hwnd, rect = info
        self._log_target_change(label, rect)

        if config.CAPTURE_USE_PRINT_WINDOW and label == "main" and hwnd:
            data = self._capture_print_window(hwnd, rect[2], rect[3], quality)
            if data is not None:
                return data

        return self._capture_mss(rect, quality)

    def stop_stadium(self, timeout: float = 5.0) -> bool:
        """Terminate running Helix Stadium Native (SAVIHost) processes."""
        target_exe = config.STADIUM_EXE_NAME.lower()
        procs = []
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                name = proc.info.get("name")
                if name and name.lower() == target_exe:
                    proc.terminate()
                    procs.append(proc)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        if not procs:
            self._tuner_rel_pos = None
            self._tuner_open = False
            self._tuner_rect = None
            self._reset_aligned_state()
            return True
        _, alive = psutil.wait_procs(procs, timeout=timeout)
        for proc in alive:
            try:
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if alive:
            psutil.wait_procs(alive, timeout=2.0)
        self._tuner_rel_pos = None
        self._tuner_open = False
        self._tuner_rect = None
        self._reset_aligned_state()
        print("[SAVIHost] stopped")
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
        """Bring target window (SAVIHost or active aux dialog) forward without closing popups/dialogs."""
        hwnd = target_hwnd if target_hwnd is not None else self.find_stadium_hwnd()
        if not hwnd:
            return False
        try:
            fg = win32gui.GetForegroundWindow()
            if fg == hwnd:
                return True
            if fg:
                _, fg_pid = win32process.GetWindowThreadProcessId(fg)
                _, target_pid = win32process.GetWindowThreadProcessId(hwnd)
                if fg_pid == target_pid:
                    # Keep popup menus and modal dialogs (e.g. Devices -> Wave/MIDI) open
                    return True
                # Never yank focus away from an open external control panel (e.g., ZOOM UAC-2)
                if target_hwnd is None and fg_pid in self._get_pids_by_names(config.AUX_DIALOG_EXE_NAMES):
                    return True
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                time.sleep(0.1)

            # Fast path: direct foreground request
            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass

            if win32gui.GetForegroundWindow() == hwnd:
                return True

            # Fallback 1: attach thread input to current foreground thread to satisfy Win32 focus lock
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            cur_tid = kernel32.GetCurrentThreadId()
            fg_hwnd = win32gui.GetForegroundWindow()
            fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
            attached = False
            try:
                if fg_tid and fg_tid != cur_tid:
                    attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
                win32gui.BringWindowToTop(hwnd)
                win32gui.SetForegroundWindow(hwnd)
            except Exception as exc:
                print(f"[Window] AttachThreadInput activate failed: {exc}")
            finally:
                if attached:
                    user32.AttachThreadInput(fg_tid, cur_tid, False)

            if win32gui.GetForegroundWindow() == hwnd:
                return True

            # Fallback 2: raise Z-order physically (TOPMOST -> NOTOPMOST) so mss/SendInput hit SAVIHost
            z_ok = False
            try:
                flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
                win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
                win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)
                z_ok = True
                win32gui.SetForegroundWindow(hwnd)
            except Exception as exc:
                print(f"[Window] Z-order raise fallback failed: {exc}")

            if win32gui.GetForegroundWindow() == hwnd:
                return True
            if z_ok:
                print("[Window] warning: focus lock prevented SetForegroundWindow; raised Z-order only")
                return True
            print("[Window] warning: SAVIHost did not acquire foreground focus")
            return False
        except Exception as exc:
            print(f"[Window] activate error: {exc}")
            return False

    def activate_stadium(self) -> bool:
        """Public wrapper to bring SAVIHost forward when entering remote view."""
        return self._activate_stadium()

    def pointer_down(self, nx: float, ny: float, target: str = "remote") -> bool:
        """Move cursor to normalized position and press left mouse button."""
        with self._input_lock:
            if target == "tuner":
                focus_hwnd = self.find_stadium_hwnd()
                rect = self._tuner_rect
                if rect is None:
                    if self.refresh_tuner_state():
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

    def click_normalized(self, nx: float, ny: float, hold_sec: float = 0.03, main_only: bool = False) -> bool:
        """Perform a left-click at normalized target coordinates."""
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
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTDOWN)
            time.sleep(hold_sec)
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTUP)
            self._is_dragging = False
            self._drag_target_rect = None
            self._last_abs_pos = (abs_x, abs_y)
            return True

    def click_tuner(self) -> bool:
        """Click the tuner button using the detected position (or fallback to config)."""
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
            self._tuner_open = False
            self._tuner_rect = None
            return False

        if not self.is_aligned(hwnd):
            print("[Tuner] window not aligned; aligning before tuner toggle")
            self.align_stadium_window(hwnd)
            hwnd = self.find_stadium_hwnd()

        main_rect = self._get_main_target_rect(hwnd)
        if not hwnd or not main_rect:
            self._tuner_open = False
            self._tuner_rect = None
            return False

        was_open = self._tuner_open
        before_img = self._capture_mss_pil(main_rect)
        if before_img is not None:
            was_open = detect_tuner_popover(before_img, icon_rel_pos=self._tuner_rel_pos) is not None

        if not self.click_tuner():
            return self._tuner_open

        # Poll briefly until UI reflects the toggled popover state
        desired_open = not was_open
        detected: Optional[Tuple[int, int, int, int]] = None
        for _ in range(4):
            time.sleep(0.14)
            img = self._capture_mss_pil(main_rect)
            if img is None:
                continue
            detected = detect_tuner_popover(img, icon_rel_pos=self._tuner_rel_pos)
            is_open_now = detected is not None
            if is_open_now == desired_open:
                break

        self._tuner_last_detect_at = time.monotonic()
        self._tuner_miss_count = 0
        if detected is not None:
            fl, ft, fw, fh = detected
            self._tuner_rect = (main_rect[0] + fl, main_rect[1] + ft, fw, fh)
            self._tuner_open = True
            self._tuner_grace_until = time.monotonic() + 0.5
            print(f"[Tuner] toggled: {was_open} -> True ({fw}x{fh})")
        else:
            self._tuner_rect = None
            self._tuner_open = False
            self._tuner_grace_until = 0.0
            print(f"[Tuner] toggled: {was_open} -> False")

        self._notify_tuner_state_change()
        return self._tuner_open

    def right_click_normalized(self, nx: float, ny: float, hold_sec: float = 0.04) -> bool:
        """Perform a right-click at normalized target coordinates (opens SAVIHost popup menu)."""
        with self._input_lock:
            info = self._find_target_info()
            if not info:
                return False
            label, focus_hwnd, rect = info
            self._log_target_change(label, rect)
            self._activate_stadium(target_hwnd=focus_hwnd)
            time.sleep(0.05)
            abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_RIGHTDOWN)
            time.sleep(hold_sec)
            _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_RIGHTUP)
            self._is_dragging = False
            self._drag_target_rect = None
            self._last_abs_pos = (abs_x, abs_y)
            return True

    def shift_click_normalized(self, nx: float, ny: float, hold_sec: float = 0.04) -> bool:
        """Perform a Shift+left-click at normalized target coordinates (e.g., snapshot assignment)."""
        with self._input_lock:
            info = self._find_target_info()
            if not info:
                return False
            label, focus_hwnd, rect = info
            self._log_target_change(label, rect)
            self._activate_stadium(target_hwnd=focus_hwnd)
            time.sleep(0.05)
            abs_x, abs_y = normalized_to_virtual_desktop(nx, ny, rect, get_virtual_screen())
            _send_key_input(VK_SHIFT, key_up=False)
            try:
                time.sleep(0.02)
                _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_MOVE)
                _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTDOWN)
                time.sleep(hold_sec)
                _send_mouse_input(abs_x, abs_y, MOUSEEVENTF_LEFTUP)
                time.sleep(0.02)
            finally:
                _send_key_input(VK_SHIFT, key_up=True)
            self._is_dragging = False
            self._drag_target_rect = None
            self._last_abs_pos = (abs_x, abs_y)
            return True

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
