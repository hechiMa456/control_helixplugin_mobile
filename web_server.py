"""aiohttp HTTP + WebSocket server for smartphone PWA UI and on-demand window streaming."""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Dict, Optional, Set

from aiohttp import WSMsgType, web

import config
from midi_handler import MidiHandler
from songs_manager import SongsManager, sanitize_song_id
from window_manager import WindowManager


class WebServer:
    """Serves the 2-tab PWA, song CRUD API, and on-demand remote stream/control WebSocket."""

    def __init__(
        self,
        window_manager: WindowManager,
        midi_handler: MidiHandler,
        songs_manager: SongsManager,
        web_dir: str = config.WEB_DIR,
    ) -> None:
        self.window_manager = window_manager
        self.midi_handler = midi_handler
        self.songs_manager = songs_manager
        self.web_dir = os.path.abspath(web_dir)

        self._clients: Dict[web.WebSocketResponse, str] = {}
        self._dragging_clients: Set[web.WebSocketResponse] = set()
        self._stream_active_event = asyncio.Event()
        self._stream_task: Optional[asyncio.Task] = None
        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None
        self._restarting = False
        self._last_remote_target = ""

        self.app = self._build_app()

    def _build_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._handle_index)
        app.router.add_get("/index.html", self._handle_index)
        app.router.add_get("/manifest.json", self._handle_static_file("manifest.json", "application/manifest+json"))
        app.router.add_get("/sw.js", self._handle_static_file("sw.js", "application/javascript"))
        app.router.add_get("/icon.svg", self._handle_static_file("icon.svg", "image/svg+xml"))
        app.router.add_get("/style.css", self._handle_static_file("style.css", "text/css"))
        app.router.add_get("/app.js", self._handle_static_file("app.js", "application/javascript"))
        app.router.add_get("/live_tab.js", self._handle_static_file("live_tab.js", "application/javascript"))
        app.router.add_get("/remote_tab.js", self._handle_static_file("remote_tab.js", "application/javascript"))

        app.router.add_get("/api/status", self._handle_status)
        app.router.add_get("/api/songs", self._handle_list_songs)
        app.router.add_get("/api/songs/{song_id}", self._handle_get_song)
        app.router.add_post("/api/songs", self._handle_create_song)
        app.router.add_put("/api/songs/{song_id}", self._handle_update_song)
        app.router.add_delete("/api/songs/{song_id}", self._handle_delete_song)

        app.router.add_get("/ws", self._handle_ws)
        return app

    def _handle_static_file(self, filename: str, content_type: str):
        async def _handler(_request: web.Request) -> web.Response:
            path = os.path.join(self.web_dir, filename)
            if not os.path.isfile(path):
                raise web.HTTPNotFound()
            with open(path, "rb") as f:
                data = f.read()
            return web.Response(
                body=data,
                content_type=content_type,
                charset="utf-8",
                headers={"Cache-Control": "no-store"},
            )

        return _handler

    async def _handle_index(self, _request: web.Request) -> web.Response:
        path = os.path.join(self.web_dir, "index.html")
        if not os.path.isfile(path):
            raise web.HTTPNotFound(text="index.html not found")
        with open(path, "rb") as f:
            data = f.read()
        return web.Response(
            body=data,
            content_type="text/html",
            charset="utf-8",
            headers={"Cache-Control": "no-store"},
        )

    async def _handle_status(self, _request: web.Request) -> web.Response:
        audio_ok = self.window_manager.get_audio_status() if hasattr(self.window_manager, "get_audio_status") else False
        stadium_running = (
            self.window_manager.is_stadium_running()
            if hasattr(self.window_manager, "is_stadium_running")
            else bool(self.window_manager.get_window_size())
        )
        return web.json_response(
            {
                "midi": self.midi_handler.get_status(),
                "audio_ok": audio_ok,
                "stadium_running": stadium_running,
                "window": self.window_manager.get_window_size(),
                "remote_clients": self.remote_client_count,
            }
        )

    async def _handle_list_songs(self, _request: web.Request) -> web.Response:
        return web.json_response({"songs": self.songs_manager.list_songs()})

    async def _handle_get_song(self, request: web.Request) -> web.Response:
        try:
            song_id = sanitize_song_id(request.match_info["song_id"])
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        song = self.songs_manager.get_song(song_id)
        if not song:
            return web.json_response({"error": "Song not found"}, status=404)
        return web.json_response({"song": song})

    async def _handle_create_song(self, request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)
        title = str(payload.get("title") or "").strip()
        if not title:
            return web.json_response({"error": "title is required"}, status=400)
        try:
            raw_id = payload.get("id")
            song = self.songs_manager.save_song(
                song_id=str(raw_id) if raw_id else None,
                title=title,
                artist=str(payload.get("artist") or ""),
                speed=payload.get("speed", 35),
                body=str(payload.get("body") or ""),
            )
            return web.json_response({"song": song}, status=201)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def _handle_update_song(self, request: web.Request) -> web.Response:
        try:
            song_id = sanitize_song_id(request.match_info["song_id"])
            payload = await request.json()
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)

        existing = self.songs_manager.get_song(song_id)
        if not existing:
            return web.json_response({"error": "Song not found"}, status=404)

        title = str(payload.get("title", existing["title"])).strip() or str(existing["title"])
        artist = str(payload.get("artist", existing["artist"]))
        speed = payload.get("speed", existing["speed"])
        body = str(payload.get("body", existing["body"]))
        song = self.songs_manager.save_song(song_id=song_id, title=title, artist=artist, speed=speed, body=body)
        return web.json_response({"song": song})

    async def _handle_delete_song(self, request: web.Request) -> web.Response:
        try:
            song_id = sanitize_song_id(request.match_info["song_id"])
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        deleted = self.songs_manager.delete_song(song_id)
        if not deleted:
            return web.json_response({"error": "Song not found"}, status=404)
        return web.json_response({"deleted": song_id})

    @property
    def remote_client_count(self) -> int:
        return sum(1 for tab in self._clients.values() if tab == "remote")

    @property
    def live_client_count(self) -> int:
        return sum(1 for tab in self._clients.values() if tab == "live")

    def _is_tuner_open(self) -> bool:
        return bool(
            hasattr(self.window_manager, "is_tuner_open")
            and self.window_manager.is_tuner_open()
        )

    def _get_tuner_rect_size(self) -> Optional[dict]:
        if hasattr(self.window_manager, "get_tuner_rect_size"):
            return self.window_manager.get_tuner_rect_size()
        return None

    def _get_remote_target_kind(self) -> str:
        if hasattr(self.window_manager, "get_remote_target_kind"):
            return self.window_manager.get_remote_target_kind() or "main"
        return "main"

    def _update_stream_state(self) -> None:
        if self.remote_client_count > 0 or (self.live_client_count > 0 and self._is_tuner_open()):
            self._stream_active_event.set()
        else:
            self._stream_active_event.clear()

    def _build_state_payload(self) -> dict:
        window_size = self.window_manager.get_window_size()
        audio_ok = self.window_manager.get_audio_status() if hasattr(self.window_manager, "get_audio_status") else False
        stadium_running = (
            self.window_manager.is_stadium_running()
            if hasattr(self.window_manager, "is_stadium_running")
            else bool(window_size)
        )
        return {
            "type": "state",
            "output_level": self.midi_handler.output_level,
            "midi_connected": self.midi_handler.is_connected,
            "midi_input_ok": self.midi_handler.input_connected,
            "midi_output_ok": self.midi_handler.output_connected,
            "audio_ok": audio_ok,
            "stadium_running": stadium_running,
            "restarting": self._restarting,
            "tuner_open": self._is_tuner_open(),
            "tuner_size": self._get_tuner_rect_size(),
            "remote_target": self._get_remote_target_kind(),
            "window": window_size,
        }

    async def broadcast_state(self, exclude: Optional[web.WebSocketResponse] = None) -> None:
        self._update_stream_state()
        await self._broadcast_state(exclude=exclude)

    async def _send_state(self, ws: web.WebSocketResponse) -> None:
        if not ws.closed:
            await ws.send_json(self._build_state_payload())

    async def _broadcast_state(self, exclude: Optional[web.WebSocketResponse] = None) -> None:
        payload = self._build_state_payload()
        for client in list(self._clients.keys()):
            if client is exclude or client.closed:
                continue
            try:
                await client.send_json(payload)
            except Exception:
                pass

    async def _handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20.0)
        await ws.prepare(request)

        self._clients[ws] = "live"
        self._update_stream_state()
        await self._send_state(ws)

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue

                msg_type = data.get("type")
                if msg_type == "set_tab":
                    prev_tab = self._clients.get(ws)
                    tab = "remote" if data.get("tab") == "remote" else "live"
                    self._clients[ws] = tab
                    if tab == "remote" and hasattr(self.window_manager, "activate_stadium"):
                        self.window_manager.activate_stadium()
                    if tab == "live" and prev_tab == "remote" and hasattr(self.window_manager, "refresh_tuner_state"):
                        loop = asyncio.get_running_loop()
                        await loop.run_in_executor(None, self.window_manager.refresh_tuner_state)
                    if tab != "remote" and ws in self._dragging_clients:
                        self._dragging_clients.discard(ws)
                        self.window_manager.release_if_pressed()
                    self._update_stream_state()
                    await self._send_state(ws)

                elif msg_type == "output_level":
                    val = data.get("value")
                    if isinstance(val, (int, float)):
                        self.midi_handler.send_output_level(int(val))
                        await self._broadcast_state(exclude=ws)

                elif msg_type == "pointer_down":
                    x = float(data.get("x", 0.5))
                    y = float(data.get("y", 0.5))
                    target = "tuner" if data.get("target") == "tuner" else "remote"
                    self._dragging_clients.add(ws)
                    if target == "tuner":
                        self.window_manager.pointer_down(x, y, target="tuner")
                    else:
                        self.window_manager.pointer_down(x, y)

                elif msg_type == "pointer_move":
                    if ws in self._dragging_clients:
                        x = float(data.get("x", 0.5))
                        y = float(data.get("y", 0.5))
                        self.window_manager.pointer_move(x, y)

                elif msg_type == "pointer_up":
                    x = float(data.get("x", 0.5))
                    y = float(data.get("y", 0.5))
                    self._dragging_clients.discard(ws)
                    self.window_manager.pointer_up(x, y)

                elif msg_type == "right_click":
                    x = float(data.get("x", 0.5))
                    y = float(data.get("y", 0.5))
                    self._dragging_clients.discard(ws)
                    self.window_manager.right_click_normalized(x, y)

                elif msg_type == "shift_click":
                    x = float(data.get("x", 0.5))
                    y = float(data.get("y", 0.5))
                    self._dragging_clients.discard(ws)
                    if hasattr(self.window_manager, "shift_click_normalized"):
                        self.window_manager.shift_click_normalized(x, y)

                elif msg_type == "open_effect_browser":
                    self._dragging_clients.discard(ws)
                    if hasattr(self.window_manager, "open_effect_browser"):
                        loop = asyncio.get_running_loop()
                        await loop.run_in_executor(None, self.window_manager.open_effect_browser)

                elif msg_type == "toggle_tuner":
                    if hasattr(self.window_manager, "toggle_tuner"):
                        loop = asyncio.get_running_loop()
                        await loop.run_in_executor(None, self.window_manager.toggle_tuner)
                    self._update_stream_state()
                    await self._broadcast_state()

                elif msg_type == "align_window":
                    self.window_manager.align_stadium_window()
                    await self._send_state(ws)

                elif msg_type == "restart_stadium":
                    if not self._restarting and hasattr(self.window_manager, "restart_stadium"):
                        self._restarting = True
                        await self._broadcast_state()
                        loop = asyncio.get_running_loop()
                        try:
                            await loop.run_in_executor(None, self.window_manager.restart_stadium)
                        finally:
                            self._restarting = False
                            await self._broadcast_state()
        finally:
            if ws in self._dragging_clients:
                self._dragging_clients.discard(ws)
                self.window_manager.release_if_pressed()
            self._clients.pop(ws, None)
            self._update_stream_state()

        return ws

    async def _stream_loop(self) -> None:
        """Capture and stream JPEG frames for remote tab clients and live tuner overlays."""
        loop = asyncio.get_running_loop()
        interval = 1.0 / max(1, config.STREAM_FPS)
        in_flight: Set[web.WebSocketResponse] = set()

        async def _send_one(client: web.WebSocketResponse, payload: bytes) -> None:
            try:
                await asyncio.wait_for(client.send_bytes(payload), timeout=0.5)
            except Exception:
                pass
            finally:
                in_flight.discard(client)

        while True:
            await self._stream_active_event.wait()
            t0 = time.monotonic()

            remote_targets = [ws for ws, tab in list(self._clients.items()) if tab == "remote" and not ws.closed]
            tuner_targets = (
                [ws for ws, tab in list(self._clients.items()) if tab == "live" and not ws.closed]
                if self._is_tuner_open() and hasattr(self.window_manager, "capture_tuner_jpeg")
                else []
            )
            if not remote_targets and not tuner_targets:
                self._stream_active_event.clear()
                continue

            send_coros = []
            if remote_targets:
                jpeg_bytes = await loop.run_in_executor(None, self.window_manager.capture_jpeg)
                target_kind = self._get_remote_target_kind()
                if target_kind != self._last_remote_target:
                    self._last_remote_target = target_kind
                    await self._broadcast_state()
                if jpeg_bytes:
                    for ws in remote_targets:
                        if ws in in_flight:
                            continue
                        in_flight.add(ws)
                        send_coros.append(_send_one(ws, jpeg_bytes))

            if tuner_targets:
                tuner_bytes = await loop.run_in_executor(None, self.window_manager.capture_tuner_jpeg)
                if tuner_bytes:
                    for ws in tuner_targets:
                        if ws in in_flight:
                            continue
                        in_flight.add(ws)
                        send_coros.append(_send_one(ws, tuner_bytes))

            if send_coros:
                await asyncio.gather(*send_coros)

            elapsed = time.monotonic() - t0
            sleep_for = max(0.005, interval - elapsed)
            await asyncio.sleep(sleep_for)

    async def start(self, host: str = config.WEB_HOST, port: int = config.WEB_PORT) -> int:
        """Start HTTP/WebSocket server and streaming loop; returns bound port."""
        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host=host, port=port)
        await self._site.start()
        self._stream_task = asyncio.create_task(self._stream_loop())

        bound_port = port
        if self._site._server and self._site._server.sockets:
            bound_port = self._site._server.sockets[0].getsockname()[1]
        print(f"[Web] server listening on http://{host}:{bound_port}")
        return bound_port

    async def stop(self) -> None:
        """Stop streaming loop, close open WebSockets, and tear down aiohttp runner."""
        if self._stream_task:
            self._stream_task.cancel()
            try:
                await self._stream_task
            except asyncio.CancelledError:
                pass
            self._stream_task = None

        for ws in list(self._clients.keys()):
            try:
                await ws.close()
            except Exception:
                pass
        self._clients.clear()
        self._dragging_clients.clear()
        self.window_manager.release_if_pressed()

        if self._runner:
            await self._runner.cleanup()
            self._runner = None
            self._site = None
        print("[Web] server stopped")
