import unittest

from telepi_keyboard.hid import HIDState
from telepi_keyboard.protocol import KeyEvent


def key(vk, pressed=True, scan=None, extended=False):
	return KeyEvent(vk_code=vk, scan_code=scan, extended=extended, pressed=pressed)


class HIDStateTests(unittest.TestCase):
	def setUp(self):
		self.keyboard = []
		self.consumer = []
		self.state = HIDState(self.keyboard.append, self.consumer.append)

	def test_letter_press_and_release(self):
		self.assertTrue(self.state.process(key(ord("A"), scan=30)))
		self.assertEqual(self.keyboard[-1], bytes([1, 0, 0, 4, 0, 0, 0, 0, 0]))
		self.state.process(key(ord("A"), False, scan=30))
		self.assertEqual(self.keyboard[-1], bytes([1, 0, 0, 0, 0, 0, 0, 0, 0]))

	def test_left_and_right_control(self):
		self.state.process(key(0x11, scan=0x1D))
		self.assertEqual(self.state.modifiers, 0x01)
		self.state.process(key(0x11, scan=0x1D, extended=True))
		self.assertEqual(self.state.modifiers, 0x11)

	def test_right_shift_accepts_inconsistent_extended_flag(self):
		self.state.process(key(0xA1, scan=0x36, extended=True))
		self.assertEqual(self.state.modifiers, 0x20)
		self.assertEqual(self.keyboard[-1][1], 0x20)
		self.state.process(key(0xA1, False, scan=0x36, extended=False))
		self.assertEqual(self.state.modifiers, 0)

	def test_generic_shift_uses_right_scan_code(self):
		self.state.process(key(0x10, scan=0x36))
		self.assertEqual(self.state.modifiers, 0x20)

	def test_rollover_report(self):
		for vk in range(ord("A"), ord("H")):
			self.state.process(key(vk))
		self.assertEqual(self.keyboard[-1][-6:], bytes([1] * 6))

	def test_media_key(self):
		self.state.process(key(0xAF))
		self.assertEqual(self.consumer[-1], bytes([2, 0xE9, 0]))
		self.state.process(key(0xAF, False))
		self.assertEqual(self.consumer[-1], bytes([2, 0, 0]))

	def test_simultaneous_media_keys_are_last_pressed_first(self):
		self.state.process(key(0xAF))
		self.state.process(key(0xAD))
		self.assertEqual(self.consumer[-1], bytes([2, 0xE2, 0]))
		self.state.process(key(0xAD, False))
		self.assertEqual(self.consumer[-1], bytes([2, 0xE9, 0]))

	def test_keypad_enter_and_high_function_keys(self):
		self.state.process(key(0x0D, scan=0x1C, extended=True))
		self.assertEqual(self.keyboard[-1][3], 0x58)
		self.state.process(key(0x0D, False, scan=0x1C, extended=True))
		self.state.process(key(0x7C))
		self.assertEqual(self.keyboard[-1][3], 0x68)
		self.state.process(key(0x7C, False))
		self.state.process(key(0x87))
		self.assertEqual(self.keyboard[-1][3], 0x73)

	def test_telepi_num_lock_ignores_sender_virtual_key_state(self):
		# Windows reports End when its Num Lock is off, but the physical scan
		# code still identifies keypad 1.
		self.state.process(key(0x23, scan=0x4F))
		self.assertEqual(self.keyboard[-1][3], 0x4D)
		self.state.process(key(0x23, False, scan=0x4F))
		self.state.set_num_lock(True)
		self.state.process(key(0x23, scan=0x4F))
		self.assertEqual(self.keyboard[-1][3], 0x1E)

	def test_telepi_num_lock_translates_decimal_and_suppresses_shift_for_digits(self):
		self.state.set_num_lock(True)
		self.state.process(key(0x10, scan=0x2A))
		self.state.process(key(0x6E, scan=0x53))
		self.assertEqual(self.keyboard[-1][1], 0)
		self.assertEqual(self.keyboard[-1][3], 0x37)
		self.state.process(key(0x6E, False, scan=0x53))
		self.assertEqual(self.keyboard[-1][1], 0x02)
		self.state.set_num_lock(False)
		self.state.process(key(0x2E, scan=0x53))
		self.assertEqual(self.keyboard[-1][3], 0x4C)

	def test_duplicate_top_row_and_translated_keypad_usage_releases_safely(self):
		self.state.set_num_lock(True)
		self.state.process(key(ord("1"), scan=0x02))
		self.state.process(key(0x61, scan=0x4F))
		self.state.process(key(0x61, False, scan=0x4F))
		self.assertEqual(self.state.keys, (0x1E,))
		self.state.process(key(ord("1"), False, scan=0x02))
		self.assertEqual(self.state.keys, ())

	def test_plain_num_lock_is_forwarded(self):
		self.state.process(key(0x90, scan=0x45))
		self.assertEqual(self.keyboard[-1][3], 0x53)

	def test_release_all(self):
		self.state.process(key(ord("A")))
		self.state.process(key(0x11))
		self.state.release_all()
		self.assertEqual(self.state.keys, ())
		self.assertEqual(self.state.modifiers, 0)


if __name__ == "__main__":
	unittest.main()
