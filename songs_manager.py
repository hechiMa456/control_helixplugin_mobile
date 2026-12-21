"""Plain-text song / chord chart storage manager for C:\\EffectSystem\\ControlGUI\\songs."""

from __future__ import annotations

import math
import os
import re
import threading
import time
from typing import Dict, List, Optional

DEFAULT_SCROLL_SPEED = 10.0
MIN_SCROLL_SPEED = 5.0
MAX_SCROLL_SPEED = 20.0

SAMPLE_SONG_CONTENT = """@title: サンプル曲 (ChordWiki形式)
@artist: Demo
@speed: 10

# セクションコメント（# 行）
{ci:Intro / Bass out}
[Am]静かな夜に [G]響く[C]メロディ [|] [F]画面タップで [G]スクロール[C]開始

{soc}
[F]サビは {soc}〜{eoc} で枠表示
[C]もう一回タップで [G]すぐに[C]停止
{eoc}
"""


def sanitize_song_id(raw_id: str) -> str:
    """Validate and normalize a song_id so it maps safely to a single .txt file."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(raw_id or "").strip())
    cleaned = cleaned.strip(" .")
    if cleaned.lower().endswith(".txt"):
        cleaned = cleaned[:-4].strip(" .")
    if not cleaned or cleaned in (".", "..") or "/" in cleaned or "\\" in cleaned:
        raise ValueError("Invalid song id")
    return cleaned[:80]


def _clamp_speed(speed: object) -> float:
    if isinstance(speed, bool):
        return DEFAULT_SCROLL_SPEED
    try:
        val = float(speed)
    except (TypeError, ValueError):
        return DEFAULT_SCROLL_SPEED
    if not math.isfinite(val):
        return DEFAULT_SCROLL_SPEED
    return round(max(MIN_SCROLL_SPEED, min(MAX_SCROLL_SPEED, val)), 1)


def parse_song_text(song_id: str, raw_text: str) -> Dict[str, object]:
    """Parse header metadata (@title, @artist, @speed) and lyric/chord body."""
    lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    title = song_id
    artist = ""
    speed = DEFAULT_SCROLL_SPEED
    body_start = 0

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("@title:"):
            val = stripped[len("@title:") :].strip()
            if val:
                title = val
            body_start = idx + 1
        elif stripped.startswith("@artist:"):
            artist = stripped[len("@artist:") :].strip()
            body_start = idx + 1
        elif stripped.startswith("@speed:"):
            speed = _clamp_speed(stripped[len("@speed:") :].strip())
            body_start = idx + 1
        elif stripped == "" and body_start == idx:
            body_start = idx + 1
            break
        else:
            break

    body = "\n".join(lines[body_start:]).lstrip("\n")
    return {
        "id": song_id,
        "title": title,
        "artist": artist,
        "speed": speed,
        "body": body,
    }


def serialize_song_text(title: str, artist: str, speed: float, body: str) -> str:
    """Serialize song metadata and body into a human-editable plain-text format."""
    clean_title = (title or "Untitled").replace("\r", "").replace("\n", " ").strip()
    clean_artist = (artist or "").replace("\r", "").replace("\n", " ").strip()
    clean_speed = _clamp_speed(speed)
    clean_body = (body or "").replace("\r\n", "\n").replace("\r", "\n").lstrip("\n")

    header = [
        f"@title: {clean_title}",
        f"@artist: {clean_artist}",
        f"@speed: {clean_speed}",
        "",
    ]
    return "\n".join(header) + clean_body


class SongsManager:
    """CRUD manager for plain-text chord/lyric files."""

    def __init__(self, songs_dir: str) -> None:
        self.songs_dir = os.path.abspath(songs_dir)
        self._io_lock = threading.Lock()
        os.makedirs(self.songs_dir, exist_ok=True)
        self.ensure_default_song()

    def ensure_default_song(self) -> None:
        """Create a starter sample song if the songs directory is empty."""
        with self._io_lock:
            existing = [f for f in os.listdir(self.songs_dir) if f.lower().endswith(".txt")]
            if not existing:
                path = os.path.join(self.songs_dir, "01_sample.txt")
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(SAMPLE_SONG_CONTENT)

    def _path_for_id(self, song_id: str) -> str:
        safe_id = sanitize_song_id(song_id)
        path = os.path.abspath(os.path.join(self.songs_dir, f"{safe_id}.txt"))
        if os.path.dirname(path) != self.songs_dir:
            raise ValueError("Invalid song path")
        return path

    def list_songs(self) -> List[Dict[str, object]]:
        """List all songs sorted by title."""
        items: List[Dict[str, object]] = []
        for entry in sorted(os.listdir(self.songs_dir)):
            if not entry.lower().endswith(".txt"):
                continue
            song_id = entry[:-4]
            full_path = os.path.join(self.songs_dir, entry)
            try:
                with open(full_path, "r", encoding="utf-8") as f:
                    parsed = parse_song_text(song_id, f.read())
                items.append(
                    {
                        "id": parsed["id"],
                        "title": parsed["title"],
                        "artist": parsed["artist"],
                        "speed": parsed["speed"],
                        "updated_at": os.path.getmtime(full_path),
                    }
                )
            except Exception as exc:
                print(f"[Songs] skipped unreadable file '{entry}': {exc}")
                continue
        items.sort(key=lambda item: str(item["title"]).lower())
        return items

    def get_song(self, song_id: str) -> Optional[Dict[str, object]]:
        """Load a single song by id."""
        path = self._path_for_id(song_id)
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
        parsed = parse_song_text(sanitize_song_id(song_id), raw)
        parsed["updated_at"] = os.path.getmtime(path)
        return parsed

    def save_song(
        self,
        song_id: Optional[str],
        title: str,
        artist: str = "",
        speed: float = DEFAULT_SCROLL_SPEED,
        body: str = "",
    ) -> Dict[str, object]:
        """Create or update a song file atomically."""
        if song_id:
            safe_id = sanitize_song_id(song_id)
        else:
            base = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", (title or "song").strip()).strip("_.")
            base = base[:40] or "song"
            safe_id = f"{base}_{int(time.time())}"

        path = self._path_for_id(safe_id)
        tmp_path = f"{path}.tmp"
        content = serialize_song_text(title=title, artist=artist, speed=speed, body=body)
        with self._io_lock:
            try:
                with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(content)
                os.replace(tmp_path, path)
            except Exception:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                raise
        return self.get_song(safe_id)  # type: ignore[return-value]

    def delete_song(self, song_id: str) -> bool:
        """Delete a song file by id."""
        path = self._path_for_id(song_id)
        with self._io_lock:
            if not os.path.isfile(path):
                return False
            os.remove(path)
            return True
