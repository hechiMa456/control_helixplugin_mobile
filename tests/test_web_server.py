import asyncio
import os
import sys
import tempfile
import unittest

from aiohttp.test_utils import AioHTTPTestCase

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from midi_handler import MidiHandler
from songs_manager import SongsManager
from web_server import WebServer


class FakeWindowManager:
    def __init__(self) -> None:
        self.capture_calls = 0
        self.pointer_events = []
        self.aligned = False

    def get_window_size(self):
        return {"width": 875, "height": 975}

    def capture_jpeg(self):
        self.capture_calls += 1
        return b"\xff\xd8\xff\xe0FAKEJPEG"

    def pointer_down(self, x, y):
        self.pointer_events.append(("down", x, y))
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


class TestWebServer(AioHTTPTestCase):
    async def get_application(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.fake_wm = FakeWindowManager()
        self.midi = MidiHandler()
        self.songs = SongsManager(self._tmpdir.name)
        self.web_server = WebServer(
            window_manager=self.fake_wm,
            midi_handler=self.midi,
            songs_manager=self.songs,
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
            json={"title": "Live Song", "artist": "Me", "speed": 42, "body": "[Am]Hello"},
        )
        self.assertEqual(resp.status, 201)
        song_id = (await resp.json())["song"]["id"]

        resp = await self.client.get(f"/api/songs/{song_id}")
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.json())["song"]["speed"], 42.0)

        resp = await self.client.delete(f"/api/songs/{song_id}")
        self.assertEqual(resp.status, 200)

    async def test_ws_streaming_only_on_remote_tab_and_pointer(self) -> None:
        self.web_server._stream_task = asyncio.create_task(self.web_server._stream_loop())

        async with self.client.ws_connect("/ws") as ws:
            init_msg = await ws.receive_json()
            self.assertEqual(init_msg["type"], "state")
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
            self.assertGreater(self.fake_wm.capture_calls, 0)

            await ws.send_json({"type": "pointer_down", "x": 0.25, "y": 0.75})
            await ws.send_json({"type": "pointer_move", "x": 0.30, "y": 0.70})
            await ws.send_json({"type": "pointer_up", "x": 0.30, "y": 0.70})
            await ws.send_json({"type": "output_level", "value": 88})
            await ws.send_json({"type": "set_tab", "tab": "live"})
            await asyncio.sleep(0.1)

            self.assertEqual(self.midi.output_level, 88)
            self.assertEqual(
                self.fake_wm.pointer_events,
                [("down", 0.25, 0.75), ("move", 0.30, 0.70), ("up", 0.30, 0.70)],
            )
            calls_after_live = self.fake_wm.capture_calls
            await asyncio.sleep(0.15)
            self.assertEqual(self.fake_wm.capture_calls, calls_after_live)


if __name__ == "__main__":
    unittest.main()
