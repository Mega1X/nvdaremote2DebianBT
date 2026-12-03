import tempfile
import unittest
from pathlib import Path

from telepi_keyboard.admin import atomic_json_write, load_names, parse_paired_output


class AdminTests(unittest.TestCase):
	def test_parse_paired_devices(self):
		devices = parse_paired_output(
			"Device AA:BB:CC:DD:EE:FF First phone\nDevice 11:22:33:44:55:66 Tablet\n"
		)
		self.assertEqual(devices[0], {"address": "AA:BB:CC:DD:EE:FF", "name": "First phone"})
		self.assertEqual(devices[1]["name"], "Tablet")

	def test_spoken_names_are_written_atomically(self):
		with tempfile.TemporaryDirectory() as directory:
			path = Path(directory) / "device-names.json"
			atomic_json_write(path, {"aa:bb:cc:dd:ee:ff": "Personal phone"})
			self.assertEqual(load_names(path), {"aa:bb:cc:dd:ee:ff": "Personal phone"})


if __name__ == "__main__":
	unittest.main()
