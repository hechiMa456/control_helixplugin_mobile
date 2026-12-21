import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from songs_manager import (
    DEFAULT_SCROLL_SPEED,
    SAMPLE_SONG_CONTENT,
    SongsManager,
    _clamp_speed,
    sanitize_song_id,
)


class TestSongsManager(unittest.TestCase):
    def test_sanitize_rejects_traversal(self) -> None:
        with self.assertRaises(ValueError):
            sanitize_song_id("..")
        with self.assertRaises(ValueError):
            sanitize_song_id("   ")

    def test_sample_song_is_pure_chordwiki_and_lf(self) -> None:
        self.assertNotIn("U-フレット", SAMPLE_SONG_CONTENT)
        self.assertIn("[|]", SAMPLE_SONG_CONTENT)
        self.assertIn("{ci:", SAMPLE_SONG_CONTENT)
        self.assertIn("{soc}", SAMPLE_SONG_CONTENT)
        self.assertIn("{eoc}", SAMPLE_SONG_CONTENT)

        with tempfile.TemporaryDirectory() as tmpdir:
            SongsManager(tmpdir)
            sample_path = os.path.join(tmpdir, "01_sample.txt")
            with open(sample_path, "rb") as f:
                raw = f.read()
            self.assertNotIn(b"\r\n", raw)

    def test_clamp_speed_rejects_bool_nan_and_inf(self) -> None:
        self.assertEqual(_clamp_speed(True), DEFAULT_SCROLL_SPEED)
        self.assertEqual(_clamp_speed(False), DEFAULT_SCROLL_SPEED)
        self.assertEqual(_clamp_speed("nan"), DEFAULT_SCROLL_SPEED)
        self.assertEqual(_clamp_speed("inf"), DEFAULT_SCROLL_SPEED)
        self.assertEqual(_clamp_speed("invalid"), DEFAULT_SCROLL_SPEED)

    def test_crud_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mgr = SongsManager(tmpdir)
            initial = mgr.list_songs()
            self.assertEqual(len(initial), 1)

            created = mgr.save_song(
                song_id=None,
                title="テスト曲",
                artist="Band",
                speed=12,
                body="[Am]テスト[G]歌詞",
            )
            self.assertEqual(created["title"], "テスト曲")
            self.assertEqual(created["speed"], 12.0)

            loaded = mgr.get_song(created["id"])
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["body"], "[Am]テスト[G]歌詞")

            # Verify speed is clamped to [5, 20]
            updated = mgr.save_song(
                song_id=created["id"],
                title="テスト曲改",
                artist="Band",
                speed=60,
                body="[C]更新",
            )
            self.assertEqual(updated["title"], "テスト曲改")
            self.assertEqual(updated["speed"], 20.0)

            clamped_low = mgr.save_song(
                song_id=created["id"],
                title="テスト曲改",
                artist="Band",
                speed=1,
                body="[C]更新",
            )
            self.assertEqual(clamped_low["speed"], 5.0)

            self.assertTrue(mgr.delete_song(created["id"]))
            self.assertIsNone(mgr.get_song(created["id"]))


if __name__ == "__main__":
    unittest.main()
