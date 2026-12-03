import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import telepi_keyboard.bluetooth as bluetooth
from telepi_keyboard.app import BridgeApplication
from telepi_keyboard.hid import HIDState


class FakeDBus:
	class Boolean:
		def __init__(self, value, **kwargs):
			self.value = value
			self.kwargs = kwargs

	class String:
		def __init__(self, value, **kwargs):
			self.value = value
			self.kwargs = kwargs


class RuntimeRegressionTests(unittest.TestCase):
	def test_num_lock_state_round_trip_and_default(self):
		with tempfile.TemporaryDirectory() as directory:
			path = Path(directory) / "num-lock.json"
			self.assertTrue(BridgeApplication._load_num_lock(path, True))
			BridgeApplication._save_num_lock(path, False)
			self.assertFalse(BridgeApplication._load_num_lock(path, True))

	def test_num_lock_command_persists_toggles_and_announces(self):
		with tempfile.TemporaryDirectory() as directory:
			path = Path(directory) / "num-lock.json"
			application = object.__new__(BridgeApplication)
			application.hid = HIDState(lambda _report: None, lambda _report: None)
			announcements = []
			application.server = SimpleNamespace(announce=announcements.append)
			application.config = SimpleNamespace(keyboard=SimpleNamespace(num_lock_state_file=path))
			application.handle_command("num_lock")
			self.assertTrue(application.hid.num_lock)
			self.assertTrue(BridgeApplication._load_num_lock(path, False))
			self.assertEqual(announcements, ["TelePi Num Lock on."])

	def test_custom_spoken_names_are_loaded_by_address(self):
		with tempfile.TemporaryDirectory() as directory:
			path = Path(directory) / "names.json"
			path.write_text('{"AA:BB:CC:DD:EE:FF": "Work phone"}', encoding="utf-8")
			manager = object.__new__(bluetooth.BluetoothManager)
			manager.config = SimpleNamespace(friendly_names_file=path)
			self.assertEqual(manager._load_friendly_names(), {"aa:bb:cc:dd:ee:ff": "Work phone"})
	def test_hidp_protocol_and_idle_transactions(self):
		state = bluetooth.HIDPControlState()
		self.assertEqual(state.handle(b"\x60"), b"\xa0\x01")
		self.assertEqual(state.handle(b"\x70"), b"\x00")
		self.assertEqual(state.handle(b"\x60"), b"\xa0\x00")
		self.assertEqual(
			state.format_input_report(bytes([1, 2, 0, 4, 0, 0, 0, 0, 0])),
			bytes([2, 0, 4, 0, 0, 0, 0, 0]),
		)
		self.assertIsNone(state.format_input_report(bytes([2, 0, 0])))
		self.assertEqual(state.handle(b"\x90\x2a"), b"\x00")
		self.assertEqual(state.handle(b"\x80"), b"\xa0\x2a")

	def test_hidp_get_report_returns_current_keyboard_state(self):
		state = bluetooth.HIDPControlState()
		report = bytes([1, 2, 0, 4, 0, 0, 0, 0, 0])
		state.record_input_report(report)
		self.assertEqual(state.handle(b"\x41\x01"), b"\xa1" + report)
		self.assertEqual(state.current_input_reports()[0], report)
		self.assertEqual(state.handle(b"\x41\x7f"), b"\x02")

	def test_hidp_suspend_and_virtual_cable_controls(self):
		state = bluetooth.HIDPControlState()
		self.assertIsNone(state.handle(b"\x13"))
		self.assertTrue(state.suspended)
		self.assertIsNone(state.handle(b"\x14"))
		self.assertFalse(state.suspended)
		self.assertIsNone(state.handle(b"\x15"))
		self.assertTrue(state.virtual_cable_unplugged)
		transport = bluetooth.ClassicHIDTransport("00:11:22:33:44:55", lambda _address: None)
		transport._control_state = state
		transport._unplugged_address = "AA:AA:AA:AA:AA:AA"
		self.assertEqual(transport.consume_virtual_cable_unplug(), "AA:AA:AA:AA:AA:AA")
		self.assertIsNone(transport.consume_virtual_cable_unplug())
		# An unplug whose sender is unknown must not be reported as one.
		state.virtual_cable_unplugged = True
		self.assertIsNone(transport.consume_virtual_cable_unplug())

	def test_control_loop_records_which_host_unplugged(self):
		class FakeControl:
			def __init__(self):
				self.packets = [b"\x15"]

			def recv(self, _size):
				return self.packets.pop(0) if self.packets else b""

			def sendall(self, _data):
				return None

			def shutdown(self, _how):
				return None

			def close(self):
				return None

		events = []
		transport = bluetooth.ClassicHIDTransport("00:11:22:33:44:55", events.append)
		control = FakeControl()
		transport._control = control
		transport._interrupt = FakeControl()
		transport._connected_address = "BB:BB:BB:BB:BB:BB"
		transport._control_loop(control)
		self.assertFalse(transport.connected)
		self.assertEqual(events, [None])
		self.assertEqual(transport.consume_virtual_cable_unplug(), "BB:BB:BB:BB:BB:BB")

	def make_unplug_manager(self, selected):
		manager = object.__new__(bluetooth.BluetoothManager)
		manager._selected_address = selected
		manager._reconnect_enabled = True
		manager._reconnect_timer = None
		manager.paired_devices = lambda: [
			{"path": "/dev_AA", "address": "AA:AA:AA:AA:AA:AA", "name": "Alpha"},
			{"path": "/dev_BB", "address": "BB:BB:BB:BB:BB:BB", "name": "Bravo"},
		]
		manager.removed = []
		manager._remove_device_path = manager.removed.append
		manager.saved = []
		manager._save_selected = lambda: manager.saved.append(manager._selected_address)
		manager.reconnects = []
		manager._schedule_automatic_reconnect = lambda *args, **kwargs: manager.reconnects.append(True)
		manager.announcements = []
		manager.announce = manager.announcements.append
		return manager

	def test_unplug_forgets_only_the_host_that_sent_it(self):
		manager = self.make_unplug_manager(selected="AA:AA:AA:AA:AA:AA")
		manager._handle_virtual_cable_unplug("BB:BB:BB:BB:BB:BB")
		self.assertEqual(manager.removed, ["/dev_BB"])
		self.assertEqual(manager._selected_address, "AA:AA:AA:AA:AA:AA")
		self.assertTrue(manager._reconnect_enabled)
		self.assertEqual(manager.reconnects, [True])
		self.assertIn("Bravo", manager.announcements[-1])

	def test_unplug_by_selected_host_clears_selection_without_reconnect(self):
		manager = self.make_unplug_manager(selected="AA:AA:AA:AA:AA:AA")
		manager._handle_virtual_cable_unplug("aa:aa:aa:aa:aa:aa")
		self.assertEqual(manager.removed, ["/dev_AA"])
		self.assertIsNone(manager._selected_address)
		self.assertEqual(manager.saved, [None])
		self.assertFalse(manager._reconnect_enabled)
		self.assertEqual(manager.reconnects, [])

	def test_unplug_from_unknown_host_deletes_nothing(self):
		manager = self.make_unplug_manager(selected=None)
		manager._handle_virtual_cable_unplug("CC:CC:CC:CC:CC:CC")
		self.assertEqual(manager.removed, [])

	def test_damaged_state_file_does_not_stop_startup(self):
		with tempfile.TemporaryDirectory() as directory:
			path = Path(directory) / "state.json"
			manager = object.__new__(bluetooth.BluetoothManager)
			manager.config = SimpleNamespace(state_file=path)
			for content, expected in (
				('{"selected_address": "AA:BB:CC:DD:EE:FF"}', "AA:BB:CC:DD:EE:FF"),
				('["AA:BB:CC:DD:EE:FF"]', None),
				('"text"', None),
				('{"selected_address": 42}', None),
				('{"selected_address": "not an address"}', None),
				('{"selected_address": null}', None),
				("{broken", None),
			):
				with self.subTest(content=content):
					path.write_text(content, encoding="utf-8")
					self.assertEqual(manager._load_selected(), expected)

	def test_controller_disconnect_resets_command_key_state(self):
		calls = []
		application = object.__new__(BridgeApplication)
		application.hid = SimpleNamespace(release_all=lambda: calls.append("release"))
		application.controls = SimpleNamespace(
			abandon_device_menu=lambda: calls.append("menu"),
			reset_key_state=lambda: calls.append("reset"),
		)
		application.handle_master_disconnect()
		self.assertEqual(calls, ["release", "menu", "reset"])

	def test_hidp_rejects_malformed_or_unknown_requests(self):
		state = bluetooth.HIDPControlState()
		self.assertEqual(state.handle(b"\x40"), b"\x04")
		self.assertEqual(state.handle(b"\x90"), b"\x04")
		self.assertEqual(state.handle(b"\xc0"), b"\x03")

	def test_bluez_properties_are_wrapped_as_dbus_variants(self):
		original = bluetooth.dbus
		bluetooth.dbus = FakeDBus
		try:
			boolean = bluetooth.variant_boolean(True)
			string = bluetooth.variant_string("keyboard")
		finally:
			bluetooth.dbus = original
		self.assertEqual(boolean.kwargs, {"variant_level": 1})
		self.assertEqual(string.kwargs, {"variant_level": 1})

	def test_latency_tracker_reports_slow_report(self):
		tracker = bluetooth.LatencyTracker()
		received = 1_000_000_000
		queued = received + 5_000_000
		sent = received + 80_000_000
		total, message = tracker.record(received, queued, sent)
		self.assertEqual(total, 80.0)
		self.assertIsNotNone(message)
		self.assertIn("Slow HID report", message)
		self.assertIn("sender_queue=75.0 ms", message)

	def test_old_control_thread_cannot_close_replacement_connection(self):
		class FakeSocket:
			def __init__(self):
				self.closed = False

			def settimeout(self, _timeout):
				return None

			def shutdown(self, _how):
				return None

			def close(self):
				self.closed = True

			def recv(self, _size):
				return b""

		old_control = FakeSocket()
		old_interrupt = FakeSocket()
		new_control = FakeSocket()
		new_interrupt = FakeSocket()
		events = []
		transport = bluetooth.ClassicHIDTransport("00:11:22:33:44:55", events.append)
		transport._control = old_control
		transport._interrupt = old_interrupt
		transport._connected_address = "AA:AA:AA:AA:AA:AA"
		transport._install_connection(new_control, new_interrupt, "BB:BB:BB:BB:BB:BB")
		transport._control_loop(old_control)
		self.assertTrue(transport.connected)
		self.assertEqual(transport.connected_address, "BB:BB:BB:BB:BB:BB")
		self.assertFalse(new_control.closed)

	def test_next_command_schedules_the_new_target(self):
		manager = object.__new__(bluetooth.BluetoothManager)
		devices = [
			{"path": "/one", "address": "AA:AA:AA:AA:AA:AA", "name": "First"},
			{"path": "/two", "address": "BB:BB:BB:BB:BB:BB", "name": "Second"},
		]
		manager._selected_address = devices[0]["address"]
		manager.paired_devices = lambda: devices
		manager._save_selected = lambda: None
		announcements = []
		manager.announce = announcements.append
		scheduled = []
		manager._schedule_connect = scheduled.append
		manager.select_next(1)
		self.assertEqual(manager._selected_address, devices[1]["address"])
		self.assertEqual(scheduled, [devices[1]])
		self.assertIn("Switching", announcements[-1])

	def test_device_menu_announces_navigates_and_connects(self):
		manager = object.__new__(bluetooth.BluetoothManager)
		devices = [
			{"path": "/one", "address": "AA:AA:AA:AA:AA:AA", "name": "First"},
			{"path": "/two", "address": "BB:BB:BB:BB:BB:BB", "name": "Second"},
		]
		manager._selected_address = devices[0]["address"]
		manager._device_menu_devices = None
		manager._device_menu_index = 0
		manager.paired_devices = lambda: devices
		manager._save_selected = lambda: None
		manager._pairing_active = False
		announcements = []
		manager.announce = announcements.append
		scheduled = []
		manager._schedule_connect = scheduled.append
		manager.open_device_menu()
		self.assertIn("1 of 2: First", announcements[-1])
		manager.move_device_menu(1)
		self.assertIn("2 of 2: Second", announcements[-1])
		manager.select_device_menu()
		self.assertEqual(manager._selected_address, devices[1]["address"])
		self.assertEqual(scheduled, [devices[1]])
		self.assertIsNone(manager._device_menu_devices)

	def test_empty_device_menu_closes_local_modal_state(self):
		manager = object.__new__(bluetooth.BluetoothManager)
		manager._device_menu_devices = None
		manager.paired_devices = lambda: []
		announcements = []
		manager.announce = announcements.append
		closed = []
		manager.on_device_menu_unavailable = lambda: closed.append(True)
		manager.open_device_menu()
		self.assertEqual(closed, [True])
		self.assertIn("No paired", announcements[-1])

	def test_device_removed_during_menu_preserves_selection(self):
		manager = object.__new__(bluetooth.BluetoothManager)
		chosen = {"path": "/two", "address": "BB:BB:BB:BB:BB:BB", "name": "Second"}
		manager._selected_address = "AA:AA:AA:AA:AA:AA"
		manager._device_menu_devices = [chosen]
		manager._device_menu_index = 0
		manager.paired_devices = lambda: []
		announcements = []
		manager.announce = announcements.append
		manager.select_device_menu()
		self.assertEqual(manager._selected_address, "AA:AA:AA:AA:AA:AA")
		self.assertIn("no longer paired", announcements[-1])

	def test_status_does_not_call_wrong_selected_target_connected(self):
		class FakeTransport:
			connected_address = "BB:BB:BB:BB:BB:BB"

		manager = object.__new__(bluetooth.BluetoothManager)
		devices = [
			{"path": "/one", "address": "AA:AA:AA:AA:AA:AA", "name": "First"},
			{"path": "/two", "address": "BB:BB:BB:BB:BB:BB", "name": "Second"},
		]
		manager.transport = FakeTransport()
		manager._selected_device = lambda: devices[0]
		manager.paired_devices = lambda: devices
		announcements = []
		manager.announce = announcements.append
		manager.announce_selected("TelePi Num Lock on.")
		self.assertIn("First, not connected", announcements[-1])
		self.assertIn("Currently connected to Second", announcements[-1])
		self.assertIn("Num Lock on", announcements[-1])

	def test_non_selected_inbound_connection_is_rejected(self):
		class FakeTransport:
			def __init__(self):
				self.disconnects = 0

			def disconnect(self):
				self.disconnects += 1

		manager = object.__new__(bluetooth.BluetoothManager)
		manager._selected_address = "AA:AA:AA:AA:AA:AA"
		manager._pairing_active = False
		manager._connect_generation = 0
		manager._loss_announced = False
		manager.transport = FakeTransport()
		announcements = []
		manager.announce = announcements.append
		reconnects = []
		manager._schedule_automatic_reconnect = lambda *args, **kwargs: reconnects.append((args, kwargs))
		manager._finish_connection("BB:BB:BB:BB:BB:BB")
		self.assertEqual(manager._selected_address, "AA:AA:AA:AA:AA:AA")
		self.assertEqual(manager.transport.disconnects, 1)
		self.assertEqual(reconnects, [((0.0,), {"replace": True})])
		self.assertIn("non-selected", announcements[-1])

	def make_peer_manager(self, selected=None, pairing=False, paired=()):
		manager = object.__new__(bluetooth.BluetoothManager)
		manager._selected_address = selected
		manager._pairing_active = pairing
		manager._paired_addresses = frozenset(address.casefold() for address in paired)
		return manager

	def test_peer_check_allows_only_the_selected_target(self):
		manager = self.make_peer_manager(selected="AA:AA:AA:AA:AA:AA", paired=["AA:AA:AA:AA:AA:AA", "BB:BB:BB:BB:BB:BB"])
		self.assertTrue(manager._peer_allowed("aa:aa:aa:aa:aa:aa"))
		self.assertFalse(manager._peer_allowed("BB:BB:BB:BB:BB:BB"))

	def test_peer_check_without_selection_rejects_unbonded_devices(self):
		manager = self.make_peer_manager(paired=["AA:AA:AA:AA:AA:AA"])
		self.assertTrue(manager._peer_allowed("AA:AA:AA:AA:AA:AA"))
		self.assertFalse(manager._peer_allowed("CC:CC:CC:CC:CC:CC"))

	def test_peer_check_allows_new_devices_only_while_pairing(self):
		manager = self.make_peer_manager(selected="AA:AA:AA:AA:AA:AA", pairing=True)
		self.assertTrue(manager._peer_allowed("CC:CC:CC:CC:CC:CC"))
		self.assertTrue(manager.pairing_window_open())
		manager._pairing_active = False
		self.assertFalse(manager._peer_allowed("CC:CC:CC:CC:CC:CC"))
		self.assertFalse(manager.pairing_window_open())

	def test_unselected_inbound_connection_never_replaces_current_target(self):
		class FakeSocket:
			def __init__(self):
				self.closed = False

			def shutdown(self, _how):
				return None

			def close(self):
				self.closed = True

			def settimeout(self, _timeout):
				return None

		current_control, current_interrupt = FakeSocket(), FakeSocket()
		intruder_control, intruder_interrupt = FakeSocket(), FakeSocket()
		rejected = []

		class FakeListener:
			def __init__(self, connection, psm):
				self.connection = connection
				self.psm = psm

			def accept(self):
				return self.connection, ("BB:BB:BB:BB:BB:BB", self.psm)

			def close(self):
				return None

		def on_rejected(address):
			rejected.append(address)
			transport._stop.set()

		transport = bluetooth.ClassicHIDTransport(
			"00:11:22:33:44:55",
			lambda _address: None,
			lambda address: address == "AA:AA:AA:AA:AA:AA",
			on_rejected,
		)
		transport._control, transport._interrupt = current_control, current_interrupt
		transport._connected_address = "AA:AA:AA:AA:AA:AA"
		transport._listener_control = FakeListener(intruder_control, 0x11)
		transport._listener_interrupt = FakeListener(intruder_interrupt, 0x13)
		transport._listen()
		self.assertEqual(rejected, ["BB:BB:BB:BB:BB:BB"])
		self.assertEqual(transport.connected_address, "AA:AA:AA:AA:AA:AA")
		self.assertFalse(current_interrupt.closed)
		self.assertTrue(intruder_control.closed)
		self.assertTrue(intruder_interrupt.closed)

	def test_hid_sockets_require_an_encrypted_bonded_link(self):
		class FakeSocket:
			def __init__(self, *args):
				self.options = []

			def setsockopt(self, level, option, value):
				self.options.append((level, option, value))

		with patch.object(bluetooth.socket, "AF_BLUETOOTH", 31, create=True), \
				patch.object(bluetooth.socket, "socket", FakeSocket):
			transport = bluetooth.ClassicHIDTransport("00:11:22:33:44:55", lambda _address: None)
			connection = transport._new_socket()
		self.assertEqual(connection.options, [(274, 4, bytes([2, 0]))])

	def make_bond_manager(self, pairing, grace_until=0.0, paired_count=1, max_bonds=8):
		manager = object.__new__(bluetooth.BluetoothManager)
		manager._pairing_active = pairing
		manager._bond_grace_until = grace_until
		manager.config = SimpleNamespace(max_bonds=max_bonds)
		manager.paired_devices = lambda: [{}] * paired_count
		manager.removed = []
		manager.trusted = []
		manager._remove_device_path = manager.removed.append
		manager._set_device_trusted = manager.trusted.append
		announcements = []
		manager.announce = announcements.append
		manager.announcements = announcements
		return manager

	def test_bond_outside_pairing_window_is_removed(self):
		manager = self.make_bond_manager(pairing=False)
		manager._handle_new_bond("/org/bluez/hci0/dev_CC")
		self.assertEqual(manager.removed, ["/org/bluez/hci0/dev_CC"])
		self.assertEqual(manager.trusted, [])
		self.assertIn("rejected", manager.announcements[-1])

	def test_bond_during_window_or_grace_is_trusted(self):
		for manager in (
			self.make_bond_manager(pairing=True),
			self.make_bond_manager(pairing=False, grace_until=bluetooth.time.monotonic() + 10),
		):
			manager._handle_new_bond("/org/bluez/hci0/dev_CC")
			self.assertEqual(manager.trusted, ["/org/bluez/hci0/dev_CC"])
			self.assertEqual(manager.removed, [])

	def test_bond_beyond_max_bonds_is_removed(self):
		manager = self.make_bond_manager(pairing=True, paired_count=3, max_bonds=2)
		manager._handle_new_bond("/org/bluez/hci0/dev_CC")
		self.assertEqual(manager.removed, ["/org/bluez/hci0/dev_CC"])
		self.assertEqual(manager.trusted, [])

	def test_end_pairing_turns_pairable_off_and_starts_grace(self):
		manager = object.__new__(bluetooth.BluetoothManager)
		manager._pairing_active = True
		manager._bond_grace_until = 0.0
		manager._reconnect_enabled = False
		properties = {}
		manager._set_adapter_property = properties.__setitem__
		manager.pairing_input = SimpleNamespace(cancel=lambda: None)
		manager._schedule_automatic_reconnect = lambda *args, **kwargs: None
		manager.end_pairing()
		self.assertEqual(properties, {"Discoverable": False, "Pairable": False})
		self.assertFalse(manager._pairing_active)
		self.assertGreater(manager._bond_grace_until, bluetooth.time.monotonic())

	def test_unexpected_loss_schedules_backoff_reconnect(self):
		class FakeTransport:
			connected = False
			connecting = False

		class FakeTimer:
			def __init__(self, interval, callback):
				self.interval = interval
				self.callback = callback
				self.daemon = False

			def start(self):
				return None

			def cancel(self):
				return None

		manager = object.__new__(bluetooth.BluetoothManager)
		manager.transport = FakeTransport()
		manager._reconnect_enabled = True
		manager._pairing_active = False
		manager._loss_announced = False
		manager._reconnect_timer = None
		manager._reconnect_delay = bluetooth.RECONNECT_INITIAL_SECONDS
		announcements = []
		manager.announce = announcements.append
		with patch.object(bluetooth.threading, "Timer", FakeTimer):
			manager._handle_connection_loss()
		self.assertEqual(manager._reconnect_timer.interval, bluetooth.RECONNECT_INITIAL_SECONDS)
		self.assertEqual(manager._reconnect_delay, bluetooth.RECONNECT_INITIAL_SECONDS * 2)
		self.assertIn("Reconnecting automatically", announcements[-1])

	def test_intentional_disconnect_does_not_schedule_reconnect(self):
		manager = object.__new__(bluetooth.BluetoothManager)
		manager._reconnect_enabled = False
		manager._pairing_active = False
		manager._loss_announced = False
		manager._reconnect_timer = None
		announcements = []
		manager.announce = announcements.append
		manager._handle_connection_loss()
		self.assertIsNone(manager._reconnect_timer)
		self.assertEqual(announcements, [])

	def test_key_activity_requests_immediate_reconnect(self):
		manager = object.__new__(bluetooth.BluetoothManager)
		manager._reconnect_enabled = True
		manager._pairing_active = False
		calls = []
		manager.dispatch = lambda callback, *args: calls.append((callback, args))
		manager._request_reconnect_on_activity()
		self.assertEqual(calls, [(manager._schedule_automatic_reconnect, (0.0, True))])

	def test_disconnect_release_reports_do_not_bypass_backoff(self):
		class FakeTransport:
			connected = False

			def __init__(self):
				self.reports = []

			def send(self, report, received_ns=None):
				self.reports.append((report, received_ns))

			def consume_virtual_cable_unplug(self):
				return False

		manager = object.__new__(bluetooth.BluetoothManager)
		manager.transport = FakeTransport()
		manager._suppress_activity_reconnect = False
		dispatched = []
		manager.dispatch = lambda callback, *args: dispatched.append((callback, args))
		manager.on_disconnect = lambda: (
			manager.send_keyboard(b"keyboard release"),
			manager.send_consumer(b"consumer release"),
		)
		manager._connection_changed(None)
		self.assertEqual(len(manager.transport.reports), 2)
		self.assertEqual(dispatched, [(manager._handle_connection_loss, ())])
		self.assertFalse(manager._suppress_activity_reconnect)


if __name__ == "__main__":
	unittest.main()
