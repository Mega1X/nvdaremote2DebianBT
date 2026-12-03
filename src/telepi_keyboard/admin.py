from __future__ import annotations

import configparser
import getpass
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .controls import COMMAND_NAMES, DEFAULT_BINDINGS, compile_bindings


CONFIG_PATH = Path("/etc/telepi-keyboard/config.ini")
DEFAULT_NAMES_PATH = Path("/var/lib/telepi-keyboard/device-names.json")
SERVICE = "telepi-keyboard.service"
BLUETOOTH_SERVICE = "bluetooth.service"
ADDRESS_PATTERN = re.compile(r"^Device\s+(([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})\s+(.+)$")


def run_command(arguments: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
	return subprocess.run(arguments, check=check, capture_output=True, text=True)


def parse_paired_output(text: str) -> list[dict[str, str]]:
	devices = []
	for line in text.splitlines():
		match = ADDRESS_PATTERN.match(line.strip())
		if match:
			devices.append({"address": match.group(1).upper(), "name": match.group(3).strip()})
	return devices


def paired_devices() -> list[dict[str, str]]:
	result = run_command(["bluetoothctl", "devices", "Paired"], check=False)
	if result.returncode != 0:
		result = run_command(["bluetoothctl", "paired-devices"], check=False)
	if result.returncode != 0:
		raise RuntimeError((result.stderr or result.stdout or "bluetoothctl failed").strip())
	return parse_paired_output(result.stdout)


def read_config() -> configparser.ConfigParser:
	if not CONFIG_PATH.is_file():
		raise RuntimeError(f"TelePi configuration was not found at {CONFIG_PATH}")
	config = configparser.ConfigParser(interpolation=None)
	if not config.read(CONFIG_PATH):
		raise RuntimeError("TelePi configuration could not be read")
	return config


def names_path(config: configparser.ConfigParser) -> Path:
	return Path(config.get("bluetooth", "friendly_names_file", fallback=str(DEFAULT_NAMES_PATH)))


def load_names(path: Path) -> dict[str, str]:
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
		if not isinstance(data, dict):
			return {}
		return {str(address).casefold(): str(name) for address, name in data.items() if str(name).strip()}
	except (OSError, ValueError, TypeError):
		return {}


def atomic_json_write(path: Path, data: dict[str, str]) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
	try:
		with os.fdopen(fd, "w", encoding="utf-8") as output:
			json.dump(data, output, indent=2, sort_keys=True)
			output.write("\n")
		os.chmod(temporary, 0o600)
		os.replace(temporary, path)
	except Exception:
		try:
			os.unlink(temporary)
		except OSError:
			pass
		raise


def validate_config(config: configparser.ConfigParser) -> None:
	channel = config.get("teleNVDA", "channel", fallback="").strip()
	if len(channel) < 12 or channel.casefold() in {"change-me-now", "password", "default"}:
		raise ValueError("The channel key must be a non-default value of at least 12 characters")
	command_values = dict(config["commands"]) if config.has_section("commands") else {}
	compile_bindings(command_values)


def write_config(config: configparser.ConfigParser) -> Path:
	validate_config(config)
	backup = CONFIG_PATH.with_name(CONFIG_PATH.name + ".backup")
	shutil.copy2(CONFIG_PATH, backup)
	fd, temporary = tempfile.mkstemp(prefix=CONFIG_PATH.name + ".", dir=CONFIG_PATH.parent)
	try:
		with os.fdopen(fd, "w", encoding="utf-8") as output:
			config.write(output)
		os.chmod(temporary, 0o600)
		os.replace(temporary, CONFIG_PATH)
	except Exception:
		try:
			os.unlink(temporary)
		except OSError:
			pass
		raise
	return backup


def restart_telepi() -> None:
	run_command(["systemctl", "restart", SERVICE])
	run_command(["systemctl", "is-active", "--quiet", SERVICE])


def apply_config(config: configparser.ConfigParser) -> None:
	backup = write_config(config)
	try:
		restart_telepi()
	except Exception as exc:
		shutil.copy2(backup, CONFIG_PATH)
		run_command(["systemctl", "restart", SERVICE], check=False)
		raise RuntimeError("The new settings failed; the previous configuration was restored") from exc


def display_devices(devices: list[dict[str, str]], names: dict[str, str]) -> None:
	if not devices:
		print("No paired Bluetooth devices were found.")
		return
	for number, device in enumerate(devices, 1):
		spoken = names.get(device["address"].casefold(), device["name"])
		print(f"{number}. {spoken}; address {device['address']}; Bluetooth name {device['name']}")


def choose_device(config: configparser.ConfigParser) -> tuple[dict[str, str], dict[str, str], Path] | None:
	devices = paired_devices()
	path = names_path(config)
	names = load_names(path)
	display_devices(devices, names)
	if not devices:
		return None
	answer = input("Device number, or 0 to cancel: ").strip()
	if not answer.isdigit() or not 1 <= int(answer) <= len(devices):
		print("Cancelled.")
		return None
	return devices[int(answer) - 1], names, path


def change_channel() -> None:
	config = read_config()
	first = getpass.getpass("New channel key, at least 12 characters: ")
	second = getpass.getpass("Enter the new channel key again: ")
	if first != second:
		raise ValueError("The channel keys did not match")
	config["teleNVDA"]["channel"] = first
	apply_config(config)
	print("Channel key changed. Update the NVDA Remote client before reconnecting.")


def list_devices() -> None:
	config = read_config()
	display_devices(paired_devices(), load_names(names_path(config)))


def delete_device() -> None:
	config = read_config()
	choice = choose_device(config)
	if choice is None:
		return
	device, names, path = choice
	if input(f"Type DELETE to remove the bond for {device['address']}: ").strip() != "DELETE":
		print("Cancelled.")
		return
	run_command(["systemctl", "stop", SERVICE])
	try:
		result = run_command(["bluetoothctl", "remove", device["address"]], check=False)
		if result.returncode != 0 or "not available" in result.stdout.casefold():
			raise RuntimeError((result.stderr or result.stdout or "Bond removal failed").strip())
		names.pop(device["address"].casefold(), None)
		atomic_json_write(path, names)
	finally:
		run_command(["systemctl", "start", SERVICE], check=False)
	print("The selected Bluetooth bond was removed.")


def restart_bluetooth() -> None:
	if input("Type RESTART to restart Bluetooth and TelePi without deleting bonds: ").strip() != "RESTART":
		print("Cancelled.")
		return
	run_command(["systemctl", "stop", SERVICE])
	try:
		run_command(["systemctl", "restart", BLUETOOTH_SERVICE])
		run_command(["rfkill", "unblock", "bluetooth"], check=False)
		time.sleep(2)
	finally:
		run_command(["systemctl", "start", SERVICE])
	run_command(["systemctl", "is-active", "--quiet", SERVICE])
	print("Bluetooth and TelePi restarted. Existing bonds were preserved.")


def current_bindings(config: configparser.ConfigParser) -> dict[str, str]:
	values = dict(DEFAULT_BINDINGS)
	if config.has_section("commands"):
		values.update(dict(config["commands"]))
	compiled = compile_bindings(values)
	return {name: compiled[name].text for name in COMMAND_NAMES}


def change_binding() -> None:
	config = read_config()
	values = current_bindings(config)
	for number, name in enumerate(COMMAND_NAMES, 1):
		print(f"{number}. {name}: {values[name]}")
	print(f"{len(COMMAND_NAMES) + 1}. Restore every command to its default")
	answer = input("Command number, or 0 to cancel: ").strip()
	if not answer.isdigit():
		print("Cancelled.")
		return
	selection = int(answer)
	if selection == len(COMMAND_NAMES) + 1:
		values = dict(DEFAULT_BINDINGS)
	elif 1 <= selection <= len(COMMAND_NAMES):
		name = COMMAND_NAMES[selection - 1]
		print("Use plus-separated names such as alt+windows+enter or left_ctrl+left_alt+f12.")
		print("Supported modifiers: left or right ctrl, alt, shift, and windows.")
		new_value = input(f"New combination for {name}: ").strip()
		values[name] = new_value
	else:
		print("Cancelled.")
		return
	compiled = compile_bindings(values)
	if not config.has_section("commands"):
		config.add_section("commands")
	for name in COMMAND_NAMES:
		config["commands"][name] = compiled[name].text
	apply_config(config)
	print("Command combinations saved and TelePi restarted.")


def rename_device() -> None:
	config = read_config()
	choice = choose_device(config)
	if choice is None:
		return
	device, names, path = choice
	name = input("New spoken name, or type CLEAR to use the Bluetooth name: ").strip()
	if name == "CLEAR":
		names.pop(device["address"].casefold(), None)
	elif not name or len(name) > 80 or any(ord(character) < 32 for character in name):
		raise ValueError("The spoken name must contain 1 to 80 printable characters")
	else:
		names[device["address"].casefold()] = name
	atomic_json_write(path, names)
	print("The spoken device name was saved. No service restart was required.")


def menu() -> None:
	actions = {
		"1": change_channel,
		"2": list_devices,
		"3": delete_device,
		"4": restart_bluetooth,
		"5": change_binding,
		"6": rename_device,
	}
	while True:
		print("\nTelePi Keyboard administration")
		print("1. Change the NVDA Remote channel key")
		print("2. List paired Bluetooth devices")
		print("3. Delete a paired Bluetooth device")
		print("4. Restart Bluetooth and TelePi")
		print("5. Change command key combinations")
		print("6. Change a device's spoken name")
		print("0. Exit")
		answer = input("Choice: ").strip()
		if answer == "0":
			return
		action = actions.get(answer)
		if action is None:
			print("Unknown choice.")
			continue
		try:
			action()
		except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
			print(f"Operation failed: {exc}")


def main() -> int:
	if not hasattr(os, "geteuid") or os.geteuid() != 0:
		print("Run this program with sudo: sudo telepi-admin")
		return 1
	try:
		menu()
	except (EOFError, KeyboardInterrupt):
		print("\nAdministration cancelled.")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
