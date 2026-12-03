import tempfile
import unittest
from pathlib import Path

from telepi_keyboard.config import load_config


class ConfigTests(unittest.TestCase):
	def test_example_contains_valid_admin_settings(self):
		root = Path(__file__).parents[1]
		text = (root / "config.example.ini").read_text(encoding="utf-8")
		text = text.replace("CHANGE-ME-NOW", "a-valid-test-channel")
		with tempfile.TemporaryDirectory() as directory:
			path = Path(directory) / "config.ini"
			path.write_text(text, encoding="utf-8")
			config = load_config(path)
		self.assertEqual(config.commands["connect"], "left_ctrl+left_alt+enter")
		self.assertEqual(config.commands["device_menu"], "left_ctrl+left_alt+grave")
		self.assertEqual(config.commands["num_lock"], "left_ctrl+left_alt+f9")
		self.assertFalse(config.keyboard.num_lock_default)
		self.assertEqual(config.keyboard.num_lock_state_file.name, "num-lock.json")
		self.assertEqual(config.bluetooth.friendly_names_file.name, "device-names.json")


if __name__ == "__main__":
	unittest.main()
