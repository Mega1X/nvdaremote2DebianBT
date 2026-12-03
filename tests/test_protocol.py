import asyncio
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import telepi_keyboard.server as server_module
from telepi_keyboard.config import ServerConfig
from telepi_keyboard.protocol import KeyEvent, MessageCodec, ProtocolError
from telepi_keyboard.server import ClientSession, DirectNVDARemoteServer


class ProtocolTests(unittest.TestCase):
	def test_plain_round_trip(self):
		codec = MessageCodec()
		encoded = codec.encode("key", vk_code=65, scan_code=30, extended=False, pressed=True)
		self.assertEqual(codec.decode(encoded), {
			"type": "key", "vk_code": 65, "scan_code": 30, "extended": False, "pressed": True,
		})

	def test_encrypted_round_trip(self):
		try:
			codec = MessageCodec("a strong test password")
		except RuntimeError:
			self.skipTest("cryptography is not installed")
		encoded = codec.encode("key", vk_code=65, scan_code=30, extended=False, pressed=True)
		self.assertEqual(json.loads(encoded)["type"], "encrypted")
		self.assertEqual(codec.decode(encoded)["vk_code"], 65)

	def test_encryption_rejects_tampering(self):
		try:
			codec = MessageCodec("a strong test password")
		except RuntimeError:
			self.skipTest("cryptography is not installed")
		message = json.loads(codec.encode("key", vk_code=65, scan_code=30, extended=False, pressed=True))
		message["data"] = message["data"][:-2] + "AA"
		with self.assertRaises(ProtocolError):
			codec.decode(json.dumps(message).encode())

	def test_malformed_scan_code_is_a_protocol_error(self):
		for scan in ([], "abc", {}):
			with self.subTest(scan=scan), self.assertRaises(ProtocolError):
				KeyEvent.from_message({"vk_code": 65, "scan_code": scan, "extended": False, "pressed": True})

	def test_missing_scan_code_is_accepted(self):
		event = KeyEvent.from_message({"type": "key", "vk_code": 17, "extended": False, "pressed": False})
		self.assertIsNone(event.scan_code)


class FakeWriter:
	def __init__(self):
		self.data = bytearray()
		self.closed = False

	def write(self, data):
		self.data.extend(data)

	async def drain(self):
		return None

	def get_extra_info(self, name):
		return ("127.0.0.1", 12345) if name == "peername" else None

	def close(self):
		self.closed = True

	async def wait_closed(self):
		return None

	def is_closing(self):
		return self.closed


class SessionTests(unittest.IsolatedAsyncioTestCase):
	def make_config(self):
		return ServerConfig(
			bind="127.0.0.1", port=6837, channel="correct-channel-key", encryption_password="",
			certificate=Path("unused"), private_key=Path("unused"),
		)

	async def test_master_joins_direct_endpoint_and_sends_key(self):
		reader = asyncio.StreamReader()
		codec = MessageCodec()
		reader.feed_data(codec.encode("protocol_version", version=2))
		reader.feed_data(codec.encode("join", channel="correct-channel-key", connection_type="master"))
		reader.feed_data(codec.encode("key", vk_code=65, scan_code=30, extended=False, pressed=True))
		reader.feed_eof()
		writer = FakeWriter()
		events = []
		config = self.make_config()
		session = ClientSession(reader, writer, config, events.append, lambda: None)
		await session.run()
		self.assertEqual(events[0].vk_code, 65)
		messages = [json.loads(line) for line in bytes(writer.data).splitlines()]
		self.assertEqual(messages[0]["type"], "channel_joined")
		self.assertEqual(messages[0]["clients"][0]["connection_type"], "slave")
		self.assertEqual(messages[1]["type"], "speak")

	async def test_non_ascii_channel_key_joins_and_wrong_one_is_rejected(self):
		config = ServerConfig(
			bind="127.0.0.1", port=6837, channel="clé-secrète-très-longue", encryption_password="",
			certificate=Path("unused"), private_key=Path("unused"),
		)
		for channel, should_join in (("clé-secrète-très-longue", True), ("clé-secrète-fausse!", False)):
			with self.subTest(channel=channel):
				reader = asyncio.StreamReader()
				codec = MessageCodec()
				reader.feed_data(codec.encode("join", channel=channel, connection_type="master"))
				reader.feed_eof()
				writer = FakeWriter()
				session = ClientSession(reader, writer, config, lambda event: None, lambda: None)
				await session.run()
				messages = [json.loads(line) for line in bytes(writer.data).splitlines()]
				self.assertEqual(session.joined, should_join)
				expected = "channel_joined" if should_join else "error"
				self.assertEqual(messages[0]["type"], expected)

	async def test_malformed_protocol_version_closes_cleanly(self):
		for version in (None, [], "two"):
			with self.subTest(version=version):
				reader = asyncio.StreamReader()
				reader.feed_data(MessageCodec().encode("protocol_version", version=version))
				reader.feed_eof()
				writer = FakeWriter()
				session = ClientSession(reader, writer, self.make_config(), lambda event: None, lambda: None)
				await session.run()  # Must not raise.
				self.assertTrue(writer.closed)

	async def test_handshake_timeout_closes_cleanly(self):
		reader = asyncio.StreamReader()  # Never receives data.
		writer = FakeWriter()
		session = ClientSession(reader, writer, self.make_config(), lambda event: None, lambda: None)
		with patch.object(server_module, "HANDSHAKE_TIMEOUT_SECONDS", 0.01):
			await session.run()  # Must not raise.
		self.assertTrue(writer.closed)
		self.assertFalse(session.joined)

	async def test_wrong_channel_is_rejected(self):
		reader = asyncio.StreamReader()
		codec = MessageCodec()
		reader.feed_data(codec.encode("join", channel="incorrect-key", connection_type="master"))
		reader.feed_eof()
		writer = FakeWriter()
		config = self.make_config()
		claims = []

		async def claim(candidate):
			claims.append(candidate)
			return True

		session = ClientSession(reader, writer, config, lambda event: None, lambda: None, claim)
		await session.run()
		self.assertEqual(json.loads(bytes(writer.data).splitlines()[0])["message"], "incorrect_password")
		self.assertEqual(claims, [])

	async def test_local_key_failure_does_not_drop_session_task(self):
		reader = asyncio.StreamReader()
		codec = MessageCodec()
		reader.feed_data(codec.encode("join", channel="correct-channel-key", connection_type="master"))
		reader.feed_data(codec.encode("key", vk_code=0x7B, scan_code=88, extended=False, pressed=True))
		reader.feed_eof()
		writer = FakeWriter()
		config = self.make_config()

		def fail(_event):
			raise RuntimeError("simulated BlueZ command failure")

		session = ClientSession(reader, writer, config, fail, lambda: None)
		await session.run()
		messages = [json.loads(line) for line in bytes(writer.data).splitlines()]
		self.assertEqual([message["type"] for message in messages], ["channel_joined", "speak", "speak"])
		self.assertIn("remains active", messages[-1]["sequence"][0])

	async def test_over_limit_line_closes_cleanly(self):
		reader = asyncio.StreamReader(limit=8)
		reader.feed_data(b"x" * 32)
		reader.feed_eof()
		writer = FakeWriter()
		session = ClientSession(reader, writer, self.make_config(), lambda event: None, lambda: None)
		await session.run()
		self.assertTrue(writer.closed)

	async def test_busy_session_is_rejected_only_after_authentication(self):
		reader = asyncio.StreamReader()
		codec = MessageCodec()
		reader.feed_data(codec.encode("join", channel="correct-channel-key", connection_type="master"))
		reader.feed_eof()
		writer = FakeWriter()
		cleanup = []

		async def reject(_session):
			return False

		session = ClientSession(reader, writer, self.make_config(), lambda event: None, lambda: cleanup.append(True), reject)
		await session.run()
		messages = [json.loads(line) for line in bytes(writer.data).splitlines()]
		self.assertEqual(messages, [{"message": "endpoint_busy", "type": "error"}])
		self.assertEqual(cleanup, [])

	async def test_authenticated_candidate_always_replaces_active_session(self):
		cleanups = []
		server = DirectNVDARemoteServer(self.make_config(), lambda event: None, lambda: None)
		active = ClientSession(
			asyncio.StreamReader(), FakeWriter(), self.make_config(), lambda event: None,
			lambda: cleanups.append("released"),
		)
		candidate = ClientSession(asyncio.StreamReader(), FakeWriter(), self.make_config(), lambda event: None, lambda: None)
		server._active = active
		self.assertTrue(await server._claim_session(candidate))
		self.assertIs(server._active, candidate)
		self.assertTrue(active.writer.closed)
		self.assertEqual(cleanups, ["released"])
		self.assertTrue(active._skip_disconnect_cleanup)
		self.assertTrue(candidate.replaced_existing)

	async def test_replaced_session_does_not_release_new_controller_keys_later(self):
		cleanups = []
		server = DirectNVDARemoteServer(self.make_config(), lambda event: None, lambda: None)
		active = ClientSession(
			asyncio.StreamReader(), FakeWriter(), self.make_config(), lambda event: None,
			lambda: cleanups.append("released"),
		)
		candidate = ClientSession(asyncio.StreamReader(), FakeWriter(), self.make_config(), lambda event: None, lambda: None)
		active.joined = True
		active.reader.feed_eof()
		server._active = active
		self.assertTrue(await server._claim_session(candidate))
		await active.run()
		self.assertEqual(cleanups, ["released"])

	def test_server_enables_tcp_keepalive(self):
		class FakeSocket:
			def __init__(self):
				self.options = []

			def setsockopt(self, level, option, value):
				self.options.append((level, option, value))

		server = DirectNVDARemoteServer(self.make_config(), lambda event: None, lambda: None)
		fake = FakeSocket()
		server._configure_client_socket(fake, ("127.0.0.1", 12345))
		self.assertIn((socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1), fake.options)

	async def test_server_sends_periodic_heartbeat(self):
		class Active:
			joined = True
			writer = FakeWriter()

			def __init__(self):
				self.sent = []
				self.alive = 0

			async def send(self, message_type):
				self.sent.append(message_type)

			def mark_alive(self):
				self.alive += 1

		server = DirectNVDARemoteServer(self.make_config(), lambda event: None, lambda: None)
		active = Active()
		server._active = active
		sleeps = 0

		async def one_iteration(_seconds):
			nonlocal sleeps
			sleeps += 1
			if sleeps > 1:
				raise asyncio.CancelledError

		with patch.object(server_module.asyncio, "sleep", one_iteration):
			with self.assertRaises(asyncio.CancelledError):
				await server._heartbeat_loop()
		self.assertEqual(active.sent, ["ping"])
		self.assertEqual(active.alive, 1)


if __name__ == "__main__":
	unittest.main()
