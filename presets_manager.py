"""VST3 preset (.vstpreset) backup and switching manager for ControlGUI."""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import tempfile
import threading
from typing import Callable, Dict, List, Optional

PRESET_EXT = ".vstpreset"
DEFAULT_PRESET_NAME = "Default"
_INVALID_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_preset_name(raw_name: str) -> str:
    """Validate and normalize a preset display name for safe use as a .vstpreset filename."""
    cleaned = str(raw_name or "").strip()
    if cleaned.lower().endswith(PRESET_EXT):
        cleaned = cleaned[: -len(PRESET_EXT)].strip()
    cleaned = cleaned.strip(" .")
    if not cleaned or cleaned in (".", ".."):
        raise ValueError("プリセット名を入力してください")
    if _INVALID_NAME_RE.search(cleaned):
        raise ValueError('使用できない文字が含まれています（\\ / : * ? " < > |）')
    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        raise ValueError("Windows の予約名は使用できません")
    if len(cleaned) > 80:
        raise ValueError("プリセット名は 80 文字以内にしてください")
    return cleaned


def _atomic_copy(src_path: str, dst_path: str) -> None:
    """Copy src_path to dst_path atomically using a temporary file in the target directory."""
    dst_dir = os.path.dirname(os.path.abspath(dst_path))
    os.makedirs(dst_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".preset_tmp_", suffix=PRESET_EXT, dir=dst_dir)
    os.close(fd)
    try:
        shutil.copy2(src_path, tmp_path)
        os.replace(tmp_path, dst_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


class PresetsManager:
    """Manages named .vstpreset backups under presets/ and tracks active preset metadata."""

    def __init__(
        self,
        presets_dir: str,
        state_file: Optional[str] = None,
        fx_bank_getter: Optional[Callable[[], Optional[str]]] = None,
    ) -> None:
        self.presets_dir = os.path.abspath(presets_dir)
        self.state_file = os.path.abspath(state_file or os.path.join(self.presets_dir, ".state.json"))
        self._fx_bank_getter = fx_bank_getter
        self._lock = threading.Lock()
        self._current_name: str = DEFAULT_PRESET_NAME
        self._last_saved_at: Optional[str] = None
        os.makedirs(self.presets_dir, exist_ok=True)
        self._load_state()

    def _load_state(self) -> None:
        if not os.path.isfile(self.state_file):
            return
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                name = raw.get("current_name")
                if isinstance(name, str) and name.strip():
                    self._current_name = name.strip()[:80]
                saved = raw.get("last_saved_at")
                if isinstance(saved, str) and saved.strip():
                    self._last_saved_at = saved.strip()
        except Exception:
            pass

    def _save_state_locked(self) -> None:
        os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
        payload = json.dumps(
            {
                "current_name": self._current_name,
                "last_saved_at": self._last_saved_at,
            },
            ensure_ascii=False,
            indent=2,
        )
        fd, tmp_path = tempfile.mkstemp(
            prefix=".state_tmp_",
            suffix=".json",
            dir=os.path.dirname(self.state_file),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp_path, self.state_file)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass

    def _resolve_fx_bank(self, explicit_path: Optional[str] = None) -> Optional[str]:
        if explicit_path:
            return os.path.abspath(explicit_path)
        if self._fx_bank_getter is not None:
            try:
                got = self._fx_bank_getter()
                if got:
                    return os.path.abspath(got)
            except Exception:
                return None
        return None

    def _preset_path(self, name: str) -> str:
        safe = sanitize_preset_name(name)
        return os.path.join(self.presets_dir, f"{safe}{PRESET_EXT}")

    def get_state(self) -> Dict[str, object]:
        fx_path = self._resolve_fx_bank()
        fx_mtime: Optional[str] = None
        if fx_path and os.path.isfile(fx_path):
            try:
                fx_mtime = (
                    datetime.datetime.fromtimestamp(os.path.getmtime(fx_path))
                    .astimezone()
                    .isoformat(timespec="seconds")
                )
            except OSError:
                fx_mtime = None
        with self._lock:
            last_saved = self._last_saved_at or fx_mtime
            return {
                "current_name": self._current_name,
                "last_saved_at": last_saved,
                "fx_bank_path": fx_path,
                "fx_bank_name": os.path.basename(fx_path) if fx_path else None,
            }

    def list_presets(self) -> List[Dict[str, object]]:
        os.makedirs(self.presets_dir, exist_ok=True)
        with self._lock:
            current_name = self._current_name
        items: List[Dict[str, object]] = []
        for entry in os.scandir(self.presets_dir):
            if not entry.is_file() or not entry.name.lower().endswith(PRESET_EXT):
                continue
            if entry.name.startswith("."):
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            name = entry.name[: -len(PRESET_EXT)]
            mtime_iso = (
                datetime.datetime.fromtimestamp(st.st_mtime)
                .astimezone()
                .isoformat(timespec="seconds")
            )
            items.append(
                {
                    "name": name,
                    "filename": entry.name,
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                    "mtime_iso": mtime_iso,
                    "is_current": name == current_name,
                }
            )
        items.sort(key=lambda item: float(item["mtime"]), reverse=True)
        return items

    def mark_quick_saved(self, fx_bank_path: Optional[str] = None) -> Dict[str, object]:
        now = _now_iso()
        with self._lock:
            self._last_saved_at = now
            self._save_state_locked()
        return self.get_state()

    def save_as(
        self,
        raw_name: str,
        src_bank_path: str,
        *,
        overwrite: bool = False,
    ) -> Dict[str, object]:
        name = sanitize_preset_name(raw_name)
        src = os.path.abspath(src_bank_path)
        if not os.path.isfile(src):
            raise FileNotFoundError(f"FX_Bank file not found: {src}")
        dst = self._preset_path(name)
        if os.path.exists(dst) and not overwrite:
            raise FileExistsError(name)
        _atomic_copy(src, dst)
        now = _now_iso()
        with self._lock:
            self._current_name = name
            self._last_saved_at = now
            self._save_state_locked()
        return {
            "name": name,
            "filename": os.path.basename(dst),
            "path": dst,
            "state": self.get_state(),
        }

    def load_preset(self, raw_name: str, dst_bank_path: str) -> Dict[str, object]:
        name = sanitize_preset_name(raw_name)
        src = self._preset_path(name)
        if not os.path.isfile(src):
            raise FileNotFoundError(f"Preset not found: {name}")
        dst = os.path.abspath(dst_bank_path)
        _atomic_copy(src, dst)
        with self._lock:
            self._current_name = name
            self._save_state_locked()
        return {
            "name": name,
            "filename": os.path.basename(src),
            "path": dst,
            "state": self.get_state(),
        }

    def delete_preset(self, raw_name: str) -> Dict[str, object]:
        name = sanitize_preset_name(raw_name)
        target = self._preset_path(name)
        if not os.path.isfile(target):
            raise FileNotFoundError(f"Preset not found: {name}")
        os.remove(target)
        with self._lock:
            if self._current_name == name:
                self._current_name = DEFAULT_PRESET_NAME
                self._save_state_locked()
        return {"deleted": name, "state": self.get_state()}
