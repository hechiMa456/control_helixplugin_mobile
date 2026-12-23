"""Process discovery, audio device check, target window lookup, and foreground activation."""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import time
from typing import Dict, Optional, Set, Tuple

import psutil
import win32con
import win32gui
import win32process

import config


_pid_cache_lock = threading.Lock()
_pid_cache: Dict[Tuple[str, ...], Tuple[float, Set[int]]] = {}


def clear_pid_cache() -> None:
    """Clear cached process IDs (e.g., after stopping or restarting SAVIHost)."""
    with _pid_cache_lock:
        _pid_cache.clear()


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


def get_pids_by_names(exe_names: Tuple[str, ...], *, cache_ttl: float = 1.5) -> Set[int]:
    """Return PIDs matching any executable name in exe_names (case-insensitive, short TTL cache)."""
    cache_key = tuple(sorted(n.lower() for n in exe_names))
    if cache_ttl > 0:
        now = time.monotonic()
        with _pid_cache_lock:
            cached = _pid_cache.get(cache_key)
            if cached is not None and (now - cached[0]) < cache_ttl:
                return set(cached[1])

    targets = set(cache_key)
    pids: Set[int] = set()
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = proc.info.get("name")
            if name and name.lower() in targets:
                pids.add(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if cache_ttl > 0:
        with _pid_cache_lock:
            _pid_cache[cache_key] = (time.monotonic(), set(pids))
    return pids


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


def union_rects(rects: list[Tuple[int, int, int, int]]) -> Tuple[int, int, int, int]:
    """Compute union bounding rect in (left, top, width, height) from (l, t, r, b) rects."""
    left = min(r[0] for r in rects)
    top = min(r[1] for r in rects)
    right = max(r[2] for r in rects)
    bottom = max(r[3] for r in rects)
    return (left, top, max(1, right - left), max(1, bottom - top))


def start_loopmidi() -> bool:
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


def launch_stadium_process() -> bool:
    """Launch Helix Stadium Native (SAVIHost)."""
    if not os.path.exists(config.STADIUM_EXE_PATH):
        print(f"[SAVIHost] executable not found: {config.STADIUM_EXE_PATH}")
        return False
    try:
        cwd = os.path.dirname(config.STADIUM_EXE_PATH)
        subprocess.Popen([config.STADIUM_EXE_PATH], cwd=cwd)
        print("[SAVIHost] launched Helix Stadium Native (x64).exe")
        return True
    except Exception as exc:
        print(f"[SAVIHost] launch error: {exc}")
        return False


def stop_stadium_processes(timeout: float = 5.0) -> None:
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
        return
    _, alive = psutil.wait_procs(procs, timeout=timeout)
    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    if alive:
        psutil.wait_procs(alive, timeout=2.0)
    clear_pid_cache()
    print("[SAVIHost] stopped")


def find_stadium_hwnd(pids: Optional[Set[int]] = None) -> Optional[int]:
    """Locate the main visible window handle of Helix Stadium Native (SAVIHost)."""
    if pids is None:
        pids = get_pids_by_names((config.STADIUM_EXE_NAME,))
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


def get_plugin_child_size(hwnd: Optional[int]) -> Optional[Tuple[int, int]]:
    """Return exact (width, height) of the embedded VST3 plugin child window (e.g., XGWINDOW-*)."""
    if not hwnd:
        return None
    found: list[Tuple[int, int]] = []

    def _child_cb(ch: int, _lp: int) -> bool:
        try:
            if not win32gui.IsWindowVisible(ch):
                return True
            cls = win32gui.GetClassName(ch) or ""
            if cls.startswith("XGWINDOW"):
                cl, ct, cr, cb = win32gui.GetClientRect(ch)
                w, h = cr - cl, cb - ct
                if w >= 200 and h >= 200:
                    found.append((w, h))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumChildWindows(hwnd, _child_cb, 0)
    except Exception:
        return None
    return found[0] if found else None


def get_main_target_rect(hwnd: Optional[int]) -> Optional[Tuple[int, int, int, int]]:
    """Return (left, top, width, height) of the main SAVIHost window client/frame region."""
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


def find_target_info(
    stadium_hwnd: Optional[int] = None,
) -> Optional[Tuple[str, Optional[int], Tuple[int, int, int, int]]]:
    """Resolve active remote capture/input target: (label, focus_hwnd, (l, t, w, h)).

    Priority:
    1. External control panel dialogs (e.g., zmuac2audiocp.exe / ZOOM UAC-2 Control Panel)
    2. SAVIHost modal/auxiliary dialogs (#32770, e.g., Devices -> Wave / MIDI) + popups
    3. SAVIHost main window unioned with any open popup menus (#32768)
    4. SAVIHost main window client area
    """
    aux_pids = get_pids_by_names(config.AUX_DIALOG_EXE_NAMES)
    stadium_pids = get_pids_by_names((config.STADIUM_EXE_NAME,))
    if stadium_hwnd is None:
        stadium_hwnd = find_stadium_hwnd(pids=stadium_pids)

    aux_rects: list[Tuple[int, int, int, int]] = []
    aux_hwnds: list[int] = []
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
                    if w >= 60 and ht >= 40 and not aux_hwnds:
                        aux_hwnds.append(h)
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

        win32gui.EnumWindows(_enum_cb, 0)

    if aux_hwnds and aux_rects:
        aux_hwnd = aux_hwnds[0]
        rect = union_rects(aux_rects)
        return (f"aux:{win32gui.GetWindowText(aux_hwnd) or 'control_panel'}", aux_hwnd, rect)

    if stadium_dialogs:
        dlg_hwnd = stadium_dialogs[0][0]
        rects = [r for (_h, r) in stadium_dialogs] + stadium_popups
        rect = union_rects(rects)
        return (f"dialog:{win32gui.GetWindowText(dlg_hwnd) or 'dialog'}", dlg_hwnd, rect)

    main_rect = get_main_target_rect(stadium_hwnd)
    if not main_rect:
        return None

    if stadium_menus:
        ml, mt, mw, mh = main_rect
        rect = union_rects([(ml, mt, ml + mw, mt + mh)] + stadium_menus)
        return ("menu", stadium_hwnd, rect)

    return ("main", stadium_hwnd, main_rect)


def activate_window(hwnd: Optional[int], *, respect_aux_focus: bool = False) -> bool:
    """Bring target window (SAVIHost or active aux dialog) forward without closing popups/dialogs."""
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
            if respect_aux_focus and fg_pid in get_pids_by_names(config.AUX_DIALOG_EXE_NAMES):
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
