from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import socket
import ssl
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .config import ServerConfig
from .protocol import KeyEvent, MessageCodec, PROTOCOL_VERSION, ProtocolError

log = logging.getLogger(__name__)

HANDSHAKE_TIMEOUT_SECONDS = 15.0
HEARTBEAT_SECONDS = 30.0
TCP_KEEPIDLE_SECONDS = 30
TCP_KEEPINTERVAL_SECONDS = 10
TCP_KEEPCOUNT = 3
TCP_USER_TIMEOUT_MS = 30_000


class ClientSession:
	def __init__(
		self,
		reader: asyncio.StreamReader,
		writer: asyncio.StreamWriter,
		config: ServerConfig,
		key_callback: Callable[[KeyEvent], None],
		disconnect_callback: Callable[[], None],
		claim_callback: Callable[["ClientSession"], Awaitable[bool]] | None = None,
	):
		self.reader = reader
		self.writer = writer
		self.config = config
		self.codec = MessageCodec(config.encryption_password)
		self.key_callback = key_callback
		self.disconnect_callback = disconnect_callback
		self.claim_callback = claim_callback
		self.joined = False
		self.replaced_existing = False
		self._skip_disconnect_cleanup = False
		self.protocol_version = 1
		self._send_lock = asyncio.Lock()
		self.peer = writer.get_extra_info("peername")
		self._started = time.monotonic()
		self._last_received = self._started

	@property
	def idle_seconds(self) -> float:
		return max(0.0, time.monotonic() - self._last_received)

	def mark_alive(self) -> None:
		"""Record successful application or heartbeat I/O for diagnostics."""
		self._last_received = time.monotonic()

	async def run(self) -> None:
		log.info("NVDA Remote connection from %s", self.peer)
		try:
			while True:
				if self.joined:
					line = await self.reader.readline()
				else:
					line = await asyncio.wait_for(self.reader.readline(), timeout=HANDSHAKE_TIMEOUT_SECONDS)
				if not line:
					log.info("NVDA Remote peer %s closed the connection", self.peer)
					break
				if len(line) > self.config.max_message_bytes:
					raise ProtocolError("NVDA Remote message is too large")
				self._last_received = time.monotonic()
				message = self.codec.decode(line)
				await self._handle(message)
		# asyncio.TimeoutError is only an alias of TimeoutError from Python 3.11;
		# on 3.9 and 3.10 (Debian 11, Raspberry Pi OS 11) it must be named.
		except (TimeoutError, asyncio.TimeoutError):
			log.warning("Closing NVDA Remote connection from %s: handshake timed out", self.peer)
		except (ProtocolError, ConnectionError, asyncio.IncompleteReadError, ssl.SSLError, ValueError) as exc:
			log.warning("Closing NVDA Remote connection from %s: %s", self.peer, exc)
		finally:
			if self.joined and not self._skip_disconnect_cleanup:
				try:
					self.disconnect_callback()
				except Exception:
					log.exception("NVDA Remote disconnect cleanup failed")
			self.writer.close()
			try:
				await asyncio.wait_for(self.writer.wait_closed(), timeout=2)
			except (ConnectionError, ssl.SSLError, TimeoutError, asyncio.TimeoutError):
				log.debug("NVDA Remote TLS shutdown did not complete cleanly for %s", self.peer)
			log.info("NVDA Remote session from %s ended after %.1f seconds", self.peer, time.monotonic() - self._started)

	async def _handle(self, message: dict[str, Any]) -> None:
		message_type = message["type"]
		if message_type == "protocol_version":
			try:
				version = int(message.get("version", 1))
			except (TypeError, ValueError) as exc:
				raise ProtocolError("Malformed NVDA Remote protocol version") from exc
			if version < 1 or version > PROTOCOL_VERSION:
				await self.send("error", message="incompatible_protocol")
				raise ProtocolError(f"Unsupported NVDA Remote protocol version {version}")
			self.protocol_version = version
			return
		if message_type == "join":
			if self.joined:
				raise ProtocolError("Duplicate NVDA Remote join")
			channel = str(message.get("channel", ""))
			# compare_digest rejects non-ASCII str with TypeError, so compare bytes.
			if not hmac.compare_digest(channel.encode("utf-8"), self.config.channel.encode("utf-8")):
				await self.send("error", message="incorrect_password")
				raise ProtocolError("Incorrect NVDA Remote channel key")
			if message.get("connection_type") not in {"master", None}:
				await self.send("error", message="endpoint_requires_master")
				raise ProtocolError("The Pi endpoint requires a controlling master")
			if self.claim_callback and not await self.claim_callback(self):
				await self.send("error", message="endpoint_busy")
				raise ProtocolError("A responsive NVDA Remote controller is already connected")
			self.joined = True
			log.info("NVDA Remote controller %s joined the direct endpoint", self.peer)
			await self.send(
				"channel_joined",
				channel=self.config.channel,
				user_ids=[2],
				clients=[{"id": 2, "connection_type": "slave"}],
			)
			if self.replaced_existing:
				await self.speak("Connected to the Debian Bluetooth keyboard server. The previous NVDA Remote controller was disconnected.")
			else:
				await self.speak("Connected to the Debian Bluetooth keyboard server.")
			return
		if message_type == "ping":
			return
		if not self.joined:
			raise ProtocolError("NVDA Remote client has not joined")
		if message_type == "key":
			try:
				self.key_callback(KeyEvent.from_message(message))
			except Exception as exc:
				# A local Bluetooth command must never tear down the controller.
				log.exception("Key or command handling failed; keeping NVDA Remote connected: %s", exc)
				await self.speak("A local keyboard command failed. The NVDA Remote connection remains active.")
			return
		# Clipboard, braille, files, SAS, and master-side speech are intentionally ignored.

	async def send(self, message_type: str, **fields: Any) -> None:
		payload = self.codec.encode(message_type, **fields)
		async with self._send_lock:
			self.writer.write(payload)
			await self.writer.drain()

	async def speak(self, text: str) -> None:
		if self.joined:
			# Omitting priority uses NVDA Remote's normal speech priority default.
			await self.send("speak", sequence=[text], origin=2)


class DirectNVDARemoteServer:
	def __init__(
		self,
		config: ServerConfig,
		key_callback: Callable[[KeyEvent], None],
		disconnect_callback: Callable[[], None],
	):
		self.config = config
		self.key_callback = key_callback
		self.disconnect_callback = disconnect_callback
		self._server: asyncio.Server | None = None
		self._active: ClientSession | None = None
		self._loop: asyncio.AbstractEventLoop | None = None
		self._claim_lock = asyncio.Lock()
		self._heartbeat_task: asyncio.Task[None] | None = None

	async def start(self) -> None:
		self._loop = asyncio.get_running_loop()
		context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
		context.minimum_version = ssl.TLSVersion.TLSv1_2
		context.load_cert_chain(self.config.certificate, self.config.private_key)
		try:
			context.set_alpn_protocols(["nvdaremote/2.0"])
		except NotImplementedError:
			pass
		self._server = await asyncio.start_server(
			self._accept,
			self.config.bind,
			self.config.port,
			ssl=context,
			limit=self.config.max_message_bytes,
		)
		addresses = ", ".join(str(sock.getsockname()) for sock in self._server.sockets or [])
		log.info("Direct NVDA Remote endpoint listening on %s", addresses)
		self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

	async def serve_forever(self) -> None:
		if self._server is None:
			await self.start()
		assert self._server is not None
		async with self._server:
			await self._server.serve_forever()

	async def stop(self) -> None:
		if self._heartbeat_task:
			self._heartbeat_task.cancel()
			with contextlib.suppress(asyncio.CancelledError):
				await self._heartbeat_task
			self._heartbeat_task = None
		if self._server:
			self._server.close()
			await self._server.wait_closed()
		if self._active:
			self._active.writer.close()

	def announce(self, text: str) -> None:
		if not self._loop or not self._active or not self._active.joined:
			log.info("Status: %s", text)
			return
		session = self._active

		def schedule() -> None:
			if session is self._active and not session.writer.is_closing():
				asyncio.create_task(session.speak(text))

		self._loop.call_soon_threadsafe(schedule)

	async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
		tcp_socket = writer.get_extra_info("socket")
		if tcp_socket:
			self._configure_client_socket(tcp_socket, writer.get_extra_info("peername"))
		session = ClientSession(
			reader,
			writer,
			self.config,
			self.key_callback,
			self.disconnect_callback,
			self._claim_session,
		)
		try:
			await session.run()
		finally:
			if self._active is session:
				self._active = None

	def _configure_client_socket(self, tcp_socket: Any, peer: Any) -> None:
		options = [
			(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
			(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
		]
		for name, value in (
			("TCP_KEEPIDLE", TCP_KEEPIDLE_SECONDS),
			("TCP_KEEPINTVL", TCP_KEEPINTERVAL_SECONDS),
			("TCP_KEEPCNT", TCP_KEEPCOUNT),
			("TCP_USER_TIMEOUT", TCP_USER_TIMEOUT_MS),
		):
			option = getattr(socket, name, None)
			if option is not None:
				options.append((socket.IPPROTO_TCP, option, value))
		for level, option, value in options:
			try:
				tcp_socket.setsockopt(level, option, value)
			except OSError:
				log.debug("Could not set TCP option %s for %s", option, peer, exc_info=True)

	async def _claim_session(self, candidate: ClientSession) -> bool:
		async with self._claim_lock:
			active = self._active
			if active is None:
				self._active = candidate
				return True
			if active is candidate:
				return True
			log.warning(
				"Authenticated NVDA Remote controller %s is taking over from controller %s",
				candidate.peer,
				active.peer,
			)
			# Release the outgoing controller's HID state before the candidate can
			# send keys. Its run() cleanup must then be skipped, or it could release
			# keys pressed by the newly active controller.
			active._skip_disconnect_cleanup = True
			try:
				active.disconnect_callback()
			except Exception:
				log.exception("NVDA Remote takeover key-state cleanup failed")
			active.writer.close()
			candidate.replaced_existing = True
			self._active = candidate
			return True

	async def _heartbeat_loop(self) -> None:
		while True:
			await asyncio.sleep(HEARTBEAT_SECONDS)
			session = self._active
			if not session or not session.joined or session.writer.is_closing():
				continue
			try:
				await session.send("ping")
				session.mark_alive()
			except (ConnectionError, ssl.SSLError, TimeoutError, OSError) as exc:
				log.warning("NVDA Remote heartbeat to %s failed: %s", session.peer, exc)
				session.writer.close()
