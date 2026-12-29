import asyncio
import os
import sys
import tempfile
import unittest

from aiohttp.test_utils import AioHTTPTestCase

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from midi_handler import MidiHandler
from presets_manager import PresetsManager
from songs_manager import DEFAULT_SCROLL_SPEED, SongsManager
from web_server import STATIC_FILES, WebServer


class FakeWindowManager:
    def __init__(self) -> None:
        self.capture_calls = 0
        self.tuner_capture_calls = 0
        self.pointer_events = []
        self.right_clicks = []
        self.shift_clicks = []
        self.double_clicks = []
        self.remote_mode = "app"
        self.opened_browser = False
        self.tuner_open = False
        self.aligned = False
        self.activated = False
        self.restarted = False
        self.text_inputs = []
        self.key_inputs = []
        self.audio_calls = []
        self.cached_size_calls = 0
        self.window_size_calls = 0
        self.fx_bank_path = None
        self.events = []
        self.save_bank_ok = True

    def get_fx_bank_path(self):
        return self.fx_bank_path

    def save_bank(self):
        self.events.append("save_bank")
        if not self.save_bank_ok or not self.fx_bank_path:
            return {"ok": False, "path": self.fx_bank_path, "error": "failed"}
        with open(self.fx_bank_path, "wb") as f:
            f.write(b"SAVED_PRESET_DATA")
        return {"ok": True, "path": self.fx_bank_path, "size": 17, "method": "wm_command"}

    def stop_stadium(self):
        self.events.append("stop_stadium")
        return True

    def start_loopmidi(self):
        self.events.append("start_loopmidi")
        return True

    def start_and_align_stadium(self):
        self.events.append("start_and_align_stadium")
        return True

    def get_window_size(self):
        self.window_size_calls += 1
        return {"width": 875, "height": 975}

    def get_cached_target_size(self):
        self.cached_size_calls += 1
        return {"width": 875, "height": 975}

    def get_audio_status(self, force_refresh=False, cache_ttl=5.0):
        self.audio_calls.append((force_refresh, cache_ttl))
        return True

    def is_stadium_running(self):
        return True

    def activate_stadium(self):
        self.activated = True
        return True

    def restart_stadium(self):
        self.restarted = True
        return True

    def right_click_normalized(self, x, y):
        self.right_clicks.append((x, y))
        return True

    def shift_click_normalized(self, x, y):
        self.shift_clicks.append((x, y))
        return True

    def double_click_normalized(self, x, y):
        self.double_clicks.append((x, y))
        return True

    def get_remote_mode(self):
        return self.remote_mode

    def set_remote_mode(self, mode):
        self.remote_mode = "desktop" if str(mode).lower() == "desktop" else "app"
        return self.remote_mode

    def open_effect_browser(self):
        self.opened_browser = True
        return True

    def get_remote_target_kind(self):
        return "desktop" if self.remote_mode == "desktop" else "main"

    def is_tuner_open(self):
        return self.tuner_open

    def get_tuner_rect_size(self):
        return {"width": 640, "height": 400} if self.tuner_open else None

    def refresh_tuner_state(self):
        return self.tuner_open

    def toggle_tuner(self):
        self.tuner_open = not self.tuner_open
        return self.tuner_open

    def capture_jpeg(self):
        self.capture_calls += 1
        return b"\xff\xd8\xff\xe0FAKEJPEG"

    def capture_tuner_jpeg(self):
        self.tuner_capture_calls += 1
        return b"\xff\xd8\xff\xe0FAKETUNER"

    def pointer_down(self, x, y, target="remote"):
        self.pointer_events.append(("down", x, y, target))
        return True

    def pointer_move(self, x, y):
        self.pointer_events.append(("move", x, y))
        return True

    def pointer_up(self, x, y):
        self.pointer_events.append(("up", x, y))
        return True

    def release_if_pressed(self):
        self.pointer_events.append(("release",))

    def align_stadium_window(self):
        self.aligned = True
        return True

    def send_text(self, text):
        self.text_inputs.append(text)
        return len(text)

    def send_key(self, key):
        self.key_inputs.append(key)
        return True


class TestWebServer(AioHTTPTestCase):
    async def get_application(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.fake_wm = FakeWindowManager()
        self.fake_wm.fx_bank_path = os.path.join(self._tmpdir.name, "Default.vstpreset")
        with open(self.fake_wm.fx_bank_path, "wb") as f:
            f.write(b"INITIAL_BANK")
        self.midi = MidiHandler()
        self.songs = SongsManager(os.path.join(self._tmpdir.name, "songs"))
        presets_dir = os.path.join(self._tmpdir.name, "presets")
        self.presets = PresetsManager(
            presets_dir,
            os.path.join(presets_dir, ".state.json"),
            fx_bank_getter=self.fake_wm.get_fx_bank_path,
        )
        self.web_server = WebServer(
            window_manager=self.fake_wm,
            midi_handler=self.midi,
            songs_manager=self.songs,
            presets_manager=self.presets,
        )
        return self.web_server.app

    async def asyncTearDown(self):
        if self.web_server._stream_task:
            self.web_server._stream_task.cancel()
            try:
                await self.web_server._stream_task
            except asyncio.CancelledError:
                pass
        await super().asyncTearDown()
        self._tmpdir.cleanup()

    async def test_index_and_songs_api(self) -> None:
        resp = await self.client.get("/")
        self.assertEqual(resp.status, 200)
        text = await resp.text()
        self.assertIn("Helix Stadium Control", text)

        resp = await self.client.post(
            "/api/songs",
            json={"title": "Live Song", "artist": "Me", "speed": 14, "body": "[Am]Hello"},
        )
        self.assertEqual(resp.status, 201)
        song_id = (await resp.json())["song"]["id"]

        resp = await self.client.get(f"/api/songs/{song_id}")
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.json())["song"]["speed"], 14.0)

        resp = await self.client.delete(f"/api/songs/{song_id}")
        self.assertEqual(resp.status, 200)

    async def test_ws_streaming_only_on_remote_tab_and_pointer(self) -> None:
        self.web_server._stream_task = asyncio.create_task(self.web_server._stream_loop())

        async with self.client.ws_connect("/ws") as ws:
            init_msg = await ws.receive_json()
            self.assertEqual(init_msg["type"], "state")
            self.assertIn("midi_input_ok", init_msg)
            self.assertIn("midi_output_ok", init_msg)
            self.assertEqual(init_msg["remote_target"], "main")
            self.assertTrue(init_msg["audio_ok"])
            await asyncio.sleep(0.12)
            # Live tab by default -> zero captures
            self.assertEqual(self.fake_wm.capture_calls, 0)

            await ws.send_json({"type": "set_tab", "tab": "remote"})
            got_frame = False
            for _ in range(10):
                msg = await ws.receive()
                if msg.data == b"\xff\xd8\xff\xe0FAKEJPEG":
                    got_frame = True
                    break
            self.assertTrue(got_frame)
            self.assertTrue(self.fake_wm.activated)
            self.assertGreater(self.fake_wm.capture_calls, 0)

            await ws.send_json({"type": "pointer_down", "x": 0.25, "y": 0.75})
            await ws.send_json({"type": "pointer_move", "x": 0.30, "y": 0.70})
            await ws.send_json({"type": "pointer_up", "x": 0.30, "y": 0.70})
            await ws.send_json({"type": "right_click", "x": 0.40, "y": 0.50})
            await ws.send_json({"type": "shift_click", "x": 0.60, "y": 0.45})
            await ws.send_json({"type": "open_effect_browser"})
            await ws.send_json({"type": "restart_stadium"})
            await ws.send_json({"type": "output_level", "value": 88})
            await ws.send_json({"type": "set_tab", "tab": "live"})
            await asyncio.sleep(0.15)

            self.assertEqual(self.midi.output_level, 88)
            self.assertEqual(
                self.fake_wm.pointer_events,
                [("down", 0.25, 0.75, "remote"), ("move", 0.30, 0.70), ("up", 0.30, 0.70)],
            )
            self.assertEqual(self.fake_wm.right_clicks, [(0.40, 0.50)])
            self.assertEqual(self.fake_wm.shift_clicks, [(0.60, 0.45)])
            self.assertTrue(self.fake_wm.opened_browser)
            self.assertTrue(self.fake_wm.restarted)
            calls_after_live = self.fake_wm.capture_calls
            await asyncio.sleep(0.15)
            self.assertEqual(self.fake_wm.capture_calls, calls_after_live)

            # Live tab tuner toggle streams cropped tuner JPEG and accepts target="tuner" taps
            await ws.send_json({"type": "toggle_tuner"})
            got_tuner = False
            for _ in range(15):
                msg = await ws.receive()
                if msg.data == b"\xff\xd8\xff\xe0FAKETUNER":
                    got_tuner = True
                    break
            self.assertTrue(got_tuner)
            self.assertTrue(self.fake_wm.tuner_open)
            await ws.send_json({"type": "pointer_down", "x": 0.90, "y": 0.85, "target": "tuner"})
            await ws.send_json({"type": "pointer_up", "x": 0.90, "y": 0.85})
            await ws.send_json({"type": "toggle_tuner"})
            await asyncio.sleep(0.1)
            self.assertFalse(self.fake_wm.tuner_open)
            self.assertIn(("down", 0.90, 0.85, "tuner"), self.fake_wm.pointer_events)

    async def test_create_song_defaults_to_default_scroll_speed(self) -> None:
        resp = await self.client.post(
            "/api/songs",
            json={"title": "Default Speed Song", "body": "[C]Test"},
        )
        self.assertEqual(resp.status, 201)
        song = (await resp.json())["song"]
        self.assertEqual(song["speed"], DEFAULT_SCROLL_SPEED)

    async def test_static_files_all_served_no_store(self) -> None:
        for filename, _content_type in STATIC_FILES:
            resp = await self.client.get(f"/{filename}")
            self.assertEqual(resp.status, 200, msg=f"Missing static route for {filename}")
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")

    async def test_malformed_json_and_ws_inputs_handled_safely(self) -> None:
        resp = await self.client.post("/api/songs", data="[1, 2, 3]", headers={"Content-Type": "application/json"})
        self.assertEqual(resp.status, 400)

        async with self.client.ws_connect("/ws") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "pointer_down", "x": "bad", "y": None})
            await ws.send_json({"type": "output_level", "value": True})
            await ws.send_json({"type": "set_tab", "tab": "live"})
            reply = await ws.receive_json()
            self.assertEqual(reply["type"], "state")
            self.assertEqual(self.fake_wm.pointer_events, [])
            self.assertEqual(self.midi.output_level, 100)

    async def test_stream_loop_survives_capture_exception(self) -> None:
        attempts = {"count": 0}

        def flaky_capture():
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("transient capture failure")
            return b"\xff\xd8\xff\xe0RECOVERED"

        self.fake_wm.capture_jpeg = flaky_capture
        self.web_server._stream_task = asyncio.create_task(self.web_server._stream_loop())

        async with self.client.ws_connect("/ws") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "set_tab", "tab": "remote"})
            got_frame = False
            for _ in range(15):
                msg = await ws.receive()
                if msg.data == b"\xff\xd8\xff\xe0RECOVERED":
                    got_frame = True
                    break
            self.assertTrue(got_frame)
            self.assertGreaterEqual(attempts["count"], 2)

    async def test_ws_text_and_key_input_messages(self) -> None:
        async with self.client.ws_connect("/ws") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "text_input", "text": "Preset_01"})
            await ws.send_json({"type": "key_input", "key": "backspace"})
            await ws.send_json({"type": "key_input", "key": "enter"})
            await ws.send_json({"type": "key_input", "key": "win"})
            await ws.send_json({"type": "key_input", "key": "alt+tab"})
            await ws.send_json({"type": "key_input", "key": "ctrl+c"})
            await ws.send_json({"type": "key_input", "key": "unsupported_key"})  # unsupported -> ignored
            await ws.send_json({"type": "text_input", "text": 123})  # non-string -> ignored
            await ws.send_json({"type": "set_tab", "tab": "live"})
            await ws.receive_json()

        self.assertEqual(self.fake_wm.text_inputs, ["Preset_01"])
        self.assertEqual(self.fake_wm.key_inputs, ["backspace", "enter", "win", "alt+tab", "ctrl+c"])

    async def test_ws_desktop_mode_and_double_click(self) -> None:
        async with self.client.ws_connect("/ws") as ws:
            init = await ws.receive_json()
            self.assertEqual(init["remote_mode"], "app")

            # Switch to desktop mode -> should NOT activate stadium
            self.fake_wm.activated = False
            await ws.send_json({"type": "set_remote_mode", "mode": "desktop"})
            st = await ws.receive_json()
            self.assertEqual(st["remote_mode"], "desktop")
            self.assertEqual(st["remote_target"], "desktop")
            self.assertFalse(self.fake_wm.activated)

            # Entering remote tab while already in desktop mode -> must NOT activate stadium
            await ws.send_json({"type": "set_tab", "tab": "remote"})
            await ws.receive_json()
            self.assertFalse(self.fake_wm.activated)

            # Double-click forwarded cleanly
            await ws.send_json({"type": "double_click", "x": 0.35, "y": 0.45})
            # align_window ignored in desktop mode
            await ws.send_json({"type": "align_window"})
            await ws.receive_json()
            self.assertEqual(self.fake_wm.double_clicks, [(0.35, 0.45)])
            self.assertFalse(self.fake_wm.aligned)

            # Switching back to app mode while on remote tab re-activates stadium
            await ws.send_json({"type": "set_remote_mode", "mode": "app"})
            st2 = await ws.receive_json()
            self.assertEqual(st2["remote_mode"], "app")
            self.assertTrue(self.fake_wm.activated)

    async def test_output_level_and_toggle_tuner_use_cached_audio_and_window(self) -> None:
        async with self.client.ws_connect("/ws") as ws1:
            await ws1.receive_json()  # initial state
            async with self.client.ws_connect("/ws") as ws2:
                await ws2.receive_json()  # initial state
                self.fake_wm.audio_calls.clear()
                self.fake_wm.cached_size_calls = 0
                self.fake_wm.window_size_calls = 0

                await ws1.send_json({"type": "output_level", "value": 88})
                state = await ws2.receive_json()
                self.assertEqual(state["output_level"], 88)
                self.assertEqual(self.fake_wm.audio_calls[-1], (False, float("inf")))
                self.assertEqual(self.fake_wm.window_size_calls, 0)
                self.assertGreaterEqual(self.fake_wm.cached_size_calls, 1)

                self.fake_wm.audio_calls.clear()
                await ws1.send_json({"type": "toggle_tuner"})
                tstate = await ws1.receive_json()
                self.assertTrue(tstate["tuner_open"])
                self.assertEqual(self.fake_wm.audio_calls[-1], (False, float("inf")))
                self.assertEqual(self.fake_wm.window_size_calls, 0)

    async def test_presets_api_save_overwrite_load_and_delete(self) -> None:
        # 1. Quick save updates FX_Bank and state
        resp = await self.client.post("/api/presets/save")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        self.assertIsNotNone(data["state"]["last_saved_at"])

        # 2. Save As (Japanese name) creates backup in presets/
        resp = await self.client.post("/api/presets/save-as", json={"name": "桜のあと"})
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["name"], "桜のあと")
        self.assertEqual(data["state"]["current_name"], "桜のあと")

        # 3. Duplicate name without overwrite returns 409 conflict without triggering Save Bank again
        self.fake_wm.events.clear()
        resp = await self.client.post("/api/presets/save-as", json={"name": "桜のあと", "overwrite": False})
        self.assertEqual(resp.status, 409)
        conflict = await resp.json()
        self.assertTrue(conflict["exists"])
        self.assertEqual(self.fake_wm.events, [])

        # 4. Overwrite succeeds
        resp = await self.client.post("/api/presets/save-as", json={"name": "桜のあと", "overwrite": True})
        self.assertEqual(resp.status, 200)

        # 5. Load stops SAVIHost before copying, then relaunches & aligns
        self.fake_wm.events.clear()
        resp = await self.client.post("/api/presets/load", json={"name": "桜のあと"})
        self.assertEqual(resp.status, 200)
        self.assertEqual(
            self.fake_wm.events,
            ["stop_stadium", "start_loopmidi", "start_and_align_stadium"],
        )

        # 6. List shows current preset
        resp = await self.client.get("/api/presets")
        self.assertEqual(resp.status, 200)
        plist = (await resp.json())["presets"]
        self.assertEqual(len(plist), 1)
        self.assertTrue(plist[0]["is_current"])

        # 7. Delete removes preset and resets active name to Default
        resp = await self.client.delete("/api/presets/桜のあと")
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.json())["state"]["current_name"], "Default")


if __name__ == "__main__":
    unittest.main()
