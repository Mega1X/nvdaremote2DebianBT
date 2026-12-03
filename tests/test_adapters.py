import tempfile
import unittest
from pathlib import Path

from telepi_keyboard.adapters import AdapterInfo, looks_like_vmware_virtual, select_adapter, sysfs_identity
from telepi_keyboard.preflight import supports_classic


class AdapterTests(unittest.TestCase):
	def setUp(self):
		self.first = AdapterInfo("/org/bluez/hci0", "hci0", "AA:BB:CC:DD:EE:01", "USB adapter")
		self.second = AdapterInfo("/org/bluez/hci1", "hci1", "AA:BB:CC:DD:EE:02", "Internal")

	def test_auto_selects_only_adapter(self):
		self.assertEqual(select_adapter([self.first], "auto"), self.first)

	def test_multiple_adapters_require_address(self):
		with self.assertRaisesRegex(RuntimeError, "Multiple"):
			select_adapter([self.first, self.second], "auto")

	def test_address_is_case_insensitive(self):
		self.assertEqual(select_adapter([self.first, self.second], "aa:bb:cc:dd:ee:02"), self.second)

	def test_missing_configured_adapter_fails(self):
		with self.assertRaisesRegex(RuntimeError, "unavailable"):
			select_adapter([self.first], "00:00:00:00:00:00")

	def test_vmware_virtual_radio_detection(self):
		self.assertTrue(looks_like_vmware_virtual("VMware Virtual Bluetooth Adapter"))
		self.assertFalse(looks_like_vmware_virtual("Realtek Bluetooth Radio VMware Virtual USB Controller"))

	def test_classic_capability_parser(self):
		self.assertTrue(supports_classic("supported settings: powered br/edr le"))
		self.assertFalse(supports_classic("supported settings: powered le advertising"))

	def test_sysfs_identity_tolerates_missing_adapter(self):
		with tempfile.TemporaryDirectory() as directory:
			self.assertEqual(sysfs_identity("hci99", Path(directory)), "")


if __name__ == "__main__":
	unittest.main()
