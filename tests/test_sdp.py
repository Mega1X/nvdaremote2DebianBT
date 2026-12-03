import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


class SDPTests(unittest.TestCase):
	def test_sdp_record_is_well_formed_and_contains_hid_uuid(self):
		root = Path(__file__).parents[1]
		record = (root / "sdp" / "keyboard.xml").read_text(encoding="utf-8")
		ET.fromstring(record)
		self.assertIn('value="0x1124"', record)
		self.assertIn('encoding="hex"', record)

	def test_keyboard_descriptor_covers_every_mapped_usage(self):
		from telepi_keyboard import keymap

		root = Path(__file__).parents[1]
		record = ET.parse(root / "sdp" / "keyboard.xml").getroot()
		descriptor = bytes.fromhex(record.find(".//text[@encoding='hex']").attrib["value"])
		# Walk short items; the keyboard key array is the first Input with
		# Usage Page 0x07 and a Usage Minimum of 0.
		page = logical_max = usage_max = usage_min = None
		key_array = None
		index = 0
		while index < len(descriptor):
			prefix = descriptor[index]
			size = (0, 1, 2, 4)[prefix & 0x03]
			value = int.from_bytes(descriptor[index + 1:index + 1 + size], "little")
			tag = prefix & 0xFC
			if tag == 0x04:
				page = value
			elif tag == 0x24:
				logical_max = value
			elif tag == 0x18:
				usage_min = value
			elif tag == 0x28:
				usage_max = value
			elif tag == 0x80 and page == 0x07 and usage_min == 0 and key_array is None:
				key_array = (logical_max, usage_max)
			index += 1 + size
		self.assertIsNotNone(key_array)
		highest = max(
			[*keymap.VK_TO_HID.values(), *(u for u in keymap.KEYPAD_NAVIGATION_USAGES.values() if u), 0x58, 0x64]
		)
		self.assertGreaterEqual(highest, 0x73)  # F24
		self.assertGreaterEqual(key_array[0], highest)
		self.assertGreaterEqual(key_array[1], highest)

	def test_windows_sensitive_hid_attributes_have_correct_ids_and_types(self):
		root = Path(__file__).parents[1]
		record = ET.parse(root / "sdp" / "keyboard.xml").getroot()
		attributes = {item.attrib["id"].casefold(): list(item)[0] for item in record.findall("attribute")}
		expected = {
			"0x020a": ("boolean", "true"),
			"0x020b": ("uint16", "0x0100"),
			"0x020c": ("uint16", "0x1f40"),
			"0x020d": ("boolean", "true"),
			"0x020e": ("boolean", "true"),
			"0x020f": ("uint16", "0x0640"),
			"0x0210": ("uint16", "0x0320"),
		}
		for attribute_id, (tag, value) in expected.items():
			with self.subTest(attribute_id=attribute_id):
				self.assertEqual(attributes[attribute_id].tag, tag)
				self.assertEqual(attributes[attribute_id].attrib["value"].casefold(), value)


if __name__ == "__main__":
	unittest.main()
