from __future__ import annotations

import configparser
import dataclasses
import ipaddress
import re
from pathlib import Path


@dataclasses.dataclass(frozen=True)
class ServerConfig:
	bind: str
	port: int
	channel: str
	encryption_password: str
	certificate: Path
	private_key: Path
	max_message_bytes: int = 65_536


@dataclasses.dataclass(frozen=True)
class BluetoothConfig:
	adapter_address: str
	name: str
	pairing_timeout: int
	max_bonds: int
	state_file: Path
	sdp_record: Path
	friendly_names_file: Path


@dataclasses.dataclass(frozen=True)
class KeyboardConfig:
	num_lock_state_file: Path
	num_lock_default: bool


@dataclasses.dataclass(frozen=True)
class AppConfig:
	server: ServerConfig
	bluetooth: BluetoothConfig
	keyboard: KeyboardConfig
	commands: dict[str, str]


def load_config(path: str | Path) -> AppConfig:
	path = Path(path)
	parser = configparser.ConfigParser(interpolation=None)
	if not parser.read(path):
		raise ValueError(f"Configuration file not found: {path}")

	server = parser["teleNVDA"]
	bt = parser["bluetooth"]
	keyboard = parser["keyboard"] if parser.has_section("keyboard") else None
	bind = server.get("bind", "0.0.0.0").strip()
	if bind not in {"", "0.0.0.0", "::"}:
		try:
			ipaddress.ip_address(bind)
		except ValueError as exc:
			raise ValueError("teleNVDA.bind must be an IP address") from exc
	port = server.getint("port", 6837)
	if not 1 <= port <= 65535:
		raise ValueError("teleNVDA.port must be between 1 and 65535")
	channel = server.get("channel", "").strip()
	if len(channel) < 12 or channel.lower() in {"change-me-now", "password", "default"}:
		raise ValueError("teleNVDA.channel must be a non-default value of at least 12 characters")
	pairing_timeout = bt.getint("pairing_timeout", 120)
	if not 30 <= pairing_timeout <= 600:
		raise ValueError("bluetooth.pairing_timeout must be between 30 and 600 seconds")
	max_bonds = bt.getint("max_bonds", 8)
	if not 1 <= max_bonds <= 32:
		raise ValueError("bluetooth.max_bonds must be between 1 and 32")
	adapter_address = bt.get("adapter_address", "auto").strip() or "auto"
	if adapter_address.casefold() != "auto" and not re.fullmatch(
		r"(?i)([0-9a-f]{2}:){5}[0-9a-f]{2}", adapter_address
	):
		raise ValueError("bluetooth.adapter_address must be auto or a Bluetooth address")

	commands = dict(parser["commands"]) if parser.has_section("commands") else {}
	from .controls import compile_bindings
	compile_bindings(commands)
	if keyboard is None:
		num_lock_state_file = Path("/var/lib/telepi-keyboard/num-lock.json")
		num_lock_default = False
	else:
		num_lock_state_file = Path(
			keyboard.get("num_lock_state_file", "/var/lib/telepi-keyboard/num-lock.json")
		)
		num_lock_default = keyboard.getboolean("num_lock_default", False)
	return AppConfig(
		server=ServerConfig(
			bind=bind or "0.0.0.0",
			port=port,
			channel=channel,
			encryption_password=server.get("encryption_password", ""),
			certificate=Path(server.get("certificate", "/etc/telepi-keyboard/server.crt")),
			private_key=Path(server.get("private_key", "/etc/telepi-keyboard/server.key")),
			max_message_bytes=server.getint("max_message_bytes", 65_536),
		),
		bluetooth=BluetoothConfig(
			adapter_address=adapter_address,
			name=bt.get("name", "NVDA Bluetooth Keyboard"),
			pairing_timeout=pairing_timeout,
			max_bonds=max_bonds,
			state_file=Path(bt.get("state_file", "/var/lib/telepi-keyboard/state.json")),
			sdp_record=Path(bt.get("sdp_record", "/opt/telepi-keyboard/sdp/keyboard.xml")),
			friendly_names_file=Path(
				bt.get("friendly_names_file", "/var/lib/telepi-keyboard/device-names.json")
			),
		),
		keyboard=KeyboardConfig(
			num_lock_state_file=num_lock_state_file,
			num_lock_default=num_lock_default,
		),
		commands=commands,
	)
