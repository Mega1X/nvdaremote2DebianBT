from __future__ import annotations

import argparse
import socket
import subprocess
import sys
from pathlib import Path

from .adapters import discover_adapters, looks_like_vmware_virtual, select_adapter
from .config import load_config


def _virtualization() -> str:
	try:
		result = subprocess.run(
			["systemd-detect-virt"], capture_output=True, check=False, text=True, timeout=5
		)
		return result.stdout.strip() or "none"
	except (OSError, subprocess.SubprocessError):
		return "unknown"


def _btmgmt_info(index: str) -> str:
	try:
		result = subprocess.run(
			["btmgmt", "--index", index, "info"], capture_output=True, check=False, text=True, timeout=10
		)
	except (OSError, subprocess.SubprocessError) as exc:
		raise RuntimeError(f"Could not run btmgmt: {exc}") from exc
	if result.returncode:
		raise RuntimeError(result.stderr.strip() or "btmgmt could not inspect the adapter")
	return result.stdout


def supports_classic(info: str) -> bool:
	text = info.casefold().replace("br / edr", "br/edr")
	return "br/edr" in text or "bredr" in text


def probe_hid_psms(address: str) -> None:
	if not hasattr(socket, "AF_BLUETOOTH"):
		raise RuntimeError("This Linux Python build has no AF_BLUETOOTH socket support")
	sockets: list[socket.socket] = []
	try:
		for psm in (0x11, 0x13):
			connection = socket.socket(
				socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, getattr(socket, "BTPROTO_L2CAP", 0)
			)
			connection.bind((address, psm))
			connection.listen(1)
			sockets.append(connection)
	except PermissionError as exc:
		raise RuntimeError("Raw Bluetooth HID sockets require root; run preflight with sudo") from exc
	except OSError as exc:
		raise RuntimeError(f"Could not reserve Bluetooth HID PSMs 0x11 and 0x13: {exc}") from exc
	finally:
		for connection in sockets:
			connection.close()


def run(config_path: str | Path, probe_sockets: bool = True) -> int:
	if not sys.platform.startswith("linux"):
		raise RuntimeError("The Debian edition must run inside Linux, not on the Windows host")
	try:
		import dbus
	except ImportError as exc:
		raise RuntimeError("python3-dbus is missing") from exc

	config = load_config(config_path)
	bus = dbus.SystemBus()
	adapter = select_adapter(discover_adapters(bus, dbus), config.bluetooth.adapter_address)
	virtualization = _virtualization()
	print(f"Virtualization: {virtualization}")
	print(f"Selected adapter: {adapter.name}, {adapter.address}, {adapter.alias}")
	print(f"Hardware identity: {adapter.identity or 'not available'}")
	if looks_like_vmware_virtual(f"{adapter.identity} {adapter.alias}"):
		raise RuntimeError(
			"VMware Bluetooth sharing was detected. Disable sharing and use VM > Removable Devices "
			"> your USB Bluetooth adapter > Connect (Disconnect from Host)."
		)
	info = _btmgmt_info(adapter.name)
	if not supports_classic(info):
		raise RuntimeError("The selected adapter does not report Bluetooth Classic BR/EDR support")
	print("Bluetooth Classic BR/EDR: supported")
	if probe_sockets:
		probe_hid_psms(adapter.address)
		print("Raw HID L2CAP PSMs: available")
	else:
		print("Raw HID L2CAP PSMs: not probed because the service may own them")
	print("Preflight passed.")
	return 0


def main() -> int:
	parser = argparse.ArgumentParser(description="Validate a Debian Bluetooth adapter for TelePi Keyboard")
	parser.add_argument("--config", default="/etc/telepi-keyboard/config.ini")
	parser.add_argument("--skip-socket-probe", action="store_true")
	args = parser.parse_args()
	try:
		return run(args.config, not args.skip_socket_probe)
	except Exception as exc:
		print(f"Preflight failed: {exc}", file=sys.stderr)
		return 1


if __name__ == "__main__":
	sys.exit(main())
