import threading
import time
import unittest

from telepi_keyboard.bluetooth import PairingInput
from telepi_keyboard.controls import ControlRouter, compile_bindings
from telepi_keyboard.protocol import KeyEvent


def key(vk, pressed=True, scan=None, extended=False):
	return KeyEvent(vk_code=vk, scan_code=scan, extended=extended, pressed=pressed)


class ControlTests(unittest.TestCase):
	def test_pairing_chord_is_consumed(self):
		commands = []
		releases = []
		router = ControlRouter(commands.append, lambda: releases.append(True))
		self.assertFalse(router.process(key(0x11)))
		self.assertFalse(router.process(key(0x12)))
		self.assertTrue(router.process(key(0x7B)))
		self.assertEqual(commands, ["pair"])
		self.assertEqual(releases, [True])
		self.assertTrue(router.process(key(0x7B, False)))

	def test_reset_stops_stale_command_keys_swallowing_the_next_press(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None)
		router.process(key(0x11))
		router.process(key(0x12))
		self.assertTrue(router.process(key(0x7B)))  # command; Ctrl/Alt now suppressed
		# The connection drops here: no key-up events ever arrive.
		router.reset_key_state()
		# On the next session, Left Ctrl must reach the target, not be swallowed.
		self.assertFalse(router.process(key(0x11)))
		self.assertFalse(router.process(key(ord("C"))))
		self.assertEqual(commands, ["pair"])

	def test_reset_removes_phantom_modifiers_from_command_matching(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None)
		router.process(key(0xA0))  # Left Shift held when the connection drops
		router.reset_key_state()
		router.process(key(0x11))
		router.process(key(0x12))
		self.assertTrue(router.process(key(0x7B)))
		self.assertEqual(commands, ["pair"])

	def test_reset_disarms_forget(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None)
		for _ in range(2):
			router.process(key(0x11))
			router.process(key(0x12))
			router.process(key(0x7A))
			# Controller changes between the two presses.
			router.reset_key_state()
		# A new controller's single press only arms Forget; it never confirms.
		self.assertEqual(commands, ["arm_forget", "arm_forget"])

	def test_forget_requires_second_chord(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None)
		for _ in range(2):
			router.process(key(0x11))
			router.process(key(0x12))
			router.process(key(0x7A))
			router.process(key(0x7A, False))
		self.assertEqual(commands, ["arm_forget", "forget"])

	def test_key_repeat_cannot_confirm_forget(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None)
		router.process(key(0x11))
		router.process(key(0x12))
		self.assertTrue(router.process(key(0x7A)))
		self.assertTrue(router.process(key(0x7A)))
		self.assertTrue(router.process(key(0x7A)))
		self.assertEqual(commands, ["arm_forget"])

	def test_altgr_chord_is_not_a_command(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None)
		router.process(key(0xA2, scan=0x1D))
		router.process(key(0xA5, scan=0x38, extended=True))
		self.assertFalse(router.process(key(0x0D)))
		self.assertEqual(commands, [])

	def test_custom_alt_windows_connect_chord(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None, {"connect": "alt+windows+enter"})
		router.process(key(0xA4, scan=0x38))
		router.process(key(0x5B, extended=True))
		self.assertTrue(router.process(key(0x0D)))
		self.assertEqual(commands, ["connect"])

	def test_duplicate_command_chords_are_rejected(self):
		with self.assertRaisesRegex(ValueError, "same key combination"):
			compile_bindings({"connect": "left_ctrl+left_alt+f10"})

	def test_control_alt_f9_is_a_repeat_safe_num_lock_command(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None)
		self.assertFalse(router.process(key(0x11, scan=0x1D)))
		self.assertFalse(router.process(key(0x12, scan=0x38)))
		self.assertTrue(router.process(key(0x78)))
		self.assertTrue(router.process(key(0x78)))
		self.assertEqual(commands, ["num_lock"])
		self.assertTrue(router.process(key(0x78, False)))

	def test_plain_num_lock_is_not_a_local_command(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None)
		self.assertFalse(router.process(key(0x90, scan=0x45)))
		self.assertEqual(commands, [])

	def test_control_num_lock_is_not_reserved_by_telepi(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None)
		router.process(key(0x11, scan=0x1D))
		self.assertFalse(router.process(key(0x90, scan=0x45)))
		self.assertEqual(commands, [])

	def test_spoken_device_menu_navigates_selects_and_consumes_keys(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None)
		router.process(key(0x11))
		router.process(key(0x12))
		self.assertTrue(router.process(key(0xC0)))
		for vk in (0xC0, 0x12, 0x11):
			self.assertTrue(router.process(key(vk, False)))
		self.assertTrue(router.process(key(ord("A"))))
		self.assertTrue(router.process(key(ord("A"), False)))
		self.assertTrue(router.process(key(0x28)))
		self.assertTrue(router.process(key(0x28, False)))
		self.assertTrue(router.process(key(0x26)))
		self.assertTrue(router.process(key(0x0D)))
		self.assertEqual(
			commands,
			["device_menu_open", "device_menu_next", "device_menu_previous", "device_menu_select"],
		)
		self.assertTrue(router.process(key(0x0D, False)))
		self.assertFalse(router.process(key(ord("A"))))

	def test_spoken_device_menu_escape_cancels(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None)
		router.process(key(0x11))
		router.process(key(0x12))
		router.process(key(0xC0))
		self.assertTrue(router.process(key(0x1B)))
		self.assertEqual(commands, ["device_menu_open", "device_menu_cancel"])

	def test_spoken_device_menu_times_out(self):
		commands = []
		router = ControlRouter(commands.append, lambda: None, device_menu_timeout=0.02)
		router.process(key(0x11))
		router.process(key(0x12))
		router.process(key(0xC0))
		deadline = time.monotonic() + 1
		while "device_menu_timeout" not in commands and time.monotonic() < deadline:
			time.sleep(0.01)
		self.assertEqual(commands, ["device_menu_open", "device_menu_timeout"])


class PairingInputTests(unittest.TestCase):
	def test_passkey_collection(self):
		announcements = []
		entry = PairingInput(announcements.append, timeout=2)
		result = []
		thread = threading.Thread(target=lambda: result.append(entry.request()))
		thread.start()
		deadline = time.monotonic() + 1
		while not entry.waiting and time.monotonic() < deadline:
			time.sleep(0.01)
		for digit in "012345":
			self.assertTrue(entry.feed(key(ord(digit))))
		entry.feed(key(0x0D))
		thread.join(1)
		self.assertEqual(result, [12345])


if __name__ == "__main__":
	unittest.main()
