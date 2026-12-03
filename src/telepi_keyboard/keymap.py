from __future__ import annotations

# Windows virtual-key values used by NVDA Remote.
VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_PAUSE = 0x13
VK_CAPITAL = 0x14
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_PRIOR = 0x21
VK_NEXT = 0x22
VK_END = 0x23
VK_HOME = 0x24
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_SNAPSHOT = 0x2C
VK_INSERT = 0x2D
VK_DELETE = 0x2E
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_APPS = 0x5D
VK_NUMPAD0 = 0x60
VK_MULTIPLY = 0x6A
VK_ADD = 0x6B
VK_SUBTRACT = 0x6D
VK_DECIMAL = 0x6E
VK_DIVIDE = 0x6F
VK_F1 = 0x70
VK_F24 = 0x87
VK_NUMLOCK = 0x90
VK_SCROLL = 0x91
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_OEM_3 = 0xC0

MODIFIER_BITS = {
	(VK_LCONTROL, False): 0x01,
	(VK_RCONTROL, True): 0x10,
	(VK_LSHIFT, False): 0x02,
	(VK_RSHIFT, False): 0x20,
	(VK_LMENU, False): 0x04,
	(VK_RMENU, True): 0x40,
	(VK_LWIN, True): 0x08,
	(VK_RWIN, True): 0x80,
}

# Consumer usages carried in a separate HID report.
CONSUMER_USAGES = {
	0xAD: 0x00E2,  # mute
	0xAE: 0x00EA,  # volume down
	0xAF: 0x00E9,  # volume up
	0xB0: 0x00B5,  # next track
	0xB1: 0x00B6,  # previous track
	0xB2: 0x00B7,  # stop
	0xB3: 0x00CD,  # play/pause
	0xB4: 0x0183,  # launch mail
	0xB5: 0x018A,  # media select
	0xB6: 0x0192,  # launch app 1
	0xB7: 0x0194,  # launch app 2
	0xA6: 0x0224,  # browser back
	0xA7: 0x0225,  # browser forward
	0xA8: 0x0227,  # browser refresh
	0xA9: 0x0226,  # browser stop
	0xAA: 0x0221,  # browser search
	0xAB: 0x022A,  # browser favorites
	0xAC: 0x0223,  # browser home
}


def _base_vk_map() -> dict[int, int]:
	mapping: dict[int, int] = {
		VK_RETURN: 0x28, VK_ESCAPE: 0x29, VK_BACK: 0x2A, VK_TAB: 0x2B, VK_SPACE: 0x2C,
		0xBD: 0x2D, 0xBB: 0x2E, 0xDB: 0x2F, 0xDD: 0x30, 0xDC: 0x31,
		0xBA: 0x33, 0xDE: 0x34, 0xC0: 0x35, 0xBC: 0x36, 0xBE: 0x37, 0xBF: 0x38,
		VK_CAPITAL: 0x39, VK_SNAPSHOT: 0x46, VK_SCROLL: 0x47, VK_PAUSE: 0x48,
		VK_INSERT: 0x49, VK_HOME: 0x4A, VK_PRIOR: 0x4B, VK_DELETE: 0x4C,
		VK_END: 0x4D, VK_NEXT: 0x4E, VK_RIGHT: 0x4F, VK_LEFT: 0x50,
		VK_DOWN: 0x51, VK_UP: 0x52, VK_NUMLOCK: 0x53, VK_DIVIDE: 0x54,
		VK_MULTIPLY: 0x55, VK_SUBTRACT: 0x56, VK_ADD: 0x57, VK_DECIMAL: 0x63,
		VK_APPS: 0x65,
	}
	for vk in range(ord("A"), ord("Z") + 1):
		mapping[vk] = 0x04 + vk - ord("A")
	for digit in range(1, 10):
		mapping[ord(str(digit))] = 0x1D + digit
	mapping[ord("0")] = 0x27
	for offset in range(12):
		mapping[VK_F1 + offset] = 0x3A + offset
	for offset in range(12, 24):
		mapping[VK_F1 + offset] = 0x68 + offset - 12
	for offset in range(10):
		mapping[VK_NUMPAD0 + offset] = 0x62 if offset == 0 else 0x58 + offset
	return mapping


VK_TO_HID = _base_vk_map()

KEYPAD_SCAN_TO_DIGIT = {
	0x52: 0,
	0x4F: 1,
	0x50: 2,
	0x51: 3,
	0x4B: 4,
	0x4C: 5,
	0x4D: 6,
	0x47: 7,
	0x48: 8,
	0x49: 9,
}

KEYPAD_NAVIGATION_USAGES = {
	0: 0x49,  # Insert
	1: 0x4D,  # End
	2: 0x51,  # Down Arrow
	3: 0x4E,  # Page Down
	4: 0x50,  # Left Arrow
	5: None,  # Keypad 5 has no portable non-Num-Lock navigation meaning.
	6: 0x4F,  # Right Arrow
	7: 0x4A,  # Home
	8: 0x52,  # Up Arrow
	9: 0x4B,  # Page Up
}


def normalize_modifier(vk_code: int, scan_code: int | None, extended: bool) -> tuple[int, bool]:
	# Side-specific virtual keys are already authoritative. Canonicalize their
	# extended flag because Windows hooks and keyboard drivers do not report it
	# consistently, especially for right Shift.
	explicit = {
		VK_LCONTROL: (VK_LCONTROL, False),
		VK_RCONTROL: (VK_RCONTROL, True),
		VK_LSHIFT: (VK_LSHIFT, False),
		VK_RSHIFT: (VK_RSHIFT, False),
		VK_LMENU: (VK_LMENU, False),
		VK_RMENU: (VK_RMENU, True),
		VK_LWIN: (VK_LWIN, True),
		VK_RWIN: (VK_RWIN, True),
	}
	if vk_code in explicit:
		return explicit[vk_code]
	if vk_code == VK_CONTROL:
		return (VK_RCONTROL, True) if extended else (VK_LCONTROL, False)
	if vk_code == VK_MENU:
		return (VK_RMENU, True) if extended else (VK_LMENU, False)
	if vk_code == VK_SHIFT:
		return (VK_RSHIFT, False) if scan_code is not None and scan_code & 0xFF == 0x36 else (VK_LSHIFT, False)
	return vk_code, extended


def modifier_bit(vk_code: int, scan_code: int | None, extended: bool) -> int | None:
	return MODIFIER_BITS.get(normalize_modifier(vk_code, scan_code, extended))


def keyboard_usage(vk_code: int, scan_code: int | None, extended: bool) -> int | None:
	if vk_code == VK_RETURN and extended:
		return 0x58  # Keypad Enter
	# The ISO non-US key is most reliably identified by its Set-1 scan code.
	if scan_code == 0x56:
		return 0x64
	return VK_TO_HID.get(vk_code)


def telepi_keypad_usage(
	vk_code: int, scan_code: int | None, extended: bool, num_lock: bool
) -> tuple[bool, int | None]:
	"""Translate a physical keypad key independently of either host's Num Lock."""
	digit: int | None = None
	if scan_code is not None and not extended:
		digit = KEYPAD_SCAN_TO_DIGIT.get(scan_code & 0xFF)
	if digit is None and VK_NUMPAD0 <= vk_code <= VK_NUMPAD0 + 9:
		digit = vk_code - VK_NUMPAD0
	if digit is not None:
		if num_lock:
			return True, 0x27 if digit == 0 else 0x1D + digit
		return True, KEYPAD_NAVIGATION_USAGES[digit]
	if (scan_code is not None and not extended and scan_code & 0xFF == 0x53) or vk_code == VK_DECIMAL:
		return True, 0x37 if num_lock else 0x4C
	return False, None


def consumer_usage(vk_code: int) -> int | None:
	return CONSUMER_USAGES.get(vk_code)
