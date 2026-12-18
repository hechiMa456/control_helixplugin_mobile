"""Unified entrypoint for ControlGUI V0.0 (SAVIHost + loopMIDI + MIDI Router + aiohttp PWA Server)."""

from __future__ import annotations

import asyncio
import os
import signal
import sys

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import config
from midi_handler import MidiHandler
from songs_manager import SongsManager
from web_server import WebServer
from window_manager import WindowManager, enable_dpi_awareness


async def async_main() -> None:
    enable_dpi_awareness()

    window_manager = WindowManager()
    songs_manager = SongsManager(config.SONGS_DIR)

    def _trigger_tuner() -> None:
        nx, ny = config.TUNER_ICON_REL_POS
        ok = window_manager.click_normalized(nx, ny)
        if not ok:
            print("[Tuner] SAVIHost window not ready for tuner toggle")

    midi_handler = MidiHandler(on_tuner_trigger=_trigger_tuner)
    web_server = WebServer(
        window_manager=window_manager,
        midi_handler=midi_handler,
        songs_manager=songs_manager,
    )

    # 1. Start loopMIDI and SAVIHost (Helix Stadium Native)
    window_manager.start_loopmidi()
    await asyncio.sleep(1.5)
    window_manager.start_and_align_stadium()

    # 2. Start MIDI listener/router
    midi_handler.start()

    # 3. Start HTTP + WebSocket server
    await web_server.start(host=config.WEB_HOST, port=config.WEB_PORT)
    print("ControlGUI V0.0 is running. Press Ctrl+C to stop.")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_stop(*_args: object) -> None:
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_a: loop.call_soon_threadsafe(_request_stop))
        except (ValueError, OSError):
            pass

    try:
        await stop_event.wait()
    finally:
        await web_server.stop()
        midi_handler.stop()


def main() -> None:
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        pass
    print("ControlGUI V0.0 stopped.")


if __name__ == "__main__":
    main()
