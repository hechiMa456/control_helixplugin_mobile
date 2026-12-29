"""Unified entrypoint for ControlGUI V0.0 (SAVIHost + loopMIDI + MIDI Router + aiohttp PWA Server)."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import threading
from logging.handlers import RotatingFileHandler

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import config
from midi_handler import MidiHandler
from presets_manager import PresetsManager
from songs_manager import SongsManager
from web_server import WebServer
from window_manager import WindowManager, enable_dpi_awareness


class _TeeStream:
    """Mirror stdout/stderr to both console and a rotating file logger with timestamps."""

    def __init__(self, stream, logger: logging.Logger, level: int, lock: threading.Lock) -> None:
        self._stream = stream
        self._logger = logger
        self._level = level
        self._lock = lock
        self._buf = ""

    def write(self, data: str) -> int:
        if not data:
            return 0
        with self._lock:
            if self._stream is not None:
                try:
                    self._stream.write(data)
                except Exception:
                    pass
            self._buf += data
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                if line:
                    self._logger.log(self._level, line)
        return len(data)

    def flush(self) -> None:
        with self._lock:
            if self._buf:
                self._logger.log(self._level, self._buf)
                self._buf = ""
            if self._stream is not None:
                try:
                    self._stream.flush()
                except Exception:
                    pass

    def isatty(self) -> bool:
        return bool(self._stream and getattr(self._stream, "isatty", lambda: False)())

    @property
    def encoding(self) -> str:
        return getattr(self._stream, "encoding", "utf-8")


def setup_logging() -> str:
    """Configure rotating timestamped log file under config.LOG_DIR and tee stdout/stderr."""
    os.makedirs(config.LOG_DIR, exist_ok=True)
    logger = logging.getLogger("controlgui")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    if not logger.handlers:
        handler = RotatingFileHandler(
            config.LOG_FILE,
            maxBytes=config.LOG_MAX_BYTES,
            backupCount=config.LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)

    if not isinstance(sys.stdout, _TeeStream):
        lock = threading.Lock()
        sys.stdout = _TeeStream(sys.stdout, logger, logging.INFO, lock)  # type: ignore[assignment]
        sys.stderr = _TeeStream(sys.stderr, logger, logging.ERROR, lock)  # type: ignore[assignment]
    return config.LOG_FILE


async def async_main() -> None:
    enable_dpi_awareness()

    window_manager = WindowManager()
    songs_manager = SongsManager(config.SONGS_DIR)
    presets_manager = PresetsManager(
        config.PRESETS_DIR,
        config.PRESET_STATE_FILE,
        fx_bank_getter=getattr(window_manager, "get_fx_bank_path", None),
    )

    loop = asyncio.get_running_loop()
    shutting_down = False
    bg_tasks: set[asyncio.Task] = set()
    web_server_ref: list[WebServer] = []

    def _trigger_tuner() -> None:
        if not window_manager.toggle_tuner():
            if not window_manager.is_stadium_running():
                print("[Tuner] SAVIHost window not ready for tuner toggle")

    def _trigger_tap_tempo() -> None:
        if not window_manager.click_tap_tempo():
            if not window_manager.is_stadium_running():
                print("[TapTempo] SAVIHost window not ready for tap tempo")

    def _schedule_broadcast() -> None:
        if shutting_down or not web_server_ref or loop.is_closed():
            return
        task = asyncio.create_task(web_server_ref[0].broadcast_state())
        bg_tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            bg_tasks.discard(t)
            if not t.cancelled():
                exc = t.exception()
                if exc is not None:
                    print(f"[Web] broadcast_state error: {exc}")

        task.add_done_callback(_done)

    def _on_status_change() -> None:
        if shutting_down or not web_server_ref or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(_schedule_broadcast)
        except RuntimeError:
            pass

    window_manager.set_tuner_state_callback(_on_status_change)

    midi_handler = MidiHandler(
        on_tuner_trigger=_trigger_tuner,
        on_tap_tempo_trigger=_trigger_tap_tempo,
        on_status_change=_on_status_change,
    )
    web_server = WebServer(
        window_manager=window_manager,
        midi_handler=midi_handler,
        songs_manager=songs_manager,
        presets_manager=presets_manager,
    )
    web_server_ref.append(web_server)

    # 1. Start loopMIDI and wait for MIDI ports + Audio IF before launching SAVIHost
    window_manager.start_loopmidi()
    print(
        f"[Startup] waiting for devices "
        f"(OUT={config.SEARCH_OUTPUT_PORT_NAME}, IN={config.SEARCH_INPUT_PORT_NAME}, "
        f"IF={config.AUDIO_DEVICE_KEYWORD}, timeout={config.DEVICE_WAIT_TIMEOUT}s)..."
    )
    deadline = loop.time() + config.DEVICE_WAIT_TIMEOUT
    out_ok = in_ok = audio_ok = False
    while loop.time() < deadline:
        if not (out_ok and in_ok):
            out_ok, in_ok = await loop.run_in_executor(None, lambda: midi_handler.wait_for_ports(timeout=0.5))
        if not audio_ok:
            audio_ok = await loop.run_in_executor(None, lambda: window_manager.get_audio_status(force_refresh=True))
        if out_ok and in_ok and audio_ok:
            break
        await asyncio.sleep(0.5)
    print(f"[Startup] device check: OUT={out_ok} IN={in_ok} IF={audio_ok}")

    stop_event = asyncio.Event()

    def _request_stop(*_args: object) -> None:
        if not loop.is_closed():
            try:
                loop.call_soon_threadsafe(stop_event.set)
            except RuntimeError:
                pass

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _request_stop)
        except (ValueError, OSError):
            pass

    async def _run_startup_align() -> None:
        await loop.run_in_executor(None, window_manager.start_and_align_stadium)

    try:
        # 2. Start MIDI listener/router and HTTP + WebSocket server without blocking on SAVIHost cold boot
        midi_handler.start()
        await web_server.start(host=config.WEB_HOST, port=config.WEB_PORT)
        print("ControlGUI V0.0 is running. Press Ctrl+C to stop.")

        # 3. Launch and align SAVIHost (Helix Stadium Native) + detect tuner button in background
        print("[Startup] launching/aligning SAVIHost in background...")
        startup_align_task = asyncio.create_task(_run_startup_align())
        bg_tasks.add(startup_align_task)

        def _align_done(t: asyncio.Task) -> None:
            bg_tasks.discard(t)
            if not t.cancelled():
                exc = t.exception()
                if exc is not None:
                    print(f"[Startup] SAVIHost align error: {exc}")

        startup_align_task.add_done_callback(_align_done)

        await stop_event.wait()
    finally:
        shutting_down = True
        window_manager.cancel_pending_align()
        window_manager.set_tuner_state_callback(None)
        midi_handler.stop()
        for task in list(bg_tasks):
            task.cancel()
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)
        await web_server.stop()


def main() -> None:
    log_path = setup_logging()
    print(f"=== ControlGUI V0.0 session started (log: {log_path}) ===")
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        pass
    finally:
        print("ControlGUI V0.0 stopped.")
        if hasattr(sys.stdout, "flush"):
            sys.stdout.flush()
        if hasattr(sys.stderr, "flush"):
            sys.stderr.flush()


if __name__ == "__main__":
    main()
