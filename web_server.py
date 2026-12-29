"""aiohttp HTTP + WebSocket server for smartphone PWA UI and on-demand window streaming."""

from __future__ import annotations

import asyncio
import json
import math
import os
import time
from typing import Dict, Optional, Set, Tuple

from aiohttp import WSMsgType, web

import config
from midi_handler import MidiHandler
from presets_manager import PresetsManager, sanitize_preset_name
from songs_manager import DEFAULT_SCROLL_SPEED, SongsManager, sanitize_song_id
from window_manager import WindowManager
from window_ops.win32_input import SUPPORTED_KEYS

STATIC_FILES: Tuple[Tuple[str, str], ...] = (
    ("manifest.json", "application/manifest+json"),
    ("sw.js", "application/javascript"),
    ("icon.svg", "image/svg+xml"),
    ("style.css", "text/css"),
    ("app.js", "application/javascript"),
    ("live_tab.js", "application/javascript"),
    ("chord_renderer.js", "application/javascript"),
    ("tuner_overlay.js", "application/javascript"),
    ("remote_tab.js", "application/javascript"),
    ("presets_ui.js", "application/javascript"),
)


def _parse_norm_xy(data: dict) -> Optional[Tuple[float, float]]:
    """Parse normalized pointer coordinates from a WebSocket payload, or None if invalid."""
    raw_x = data.get("x", 0.5)
    raw_y = data.get("y", 0.5)
    if isinstance(raw_x, bool) or isinstance(raw_y, bool):
        return None
    try:
        x = float(raw_x)
        y = float(raw_y)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return (x, y)


def _is_valid_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


class WebServer:
    """Serves the 2-tab PWA, song CRUD API, and on-demand remote stream/control WebSocket."""

    def __init__(
        self,
        window_manager: WindowManager,
        midi_handler: MidiHandler,
        songs_manager: SongsManager,
        web_dir: str = config.WEB_DIR,
        presets_manager: Optional[PresetsManager] = None,
    ) -> None:
        self.window_manager = window_manager
        self.midi_handler = midi_handler
        self.songs_manager = songs_manager
        self.presets_manager = presets_manager or PresetsManager(
            config.PRESETS_DIR,
            config.PRESET_STATE_FILE,
            fx_bank_getter=getattr(window_manager, "get_fx_bank_path", None),
        )
        self.web_dir = os.path.abspath(web_dir)

        self._clients: Dict[web.WebSocketResponse, str] = {}
        self._dragging_clients: Set[web.WebSocketResponse] = set()
        self._stream_active_event = asyncio.Event()
        self._stream_task: Optional[asyncio.Task] = None
        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None
        self._restarting = False
        self._last_remote_target = ""
        self._last_stadium_running = False

        self.app = self._build_app()

    def _build_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._handle_static_file("index.html", "text/html"))
        app.router.add_get("/index.html", self._handle_static_file("index.html", "text/html"))
        for filename, content_type in STATIC_FILES:
            app.router.add_get(f"/{filename}", self._handle_static_file(filename, content_type))

        app.router.add_get("/api/status", self._handle_status)
        app.router.add_get("/api/songs", self._handle_list_songs)
        app.router.add_get("/api/songs/{song_id}", self._handle_get_song)
        app.router.add_post("/api/songs", self._handle_create_song)
        app.router.add_put("/api/songs/{song_id}", self._handle_update_song)
        app.router.add_delete("/api/songs/{song_id}", self._handle_delete_song)

        app.router.add_get("/api/presets", self._handle_list_presets)
        app.router.add_post("/api/presets/save", self._handle_save_bank)
        app.router.add_post("/api/presets/save-as", self._handle_save_preset_as)
        app.router.add_post("/api/presets/load", self._handle_load_preset)
        app.router.add_delete("/api/presets/{name}", self._handle_delete_preset)

        app.router.add_get("/ws", self._handle_ws)
        return app

    def _handle_static_file(self, filename: str, content_type: str):
        async def _handler(_request: web.Request) -> web.Response:
            path = os.path.join(self.web_dir, filename)
            if not os.path.isfile(path):
                raise web.HTTPNotFound(text=f"{filename} not found")
            with open(path, "rb") as f:
                data = f.read()
            return web.Response(
                body=data,
                content_type=content_type,
                charset="utf-8",
                headers={"Cache-Control": "no-store"},
            )

        return _handler

    async def _handle_status(self, _request: web.Request) -> web.Response:
        loop = asyncio.get_running_loop()
        audio_ok = await loop.run_in_executor(None, self.window_manager.get_audio_status)
        stadium_running = await loop.run_in_executor(None, self.window_manager.is_stadium_running)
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

    async def _parse_json_object(self, request: web.Request) -> Optional[dict]:
        try:
            payload = await request.json()
        except Exception:
            return None
        return payload if isinstance(payload, dict) else None

    async def _handle_create_song(self, request: web.Request) -> web.Response:
        payload = await self._parse_json_object(request)
        if payload is None:
            return web.json_response({"error": "Invalid JSON object"}, status=400)
        title = str(payload.get("title") or "").strip()
        if not title:
            return web.json_response({"error": "title is required"}, status=400)
        try:
            raw_id = payload.get("id")
            song = self.songs_manager.save_song(
                song_id=str(raw_id) if raw_id else None,
                title=title,
                artist=str(payload.get("artist") or ""),
                speed=payload.get("speed", DEFAULT_SCROLL_SPEED),
                body=str(payload.get("body") or ""),
            )
            return web.json_response({"song": song}, status=201)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def _handle_update_song(self, request: web.Request) -> web.Response:
        try:
            song_id = sanitize_song_id(request.match_info["song_id"])
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        payload = await self._parse_json_object(request)
        if payload is None:
            return web.json_response({"error": "Invalid JSON object"}, status=400)

        existing = self.songs_manager.get_song(song_id)
        if not existing:
            return web.json_response({"error": "Song not found"}, status=404)

        title = str(payload.get("title", existing["title"])).strip() or str(existing["title"])
        artist = str(payload.get("artist", existing["artist"]))
        speed = payload.get("speed", existing["speed"])
        body = str(payload.get("body", existing["body"]))
        try:
            song = self.songs_manager.save_song(song_id=song_id, title=title, artist=artist, speed=speed, body=body)
            return web.json_response({"song": song})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def _handle_delete_song(self, request: web.Request) -> web.Response:
        try:
            song_id = sanitize_song_id(request.match_info["song_id"])
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        deleted = self.songs_manager.delete_song(song_id)
        if not deleted:
            return web.json_response({"error": "Song not found"}, status=404)
        return web.json_response({"deleted": song_id})

    async def _handle_list_presets(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "presets": self.presets_manager.list_presets(),
                "state": self.presets_manager.get_state(),
            }
        )

    async def _handle_save_bank(self, _request: web.Request) -> web.Response:
        if self._restarting:
            return web.json_response({"ok": False, "error": "SAVIHost 再起動中です"}, status=409)
        loop = asyncio.get_running_loop()
        res = await loop.run_in_executor(None, self.window_manager.save_bank)
        if not res.get("ok"):
            return web.json_response(res, status=500)
        state = self.presets_manager.mark_quick_saved(res.get("path"))
        await self.broadcast_state(refresh_audio=False, use_cached_window=True)
        return web.json_response({"ok": True, "state": state, "path": res.get("path")})

    async def _handle_save_preset_as(self, request: web.Request) -> web.Response:
        if self._restarting:
            return web.json_response({"ok": False, "error": "SAVIHost 再起動中です"}, status=409)
        payload = await self._parse_json_object(request)
        if payload is None:
            return web.json_response({"ok": False, "error": "Invalid JSON object"}, status=400)
        try:
            name = sanitize_preset_name(str(payload.get("name") or ""))
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        overwrite = bool(payload.get("overwrite", False))

        # Check conflict before triggering Save Bank
        existing_names = {str(item["name"]) for item in self.presets_manager.list_presets()}
        if name in existing_names and not overwrite:
            return web.json_response(
                {
                    "ok": False,
                    "exists": True,
                    "name": name,
                    "error": f"同名の {name}.vstpreset が既に存在します",
                },
                status=409,
            )

        loop = asyncio.get_running_loop()
        save_res = await loop.run_in_executor(None, self.window_manager.save_bank)
        if not save_res.get("ok"):
            return web.json_response(save_res, status=500)

        bank_path = save_res.get("path")
        if not bank_path:
            return web.json_response({"ok": False, "error": "FX_Bank パスが取得できませんでした"}, status=500)

        try:
            res = self.presets_manager.save_as(name, bank_path, overwrite=overwrite)
        except FileExistsError:
            return web.json_response(
                {
                    "ok": False,
                    "exists": True,
                    "name": name,
                    "error": f"同名の {name}.vstpreset が既に存在します",
                },
                status=409,
            )
        except (ValueError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

        await self.broadcast_state(refresh_audio=False, use_cached_window=True)
        return web.json_response({"ok": True, **res})

    async def _handle_load_preset(self, request: web.Request) -> web.Response:
        if self._restarting:
            return web.json_response({"ok": False, "error": "SAVIHost 再起動中です"}, status=409)
        payload = await self._parse_json_object(request)
        if payload is None:
            return web.json_response({"ok": False, "error": "Invalid JSON object"}, status=400)
        try:
            name = sanitize_preset_name(str(payload.get("name") or ""))
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

        bank_path = self.window_manager.get_fx_bank_path()
        if not bank_path:
            return web.json_response({"ok": False, "error": "FX_Bank パスを取得できませんでした"}, status=500)

        existing = {str(item["name"]) for item in self.presets_manager.list_presets()}
        if name not in existing:
            return web.json_response({"ok": False, "error": "プリセットが見つかりません"}, status=404)

        loop = asyncio.get_running_loop()
        self._restarting = True
        await self._broadcast_state(refresh_audio=False, use_cached_window=True)
        try:
            # Stop SAVIHost first so it cannot overwrite FX_Bank on exit
            await loop.run_in_executor(None, self.window_manager.stop_stadium)
            res = self.presets_manager.load_preset(name, bank_path)
            await loop.run_in_executor(None, self.window_manager.start_loopmidi)
            ok = await loop.run_in_executor(None, self.window_manager.start_and_align_stadium)
            if not ok:
                return web.json_response(
                    {"ok": False, "error": "プリセットは反映しましたが、SAVIHost の再起動整列に失敗しました", "state": res["state"]},
                    status=500,
                )
            return web.json_response({"ok": True, **res})
        except (FileNotFoundError, ValueError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        finally:
            self._restarting = False
            await self.broadcast_state()

    async def _handle_delete_preset(self, request: web.Request) -> web.Response:
        try:
            name = sanitize_preset_name(request.match_info["name"])
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        try:
            res = self.presets_manager.delete_preset(name)
        except FileNotFoundError:
            return web.json_response({"ok": False, "error": "プリセットが見つかりません"}, status=404)
        await self.broadcast_state(refresh_audio=False, use_cached_window=True)
        return web.json_response({"ok": True, **res})

    @property
    def remote_client_count(self) -> int:
        return sum(1 for tab in self._clients.values() if tab == "remote")

    @property
    def live_client_count(self) -> int:
        return sum(1 for tab in self._clients.values() if tab == "live")

    def _update_stream_state(self) -> None:
        if self.remote_client_count > 0 or (self.live_client_count > 0 and self.window_manager.is_tuner_open()):
            self._stream_active_event.set()
        else:
            self._stream_active_event.clear()

    async def _build_state_payload(
        self,
        *,
        refresh_audio: bool = True,
        use_cached_window: bool = False,
    ) -> dict:
        loop = asyncio.get_running_loop()
        if refresh_audio:
            audio_ok = await loop.run_in_executor(None, self.window_manager.get_audio_status)
            stadium_running = await loop.run_in_executor(None, self.window_manager.is_stadium_running)
            self._last_stadium_running = bool(stadium_running)
        else:
            audio_ok = self.window_manager.get_audio_status(cache_ttl=float("inf"))
            stadium_running = self._last_stadium_running
        if use_cached_window:
            window_size = self.window_manager.get_cached_target_size() or self.window_manager.get_window_size()
        else:
            window_size = self.window_manager.get_window_size()
        return {
            "type": "state",
            "output_level": self.midi_handler.output_level,
            "midi_connected": self.midi_handler.is_connected,
            "midi_input_ok": self.midi_handler.input_connected,
            "midi_output_ok": self.midi_handler.output_connected,
            "audio_ok": audio_ok,
            "stadium_running": stadium_running,
            "restarting": self._restarting,
            "tuner_open": bool(self.window_manager.is_tuner_open()),
            "tuner_size": self.window_manager.get_tuner_rect_size(),
            "remote_mode": self.window_manager.get_remote_mode(),
            "remote_target": self.window_manager.get_remote_target_kind() or "main",
            "window": window_size,
            "preset": self.presets_manager.get_state(),
        }

    async def broadcast_state(
        self,
        exclude: Optional[web.WebSocketResponse] = None,
        *,
        refresh_audio: bool = True,
        use_cached_window: bool = False,
    ) -> None:
        self._update_stream_state()
        await self._broadcast_state(
            exclude=exclude,
            refresh_audio=refresh_audio,
            use_cached_window=use_cached_window,
        )

    async def _send_state(
        self,
        ws: web.WebSocketResponse,
        *,
        refresh_audio: bool = True,
        use_cached_window: bool = False,
    ) -> None:
        if ws.closed:
            return
        payload = await self._build_state_payload(
            refresh_audio=refresh_audio,
            use_cached_window=use_cached_window,
        )
        if not ws.closed:
            try:
                await ws.send_json(payload)
            except Exception:
                pass

    async def _broadcast_state(
        self,
        exclude: Optional[web.WebSocketResponse] = None,
        *,
        refresh_audio: bool = True,
        use_cached_window: bool = False,
    ) -> None:
        payload = await self._build_state_payload(
            refresh_audio=refresh_audio,
            use_cached_window=use_cached_window,
        )
        for client in list(self._clients.keys()):
            if client is exclude or client.closed:
                continue
            try:
                await client.send_json(payload)
            except Exception:
                pass

    def _release_client_drag(self, ws: web.WebSocketResponse) -> None:
        if ws in self._dragging_clients:
            self._dragging_clients.discard(ws)
            if not self._dragging_clients:
                self.window_manager.release_if_pressed()

    async def _dispatch_ws_message(self, ws: web.WebSocketResponse, data: dict) -> None:
        loop = asyncio.get_running_loop()
        msg_type = data.get("type")

        if msg_type == "set_tab":
            prev_tab = self._clients.get(ws)
            tab = "remote" if data.get("tab") == "remote" else "live"
            self._clients[ws] = tab
            if tab == "remote":
                if self.window_manager.get_remote_mode() == "app":
                    await loop.run_in_executor(None, self.window_manager.activate_stadium)
            elif prev_tab == "remote":
                await loop.run_in_executor(None, self.window_manager.refresh_tuner_state)
            if tab != "remote":
                self._release_client_drag(ws)
            self._update_stream_state()
            await self._send_state(ws)

        elif msg_type == "set_remote_mode":
            mode = "desktop" if data.get("mode") == "desktop" else "app"
            self._release_client_drag(ws)
            self.window_manager.set_remote_mode(mode)
            if mode == "app" and self._clients.get(ws) == "remote":
                await loop.run_in_executor(None, self.window_manager.activate_stadium)
            await self.broadcast_state(refresh_audio=False, use_cached_window=False)

        elif msg_type == "output_level":
            val = data.get("value")
            if _is_valid_number(val):
                self.midi_handler.send_output_level(int(val))
                await self._broadcast_state(exclude=ws, refresh_audio=False, use_cached_window=True)

        elif msg_type == "pointer_down":
            coords = _parse_norm_xy(data)
            if coords is None:
                return
            x, y = coords
            target = "tuner" if data.get("target") == "tuner" else "remote"
            self._dragging_clients.add(ws)
            if target == "tuner":
                self.window_manager.pointer_down(x, y, target="tuner")
            else:
                self.window_manager.pointer_down(x, y)

        elif msg_type == "pointer_move":
            if ws in self._dragging_clients:
                coords = _parse_norm_xy(data)
                if coords is not None:
                    self.window_manager.pointer_move(*coords)

        elif msg_type == "pointer_up":
            coords = _parse_norm_xy(data)
            self._dragging_clients.discard(ws)
            if coords is not None:
                self.window_manager.pointer_up(*coords)
            elif not self._dragging_clients:
                self.window_manager.release_if_pressed()

        elif msg_type == "right_click":
            coords = _parse_norm_xy(data)
            if coords is not None:
                self._dragging_clients.discard(ws)
                self.window_manager.right_click_normalized(*coords)

        elif msg_type == "shift_click":
            coords = _parse_norm_xy(data)
            if coords is not None:
                self._dragging_clients.discard(ws)
                self.window_manager.shift_click_normalized(*coords)

        elif msg_type == "double_click":
            coords = _parse_norm_xy(data)
            if coords is not None:
                self._dragging_clients.discard(ws)
                self.window_manager.double_click_normalized(*coords)

        elif msg_type == "text_input":
            text = data.get("text")
            if isinstance(text, str) and text:
                self.window_manager.send_text(text[:256])

        elif msg_type == "key_input":
            key = data.get("key")
            if isinstance(key, str) and key.lower() in SUPPORTED_KEYS:
                self.window_manager.send_key(key.lower())

        elif msg_type == "open_effect_browser":
            self._dragging_clients.discard(ws)
            await loop.run_in_executor(None, self.window_manager.open_effect_browser)

        elif msg_type == "toggle_tuner":
            await loop.run_in_executor(None, self.window_manager.toggle_tuner)
            await self.broadcast_state(refresh_audio=False, use_cached_window=True)

        elif msg_type == "align_window":
            if self.window_manager.get_remote_mode() == "app":
                await loop.run_in_executor(None, self.window_manager.align_stadium_window)
            await self._send_state(ws)

        elif msg_type == "restart_stadium":
            if not self._restarting:
                self._restarting = True
                await self._broadcast_state()
                try:
                    await loop.run_in_executor(None, self.window_manager.restart_stadium)
                finally:
                    self._restarting = False
                    await self.broadcast_state()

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
                if isinstance(data, dict):
                    await self._dispatch_ws_message(ws, data)
        finally:
            self._release_client_drag(ws)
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
                if self.window_manager.is_tuner_open()
                else []
            )
            if not remote_targets and not tuner_targets:
                self._stream_active_event.clear()
                continue

            send_coros = []
            if remote_targets:
                jpeg_bytes: Optional[bytes] = None
                try:
                    jpeg_bytes = await loop.run_in_executor(None, self.window_manager.capture_jpeg)
                except Exception as exc:
                    print(f"[Stream] remote capture error: {exc}")
                target_kind = self.window_manager.get_remote_target_kind() or "main"
                if target_kind != self._last_remote_target:
                    self._last_remote_target = target_kind
                    await self._broadcast_state(refresh_audio=False, use_cached_window=True)
                if jpeg_bytes:
                    for ws in remote_targets:
                        if ws in in_flight:
                            continue
                        in_flight.add(ws)
                        send_coros.append(_send_one(ws, jpeg_bytes))

            if tuner_targets:
                tuner_bytes: Optional[bytes] = None
                try:
                    tuner_bytes = await loop.run_in_executor(None, self.window_manager.capture_tuner_jpeg)
                except Exception as exc:
                    print(f"[Stream] tuner capture error: {exc}")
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
