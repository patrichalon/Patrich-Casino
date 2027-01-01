"""Threaded TCP room server. All mutable game state lives in this process."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .engine import GameEngine

LOG = logging.getLogger(__name__)
MAX_MESSAGE_BYTES = 16_384
DISCOVERY_PORT = 50_551


@dataclass(eq=False)
class Peer:
    sock: socket.socket
    address: tuple[str, int]
    player_id: str | None = None
    is_admin: bool = False
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    closed: bool = False

    def send(self, message: dict[str, Any]) -> None:
        payload = json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(payload) > MAX_MESSAGE_BYTES:
            raise ValueError("Outgoing message exceeds the protocol limit.")
        with self.send_lock:
            if not self.closed:
                self.sock.sendall(payload)

    def close(self) -> None:
        with self.send_lock:
            if self.closed:
                return
            self.closed = True
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass


class RoomServer:
    def __init__(self, room_name: str, max_players: int, starting_score: int, port: int = 5050):
        self.admin_key = socket_token()
        self.engine = GameEngine(room_name, max_players, starting_score, self.admin_key)
        self.port = port
        self.host_ip = local_ipv4()
        self._listener: socket.socket | None = None
        self._peers: set[Peer] = set()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._accept_thread: threading.Thread | None = None
        self._discovery_thread: threading.Thread | None = None

    def start(self) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("0.0.0.0", self.port))
            listener.listen(16)
            listener.settimeout(0.5)
        except OSError:
            listener.close()
            raise
        self._listener = listener
        self.port = listener.getsockname()[1]
        self._accept_thread = threading.Thread(target=self._accept_loop, name="room-accept", daemon=True)
        self._accept_thread.start()
        self._discovery_thread = threading.Thread(target=self._announce_loop, name="room-discovery", daemon=True)
        self._discovery_thread.start()
        LOG.info("Room '%s' listening on %s:%s", self.engine.room_name, self.host_ip, self.port)

    def stop(self) -> None:
        self._stop.set()
        if self._listener:
            try:
                self._listener.close()
            except OSError:
                pass
        with self._lock:
            peers = list(self._peers)
        for peer in peers:
            peer.close()
        for thread in (self._accept_thread, self._discovery_thread):
            if thread and thread is not threading.current_thread():
                thread.join(timeout=1)

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                sock, address = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                if not self._stop.is_set():
                    LOG.exception("Room listener failed")
                break
            sock.settimeout(1.0)
            peer = Peer(sock, address)
            with self._lock:
                self._peers.add(peer)
            threading.Thread(
                target=self._client_loop, args=(peer,), name=f"room-client-{address[0]}",
                daemon=True,
            ).start()

    def _client_loop(self, peer: Peer) -> None:
        buffer = bytearray()
        last_activity = time.monotonic()
        try:
            while not self._stop.is_set():
                try:
                    chunk = peer.sock.recv(4096)
                except socket.timeout:
                    if time.monotonic() - last_activity > 180:
                        raise TimeoutError("Client idle timeout")
                    continue
                if not chunk:
                    break
                last_activity = time.monotonic()
                buffer.extend(chunk)
                if len(buffer) > MAX_MESSAGE_BYTES and b"\n" not in buffer:
                    raise ValueError("Incoming message exceeds the protocol limit.")
                while b"\n" in buffer:
                    raw, _, remainder = buffer.partition(b"\n")
                    buffer[:] = remainder
                    if len(raw) > MAX_MESSAGE_BYTES:
                        raise ValueError("Incoming message exceeds the protocol limit.")
                    if raw.strip():
                        try:
                            message = json.loads(raw.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                            self._send_error(peer, f"Malformed JSON: {exc}")
                            continue
                        try:
                            self._handle_message(peer, message)
                        except ValueError as exc:
                            self._send_error(peer, str(exc))
                            if peer.player_id is None:
                                return
        except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError, TimeoutError) as exc:
            if not peer.closed:
                LOG.info("Client %s disconnected: %s", peer.address[0], exc)
                if isinstance(exc, (ValueError, UnicodeDecodeError, json.JSONDecodeError)):
                    self._send_error(peer, str(exc))
        finally:
            self._disconnect(peer)

    def _handle_message(self, peer: Peer, message: Any) -> None:
        if not isinstance(message, dict) or not isinstance(message.get("type"), str):
            raise ValueError("Messages must be JSON objects with a type.")
        kind = message["type"]
        if peer.player_id is None:
            if kind != "join":
                raise ValueError("Join the room before sending other messages.")
            name = message.get("name")
            if not isinstance(name, str):
                raise ValueError("Join message requires a player name.")
            admin_key = message.get("adminKey")
            reconnect_token = message.get("reconnectToken")
            if admin_key is not None and not isinstance(admin_key, str):
                raise ValueError("Administrator key must be text.")
            if reconnect_token is not None and not isinstance(reconnect_token, str):
                raise ValueError("Reconnect token must be text.")
            with self._lock:
                player, is_admin = self.engine.join(
                    name, admin_key, reconnect_token
                )
                peer.player_id = player.player_id
                peer.is_admin = is_admin
                self._broadcast_locked()
            return
        player_id = peer.player_id
        if kind == "action":
            action = message.get("action")
            if not isinstance(action, str):
                raise ValueError("Action message requires an action.")
            with self._lock:
                self.engine.act(player_id, action, message.get("amount"))
                self._broadcast_locked()
        elif kind == "reenter":
            with self._lock:
                self.engine.reenter(player_id)
                self._broadcast_locked()
        elif kind == "start":
            with self._lock:
                self.engine.start_round(player_id)
                self._broadcast_locked()
        elif kind == "chat":
            text = message.get("text")
            if not isinstance(text, str):
                raise ValueError("Chat message requires text.")
            with self._lock:
                entry = self.engine.chat(player_id, text)
                self._broadcast_locked({"type": "chat", **entry})
                self._broadcast_locked()
        elif kind == "remove":
            target_id = message.get("playerId")
            if not isinstance(target_id, str):
                raise ValueError("Remove message requires a player ID.")
            with self._lock:
                self.engine.remove_player(player_id, target_id)
                self._broadcast_locked()
        elif kind == "ping":
            peer.send({"type": "pong"})
        else:
            raise ValueError(f"Unknown message type: {kind[:40]}")

    def _disconnect(self, peer: Peer) -> None:
        with self._lock:
            if peer in self._peers:
                self._peers.remove(peer)
            if peer.player_id:
                self.engine.disconnect(peer.player_id)
                if not self._stop.is_set():
                    self._broadcast_locked()
        peer.close()

    def _broadcast_locked(self, extra: dict[str, Any] | None = None) -> None:
        dead = []
        for peer in tuple(self._peers):
            if peer.player_id is None:
                continue
            try:
                if extra:
                    peer.send(extra)
                peer.send({
                    "type": "state",
                    "state": self.engine.snapshot(peer.player_id, peer.is_admin),
                })
            except (OSError, ValueError):
                dead.append(peer)
        for peer in dead:
            peer.close()

    @staticmethod
    def _send_error(peer: Peer, text: str) -> None:
        try:
            peer.send({"type": "error", "message": text[:200]})
        except OSError:
            pass

    def _announce_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        while not self._stop.is_set():
            with self._lock:
                connected = sum(player.connected for player in self.engine.players)
                packet = {
                    "type": "lanpoker-room",
                    "room": self.engine.room_name,
                    "host": self.host_ip,
                    "port": self.port,
                    "players": connected,
                    "maxPlayers": self.engine.max_players,
                    "phase": self.engine.phase,
                }
            try:
                payload = json.dumps(packet, separators=(",", ":")).encode("utf-8")
                sock.sendto(payload, ("255.255.255.255", DISCOVERY_PORT))
                sock.sendto(payload, ("127.0.0.1", DISCOVERY_PORT))
            except OSError as exc:
                LOG.debug("LAN discovery announcement failed: %s", exc)
            self._stop.wait(2.5)
        sock.close()


def socket_token() -> str:
    import secrets
    return secrets.token_urlsafe(32)


def local_ipv4() -> str:
    """Choose the IPv4 route address without sending traffic off the local machine."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()
