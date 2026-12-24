"""Win32 ctypes structures, DPI/monitor geometry helpers, and SendInput wrappers."""

from __future__ import annotations

import ctypes
from ctypes import Structure, Union, c_long, c_size_t, c_ulong, c_ushort, sizeof
from typing import Optional, Tuple

# Win32 SendInput constants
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
KEYEVENTF_UNICODE = 0x0004
VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_ESCAPE = 0x1B
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_DELETE = 0x2E
VK_A = 0x41
VK_C = 0x43
VK_V = 0x56
VK_Z = 0x5A
VK_LWIN = 0x5B

NAMED_VIRTUAL_KEYS = {
    "backspace": VK_BACK,
    "enter": VK_RETURN,
    "tab": VK_TAB,
    "esc": VK_ESCAPE,
    "win": VK_LWIN,
    "delete": VK_DELETE,
    "left": VK_LEFT,
    "up": VK_UP,
    "right": VK_RIGHT,
    "down": VK_DOWN,
}

KEY_COMBOS = {
    "alt+tab": (VK_MENU, VK_TAB),
    "ctrl+c": (VK_CONTROL, VK_C),
    "ctrl+v": (VK_CONTROL, VK_V),
    "ctrl+a": (VK_CONTROL, VK_A),
    "ctrl+z": (VK_CONTROL, VK_Z),
}

SUPPORTED_KEYS = frozenset(NAMED_VIRTUAL_KEYS.keys()) | frozenset(KEY_COMBOS.keys())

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


class MONITORINFO(Structure):
    _fields_ = [
        ("cbSize", c_ulong),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", c_ulong),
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


def get_work_area(hwnd: Optional[int] = None) -> Tuple[int, int, int, int]:
    """Return work area (left, top, right, bottom) of hwnd's monitor (or primary monitor)."""
    if hwnd:
        try:
            monitor_default_to_nearest = 2
            hmon = ctypes.windll.user32.MonitorFromWindow(int(hwnd), monitor_default_to_nearest)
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


def send_mouse_input(abs_x: int, abs_y: int, flags: int) -> None:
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


def send_key_input(vk: int, key_up: bool = False) -> None:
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


def send_unicode_text(text: str) -> int:
    """Send printable ASCII characters via KEYEVENTF_UNICODE (layout-independent)."""
    events: list[INPUT] = []
    sent = 0
    for ch in text:
        code = ord(ch)
        if not (0x20 <= code <= 0x7E):
            continue
        events.append(
            INPUT(
                type=INPUT_KEYBOARD,
                ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0),
            )
        )
        events.append(
            INPUT(
                type=INPUT_KEYBOARD,
                ki=KEYBDINPUT(
                    wVk=0,
                    wScan=code,
                    dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                    time=0,
                    dwExtraInfo=0,
                ),
            )
        )
        sent += 1
    if not events:
        return 0
    arr = (INPUT * len(events))(*events)
    ctypes.windll.user32.SendInput(len(events), arr, sizeof(INPUT))
    return sent


def send_named_key(key: str) -> bool:
    """Send a supported named virtual key or combo (e.g. 'win', 'alt+tab', 'ctrl+c')."""
    k = str(key).lower()
    combo = KEY_COMBOS.get(k)
    if combo is not None:
        mod_vk, main_vk = combo
        send_key_input(mod_vk, key_up=False)
        try:
            send_key_input(main_vk, key_up=False)
            send_key_input(main_vk, key_up=True)
        finally:
            send_key_input(mod_vk, key_up=True)
        return True
    vk = NAMED_VIRTUAL_KEYS.get(k)
    if vk is None:
        return False
    send_key_input(vk, key_up=False)
    send_key_input(vk, key_up=True)
    return True
