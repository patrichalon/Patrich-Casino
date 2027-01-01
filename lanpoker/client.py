"""Small threaded TCP client with newline-delimited JSON messages."""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import threading
import time
from typing import Any, Callable

from .server import MAX_MESSAGE_BYTES

LOG = logging.getLogger(__name__)


class RoomClient:
    def __init__(self, host: str, port: int, name: str,
                 on_message: Callable[[dict[str, Any]], None],
                 admin_key: str | None = None, reconnect_token: str | None = None):
        self.host = host
        self.port = port
        self.name = name
        self.on_message = on_message
        self.admin_key = admin_key
        self.reconnect_token = reconnect_token
        self.sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None

    def connect(self, timeout: float = 5) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=timeout)
        sock.settimeout(1.0)
        self.sock = sock
        self.send({
            "type": "join",
            "name": self.name,
            "adminKey": self.admin_key,
            "reconnectToken": self.reconnect_token,
        })
        self._reader = threading.Thread(target=self._read_loop, name="room-client-reader", daemon=True)
        self._reader.start()

    def send(self, message: dict[str, Any]) -> None:
        data = json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(data) > MAX_MESSAGE_BYTES:
            raise ValueError("Message exceeds the protocol size limit.")
        with self._send_lock:
            if not self.sock or self._stop.is_set():
                raise ConnectionError("Not connected to a room.")
            self.sock.sendall(data)

    def close(self) -> None:
        self._stop.set()
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
        if self._reader and self._reader is not threading.current_thread():
            self._reader.join(timeout=1)

    def _read_loop(self) -> None:
        buffer = bytearray()
        try:
            while not self._stop.is_set():
                try:
                    chunk = self.sock.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buffer.extend(chunk)
                if len(buffer) > MAX_MESSAGE_BYTES and b"\n" not in buffer:
                    raise ValueError("Server message exceeds the protocol limit.")
                while b"\n" in buffer:
                    raw, _, remainder = buffer.partition(b"\n")
                    buffer[:] = remainder
                    if len(raw) > MAX_MESSAGE_BYTES:
                        raise ValueError("Server message exceeds the protocol limit.")
                    if raw.strip():
                        message = json.loads(raw.decode("utf-8"))
                        if not isinstance(message, dict):
                            raise ValueError("Server sent a non-object message.")
                        self.on_message(message)
        except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            if not self._stop.is_set():
                LOG.info("Room connection ended: %s", exc)
                self.on_message({"type": "disconnected", "message": str(exc)})
        else:
            if not self._stop.is_set():
                self.on_message({"type": "disconnected", "message": "The room server closed the connection."})
        finally:
            self.close()


def discover_rooms(timeout: float = 2.0) -> list[dict[str, Any]]:
    """Listen briefly for room beacons. Manual IP connection is the fallback."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rooms: dict[tuple[str, int], dict[str, Any]] = {}
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("", 50_551))
        except OSError:
            # Discovery is best-effort and must not prevent manual room entry.
            sock.bind(("", 0))
        sock.settimeout(0.25)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                raw, source = sock.recvfrom(4096)
            except socket.timeout:
                continue
            try:
                packet = json.loads(raw.decode("utf-8"))
                if not isinstance(packet, dict):
                    continue
                if packet.get("type") != "lanpoker-room":
                    continue
                host = packet.get("host") or source[0]
                port = int(packet["port"])
                room_name = packet.get("room")
                if not isinstance(host, str) or not isinstance(room_name, str):
                    continue
                address = ipaddress.IPv4Address(host)
                if not (address.is_private or address.is_loopback) or not 1 <= port <= 65535:
                    continue
                packet["host"] = host
                packet["room"] = room_name[:40]
                rooms[(host, port)] = packet
            except (ValueError, KeyError, TypeError, UnicodeDecodeError):
                continue
    finally:
        sock.close()
    return sorted(rooms.values(), key=lambda room: room.get("room", "").casefold())
