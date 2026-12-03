from __future__ import annotations

import dataclasses
import threading
import time
from collections.abc import Callable, Mapping

from . import keymap
from .protocol import KeyEvent


COMMAND_NAMES = (
	"pair", "device_menu", "num_lock", "previous", "next", "connect", "disconnect", "announce", "forget"
)

DEVICE_MENU_TIMEOUT_SECONDS = 20.0

DEFAULT_BINDINGS = {
	"pair": "left_ctrl+left_alt+f12",
	"device_menu": "left_ctrl+left_alt+grave",
	"num_lock": "left_ctrl+left_alt+f9",
	"previous": "left_ctrl+left_alt+page_up",
	"next": "left_ctrl+left_alt+page_down",
	"connect": "left_ctrl+left_alt+enter",
	"disconnect": "left_ctrl+left_alt+backspace",
	"announce": "left_ctrl+left_alt+f10",
	"forget": "left_ctrl+left_alt+f11",
}

MODIFIER_TOKENS = {
	"left_ctrl": (keymap.VK_LCONTROL, False),
	"right_ctrl": (keymap.VK_RCONTROL, True),
	"left_alt": (keymap.VK_LMENU, False),
	"right_alt": (keymap.VK_RMENU, True),
	"left_shift": (keymap.VK_LSHIFT, False),
	"right_shift": (keymap.VK_RSHIFT, False),
	"left_windows": (keymap.VK_LWIN, True),
	"right_windows": (keymap.VK_RWIN, True),
}

TOKEN_ALIASES = {
	"ctrl": "left_ctrl",
	"control": "left_ctrl",
	"left_control": "left_ctrl",
	"right_control": "right_ctrl",
	"alt": "left_alt",
	"shift": "left_shift",
	"win": "left_windows",
	"windows": "left_windows",
	"left_win": "left_windows",
	"right_win": "right_windows",
	"pageup": "page_up",
	"pagedown": "page_down",
	"escape": "esc",
	"return": "enter",
	"backtick": "grave",
	"`": "grave",
	"del": "delete",
	"ins": "insert",
}

TRIGGER_TOKENS = {
	"backspace": keymap.VK_BACK,
	"tab": keymap.VK_TAB,
	"enter": keymap.VK_RETURN,
	"esc": keymap.VK_ESCAPE,
	"space": keymap.VK_SPACE,
	"page_up": keymap.VK_PRIOR,
	"page_down": keymap.VK_NEXT,
	"end": keymap.VK_END,
	"home": keymap.VK_HOME,
	"left": keymap.VK_LEFT,
	"up": keymap.VK_UP,
	"right": keymap.VK_RIGHT,
	"down": keymap.VK_DOWN,
	"insert": keymap.VK_INSERT,
	"delete": keymap.VK_DELETE,
	"grave": keymap.VK_OEM_3,
	"num_lock": keymap.VK_NUMLOCK,
}
TRIGGER_TOKENS.update({f"f{number}": keymap.VK_F1 + number - 1 for number in range(1, 25)})
TRIGGER_TOKENS.update({letter.casefold(): ord(letter) for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"})
TRIGGER_TOKENS.update({str(number): ord(str(number)) for number in range(10)})

MODIFIER_KEYS = frozenset(MODIFIER_TOKENS.values())


@dataclasses.dataclass(frozen=True)
class CommandBinding:
	name: str
	modifiers: frozenset[tuple[int, bool]]
	trigger_vk: int
	text: str


def _token(value: str) -> str:
	value = value.strip().casefold().replace("-", "_").replace(" ", "_")
	return TOKEN_ALIASES.get(value, value)


def parse_binding(name: str, text: str) -> CommandBinding:
	if name not in COMMAND_NAMES:
		raise ValueError(f"Unknown command name: {name}")
	tokens = [_token(item) for item in text.split("+") if item.strip()]
	modifiers: set[tuple[int, bool]] = set()
	modifier_names: list[str] = []
	trigger_name: str | None = None
	trigger_vk: int | None = None
	for token in tokens:
		if token in MODIFIER_TOKENS:
			modifier = MODIFIER_TOKENS[token]
			if modifier not in modifiers:
				modifiers.add(modifier)
				modifier_names.append(token)
			continue
		if token not in TRIGGER_TOKENS:
			raise ValueError(f"Unsupported key name in {name}: {token}")
		if trigger_vk is not None:
			raise ValueError(f"The {name} command must have exactly one non-modifier key")
		trigger_name = token
		trigger_vk = TRIGGER_TOKENS[token]
	if not modifiers:
		raise ValueError(f"The {name} command must contain at least one modifier")
	if trigger_vk is None or trigger_name is None:
		raise ValueError(f"The {name} command needs a non-modifier key")
	canonical = "+".join([*modifier_names, trigger_name])
	return CommandBinding(name, frozenset(modifiers), trigger_vk, canonical)


def compile_bindings(overrides: Mapping[str, str] | None = None) -> dict[str, CommandBinding]:
	values = dict(DEFAULT_BINDINGS)
	if overrides:
		unknown = sorted(set(overrides) - set(COMMAND_NAMES))
		if unknown:
			raise ValueError(f"Unknown command setting: {', '.join(unknown)}")
		values.update({name: str(value) for name, value in overrides.items()})
	bindings = {name: parse_binding(name, values[name]) for name in COMMAND_NAMES}
	seen: dict[tuple[frozenset[tuple[int, bool]], int], str] = {}
	for binding in bindings.values():
		signature = (binding.modifiers, binding.trigger_vk)
		if signature in seen:
			raise ValueError(f"Commands {seen[signature]} and {binding.name} use the same key combination")
		seen[signature] = binding.name
	return bindings


class ControlRouter:
	"""Recognizes bridge commands and keeps their releases away from the HID host."""

	def __init__(
		self,
		command_callback: Callable[[str], None],
		release_callback: Callable[[], None],
		bindings: Mapping[str, str] | None = None,
		device_menu_timeout: float = DEVICE_MENU_TIMEOUT_SECONDS,
	):
		self._command_callback = command_callback
		self._release_callback = release_callback
		self._bindings = compile_bindings(bindings)
		self._down: set[tuple[int, bool]] = set()
		self._suppressed: set[tuple[int, bool]] = set()
		self._forget_armed_until = 0.0
		self._device_menu_timeout = device_menu_timeout
		self._device_menu_active = False
		self._device_menu_generation = 0
		self._device_menu_timer: threading.Timer | None = None
		self._lock = threading.RLock()

	def binding_text(self, name: str) -> str:
		return self._bindings[name].text.replace("_", " ").replace("+", " plus ")

	def process(self, event: KeyEvent) -> bool:
		with self._lock:
			return self._process_locked(event)

	def _process_locked(self, event: KeyEvent) -> bool:
		key = keymap.normalize_modifier(event.vk_code, event.scan_code, event.extended)
		if event.pressed:
			already_down = key in self._down
			self._down.add(key)
			if already_down:
				return key in self._suppressed
		else:
			self._down.discard(key)
			if key in self._suppressed:
				self._suppressed.discard(key)
				return True

		if not event.pressed:
			return False
		if self._device_menu_active:
			self._suppressed.add(key)
			action = {
				keymap.VK_UP: "device_menu_previous",
				keymap.VK_DOWN: "device_menu_next",
				keymap.VK_RETURN: "device_menu_select",
				keymap.VK_ESCAPE: "device_menu_cancel",
			}.get(event.vk_code)
			if action:
				if action in {"device_menu_select", "device_menu_cancel"}:
					self._close_device_menu_locked()
				else:
					self._reset_device_menu_timer_locked()
				self._command_callback(action)
			else:
				self._reset_device_menu_timer_locked()
			return True
		modifiers = frozenset(item for item in self._down if item in MODIFIER_KEYS)
		command = next(
			(binding for binding in self._bindings.values()
			 if binding.trigger_vk == event.vk_code and binding.modifiers == modifiers),
			None,
		)
		if command is None:
			return False

		self._suppressed.update(self._down)
		self._release_callback()
		if command.name == "device_menu":
			self._device_menu_active = True
			self._reset_device_menu_timer_locked()
			self._command_callback("device_menu_open")
		elif command.name == "forget":
			now = time.monotonic()
			if now > self._forget_armed_until:
				self._forget_armed_until = now + 5.0
				self._command_callback("arm_forget")
			else:
				self._forget_armed_until = 0.0
				self._command_callback("forget")
		else:
			self._command_callback(command.name)
		return True

	def reset_key_state(self) -> None:
		"""Forget held and suppressed keys when the controlling session ends.

		NVDA Remote sends no key-up events for keys held when a connection drops or
		another controller takes over. Stale entries would swallow the next real
		press of that key or add phantom modifiers to command matching.
		"""
		with self._lock:
			self._down.clear()
			self._suppressed.clear()
			self._forget_armed_until = 0.0

	def dismiss_device_menu(self) -> None:
		"""Close the local modal state when Bluetooth cannot open the menu."""
		with self._lock:
			self._close_device_menu_locked()

	def abandon_device_menu(self) -> None:
		"""Close both sides when the controlling NVDA Remote session ends."""
		with self._lock:
			if not self._device_menu_active:
				return
			self._close_device_menu_locked()
		self._command_callback("device_menu_abandon")

	def _reset_device_menu_timer_locked(self) -> None:
		if self._device_menu_timer:
			self._device_menu_timer.cancel()
		self._device_menu_generation += 1
		generation = self._device_menu_generation
		self._device_menu_timer = threading.Timer(
			self._device_menu_timeout, self._device_menu_timed_out, args=(generation,)
		)
		self._device_menu_timer.daemon = True
		self._device_menu_timer.start()

	def _close_device_menu_locked(self) -> None:
		self._device_menu_active = False
		self._device_menu_generation += 1
		if self._device_menu_timer:
			self._device_menu_timer.cancel()
			self._device_menu_timer = None

	def _device_menu_timed_out(self, generation: int) -> None:
		with self._lock:
			if not self._device_menu_active or generation != self._device_menu_generation:
				return
			self._close_device_menu_locked()
		self._command_callback("device_menu_timeout")
