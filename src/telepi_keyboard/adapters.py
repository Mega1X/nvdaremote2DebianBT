from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any, Iterable


@dataclasses.dataclass(frozen=True)
class AdapterInfo:
	path: str
	name: str
	address: str
	alias: str
	identity: str = ""


def sysfs_identity(adapter_name: str, root: Path = Path("/sys/class/bluetooth")) -> str:
	"""Return USB/PCI identity text without relying on a stable sysfs depth."""
	try:
		device = (root / adapter_name / "device").resolve(strict=True)
	except OSError:
		return ""
	values: list[str] = []
	for directory in (device, *device.parents):
		for filename in ("manufacturer", "product", "idVendor", "idProduct", "vendor", "device"):
			try:
				value = (directory / filename).read_text(encoding="utf-8", errors="replace").strip()
			except OSError:
				continue
			if value and value not in values:
				values.append(value)
		if directory == Path("/sys"):
			break
	return " ".join(values)


def looks_like_vmware_virtual(identity: str) -> bool:
	text = re.sub(r"\s+", " ", identity.casefold())
	return any(
		phrase in text
		for phrase in (
			"vmware virtual bluetooth",
			"vmware bluetooth virtual",
			"vmware bluetooth adapter",
		)
	)


def select_adapter(adapters: Iterable[AdapterInfo], configured_address: str) -> AdapterInfo:
	available = list(adapters)
	if not available:
		raise RuntimeError("No Linux Bluetooth adapter was found")
	configured_address = configured_address.strip()
	if configured_address and configured_address.casefold() != "auto":
		for adapter in available:
			if adapter.address.casefold() == configured_address.casefold():
				return adapter
		addresses = ", ".join(adapter.address for adapter in available)
		raise RuntimeError(f"Configured Bluetooth adapter {configured_address} is unavailable; found: {addresses}")
	if len(available) != 1:
		choices = ", ".join(f"{item.address} ({item.alias})" for item in available)
		raise RuntimeError(f"Multiple Bluetooth adapters were found; set bluetooth.adapter_address to one of: {choices}")
	return available[0]


def discover_adapters(bus: Any, dbus_module: Any) -> list[AdapterInfo]:
	manager = dbus_module.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
	result: list[AdapterInfo] = []
	for path, interfaces in manager.GetManagedObjects().items():
		properties = interfaces.get("org.bluez.Adapter1")
		if not properties:
			continue
		name = str(path).rsplit("/", 1)[-1]
		result.append(
			AdapterInfo(
				path=str(path),
				name=name,
				address=str(properties.get("Address", "")),
				alias=str(properties.get("Alias", name)),
				identity=sysfs_identity(name),
			)
		)
	return sorted(result, key=lambda item: item.name)
