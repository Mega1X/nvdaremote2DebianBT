from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import dataclass
from typing import Any

try:
	from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:  # Allows unencrypted protocol tests on non-Pi development systems.
	AESGCM = None  # type: ignore[assignment]


PROTOCOL_VERSION = 2
UNENCRYPTED_TYPES = frozenset(
	{
		"join",
		"protocol_version",
		"encrypted",
		"channel_joined",
		"motd",
		"nvda_not_connected",
		"client_left",
		"ping",
		"error",
		"client_joined",
		"generate_key",
	}
)


class ProtocolError(Exception):
	pass


@dataclass(frozen=True)
class KeyEvent:
	vk_code: int
	scan_code: int | None
	extended: bool
	pressed: bool

	@classmethod
	def from_message(cls, message: dict[str, Any]) -> "KeyEvent":
		try:
			vk = int(message["vk_code"])
			extended = bool(message["extended"])
			pressed = bool(message["pressed"])
		except (KeyError, TypeError, ValueError) as exc:
			raise ProtocolError("Malformed NVDA Remote key message") from exc
		if not 0 <= vk <= 0xFF:
			raise ProtocolError("Virtual-key code is out of range")
		scan_raw = message.get("scan_code")
		try:
			scan = None if scan_raw is None else int(scan_raw)
		except (TypeError, ValueError) as exc:
			raise ProtocolError("Malformed NVDA Remote scan code") from exc
		if scan is not None and not 0 <= scan <= 0xFFFF:
			raise ProtocolError("Scan code is out of range")
		return cls(vk_code=vk, scan_code=scan, extended=extended, pressed=pressed)


class MessageCodec:
	"""NVDA Remote newline-JSON codec with TeleNVDA's optional AES-256-GCM envelope."""

	def __init__(self, encryption_password: str = ""):
		self._key = hashlib.sha256(encryption_password.encode("utf-8")).digest() if encryption_password else None
		if self._key and AESGCM is None:
			raise RuntimeError("python3-cryptography is required when TeleNVDA encryption is enabled")

	@property
	def encryption_enabled(self) -> bool:
		return self._key is not None

	def encode(self, message_type: str, **fields: Any) -> bytes:
		message = dict(fields)
		message["type"] = message_type
		plain = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
		if self._key is None or message_type in UNENCRYPTED_TYPES:
			return plain
		nonce = os.urandom(12)
		ciphertext_and_tag = AESGCM(self._key).encrypt(nonce, plain, None)
		wrapper = {
			"type": "encrypted",
			"nonce": base64.b64encode(nonce).decode("ascii"),
			"data": base64.b64encode(ciphertext_and_tag[:-16]).decode("ascii"),
			"tag": base64.b64encode(ciphertext_and_tag[-16:]).decode("ascii"),
		}
		return json.dumps(wrapper, separators=(",", ":")).encode("utf-8") + b"\n"

	def decode(self, line: bytes) -> dict[str, Any]:
		try:
			message = json.loads(line)
		except (UnicodeDecodeError, json.JSONDecodeError) as exc:
			raise ProtocolError("Invalid NVDA Remote JSON") from exc
		if not isinstance(message, dict) or not isinstance(message.get("type"), str):
			raise ProtocolError("NVDA Remote message has no type")
		if message["type"] != "encrypted":
			if self._key is not None and message["type"] not in UNENCRYPTED_TYPES:
				raise ProtocolError("Expected an encrypted NVDA Remote message")
			return message
		if self._key is None:
			raise ProtocolError("Encrypted message received but encryption is disabled")
		try:
			nonce = base64.b64decode(message["nonce"], validate=True)
			ciphertext = base64.b64decode(message["data"], validate=True)
			tag = base64.b64decode(message["tag"], validate=True)
			plain = AESGCM(self._key).decrypt(nonce, ciphertext + tag, None)
			inner = json.loads(plain)
		except Exception as exc:
			raise ProtocolError("NVDA Remote message authentication failed") from exc
		if not isinstance(inner, dict) or not isinstance(inner.get("type"), str):
			raise ProtocolError("Encrypted NVDA Remote message has no type")
		return inner

