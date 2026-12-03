from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
from pathlib import Path

from .bluetooth import BluetoothManager
from .config import AppConfig
from .controls import ControlRouter
from .hid import HIDState
from .protocol import KeyEvent
from .server import DirectNVDARemoteServer

log = logging.getLogger(__name__)


class BridgeApplication:
	def __init__(self, config: AppConfig):
		self.config = config
		self.server = DirectNVDARemoteServer(config.server, self.handle_key, self.handle_master_disconnect)
		self.bluetooth = BluetoothManager(config.bluetooth, self.server.announce)
		self._active_event_ns: int | None = None
		self.hid = HIDState(
			self._send_keyboard,
			self._send_consumer,
			self._load_num_lock(config.keyboard.num_lock_state_file, config.keyboard.num_lock_default),
		)
		self.bluetooth.on_disconnect = self.hid.release_all
		self.controls = ControlRouter(self.handle_command, self.hid.release_all, config.commands)
		self.bluetooth.on_device_menu_unavailable = self.controls.dismiss_device_menu
		self._stop = asyncio.Event()
		self._loop: asyncio.AbstractEventLoop | None = None
		self.bluetooth.on_adapter_removed = self.request_restart

	async def run(self) -> None:
		loop = asyncio.get_running_loop()
		self._loop = loop
		for sig in (signal.SIGINT, signal.SIGTERM):
			try:
				loop.add_signal_handler(sig, self._stop.set)
			except NotImplementedError:
				pass
		self.bluetooth.start()
		await self.server.start()
		await self._stop.wait()
		self.hid.release_all()
		self.bluetooth.stop()
		await self.server.stop()

	def request_restart(self) -> None:
		"""Exit cleanly when a USB adapter disappears; systemd restarts us."""
		if self._loop:
			self._loop.call_soon_threadsafe(self._stop.set)

	def handle_key(self, event: KeyEvent) -> None:
		self._active_event_ns = time.perf_counter_ns()
		try:
			if self.bluetooth.feed_pairing_key(event):
				return
			if self.controls.process(event):
				return
			if not self.hid.process(event) and event.pressed:
				log.debug("Unmapped virtual key: %#x scan=%r", event.vk_code, event.scan_code)
		finally:
			self._active_event_ns = None

	def _send_keyboard(self, report: bytes) -> None:
		self.bluetooth.send_keyboard(report, self._active_event_ns)

	def _send_consumer(self, report: bytes) -> None:
		self.bluetooth.send_consumer(report, self._active_event_ns)

	def handle_master_disconnect(self) -> None:
		# Also runs on authenticated takeover, before the new controller's keys.
		self.hid.release_all()
		self.controls.abandon_device_menu()
		self.controls.reset_key_state()

	def handle_command(self, command: str) -> None:
		log.info("TelePi control command: %s", command)
		if command == "pair":
			self.bluetooth.dispatch(self.bluetooth.begin_pairing)
		elif command == "device_menu_open":
			self.bluetooth.dispatch(self.bluetooth.open_device_menu)
		elif command == "device_menu_previous":
			self.bluetooth.dispatch(self.bluetooth.move_device_menu, -1)
		elif command == "device_menu_next":
			self.bluetooth.dispatch(self.bluetooth.move_device_menu, 1)
		elif command == "device_menu_select":
			self.bluetooth.dispatch(self.bluetooth.select_device_menu)
		elif command == "device_menu_cancel":
			self.bluetooth.dispatch(self.bluetooth.cancel_device_menu, "Bluetooth device menu cancelled.")
		elif command == "device_menu_timeout":
			self.bluetooth.dispatch(self.bluetooth.cancel_device_menu, "Bluetooth device menu timed out.")
		elif command == "device_menu_abandon":
			self.bluetooth.dispatch(self.bluetooth.cancel_device_menu, None)
		elif command == "num_lock":
			enabled = not self.hid.num_lock
			self._save_num_lock(self.config.keyboard.num_lock_state_file, enabled)
			self.hid.set_num_lock(enabled)
			self.server.announce(f"TelePi Num Lock {'on' if enabled else 'off'}.")
		elif command == "previous":
			self.bluetooth.dispatch(self.bluetooth.select_next, -1)
		elif command == "next":
			self.bluetooth.dispatch(self.bluetooth.select_next, 1)
		elif command == "connect":
			self.bluetooth.dispatch(self.bluetooth.connect_selected)
		elif command == "disconnect":
			self.bluetooth.dispatch(self.bluetooth.disconnect)
		elif command == "announce":
			status = f"TelePi Num Lock {'on' if self.hid.num_lock else 'off'}."
			self.bluetooth.dispatch(self.bluetooth.announce_selected, status)
		elif command == "arm_forget":
			binding = self.controls.binding_text("forget")
			self.server.announce(f"Release the final key, then press {binding} again within five seconds to forget the selected device.")
		elif command == "forget":
			self.bluetooth.dispatch(self.bluetooth.forget_selected)

	@staticmethod
	def _load_num_lock(path: Path, default: bool) -> bool:
		try:
			data = json.loads(path.read_text(encoding="utf-8"))
			if not isinstance(data, dict):
				return default
			value = data.get("enabled")
			return value if isinstance(value, bool) else default
		except (OSError, ValueError, TypeError):
			return default

	@staticmethod
	def _save_num_lock(path: Path, enabled: bool) -> None:
		path.parent.mkdir(parents=True, exist_ok=True)
		temporary = path.with_suffix(path.suffix + ".tmp")
		try:
			temporary.write_text(json.dumps({"enabled": enabled}) + "\n", encoding="utf-8")
			os.chmod(temporary, 0o600)
			os.replace(temporary, path)
		except Exception:
			try:
				temporary.unlink()
			except OSError:
				pass
			raise
