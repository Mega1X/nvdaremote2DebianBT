from __future__ import annotations

import threading
from collections.abc import Callable

from . import keymap
from .protocol import KeyEvent


class HIDState:
	"""Tracks pressed keys and emits Bluetooth HID report payloads."""

	def __init__(
		self,
		send_report: Callable[[bytes], None],
		send_consumer: Callable[[bytes], None],
		num_lock: bool = False,
	):
		self._send_report = send_report
		self._send_consumer = send_consumer
		self._modifiers = 0
		self._keys: list[int] = []
		self._pressed_keys: dict[tuple[object, ...], int] = {}
		self._numeric_keypad_tokens: set[tuple[object, ...]] = set()
		self._num_lock = bool(num_lock)
		# Preserve press order so simultaneous consumer keys are deterministic.
		self._consumer: list[int] = []
		self._lock = threading.RLock()

	@property
	def modifiers(self) -> int:
		return self._modifiers

	@property
	def keys(self) -> tuple[int, ...]:
		return tuple(self._keys)

	@property
	def num_lock(self) -> bool:
		return self._num_lock

	def set_num_lock(self, enabled: bool) -> None:
		with self._lock:
			self._num_lock = bool(enabled)

	def process(self, event: KeyEvent) -> bool:
		with self._lock:
			bit = keymap.modifier_bit(event.vk_code, event.scan_code, event.extended)
			if bit is not None:
				if event.pressed:
					self._modifiers |= bit
				else:
					self._modifiers &= ~bit
				self._emit_keyboard()
				return True

			consumer = keymap.consumer_usage(event.vk_code)
			if consumer is not None:
				if event.pressed and consumer not in self._consumer:
					self._consumer.append(consumer)
				elif not event.pressed and consumer in self._consumer:
					self._consumer.remove(consumer)
				self._emit_consumer()
				return True

			is_keypad, usage = keymap.telepi_keypad_usage(
				event.vk_code, event.scan_code, event.extended, self._num_lock
			)
			if is_keypad and usage is None:
				return True
			if usage is None:
				usage = keymap.keyboard_usage(event.vk_code, event.scan_code, event.extended)
			if usage is None:
				return False
			token = self._key_token(event, is_keypad)
			if event.pressed:
				if token not in self._pressed_keys:
					self._pressed_keys[token] = usage
					if usage not in self._keys:
						self._keys.append(usage)
				if is_keypad and self._num_lock:
					self._numeric_keypad_tokens.add(token)
			else:
				released_usage = self._pressed_keys.pop(token, usage)
				self._numeric_keypad_tokens.discard(token)
				if released_usage in self._keys and released_usage not in self._pressed_keys.values():
					self._keys.remove(released_usage)
			self._emit_keyboard()
			return True

	def release_all(self) -> None:
		with self._lock:
			self._modifiers = 0
			self._keys.clear()
			self._pressed_keys.clear()
			self._numeric_keypad_tokens.clear()
			self._consumer.clear()
			self._emit_keyboard()
			self._emit_consumer()

	def _emit_keyboard(self) -> None:
		# Six-key rollover is maximally compatible with mobile Bluetooth hosts.
		if len(self._keys) > 6:
			key_bytes = bytes([0x01] * 6)  # HID ErrorRollOver
		else:
			key_bytes = bytes(self._keys + [0] * (6 - len(self._keys)))
		modifiers = self._modifiers
		if self._numeric_keypad_tokens:
			# Top-row digit usages become symbols with Shift, so suppress Shift
			# while a locally numeric keypad key is held.
			modifiers &= ~0x22
		self._send_report(bytes([0x01, modifiers, 0x00]) + key_bytes)

	@staticmethod
	def _key_token(event: KeyEvent, is_keypad: bool) -> tuple[object, ...]:
		if is_keypad and event.scan_code is not None:
			return ("keypad", event.scan_code & 0xFF)
		return ("key", event.vk_code, event.scan_code, event.extended)

	def _emit_consumer(self) -> None:
		usage = self._consumer[-1] if self._consumer else 0
		self._send_consumer(bytes([0x02, usage & 0xFF, (usage >> 8) & 0xFF]))
