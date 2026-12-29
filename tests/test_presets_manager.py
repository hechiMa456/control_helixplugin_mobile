import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from presets_manager import DEFAULT_PRESET_NAME, PresetsManager, sanitize_preset_name


class TestPresetsManager(unittest.TestCase):
    def test_sanitize_preset_name_allows_japanese_and_rejects_invalid(self) -> None:
        self.assertEqual(sanitize_preset_name("桜のあと"), "桜のあと")
        self.assertEqual(sanitize_preset_name("  Clean Base.vstpreset  "), "Clean Base")
        for bad in ("", "   ", ".", "..", "a/b", "a\\b", "a:b", "CON", "NUL", "x" * 81):
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                sanitize_preset_name(bad)

    def test_save_as_overwrite_list_load_delete_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            presets_dir = os.path.join(tmp, "presets")
            state_file = os.path.join(presets_dir, ".state.json")
            bank_path = os.path.join(tmp, "Default.vstpreset")
            with open(bank_path, "wb") as f:
                f.write(b"BANK_V1")

            mgr = PresetsManager(presets_dir, state_file, fx_bank_getter=lambda: bank_path)
            self.assertEqual(mgr.get_state()["current_name"], DEFAULT_PRESET_NAME)
            self.assertEqual(mgr.list_presets(), [])

            # Save new Japanese-named preset
            res = mgr.save_as("桜のあと", bank_path)
            self.assertEqual(res["name"], "桜のあと")
            self.assertEqual(mgr.get_state()["current_name"], "桜のあと")

            # Duplicate without overwrite raises FileExistsError
            with self.assertRaises(FileExistsError):
                mgr.save_as("桜のあと", bank_path, overwrite=False)

            # Update bank and overwrite
            with open(bank_path, "wb") as f:
                f.write(b"BANK_V2")
            mgr.save_as("桜のあと", bank_path, overwrite=True)

            # Save another preset
            with open(bank_path, "wb") as f:
                f.write(b"BANK_FLASH")
            mgr.save_as("閃光", bank_path)

            items = mgr.list_presets()
            self.assertEqual({i["name"] for i in items}, {"桜のあと", "閃光"})
            current_items = [i for i in items if i["is_current"]]
            self.assertEqual(len(current_items), 1)
            self.assertEqual(current_items[0]["name"], "閃光")

            # Reloading manager preserves current_name
            mgr2 = PresetsManager(presets_dir, state_file, fx_bank_getter=lambda: bank_path)
            self.assertEqual(mgr2.get_state()["current_name"], "閃光")

            # Load older preset copies its contents to FX_Bank
            mgr2.load_preset("桜のあと", bank_path)
            with open(bank_path, "rb") as f:
                self.assertEqual(f.read(), b"BANK_V2")
            self.assertEqual(mgr2.get_state()["current_name"], "桜のあと")

            # Delete active preset resets current_name to Default
            mgr2.delete_preset("桜のあと")
            self.assertEqual(mgr2.get_state()["current_name"], DEFAULT_PRESET_NAME)
            self.assertEqual([i["name"] for i in mgr2.list_presets()], ["閃光"])


if __name__ == "__main__":
    unittest.main()
