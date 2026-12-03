from __future__ import annotations

import json
import logging
import os
import queue
import re
import socket
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .adapters import AdapterInfo, discover_adapters, looks_like_vmware_virtual, select_adapter
from .config import BluetoothConfig
from .protocol import KeyEvent

log = logging.getLogger(__name__)

try:
	import dbus
	import dbus.service
	from dbus.mainloop.glib import DBusGMainLoop
	from gi.repository import GLib
	except_import_error = None
except ImportError as exc:  # Hardware-free tests can still import this module.
	dbus = None  # type: ignore[assignment]
	GLib = None  # type: ignore[assignment]
	except_import_error = exc


HID_UUID = "00001124-0000-1000-8000-00805f9b34fb"
BLUEZ_SERVICE = "org.bluez"
AGENT_PATH = "/org/telepi/keyboard/agent"
PROFILE_PATH = "/org/telepi/keyboard/profile"
PSM_CONTROL = 0x11
PSM_INTERRUPT = 0x13
LATENCY_WARNING_MS = 50.0

HIDP_TRANS_HANDSHAKE = 0x00
HIDP_TRANS_HID_CONTROL = 0x10
HIDP_TRANS_GET_REPORT = 0x40
HIDP_TRANS_SET_REPORT = 0x50
HIDP_TRANS_GET_PROTOCOL = 0x60
HIDP_TRANS_SET_PROTOCOL = 0x70
HIDP_TRANS_GET_IDLE = 0x80
HIDP_TRANS_SET_IDLE = 0x90
HIDP_TRANS_DATA = 0xA0
HIDP_TRANS_DATC = 0xB0

HIDP_HSHK_SUCCESSFUL = 0x00
HIDP_HSHK_ERR_INVALID_REPORT_ID = 0x02
HIDP_HSHK_ERR_UNSUPPORTED_REQUEST = 0x03
HIDP_HSHK_ERR_INVALID_PARAMETER = 0x04

HIDP_CTRL_SUSPEND = 0x03
HIDP_CTRL_EXIT_SUSPEND = 0x04
HIDP_CTRL_VIRTUAL_CABLE_UNPLUG = 0x05

HIDP_DATA_RTYPE_OTHER = 0x00
HIDP_DATA_RTYPE_INPUT = 0x01
HIDP_PROTO_BOOT = 0x00
HIDP_PROTO_REPORT = 0x01

RECONNECT_INITIAL_SECONDS = 2.0
RECONNECT_MAX_SECONDS = 30.0

# Linux <bluetooth/bluetooth.h>. Python does not export these constants.
SOL_BLUETOOTH = 274
BT_SECURITY = 4
# MEDIUM requires an encrypted link, which in turn requires a stored bond.
# HIGH would additionally require MITM protection and reject Just Works hosts.
BT_SECURITY_MEDIUM = 2

# A bond reported shortly after the pairing window closes is still legitimate:
# BlueZ may deliver the Paired/Bonded signal after the HID connection that
# closed the window.
PAIRING_GRACE_SECONDS = 30.0


def variant_boolean(value: bool) -> Any:
	return dbus.Boolean(value, variant_level=1)


def variant_string(value: str) -> Any:
	return dbus.String(value, variant_level=1)


class LatencyTracker:
	"""Aggregates server-side key-to-kernel timing without logging every key."""

	def __init__(self, report_interval: int = 100):
		self.report_interval = report_interval
		self.count = 0
		self.total_ms = 0.0
		self.maximum_ms = 0.0

	def record(self, received_ns: int, queued_ns: int, sent_ns: int) -> tuple[float, str | None]:
		processing_ms = max(0.0, (queued_ns - received_ns) / 1_000_000)
		queue_ms = max(0.0, (sent_ns - queued_ns) / 1_000_000)
		total_ms = max(0.0, (sent_ns - received_ns) / 1_000_000)
		self.count += 1
		self.total_ms += total_ms
		self.maximum_ms = max(self.maximum_ms, total_ms)
		if total_ms >= LATENCY_WARNING_MS:
			return total_ms, (
				f"Slow HID report: total={total_ms:.1f} ms, processing={processing_ms:.1f} ms, "
				f"sender_queue={queue_ms:.1f} ms"
			)
		if self.count % self.report_interval == 0:
			average = self.total_ms / self.count
			return total_ms, (
				f"HID latency summary: reports={self.count}, average={average:.1f} ms, "
				f"maximum={self.maximum_ms:.1f} ms"
			)
		return total_ms, None


class HIDPControlState:
	"""Implements the Bluetooth HID control-channel transactions used by keyboards."""

	def __init__(self):
		self._lock = threading.RLock()
		self._reports: dict[int, bytes] = {
			1: bytes([1, 0, 0, 0, 0, 0, 0, 0, 0]),
			2: bytes([2, 0, 0]),
		}
		self.protocol = HIDP_PROTO_REPORT
		self.idle_rate = 0
		self.suspended = False
		self.virtual_cable_unplugged = False

	def reset_connection(self) -> None:
		with self._lock:
			self.protocol = HIDP_PROTO_REPORT
			self.idle_rate = 0
			self.suspended = False
			self.virtual_cable_unplugged = False

	def record_input_report(self, report: bytes) -> None:
		if not report:
			return
		with self._lock:
			self._reports[report[0]] = bytes(report)

	def format_input_report(self, report: bytes) -> bytes | None:
		"""Return report-mode or boot-keyboard payload for the current protocol."""
		if not report:
			return None
		with self._lock:
			if self.protocol == HIDP_PROTO_BOOT:
				return report[1:] if report[0] == 1 else None
			return report

	def current_input_reports(self) -> tuple[bytes, ...]:
		with self._lock:
			return tuple(self._reports[report_id] for report_id in sorted(self._reports))

	def handle(self, packet: bytes) -> bytes | None:
		if not packet:
			return None
		transaction = packet[0] & 0xF0
		parameter = packet[0] & 0x0F
		with self._lock:
			if transaction == HIDP_TRANS_HID_CONTROL:
				if parameter == HIDP_CTRL_SUSPEND:
					self.suspended = True
				elif parameter == HIDP_CTRL_EXIT_SUSPEND:
					self.suspended = False
				elif parameter == HIDP_CTRL_VIRTUAL_CABLE_UNPLUG:
					self.virtual_cable_unplugged = True
				return None
			if transaction == HIDP_TRANS_GET_REPORT:
				if len(packet) < 2:
					return bytes([HIDP_HSHK_ERR_INVALID_PARAMETER])
				report = self._reports.get(packet[1])
				if report is None:
					return bytes([HIDP_HSHK_ERR_INVALID_REPORT_ID])
				return bytes([HIDP_TRANS_DATA | (parameter & 0x03)]) + report
			if transaction == HIDP_TRANS_SET_REPORT:
				# The descriptor has no keyboard-output report, but accepting a
				# well-formed report is compatible with hosts that still send LEDs.
				return bytes([
					HIDP_HSHK_SUCCESSFUL if len(packet) >= 2 else HIDP_HSHK_ERR_INVALID_PARAMETER
				])
			if transaction == HIDP_TRANS_GET_PROTOCOL:
				return bytes([HIDP_TRANS_DATA | HIDP_DATA_RTYPE_OTHER, self.protocol])
			if transaction == HIDP_TRANS_SET_PROTOCOL:
				if parameter not in {HIDP_PROTO_BOOT, HIDP_PROTO_REPORT}:
					return bytes([HIDP_HSHK_ERR_INVALID_PARAMETER])
				self.protocol = parameter
				return bytes([HIDP_HSHK_SUCCESSFUL])
			if transaction == HIDP_TRANS_GET_IDLE:
				return bytes([HIDP_TRANS_DATA | HIDP_DATA_RTYPE_OTHER, self.idle_rate])
			if transaction == HIDP_TRANS_SET_IDLE:
				if len(packet) < 2:
					return bytes([HIDP_HSHK_ERR_INVALID_PARAMETER])
				self.idle_rate = packet[1]
				return bytes([HIDP_HSHK_SUCCESSFUL])
			if transaction in {HIDP_TRANS_HANDSHAKE, HIDP_TRANS_DATA, HIDP_TRANS_DATC}:
				return None
			return bytes([HIDP_HSHK_ERR_UNSUPPORTED_REQUEST])


class PairingInput:
	"""Collects an SSP passkey from NVDA Remote while BlueZ waits for it."""

	def __init__(self, announce: Callable[[str], None], timeout: int):
		self._announce = announce
		self._timeout = timeout
		self._condition = threading.Condition()
		self._waiting = False
		self._digits = ""
		self._completed = False
		self._cancelled = False

	@property
	def waiting(self) -> bool:
		with self._condition:
			return self._waiting

	def request(self) -> int:
		with self._condition:
			self._waiting = True
			self._digits = ""
			self._completed = False
			self._cancelled = False
		self._announce("Type the Bluetooth passkey shown on the mobile device, then press Enter.")
		log.info("BlueZ requested passkey input from NVDA Remote")
		deadline = time.monotonic() + self._timeout
		with self._condition:
			while not self._completed and not self._cancelled:
				remaining = deadline - time.monotonic()
				if remaining <= 0:
					self._cancelled = True
					break
				self._condition.wait(remaining)
			self._waiting = False
			if self._cancelled or not self._digits:
				log.warning("Bluetooth passkey entry cancelled or timed out")
				raise RuntimeError("Bluetooth passkey entry was cancelled")
			log.info("Bluetooth passkey accepted with %d digits", len(self._digits))
			return int(self._digits)

	def cancel(self) -> None:
		with self._condition:
			self._cancelled = True
			self._condition.notify_all()
		if self._waiting:
			log.info("Bluetooth passkey input was cancelled")

	def feed(self, event: KeyEvent) -> bool:
		with self._condition:
			if not self._waiting:
				return False
			if not event.pressed:
				return True
			vk = event.vk_code
			if 0x30 <= vk <= 0x39 and len(self._digits) < 6:
				self._digits += chr(vk)
				self._announce(f"{len(self._digits)} digit{'s' if len(self._digits) != 1 else ''} entered.")
				log.info("Bluetooth passkey input now contains %d digit(s)", len(self._digits))
			elif 0x60 <= vk <= 0x69 and len(self._digits) < 6:
				self._digits += str(vk - 0x60)
				self._announce(f"{len(self._digits)} digit{'s' if len(self._digits) != 1 else ''} entered.")
				log.info("Bluetooth passkey input now contains %d digit(s)", len(self._digits))
			elif vk == 0x08:
				self._digits = self._digits[:-1]
				self._announce(f"{len(self._digits)} digits remain.")
				log.info("Bluetooth passkey Backspace; %d digit(s) remain", len(self._digits))
			elif vk == 0x1B:
				log.info("Bluetooth passkey entry cancelled with Escape")
				self._cancelled = True
				self._condition.notify_all()
			elif vk == 0x0D:
				if 1 <= len(self._digits) <= 6:
					log.info("Bluetooth passkey submitted from NVDA Remote")
					self._completed = True
					self._condition.notify_all()
				else:
					self._announce("Enter between one and six passkey digits.")
			return True


if dbus is not None:
	class PairingAgent(dbus.service.Object):
		def __init__(
			self,
			bus: Any,
			pairing_input: PairingInput,
			announce: Callable[[str], None],
			pairing_open: Callable[[], bool],
		):
			super().__init__(bus, AGENT_PATH)
			self._input = pairing_input
			self._announce = announce
			self._pairing_open = pairing_open

		def _require_pairing_window(self, request: str, device: str) -> None:
			"""Refuse every pairing request unless the user opened the window."""
			if not self._pairing_open():
				log.warning("Rejected BlueZ %s for %s: the pairing window is closed", request, device)
				raise dbus.exceptions.DBusException(
					"org.bluez.Error.Rejected", "TelePi pairing is not open"
				)

		@dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
		def Release(self) -> None:
			self._input.cancel()

		@dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="s")
		def RequestPinCode(self, device: str) -> str:
			log.info("BlueZ RequestPinCode for %s", device)
			self._require_pairing_window("RequestPinCode", device)
			return f"{self._input.request():06d}"

		@dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="u")
		def RequestPasskey(self, device: str) -> int:
			log.info("BlueZ RequestPasskey for %s", device)
			self._require_pairing_window("RequestPasskey", device)
			return self._input.request()

		@dbus.service.method("org.bluez.Agent1", in_signature="ou", out_signature="")
		def RequestConfirmation(self, device: str, passkey: int) -> None:
			log.info("BlueZ RequestConfirmation for %s", device)
			self._require_pairing_window("RequestConfirmation", device)
			self._announce(f"Confirming Bluetooth passkey {passkey:06d}.")

		@dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="")
		def RequestAuthorization(self, device: str) -> None:
			# Just Works pairing: no passkey, so the window is the only protection.
			log.info("BlueZ RequestAuthorization for %s", device)
			self._require_pairing_window("RequestAuthorization", device)
			self._announce("Pairing a Bluetooth device without a passkey.")

		@dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
		def AuthorizeService(self, device: str, uuid: str) -> None:
			log.info("BlueZ AuthorizeService for %s: %s", device, uuid)
			if uuid.lower() != HID_UUID:
				raise dbus.exceptions.DBusException("org.bluez.Error.Rejected", "Only HID is authorized")

		@dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
		def Cancel(self) -> None:
			log.info("BlueZ cancelled the pairing-agent request")
			self._input.cancel()
			self._announce("Bluetooth pairing cancelled.")


	class HIDProfile(dbus.service.Object):
		def __init__(self, bus: Any):
			super().__init__(bus, PROFILE_PATH)

		@dbus.service.method("org.bluez.Profile1", in_signature="", out_signature="")
		def Release(self) -> None:
			return None

		@dbus.service.method("org.bluez.Profile1", in_signature="oha{sv}", out_signature="")
		def NewConnection(self, device: str, fd: Any, properties: dict[str, Any]) -> None:
			# Raw HID L2CAP sockets are used. Close any duplicate fd delivered by BlueZ.
			try:
				os.close(fd.take())
			except Exception:
				log.debug("Unable to close BlueZ profile fd", exc_info=True)

		@dbus.service.method("org.bluez.Profile1", in_signature="o", out_signature="")
		def RequestDisconnection(self, device: str) -> None:
			return None

		@dbus.service.method("org.bluez.Profile1", in_signature="o", out_signature="")
		def Cancel(self, device: str) -> None:
			return None


class ClassicHIDTransport:
	"""Bluetooth Classic HIDP transport using Linux L2CAP sockets."""

	def __init__(
		self,
		adapter_address: str,
		on_connection: Callable[[str | None], None],
		accept_peer: Callable[[str], bool] = lambda _address: True,
		on_peer_rejected: Callable[[str], None] = lambda _address: None,
	):
		self.adapter_address = adapter_address
		self._on_connection = on_connection
		# Consulted before a connection is installed, so no report can ever be
		# sent to a peer that is later found to be the wrong target.
		self._accept_peer = accept_peer
		self._on_peer_rejected = on_peer_rejected
		self._control: socket.socket | None = None
		self._interrupt: socket.socket | None = None
		self._connected_address: str | None = None
		self._unplugged_address: str | None = None
		self._listener_control: socket.socket | None = None
		self._listener_interrupt: socket.socket | None = None
		self._lock = threading.RLock()
		self._stop = threading.Event()
		self._connecting_address: str | None = None
		self._connect_generation = 0
		self._listener_thread: threading.Thread | None = None
		self._sender_queue: queue.Queue[tuple[bytes, int | None, int] | None] = queue.Queue(maxsize=512)
		self._sender_thread: threading.Thread | None = None
		self._latency = LatencyTracker()
		self._control_state = HIDPControlState()

	@property
	def connected(self) -> bool:
		with self._lock:
			return self._interrupt is not None

	@property
	def connected_address(self) -> str | None:
		with self._lock:
			return self._connected_address

	@property
	def connecting(self) -> bool:
		with self._lock:
			return self._connecting_address is not None

	def consume_virtual_cable_unplug(self) -> str | None:
		"""Return the address of the host that sent Virtual Cable Unplug, once.

		None means no unplug, or one whose sender could not be identified; the
		caller must then treat it as an ordinary connection loss and delete nothing.
		"""
		with self._lock:
			unplugged = self._control_state.virtual_cable_unplugged
			address = self._unplugged_address
			self._control_state.virtual_cable_unplugged = False
			self._unplugged_address = None
			return address if unplugged else None

	def start(self) -> None:
		if not hasattr(socket, "AF_BLUETOOTH"):
			raise RuntimeError("This Python build does not support Linux Bluetooth sockets")
		# Bind before reporting startup success. This catches missing privileges,
		# unsuitable virtual radios, and another service claiming the HID PSMs.
		self._open_listeners()
		self._sender_thread = threading.Thread(target=self._sender_loop, name="hid-report-sender", daemon=True)
		self._sender_thread.start()
		self._listener_thread = threading.Thread(target=self._listen, name="hid-l2cap-listener", daemon=True)
		self._listener_thread.start()

	def stop(self) -> None:
		self._stop.set()
		self.disconnect()
		self._sender_queue.put_nowait(None)
		for listener in (self._listener_control, self._listener_interrupt):
			if listener:
				try:
					listener.close()
				except OSError:
					pass

	def _new_socket(self) -> socket.socket:
		proto = getattr(socket, "BTPROTO_L2CAP", 0)
		connection = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, proto)
		# Without this, L2CAP defaults to BT_SECURITY_LOW and an unpaired device
		# can open the HID channels. Accepted sockets inherit the listener's level.
		# Failing here is deliberate: never run the HID channels unprotected.
		try:
			connection.setsockopt(SOL_BLUETOOTH, BT_SECURITY, struct.pack("BB", BT_SECURITY_MEDIUM, 0))
		except OSError:
			connection.close()
			raise
		return connection

	def _open_listeners(self) -> None:
		control_listener = self._new_socket()
		interrupt_listener = self._new_socket()
		try:
			control_listener.bind((self.adapter_address, PSM_CONTROL))
			interrupt_listener.bind((self.adapter_address, PSM_INTERRUPT))
			control_listener.listen(1)
			interrupt_listener.listen(1)
		except OSError:
			control_listener.close()
			interrupt_listener.close()
			raise
		self._listener_control, self._listener_interrupt = control_listener, interrupt_listener

	def _listen(self) -> None:
		while not self._stop.is_set():
			try:
				if not self._listener_control or not self._listener_interrupt:
					self._open_listeners()
				control_listener = self._listener_control
				interrupt_listener = self._listener_interrupt
				control, control_peer = control_listener.accept()
				interrupt, interrupt_peer = interrupt_listener.accept()
				if control_peer[0] != interrupt_peer[0]:
					control.close()
					interrupt.close()
					continue
				if not self._accept_peer(control_peer[0]):
					log.warning("Rejected inbound Bluetooth HID connection from %s", control_peer[0])
					for connection in (control, interrupt):
						try:
							connection.shutdown(socket.SHUT_RDWR)
						except OSError:
							pass
						connection.close()
					self._on_peer_rejected(control_peer[0])
					continue
				log.info("Incoming Bluetooth HID connection from %s", control_peer[0])
				self._install_connection(control, interrupt, control_peer[0])
				threading.Thread(target=self._control_loop, args=(control,), daemon=True).start()
				while self.connected and not self._stop.wait(0.5):
					pass
			except OSError as exc:
				if not self._stop.is_set():
					log.exception("Bluetooth HID listener failed; retrying: %s", exc)
					time.sleep(2)
			finally:
				for listener in (self._listener_control, self._listener_interrupt):
					if listener:
						try:
							listener.close()
						except OSError:
							pass
				self._listener_control = self._listener_interrupt = None

	def connect(self, address: str) -> None:
		with self._lock:
			if self._connected_address == address or self._connecting_address is not None:
				return
			self._connect_generation += 1
			generation = self._connect_generation
			self._connecting_address = address

		def worker() -> None:
			control = self._new_socket()
			interrupt = self._new_socket()
			try:
				log.info("Opening outbound Bluetooth HID connection to %s", address)
				control.settimeout(12)
				interrupt.settimeout(12)
				control.connect((address, PSM_CONTROL))
				interrupt.connect((address, PSM_INTERRUPT))
				control.settimeout(None)
				interrupt.settimeout(None)
				# The selection may have changed while this attempt was in flight.
				if not self._accept_peer(address):
					raise OSError(f"{address} is no longer the selected Bluetooth target")
				if not self._install_connection(control, interrupt, address, generation):
					control.close()
					interrupt.close()
					return
				self._control_loop(control)
			except OSError as exc:
				log.warning("Bluetooth HID connection to %s failed: %s", address, exc)
				control.close()
				interrupt.close()
				with self._lock:
					current_attempt = (
						self._connect_generation == generation and self._connecting_address == address
					)
					if current_attempt:
						self._connecting_address = None
				if current_attempt and not self.connected:
					self._on_connection(None)

		threading.Thread(target=worker, name="hid-connect", daemon=True).start()

	def _install_connection(
		self,
		control: socket.socket,
		interrupt: socket.socket,
		address: str,
		expected_generation: int | None = None,
	) -> bool:
		with self._lock:
			if expected_generation is not None and expected_generation != self._connect_generation:
				return False
			self._connect_generation += 1
			self._connecting_address = None
			for connection in (self._control, self._interrupt):
				if connection:
					try:
						connection.shutdown(socket.SHUT_RDWR)
					except OSError:
						pass
					connection.close()
			interrupt.settimeout(2.0)
			self._control, self._interrupt = control, interrupt
			self._connected_address = address
			self._control_state.reset_connection()
		self._clear_sender_queue()
		log.info("Bluetooth HID channels established with %s", address)
		self._on_connection(address)
		return True

	def _control_loop(self, control: socket.socket) -> None:
		try:
			while not self._stop.is_set():
				packet = control.recv(64)
				if not packet:
					log.info("Bluetooth HID peer closed the control channel")
					break
				response = self._control_state.handle(packet)
				if response is not None:
					control.sendall(response)
				if self._control_state.virtual_cable_unplugged:
					# Record the sender now: disconnect() clears the address.
					with self._lock:
						if self._control is control:
							self._unplugged_address = self._connected_address
					log.info("Bluetooth host %s requested virtual-cable unplug", self._unplugged_address)
					break
		except OSError as exc:
			if not self._stop.is_set():
				log.info("Bluetooth HID control channel closed: %s", exc)
		finally:
			# A replacement connection may already be installed. An obsolete
			# control thread must not close that newer target.
			self.disconnect(expected_control=control)

	def send(self, payload: bytes, received_ns: int | None = None) -> None:
		self._control_state.record_input_report(payload)
		with self._lock:
			if not self._interrupt:
				return
		try:
			self._sender_queue.put_nowait((payload, received_ns, time.perf_counter_ns()))
		except queue.Full:
			log.error("Bluetooth HID sender queue is full; dropping a report and disconnecting")
			self.disconnect()

	def resend_current_reports(self) -> None:
		for report in self._control_state.current_input_reports():
			self.send(report)

	def _sender_loop(self) -> None:
		while True:
			item = self._sender_queue.get()
			if item is None:
				return
			payload, received_ns, queued_ns = item
			try:
				with self._lock:
					connection = self._interrupt
					if not connection:
						continue
					wire_payload = self._control_state.format_input_report(payload)
					if wire_payload is None:
						continue
					connection.sendall(b"\xA1" + wire_payload)
			except OSError as exc:
				log.warning("Bluetooth HID report send failed: %s", exc)
				self.disconnect(expected_interrupt=connection)
				continue
			if received_ns is not None:
				_, message = self._latency.record(received_ns, queued_ns, time.perf_counter_ns())
				if message:
					if message.startswith("Slow"):
						log.warning(message)
					else:
						log.info(message)

	def disconnect(
		self,
		notify: bool = True,
		expected_control: socket.socket | None = None,
		expected_interrupt: socket.socket | None = None,
	) -> None:
		with self._lock:
			if expected_control is not None and self._control is not expected_control:
				return
			if expected_interrupt is not None and self._interrupt is not expected_interrupt:
				return
			self._connect_generation += 1
			for connection in (self._control, self._interrupt):
				if connection:
					try:
						connection.shutdown(socket.SHUT_RDWR)
					except OSError:
						pass
					connection.close()
			self._control = self._interrupt = None
			self._connected_address = None
			self._connecting_address = None
		self._clear_sender_queue()
		if notify:
			self._on_connection(None)

	def _clear_sender_queue(self) -> None:
		while True:
			try:
				self._sender_queue.get_nowait()
			except queue.Empty:
				break


class BluetoothManager:
	def __init__(self, config: BluetoothConfig, announce: Callable[[str], None]):
		if dbus is None:
			raise RuntimeError(f"python3-dbus and python3-gi are required: {except_import_error}")
		self.config = config
		self.announce = announce
		self.pairing_input = PairingInput(announce, config.pairing_timeout)
		self._bus: Any = None
		self._adapter_path = ""
		self.adapter_info: AdapterInfo | None = None
		self._agent: Any = None
		self._profile: Any = None
		self._glib_loop: Any = None
		self._pair_timer: threading.Timer | None = None
		self._reconnect_timer: threading.Timer | None = None
		self._reconnect_delay = RECONNECT_INITIAL_SECONDS
		self._reconnect_enabled = True
		self._pairing_active = False
		self._bond_grace_until = 0.0
		self._next_rejection_announcement = 0.0
		# Refreshed by paired_devices() on the GLib thread; read by the L2CAP
		# listener thread, so it is replaced atomically rather than mutated.
		self._paired_addresses: frozenset[str] = frozenset()
		self._suppress_activity_reconnect = False
		self._loss_announced = False
		self._connect_generation = 0
		self._selected_address: str | None = self._load_selected()
		self._device_menu_devices: list[dict[str, str]] | None = None
		self._device_menu_index = 0
		self.transport: ClassicHIDTransport | None = None
		self.on_disconnect: Callable[[], None] = lambda: None
		self.on_adapter_removed: Callable[[], None] = lambda: None
		self.on_device_menu_unavailable: Callable[[], None] = lambda: None

	def start(self) -> None:
		DBusGMainLoop(set_as_default=True)
		self._bus = dbus.SystemBus()
		self.adapter_info = select_adapter(discover_adapters(self._bus, dbus), self.config.adapter_address)
		if looks_like_vmware_virtual(f"{self.adapter_info.identity} {self.adapter_info.alias}"):
			raise RuntimeError(
				"VMware's shared virtual Bluetooth controller cannot advertise a keyboard. "
				"Disable Bluetooth sharing and pass a complete physical USB Bluetooth adapter to the VM."
			)
		self._adapter_path = self.adapter_info.path
		adapter = self._bus.get_object(BLUEZ_SERVICE, self._adapter_path)
		props = dbus.Interface(adapter, "org.freedesktop.DBus.Properties")
		props.Set("org.bluez.Adapter1", "Powered", variant_boolean(True))
		props.Set("org.bluez.Adapter1", "Alias", variant_string(self.config.name))
		# Existing bonds reconnect normally while Pairable is off. New bonds are
		# allowed only inside the window opened by the pair command.
		props.Set("org.bluez.Adapter1", "Discoverable", variant_boolean(False))
		props.Set("org.bluez.Adapter1", "Pairable", variant_boolean(False))

		self._agent = PairingAgent(self._bus, self.pairing_input, self.announce, self.pairing_window_open)
		agent_manager = dbus.Interface(self._bus.get_object(BLUEZ_SERVICE, "/org/bluez"), "org.bluez.AgentManager1")
		try:
			agent_manager.RegisterAgent(AGENT_PATH, "KeyboardOnly")
		except dbus.exceptions.DBusException as exc:
			if "AlreadyExists" not in str(exc):
				raise
		agent_manager.RequestDefaultAgent(AGENT_PATH)

		self._profile = HIDProfile(self._bus)
		profile_manager = dbus.Interface(self._bus.get_object(BLUEZ_SERVICE, "/org/bluez"), "org.bluez.ProfileManager1")
		record = self.config.sdp_record.read_text(encoding="utf-8").replace("@DEVICE_NAME@", self.config.name)
		options = {
			"Name": self.config.name,
			"ServiceRecord": record,
			"Role": "server",
			"RequireAuthentication": True,
			"RequireAuthorization": False,
			"AutoConnect": True,
		}
		try:
			profile_manager.RegisterProfile(PROFILE_PATH, HID_UUID, options)
		except dbus.exceptions.DBusException as exc:
			if "AlreadyExists" not in str(exc):
				raise

		address = self.adapter_info.address
		self.paired_devices()  # Populate the bond cache before the listener can accept.
		self.transport = ClassicHIDTransport(
			address, self._connection_changed, self._peer_allowed, self._peer_rejected
		)
		self.transport.start()
		self._bus.add_signal_receiver(
			self._interfaces_removed,
			dbus_interface="org.freedesktop.DBus.ObjectManager",
			signal_name="InterfacesRemoved",
		)
		self._bus.add_signal_receiver(
			self._properties_changed,
			dbus_interface="org.freedesktop.DBus.Properties",
			signal_name="PropertiesChanged",
			path_keyword="path",
		)
		self._glib_loop = GLib.MainLoop()
		threading.Thread(target=self._glib_loop.run, name="bluez-dbus", daemon=True).start()
		for device in self.paired_devices():
			self._set_device_trusted(device["path"])
		self.announce("Bluetooth keyboard service started.")
		# Give BlueZ and the listener a moment to settle before trying the saved target.
		self._schedule_automatic_reconnect(RECONNECT_INITIAL_SECONDS, replace=True)

	def stop(self) -> None:
		self._reconnect_enabled = False
		self._cancel_reconnect_timer()
		if self._pair_timer:
			self._pair_timer.cancel()
		if self.transport:
			self.transport.stop()
		if self._glib_loop:
			self._glib_loop.quit()

	def feed_pairing_key(self, event: KeyEvent) -> bool:
		return self.pairing_input.feed(event)

	def send_keyboard(self, report: bytes, received_ns: int | None = None) -> None:
		if self.transport:
			self.transport.send(report, received_ns)
			if not self.transport.connected and not self._suppress_activity_reconnect:
				self._request_reconnect_on_activity()

	def send_consumer(self, report: bytes, received_ns: int | None = None) -> None:
		if self.transport:
			self.transport.send(report, received_ns)
			if not self.transport.connected and not self._suppress_activity_reconnect:
				self._request_reconnect_on_activity()

	def dispatch(self, callback: Callable[..., None], *args: Any) -> None:
		"""Run BlueZ/D-Bus work on the GLib thread, never the NVDA Remote loop."""
		def invoke() -> bool:
			try:
				callback(*args)
			except Exception as exc:
				log.exception("Bluetooth command failed: %s", exc)
				self.announce(f"Bluetooth command failed: {exc}.")
			return False

		GLib.idle_add(invoke)

	def begin_pairing(self) -> None:
		devices = self.paired_devices()
		log.info(
			"Opening pairing window; %d bonded device(s): %s",
			len(devices),
			", ".join(f"{device['name']} ({device['address']})" for device in devices) or "none",
		)
		if len(devices) >= self.config.max_bonds:
			self.announce("The Bluetooth bond list is full. Forget a device before pairing another.")
			return
		self._reconnect_enabled = False
		self._pairing_active = True
		self._cancel_reconnect_timer()
		self._connect_generation += 1
		if self.transport and self.transport.connected:
			log.info("Disconnecting %s before pairing another device", self.transport.connected_address)
			self.transport.disconnect()
		self._set_adapter_property("Discoverable", True)
		self._set_adapter_property("Pairable", True)
		if self._pair_timer:
			self._pair_timer.cancel()
		self._pair_timer = threading.Timer(
			self.config.pairing_timeout, lambda: self.dispatch(self.end_pairing)
		)
		self._pair_timer.daemon = True
		self._pair_timer.start()
		self.announce(f"Pairing enabled for {self.config.pairing_timeout} seconds. Select {self.config.name} on the mobile device.")

	def end_pairing(self) -> None:
		log.info("Closing Bluetooth pairing window")
		if self._pairing_active:
			self._bond_grace_until = time.monotonic() + PAIRING_GRACE_SECONDS
		self._set_adapter_property("Discoverable", False)
		self._set_adapter_property("Pairable", False)
		self.pairing_input.cancel()
		self._pairing_active = False
		self._reconnect_enabled = True
		self._schedule_automatic_reconnect()

	def paired_devices(self) -> list[dict[str, str]]:
		manager = dbus.Interface(self._bus.get_object(BLUEZ_SERVICE, "/"), "org.freedesktop.DBus.ObjectManager")
		friendly_names = self._load_friendly_names()
		result: list[dict[str, str]] = []
		for path, interfaces in manager.GetManagedObjects().items():
			device = interfaces.get("org.bluez.Device1")
			if not device or not bool(device.get("Paired", False)):
				continue
			if not str(path).startswith(self._adapter_path + "/"):
				continue
			address = str(device["Address"])
			name = friendly_names.get(address.casefold(), str(device.get("Alias", address)))
			result.append({"path": str(path), "address": address, "name": name})
		self._paired_addresses = frozenset(item["address"].casefold() for item in result)
		return sorted(result, key=lambda item: item["name"].casefold())

	def pairing_window_open(self) -> bool:
		return self._pairing_active

	def _peer_allowed(self, address: str) -> bool:
		"""Decide whether HID reports may flow to this peer.

		Called on the L2CAP listener and connect threads before a connection is
		installed. Reads only fields that are replaced atomically.
		"""
		if self._pairing_active:
			return True
		selected = self._selected_address
		if selected:
			return address.casefold() == selected.casefold()
		# No target selected yet: accept only an existing bond, never a stranger.
		return address.casefold() in self._paired_addresses

	def _peer_rejected(self, address: str) -> None:
		# A host retrying in a loop must not flood NVDA with speech.
		now = time.monotonic()
		if now >= self._next_rejection_announcement:
			self._next_rejection_announcement = now + 30.0
			self.announce("A non-selected Bluetooth target tried to connect and was rejected.")

	def select_next(self, delta: int) -> None:
		devices = self.paired_devices()
		if not devices:
			self._selected_address = None
			self.announce("No paired Bluetooth devices.")
			return
		addresses = [device["address"] for device in devices]
		try:
			index = addresses.index(self._selected_address) if self._selected_address else -1
		except ValueError:
			index = -1
		self._selected_address = addresses[(index + delta) % len(addresses)]
		self._save_selected()
		self._pairing_active = False
		self._reconnect_enabled = True
		self._reconnect_delay = RECONNECT_INITIAL_SECONDS
		self._loss_announced = False
		device = next(item for item in devices if item["address"] == self._selected_address)
		if len(devices) == 1:
			self.announce(f"Only one paired Bluetooth device: {device['name']}.")
		else:
			self.announce(f"Switching Bluetooth keyboard to {device['name']}.")
		self._schedule_connect(device)

	def open_device_menu(self) -> None:
		devices = self.paired_devices()
		if not devices:
			self._device_menu_devices = None
			self.announce("No paired Bluetooth devices.")
			self.on_device_menu_unavailable()
			return
		self._device_menu_devices = devices
		addresses = [device["address"] for device in devices]
		try:
			self._device_menu_index = addresses.index(self._selected_address)
		except (ValueError, TypeError):
			self._device_menu_index = 0
		device = devices[self._device_menu_index]
		self.announce(
			f"Bluetooth device menu. {self._device_menu_index + 1} of {len(devices)}: "
			f"{device['name']}. Use Up and Down Arrow, Enter to connect, or Escape to cancel."
		)

	def move_device_menu(self, delta: int) -> None:
		devices = self._device_menu_devices
		if not devices:
			return
		self._device_menu_index = (self._device_menu_index + delta) % len(devices)
		device = devices[self._device_menu_index]
		self.announce(f"{self._device_menu_index + 1} of {len(devices)}: {device['name']}.")

	def select_device_menu(self) -> None:
		devices = self._device_menu_devices
		if not devices:
			return
		chosen = devices[self._device_menu_index]
		self._device_menu_devices = None
		current = next(
			(device for device in self.paired_devices() if device["address"] == chosen["address"]), None
		)
		if current is None:
			self.announce(f"{chosen['name']} is no longer paired. The current selection was not changed.")
			return
		self._selected_address = current["address"]
		self._save_selected()
		self._pairing_active = False
		self._reconnect_enabled = True
		self._reconnect_delay = RECONNECT_INITIAL_SECONDS
		self._loss_announced = False
		self._schedule_connect(current)

	def cancel_device_menu(self, announcement: str | None) -> None:
		was_open = self._device_menu_devices is not None
		self._device_menu_devices = None
		if was_open and announcement:
			self.announce(announcement)

	def announce_selected(self, extra_status: str = "") -> None:
		def message(text: str) -> str:
			return f"{text} {extra_status}" if extra_status else text

		device = self._selected_device()
		if device:
			connected_address = self.transport.connected_address if self.transport else None
			if connected_address == device["address"]:
				self.announce(message(f"Selected Bluetooth device: {device['name']}, connected."))
			elif connected_address:
				connected = next(
					(item for item in self.paired_devices() if item["address"] == connected_address), None
				)
				connected_name = connected["name"] if connected else connected_address
				self.announce(message(
					f"Selected Bluetooth device: {device['name']}, not connected. "
					f"Currently connected to {connected_name}."
				))
			else:
				self.announce(message(f"Selected Bluetooth device: {device['name']}, not connected."))
		else:
			self.announce(message("No Bluetooth device is selected."))

	def connect_selected(self) -> None:
		device = self._selected_device()
		if not device:
			self.announce("No Bluetooth device is selected.")
			return
		self._pairing_active = False
		self._reconnect_enabled = True
		self._reconnect_delay = RECONNECT_INITIAL_SECONDS
		self._loss_announced = False
		self._schedule_connect(device)

	def disconnect(self) -> None:
		self._reconnect_enabled = False
		self._pairing_active = False
		self._cancel_reconnect_timer()
		self._connect_generation += 1
		if self.transport:
			self.transport.disconnect()
		self.announce("Bluetooth keyboard disconnected.")

	def forget_selected(self) -> None:
		device = self._selected_device()
		if not device:
			self.announce("No Bluetooth device is selected.")
			return
		self._reconnect_enabled = False
		self._cancel_reconnect_timer()
		if self.transport:
			self.transport.disconnect()
		adapter = dbus.Interface(self._bus.get_object(BLUEZ_SERVICE, self._adapter_path), "org.bluez.Adapter1")
		adapter.RemoveDevice(device["path"])
		self.announce(f"Forgot Bluetooth device {device['name']}.")
		self._selected_address = None
		self._save_selected()
		self.select_next(1)

	def _connection_changed(self, address: str | None) -> None:
		if address:
			self.dispatch(self._finish_connection, address)
		else:
			# release_all emits two reports. They are safety cleanup, not user
			# activity, and must not replace the bounded reconnect backoff.
			self._suppress_activity_reconnect = True
			try:
				self.on_disconnect()
			finally:
				self._suppress_activity_reconnect = False
			unplugged = self.transport.consume_virtual_cable_unplug() if self.transport else None
			if unplugged:
				self.dispatch(self._handle_virtual_cable_unplug, unplugged)
			else:
				self.dispatch(self._handle_connection_loss)

	def _finish_connection(self, address: str) -> None:
		# The transport already applied this check before installing the
		# connection; repeat it here in case the selection changed meanwhile.
		if not self._pairing_active and not self._selected_address:
			self.paired_devices()  # Refresh the bond cache on the GLib thread.
		if not self._peer_allowed(address):
			log.warning(
				"Rejecting unsolicited Bluetooth connection from %s; selected target is %s",
				address,
				self._selected_address or "none",
			)
			self._connect_generation += 1
			self._loss_announced = True
			self.announce("A non-selected Bluetooth target tried to connect and was rejected.")
			if self.transport:
				self.transport.disconnect()
			self._schedule_automatic_reconnect(0.0, replace=True)
			return
		self._cancel_reconnect_timer()
		self._reconnect_enabled = True
		self._reconnect_delay = RECONNECT_INITIAL_SECONDS
		self._loss_announced = False
		self._connect_generation += 1
		self._selected_address = address
		self._save_selected()
		if self.transport:
			self.transport.resend_current_reports()
		device = self._selected_device()
		self.announce(f"Bluetooth keyboard connected to {device['name'] if device else address}.")
		self.end_pairing()

	def _auto_reconnect(self) -> None:
		self._schedule_automatic_reconnect(0.0, replace=True)

	def _schedule_connect(
		self,
		device: dict[str, str],
		delay: float = 0.75,
		verb: str = "Connecting",
		announce: bool = True,
	) -> None:
		assert self.transport is not None
		self._cancel_reconnect_timer()
		address = device["address"]
		if self.transport.connected_address == address:
			self.announce(f"{device['name']} is already connected.")
			return
		self._connect_generation += 1
		generation = self._connect_generation
		if self.transport.connected:
			log.info("Switching away from %s before connecting to %s", self.transport.connected_address, address)
			self.transport.disconnect()
		if announce:
			self.announce(f"{verb} to {device['name']}.")

		def connect_if_current() -> None:
			if generation != self._connect_generation or not self.transport:
				return
			self.transport.connect(address)

		timer = threading.Timer(delay, connect_if_current)
		timer.daemon = True
		timer.start()

	def _handle_connection_loss(self) -> None:
		if not self._reconnect_enabled or self._pairing_active:
			return
		if not self._loss_announced:
			self.announce("Bluetooth keyboard connection closed. Reconnecting automatically.")
			self._loss_announced = True
		self._schedule_automatic_reconnect()

	def _handle_virtual_cable_unplug(self, address: str) -> None:
		# Act only on the host that actually sent the unplug. Never fall back to
		# the selected or first-listed device: that could delete a different bond.
		device = next(
			(item for item in self.paired_devices() if item["address"].casefold() == address.casefold()),
			None,
		)
		was_selected = bool(self._selected_address) and self._selected_address.casefold() == address.casefold()
		if was_selected:
			self._reconnect_enabled = False
			self._cancel_reconnect_timer()
			self._selected_address = None
			self._save_selected()
		if device:
			self._remove_device_path(device["path"])
			self.announce(f"Bluetooth host {device['name']} unplugged and was forgotten.")
		else:
			self.announce("Bluetooth host unplugged the virtual keyboard cable.")
		if not was_selected:
			# The selected target is unaffected; resume connecting to it.
			self._schedule_automatic_reconnect()

	def _request_reconnect_on_activity(self) -> None:
		if self._reconnect_enabled and not self._pairing_active:
			self.dispatch(self._schedule_automatic_reconnect, 0.0, True)

	def _cancel_reconnect_timer(self) -> None:
		if self._reconnect_timer:
			self._reconnect_timer.cancel()
			self._reconnect_timer = None

	def _schedule_automatic_reconnect(self, delay: float | None = None, replace: bool = False) -> None:
		if not self._reconnect_enabled or self._pairing_active or not self.transport:
			return
		if self.transport.connected or self.transport.connecting:
			return
		if self._reconnect_timer:
			if not replace:
				return
			self._cancel_reconnect_timer()
		seconds = self._reconnect_delay if delay is None else max(0.0, delay)
		if delay is None:
			self._reconnect_delay = min(RECONNECT_MAX_SECONDS, max(RECONNECT_INITIAL_SECONDS, seconds * 2))
		log.info("Scheduling Bluetooth reconnect attempt in %.1f seconds", seconds)
		self._reconnect_timer = threading.Timer(seconds, lambda: self.dispatch(self._run_automatic_reconnect))
		self._reconnect_timer.daemon = True
		self._reconnect_timer.start()

	def _run_automatic_reconnect(self) -> None:
		self._reconnect_timer = None
		if not self._reconnect_enabled or self._pairing_active or not self.transport:
			return
		if self.transport.connected or self.transport.connecting:
			return
		device = self._selected_device()
		if not device:
			return
		log.info("Automatic Bluetooth reconnect attempt to %s", device["address"])
		self._schedule_connect(device, delay=0.0, verb="Reconnecting", announce=False)

	def _interfaces_removed(self, path: Any, interfaces: Any) -> None:
		if str(path) == self._adapter_path and "org.bluez.Adapter1" in {str(item) for item in interfaces}:
			log.error("Selected Bluetooth adapter was removed: %s", self.config.adapter_address)
			self.on_disconnect()
			self.on_adapter_removed()

	def _properties_changed(self, interface: Any, changed: Any, invalidated: Any, path: Any = None) -> None:
		if str(interface) != "org.bluez.Device1" or not str(path).startswith(self._adapter_path + "/"):
			return
		interesting = {
			str(key): bool(value) if str(key) in {"Paired", "Bonded", "Connected", "ServicesResolved"} else str(value)
			for key, value in changed.items()
			if str(key) in {"Paired", "Bonded", "Connected", "ServicesResolved", "Alias"}
		}
		if interesting:
			log.info("BlueZ device state %s: %s", path, interesting)
		if interesting.get("Paired") is True or interesting.get("Bonded") is True:
			self._handle_new_bond(str(path))

	def _handle_new_bond(self, path: str) -> None:
		window_open = self._pairing_active or time.monotonic() < self._bond_grace_until
		if not window_open:
			log.warning("Removing Bluetooth bond %s created outside the pairing window", path)
			self._remove_device_path(path)
			self.announce("An unexpected Bluetooth pairing was rejected and removed.")
			return
		if len(self.paired_devices()) > self.config.max_bonds:
			log.warning("Removing Bluetooth bond %s because max_bonds was exceeded", path)
			self._remove_device_path(path)
			self.announce("The Bluetooth bond list is full. Forget a device before pairing another.")
			return
		self._set_device_trusted(path)
		self.announce("Bluetooth pairing and bond completed.")

	def _remove_device_path(self, path: str) -> None:
		try:
			adapter = dbus.Interface(self._bus.get_object(BLUEZ_SERVICE, self._adapter_path), "org.bluez.Adapter1")
			adapter.RemoveDevice(path)
		except Exception:
			log.exception("Could not remove Bluetooth bond %s", path)
		finally:
			self.paired_devices()  # Refresh the bond cache.

	def _selected_device(self) -> dict[str, str] | None:
		devices = self.paired_devices()
		if not devices:
			return None
		if self._selected_address:
			for device in devices:
				if device["address"] == self._selected_address:
					return device
		self._selected_address = devices[0]["address"]
		self._save_selected()
		return devices[0]

	def _set_adapter_property(self, name: str, value: bool) -> None:
		adapter = self._bus.get_object(BLUEZ_SERVICE, self._adapter_path)
		props = dbus.Interface(adapter, "org.freedesktop.DBus.Properties")
		props.Set("org.bluez.Adapter1", name, variant_boolean(value))

	def _set_device_trusted(self, path: str) -> None:
		try:
			device = self._bus.get_object(BLUEZ_SERVICE, path)
			props = dbus.Interface(device, "org.freedesktop.DBus.Properties")
			props.Set("org.bluez.Device1", "Trusted", variant_boolean(True))
			log.info("Trusted bonded Bluetooth host %s", path)
		except Exception:
			log.warning("Could not mark bonded Bluetooth host trusted: %s", path, exc_info=True)

	def _load_selected(self) -> str | None:
		# A damaged or hand-edited state file must never stop the service from
		# starting; fall back to "nothing selected" instead.
		try:
			data = json.loads(self.config.state_file.read_text(encoding="utf-8"))
		except (OSError, ValueError, TypeError):
			return None
		if not isinstance(data, dict):
			log.warning("Ignoring malformed Bluetooth state file %s", self.config.state_file)
			return None
		address = data.get("selected_address")
		if address is None:
			return None
		if not isinstance(address, str) or not re.fullmatch(r"(?i)([0-9a-f]{2}:){5}[0-9a-f]{2}", address):
			log.warning("Ignoring invalid selected address in %s", self.config.state_file)
			return None
		return address

	def _load_friendly_names(self) -> dict[str, str]:
		try:
			data = json.loads(self.config.friendly_names_file.read_text(encoding="utf-8"))
			if not isinstance(data, dict):
				return {}
			return {
				str(address).casefold(): str(name)
				for address, name in data.items()
				if str(name).strip()
			}
		except (OSError, ValueError, TypeError):
			return {}

	def _save_selected(self) -> None:
		self.config.state_file.parent.mkdir(parents=True, exist_ok=True)
		temporary = self.config.state_file.with_suffix(".tmp")
		temporary.write_text(json.dumps({"selected_address": self._selected_address}) + "\n", encoding="utf-8")
		os.replace(temporary, self.config.state_file)
