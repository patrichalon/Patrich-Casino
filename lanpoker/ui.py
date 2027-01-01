"""Tkinter interface for lobby, LAN discovery, and the poker table."""

from __future__ import annotations

import ipaddress
import logging
import math
import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

from .client import RoomClient, discover_rooms
from .server import RoomServer

LOG = logging.getLogger(__name__)

BG = "#101916"
PANEL = "#182520"
PANEL_LIGHT = "#21332b"
TEXT = "#f4f2e9"
MUTED = "#a7b7ad"
GOLD = "#e5bd69"
GREEN = "#1f754f"
RED = "#df6969"
FELT = "#14553d"
EVENT_RED = "#a52b31"


class PokerApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Patrich Casino")
        self.root.geometry("1160x780")
        self.root.minsize(940, 650)
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.client: RoomClient | None = None
        self.pending_client: RoomClient | None = None
        self.server: RoomServer | None = None
        self.state: dict[str, Any] | None = None
        self.rooms: list[dict[str, Any]] = []
        self.last_connection: dict[str, Any] | None = None
        self._scan_in_progress = False
        self.chat_lines: list[tuple[str, str]] = []
        self.selected_player_id: str | None = None
        self._private_cards_visible = True
        self._draw_job: str | None = None
        self._last_community_count = 0
        self._community_animation_started = 0.0
        self._community_animation_start_index = 0
        self._community_animation_end_index = 0
        self._community_animation_duration = 0.42
        self._install_styles()
        self._show_home()
        self.root.after(100, self._poll_events)

    def _install_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=TEXT, font=("Segoe UI", 10))
        style.configure("Muted.TLabel", background=BG, foreground=MUTED, font=("Segoe UI", 9))
        style.configure("Title.TLabel", background=BG, foreground=TEXT, font=("Segoe UI", 25, "bold"))
        style.configure("Section.TLabel", background=PANEL, foreground=TEXT, font=("Segoe UI", 12, "bold"))
        style.configure("TButton", font=("Segoe UI", 10, "bold"), padding=(13, 9),
                        background=PANEL_LIGHT, foreground=TEXT, borderwidth=0)
        style.map("TButton", background=[("active", "#30483b"), ("disabled", "#334039")])
        style.configure("Accent.TButton", background=GOLD, foreground="#172019")
        style.map("Accent.TButton", background=[("active", "#f0cf83"), ("disabled", "#887c60")])
        style.configure("Danger.TButton", background="#7b3938", foreground=TEXT)
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT,
                        rowheight=31, borderwidth=0, font=("Segoe UI", 10))
        style.configure("Treeview.Heading", background=PANEL_LIGHT, foreground=MUTED,
                        font=("Segoe UI", 9, "bold"), borderwidth=0)
        style.map("Treeview", background=[("selected", "#3b5c49")])

    def _show_home(self) -> None:
        self._clear()
        shell = ttk.Frame(self.root, padding=(44, 32))
        shell.pack(fill="both", expand=True)
        header = ttk.Frame(shell)
        header.pack(fill="x", pady=(0, 26))
        ttk.Label(header, text="♠  PATRICH CASINO", style="Title.TLabel").pack(anchor="w")
        ttk.Label(header, text="Private tables. Local network. No cloud.", style="Muted.TLabel").pack(anchor="w", pady=(3, 0))

        content = ttk.Frame(shell)
        content.pack(fill="both", expand=True)
        left = ttk.Frame(content, style="Panel.TFrame", padding=25)
        left.pack(side="left", fill="both", expand=True, padx=(0, 14))
        ttk.Label(left, text="Create a table", style="Section.TLabel").pack(anchor="w")
        ttk.Label(left, text="Host a room on this computer. You will join as the administrator and play normally.",
                  wraplength=360, justify="left", background=PANEL, foreground=MUTED).pack(anchor="w", pady=(10, 22))
        ttk.Button(left, text="Create room", style="Accent.TButton",
                   command=self._create_room_dialog).pack(anchor="w")
        ttk.Separator(left).pack(fill="x", pady=26)
        ttk.Label(left, text="Join by address", style="Section.TLabel").pack(anchor="w")
        ttk.Label(left, text="Connect directly to a private IPv4 address if discovery is unavailable.",
                  wraplength=360, justify="left", background=PANEL, foreground=MUTED).pack(anchor="w", pady=(10, 15))
        ttk.Button(left, text="Enter IP address", command=self._join_dialog).pack(anchor="w")
        if self.last_connection:
            ttk.Button(left, text="Reconnect to last room", command=self._reconnect_last).pack(anchor="w", pady=(9, 0))
        ttk.Label(left, text="Default port: 5050", background=PANEL, foreground=MUTED).pack(anchor="w", pady=(12, 0))

        right = ttk.Frame(content, style="Panel.TFrame", padding=20)
        right.pack(side="right", fill="both", expand=True, padx=(14, 0))
        top = ttk.Frame(right, style="Panel.TFrame")
        top.pack(fill="x")
        ttk.Label(top, text="Rooms on your LAN", style="Section.TLabel").pack(side="left")
        ttk.Button(top, text="Scan", command=self._scan_rooms).pack(side="right")
        ttk.Label(right, text="Rooms announce over UDP broadcast. Your firewall may ask permission.",
                  background=PANEL, foreground=MUTED, wraplength=390).pack(anchor="w", pady=(8, 12))
        self.room_tree = ttk.Treeview(right, columns=("players", "status", "address"),
                                      show="headings", selectmode="browse", height=10)
        self.room_tree.heading("players", text="PLAYERS")
        self.room_tree.heading("status", text="STATUS")
        self.room_tree.heading("address", text="HOST")
        self.room_tree.column("players", width=72, anchor="center")
        self.room_tree.column("status", width=110, anchor="center")
        self.room_tree.column("address", width=150, anchor="w")
        self.room_tree.pack(fill="both", expand=True)
        self.room_tree.bind("<Double-1>", lambda _event: self._join_selected_room())
        self.scan_status = ttk.Label(right, text="Select a room to join, or scan again.", background=PANEL, foreground=MUTED)
        self.scan_status.pack(anchor="w", pady=(12, 0))
        ttk.Button(right, text="Join selected room", style="Accent.TButton",
                   command=self._join_selected_room).pack(anchor="e", pady=(14, 0))
        self.root.after(500, self._scan_rooms)

    def _create_room_dialog(self) -> None:
        values = self._form_dialog(
            "Create room",
            [
                ("Player name", "You", "entry"),
                ("Room name", "Friday Night", "entry"),
                ("Maximum players (2–8)", "6", "spin"),
                ("Starting balance (ILS)", "1000", "spin"),
                ("TCP port", "5050", "spin"),
            ],
        )
        if not values:
            return
        try:
            name, room, maximum, score, port = values
            if not room.strip():
                raise ValueError("Room name cannot be empty.")
            max_players = int(maximum)
            starting_score = int(score)
            tcp_port = int(port)
            if not 2 <= max_players <= 8:
                raise ValueError("Maximum players must be between 2 and 8.")
            if not 1 <= starting_score <= 9999:
                raise ValueError("Starting score must be between 1 and 9999.")
            if not 0 <= tcp_port <= 65535:
                raise ValueError("Port must be between 0 and 65535.")
        except ValueError as exc:
            messagebox.showerror("Invalid room settings", str(exc), parent=self.root)
            return
        self._set_status("Starting room server…")

        def start() -> None:
            try:
                server = RoomServer(room.strip()[:40], max_players, starting_score, tcp_port)
                server.start()
                self.events.put(("server_started", (server, name.strip(), server.host_ip)))
            except OSError as exc:
                self.events.put(("operation_error", f"Could not start server: {exc}"))
        threading.Thread(target=start, name="room-start", daemon=True).start()

    def _join_dialog(self) -> None:
        values = self._form_dialog(
            "Join a room",
            [("Player name", "Player", "entry"), ("Host IPv4 address", "", "entry"),
             ("TCP port", "5050", "spin")],
        )
        if not values:
            return
        name, host, port = values
        try:
            tcp_port = int(port)
            if not 1 <= tcp_port <= 65535:
                raise ValueError("Port must be between 1 and 65535.")
            if not name.strip() or not host.strip():
                raise ValueError("Enter a player name and host address.")
            address = ipaddress.IPv4Address(host.strip())
            if not (address.is_private or address.is_loopback):
                raise ValueError("Use a private LAN IPv4 address.")
        except ValueError as exc:
            messagebox.showerror("Invalid connection", str(exc), parent=self.root)
            return
        self._connect(name.strip(), host.strip(), tcp_port)

    def _form_dialog(self, title: str, fields: list[tuple[str, str, str]]) -> list[str] | None:
        window = tk.Toplevel(self.root)
        window.title(title)
        window.configure(bg=BG)
        window.transient(self.root)
        window.grab_set()
        window.resizable(False, False)
        frame = ttk.Frame(window, padding=22)
        frame.pack(fill="both", expand=True)
        entries: list[tk.Widget] = []
        for row, (label, default, kind) in enumerate(fields):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=7, padx=(0, 18))
            if kind == "spin":
                widget = ttk.Spinbox(frame, from_=0, to=65535, width=27)
                widget.set(default)
            else:
                widget = ttk.Entry(frame, width=30)
                widget.insert(0, default)
            widget.grid(row=row, column=1, sticky="ew", pady=7)
            entries.append(widget)
        result: list[str] | None = None

        def submit() -> None:
            nonlocal result
            result = [widget.get() for widget in entries]  # type: ignore[attr-defined]
            window.destroy()

        buttons = ttk.Frame(frame)
        buttons.grid(row=len(fields), column=0, columnspan=2, sticky="e", pady=(16, 0))
        ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(buttons, text="Continue", style="Accent.TButton", command=submit).pack(side="right")
        window.bind("<Return>", lambda _event: submit())
        entries[0].focus_set()  # type: ignore[attr-defined]
        self.root.wait_window(window)
        return result

    def _scan_rooms(self) -> None:
        if not hasattr(self, "room_tree") or self._scan_in_progress:
            return
        self._scan_in_progress = True
        self.scan_status.configure(text="Scanning local network…")

        def scan() -> None:
            try:
                self.events.put(("rooms", discover_rooms(2.5)))
            except OSError as exc:
                self.events.put(("rooms_error", str(exc)))
        threading.Thread(target=scan, name="room-discovery", daemon=True).start()

    def _join_selected_room(self) -> None:
        selection = self.room_tree.selection()
        if not selection:
            self.scan_status.configure(text="Select a room first.")
            return
        index = int(selection[0])
        if index >= len(self.rooms):
            return
        room = self.rooms[index]
        values = self._form_dialog("Join room", [("Player name", "Player", "entry")])
        if values and values[0].strip():
            self._connect(values[0].strip(), room["host"], int(room["port"]))

    def _connect(self, name: str, host: str, port: int, admin_key: str | None = None,
                 reconnect_token: str | None = None) -> None:
        self._set_status(f"Connecting to {host}:{port}…")

        client_ref: list[RoomClient] = []

        def on_message(message: dict[str, Any]) -> None:
            self.events.put(("message", (client_ref[0], message)))

        def connect() -> None:
            client = RoomClient(host, port, name, on_message, admin_key, reconnect_token)
            client_ref.append(client)
            self.pending_client = client
            try:
                client.connect()
                self.events.put(("connected", client))
            except (OSError, ValueError, ConnectionError) as exc:
                client.close()
                self.events.put(("connect_failed", str(exc)))
        threading.Thread(target=connect, name="room-connect", daemon=True).start()

    def _poll_events(self) -> None:
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event == "server_started":
                    server, name, host = payload
                    self.server = server
                    self._connect(name or "Host", host, server.port, server.admin_key)
                elif event == "connected":
                    if payload._stop.is_set():
                        continue
                    self.client = payload
                    self.pending_client = None
                    self.chat_lines.clear()
                    self._show_game()
                    if self.state:
                        self._render_state()
                elif event == "connect_failed":
                    if self.server:
                        self.server.stop()
                        self.server = None
                    self.pending_client = None
                    self._show_home()
                    messagebox.showerror("Connection failed", payload, parent=self.root)
                elif event == "operation_error":
                    self._show_home()
                    messagebox.showerror("Patrich Casino", payload, parent=self.root)
                elif event == "rooms":
                    self._scan_in_progress = False
                    self.rooms = payload
                    if hasattr(self, "room_tree") and self.room_tree.winfo_exists():
                        for row in self.room_tree.get_children():
                            self.room_tree.delete(row)
                        for index, room in enumerate(self.rooms):
                            self.room_tree.insert(
                                "", "end", iid=str(index),
                                values=(f'{room.get("players", 0)}/{room.get("maxPlayers", "?")}',
                                        room.get("phase", "lobby").replace("_", " ").title(),
                                        f'{room.get("host", "?")}:{room.get("port", "?")}'),
                            )
                        self.scan_status.configure(
                            text=f"{len(self.rooms)} room(s) found." if self.rooms else
                            "No rooms found. Check firewall or enter an IP address."
                        )
                elif event == "rooms_error":
                    self._scan_in_progress = False
                    if hasattr(self, "scan_status") and self.scan_status.winfo_exists():
                        self.scan_status.configure(text=f"Room scan failed: {payload}")
                elif event == "message":
                    client, message = payload
                    if client not in (self.client, self.pending_client):
                        continue
                    if message.get("type") == "state":
                        new_state = message.get("state")
                        if isinstance(new_state, dict):
                            self.last_connection = {
                                "name": client.name,
                                "host": client.host,
                                "port": client.port,
                                "token": new_state.get("reconnectToken"),
                            }
                            old_count = len(self.state.get("community", [])) if self.state else 0
                            self.state = new_state
                            new_count = len(new_state.get("community", []))
                            if new_count > old_count:
                                self._community_animation_started = self.root.tk.call("clock", "milliseconds") / 1000
                                self._community_animation_start_index = old_count
                                self._community_animation_end_index = new_count
                            self._last_community_count = new_count
                            if self.client:
                                self._render_state()
                    elif message.get("type") == "chat":
                        self.chat_lines.append((str(message.get("player", "?")), str(message.get("text", ""))))
                        self._render_chat()
                    elif message.get("type") == "error":
                        self._set_status(f"Server: {message.get('message', 'Request rejected')}")
                    elif message.get("type") == "disconnected":
                        self._connection_lost(str(message.get("message", "Connection closed")))
        except queue.Empty:
            pass
        self.root.after(100, self._poll_events)

    def _show_game(self) -> None:
        self._clear()
        shell = ttk.Frame(self.root, padding=(22, 15))
        shell.pack(fill="both", expand=True)
        header = ttk.Frame(shell)
        header.pack(fill="x", pady=(0, 12))
        self.room_title = ttk.Label(header, text="♠  PATRICH CASINO", style="Title.TLabel")
        self.room_title.pack(side="left")
        self.connection_label = ttk.Label(header, text="● Connected", foreground="#75d19a")
        self.connection_label.pack(side="right", pady=(10, 0))

        self.event_banner = tk.Frame(
            shell, bg=EVENT_RED, height=50, highlightthickness=1,
            highlightbackground="#d97575",
        )
        self.event_banner.pack(fill="x", pady=(0, 10))
        self.event_banner.pack_propagate(False)
        self.event_banner_label = tk.Label(
            self.event_banner, text="Waiting for table state…", bg=EVENT_RED,
            fg="#fff8f1", font=("Segoe UI", 11, "bold"), anchor="w", padx=16,
            wraplength=1000,
        )
        self.event_banner_label.pack(fill="both", expand=True)

        body = ttk.Frame(shell)
        body.pack(fill="both", expand=True)
        self.table = tk.Canvas(body, bg=BG, highlightthickness=0, height=500)
        self.table.pack(side="left", fill="both", expand=True, padx=(0, 12))
        self.table.bind("<Button-1>", self._select_seat)
        self.private_cards_button = ttk.Button(
            self.table, command=self._toggle_private_cards,
        )

        chat = ttk.Frame(body, style="Panel.TFrame", padding=13)
        chat.pack(side="right", fill="y")
        chat.configure(width=250)
        chat.pack_propagate(False)
        ttk.Label(chat, text="TABLE CHAT", style="Section.TLabel").pack(anchor="w", pady=(0, 10))
        self.chat_list = tk.Listbox(
            chat, bg=PANEL, fg=TEXT, selectbackground=PANEL_LIGHT,
            highlightthickness=0, borderwidth=0, font=("Segoe UI", 9),
            activestyle="none",
        )
        self.chat_list.pack(fill="both", expand=True)
        compose = ttk.Frame(chat, style="Panel.TFrame")
        compose.pack(fill="x", pady=(10, 0))
        self.chat_entry = ttk.Entry(compose)
        self.chat_entry.pack(side="left", fill="x", expand=True)
        self.chat_entry.bind("<Return>", lambda _event: self._send_chat())
        ttk.Button(compose, text="Send", command=self._send_chat).pack(side="right", padx=(6, 0))

        footer = ttk.Frame(shell)
        footer.pack(fill="x", pady=(12, 0))
        self.status_label = ttk.Label(footer, text="Connecting…", foreground=GOLD)
        self.status_label.pack(side="left", fill="x", expand=True)
        self.remove_button = ttk.Button(footer, text="Remove selected", style="Danger.TButton",
                                        command=self._remove_selected)
        self.remove_button.pack(side="right", padx=(8, 0))
        self.leave_button = ttk.Button(footer, text="Leave room", command=self._leave_room)
        self.leave_button.pack(side="right", padx=(8, 0))
        self.fold_button = ttk.Button(footer, text="Fold", style="Danger.TButton",
                                      command=lambda: self._send_action("fold"))
        self.fold_button.pack(side="right", padx=(8, 0))
        self.check_button = ttk.Button(footer, text="Check", style="Accent.TButton",
                                       command=self._call_or_check)
        self.check_button.pack(side="right", padx=(8, 0))
        self.raise_amount = ttk.Spinbox(footer, from_=1, to=1000, width=8)
        self.raise_amount.pack(side="right", padx=(8, 0))
        self.raise_button = ttk.Button(footer, text="Raise to", style="Accent.TButton",
                                       command=self._raise)
        self.raise_button.pack(side="right", padx=(8, 0))
        self.reenter_button = ttk.Button(
            footer, text="Re-enter", style="Accent.TButton",
            command=lambda: self._send({"type": "reenter"}),
        )
        self.reenter_button.pack(side="right", padx=(8, 0))
        self.start_button = ttk.Button(footer, text="Start next round", style="Accent.TButton",
                                       command=self._start_round)
        self.start_button.pack(side="right")
        self._render_state()

    def _render_state(self) -> None:
        if not self.state or not hasattr(self, "table") or not self.table.winfo_exists():
            return
        state = self.state
        self.room_title.configure(text=f"♠  PATRICH CASINO  ·  {state.get('room', 'Table')}")
        endpoint = (f"Host {self.server.host_ip}:{self.server.port}" if self.server else
                    f"{self.client.host}:{self.client.port}" if self.client else "Disconnected")
        self.connection_label.configure(text=f"●  {endpoint}")
        self.status_label.configure(text=state.get("status", "Ready"))
        if hasattr(self, "event_banner_label") and self.event_banner_label.winfo_exists():
            self.event_banner_label.configure(text=state.get("status", "Ready"))
        is_admin = bool(state.get("isAdmin"))
        phase = state.get("phase")
        available = state.get("availableActions", [])
        can_act = state.get("turnId") == state.get("yourId")
        can_check = can_act and "check" in available
        can_call = can_act and "call" in available
        self.check_button.configure(
            text=f"Call {state.get('callAmount', 0)} ILS" if can_call else "Check",
            state="normal" if can_check or can_call else "disabled",
        )
        self.fold_button.configure(state="normal" if can_act and "fold" in available else "disabled")
        bet_action = "bet" in available
        can_raise = can_act and (bet_action or "raise" in available)
        self.raise_button.configure(text="Bet to" if bet_action else "Raise to")
        maximum_to = int(state.get("maximumRaiseTo", 0))
        minimum_to = min(int(state.get("minimumRaiseTo", 1)), maximum_to)
        self.raise_amount.configure(
            from_=max(1, minimum_to),
            to=max(1, maximum_to),
            state="normal" if can_raise else "disabled",
        )
        if maximum_to:
            current_value = self.raise_amount.get()
            try:
                value = int(current_value)
            except ValueError:
                value = minimum_to
            self.raise_amount.set(min(max(value, max(1, minimum_to)), maximum_to))
        self.raise_button.configure(state="normal" if can_raise else "disabled")
        if state.get("canReenter"):
            self.reenter_button.configure(
                text=f"Re-enter · {state.get('startingBalance', 0)} ILS",
                state="normal",
            )
            self.reenter_button.pack(side="right", padx=(8, 0))
        else:
            self.reenter_button.pack_forget()
        self.start_button.configure(
            state="normal" if is_admin and phase in ("lobby", "round_over") and
            sum(1 for p in state.get("players", []) if p.get("connected") and p.get("score", 0) > 0) >= 2
            else "disabled"
        )
        self.remove_button.configure(
            state="normal" if is_admin and self.selected_player_id
            and phase in ("lobby", "round_over") else "disabled"
        )
        self._draw_table()

    def _draw_table(self) -> None:
        canvas = self.table
        width = max(canvas.winfo_width(), 500)
        height = max(canvas.winfo_height(), 420)
        canvas.delete("all")
        cx, cy = width * 0.5, height * 0.51
        rx, ry = width * 0.40, height * 0.36
        canvas.create_oval(cx-rx-8, cy-ry-8, cx+rx+8, cy+ry+8,
                           fill="#32251a", outline="#85633b", width=3)
        canvas.create_oval(cx-rx, cy-ry, cx+rx, cy+ry,
                           fill=FELT, outline="#2c8a60", width=3)
        canvas.create_oval(cx-rx*0.77, cy-ry*0.74, cx+rx*0.77, cy+ry*0.74,
                           outline="#2b7754", width=1)
        canvas.create_text(cx, cy-ry*0.72, text=f"ROUND {self.state.get('round', 0)}",
                           fill="#afd4bc", font=("Segoe UI", 9, "bold"))
        canvas.create_text(cx, cy-ry*0.58,
                           text=f"PHASE  {str(self.state.get('phase', 'lobby')).replace('_', ' ').upper()}",
                           fill="#afd4bc", font=("Segoe UI", 9, "bold"))
        current_turn = next(
            (player.get("name", "Player") for player in self.state.get("players", [])
             if player.get("id") == self.state.get("turnId")),
            "Waiting for next round",
        )
        if self.state.get("turnId") == self.state.get("yourId"):
            current_turn = "YOUR TURN"
        canvas.create_text(cx, cy-ry*0.44, text=f"TURN  {current_turn}",
                           fill=GOLD, font=("Segoe UI", 9, "bold"))
        canvas.create_text(cx, cy-ry*0.29, text=f"POT  {self.state.get('pot', 0)} ILS",
                           fill=GOLD, font=("Segoe UI", 13, "bold"))

        community = self.state.get("community", [])
        slot_w, slot_h, gap = 48, 68, 8
        start_x = cx - (5 * slot_w + 4 * gap) / 2
        card_y = cy - slot_h * 0.15
        now = self.root.tk.call("clock", "milliseconds") / 1000
        animation_pending = False
        for index in range(5):
            x = start_x + index * (slot_w + gap)
            if index < len(community):
                animating = (
                    self._community_animation_start_index <= index
                    < self._community_animation_end_index
                )
                elapsed = (
                    now - self._community_animation_started
                    - (index - self._community_animation_start_index) * 0.10
                ) if animating else self._community_animation_duration
                progress = min(1.0, max(0.0, elapsed / self._community_animation_duration))
                if animating and progress < 1:
                    animation_pending = True
                    card_width = max(8, slot_w * abs(math.cos(math.pi * progress)))
                    face_up = progress >= 0.5
                    self._draw_card(
                        x + (slot_w - card_width) / 2, card_y, card_width, slot_h,
                        community[index].get("label", "??") if face_up else "",
                        community[index].get("suit") in ("H", "D"),
                        back=not face_up,
                    )
                else:
                    card = community[index]
                    self._draw_card(x, card_y, slot_w, slot_h, card.get("label", "??"),
                                    card.get("suit") in ("H", "D"))
            elif self.state.get("phase") in ("preflop", "flop", "turn", "river"):
                canvas.create_rectangle(x, card_y, x+slot_w, card_y+slot_h,
                                        fill="#114632", outline="#4d8969", dash=(3, 3), width=1)
        if animation_pending and self._draw_job is None:
            self._draw_job = self.root.after(16, self._animate_table)

        players = self.state.get("players", [])
        positions = self._seat_positions(len(players), cx, cy, rx, ry)
        self._seat_bounds: list[tuple[float, float, float, float, str]] = []
        for player, (px, py) in zip(players, positions):
            self._draw_player(player, px, py)
        your_cards = self.state.get("yourCards", [])
        if your_cards:
            card_width, card_height, card_gap = 58, 82, 12
            left = cx - card_width - card_gap/2
            base_y = cy + ry * 0.32
            for index, card in enumerate(your_cards[:2]):
                self._draw_card(
                    left + index*(card_width+card_gap), base_y, card_width, card_height,
                    card.get("label", "??") if self._private_cards_visible else "",
                    card.get("suit") in ("H", "D"),
                    back=not self._private_cards_visible,
                )
            self.private_cards_button.configure(
                text="Hide cards" if self._private_cards_visible else "Show cards",
            )
            canvas.create_window(
                left - card_gap / 2 - 12 - 112 / 2, base_y + card_height / 2,
                window=self.private_cards_button,
                width=112, height=32,
            )
        elif self.state.get("phase") == "lobby":
            canvas.create_text(cx, height-48, text="Your private cards appear here when the round begins",
                               fill="#c0d4c8", font=("Segoe UI", 9))

    def _animate_table(self) -> None:
        self._draw_job = None
        if self.state and hasattr(self, "table") and self.table.winfo_exists():
            self._draw_table()

    def _toggle_private_cards(self) -> None:
        self._private_cards_visible = not self._private_cards_visible
        self._render_state()

    def _seat_positions(self, count: int, cx: float, cy: float,
                        rx: float, ry: float) -> list[tuple[float, float]]:
        if count <= 0:
            return []
        players = self.state.get("players", [])
        own_id = self.state.get("yourId")
        local_index = next((i for i, p in enumerate(players) if p.get("id") == own_id), 0)
        points = []
        for index in range(count):
            seat_index = (index - local_index) % count
            angle = math.radians(90 + seat_index * 360 / count)
            points.append((cx + math.cos(angle)*rx*0.91, cy + math.sin(angle)*ry*0.84))
        return points

    def _draw_player(self, player: dict[str, Any], x: float, y: float) -> None:
        canvas = self.table
        width, height = 170, 72
        x0, y0, x1, y1 = x-width/2, y-height/2, x+width/2, y+height/2
        self._seat_bounds.append((x0, y0, x1, y1, player.get("id", "")))
        selected = player.get("id") == self.selected_player_id
        is_turn = player.get("isTurn")
        outline = GOLD if selected or is_turn else "#47735b"
        if is_turn:
            canvas.create_oval(x0-5, y0-5, x1+5, y1+5, outline=GOLD, width=2)
        canvas.create_rectangle(x0, y0, x1, y1, fill="#17251f" if player.get("connected") else "#282827",
                                outline=outline, width=2 if selected or is_turn else 1)
        avatar = player.get("name", "?")[:1].upper()
        canvas.create_oval(x0+8, y0+10, x0+43, y0+45, fill="#3b604b", outline="#789b82")
        canvas.create_text(x0+25.5, y0+27.5, text=avatar, fill=TEXT, font=("Segoe UI", 12, "bold"))
        name = player.get("name", "Player")
        suffix = "  ★" if player.get("isAdmin") else ""
        canvas.create_text(x0+52, y0+18, text=(name+suffix)[:17], anchor="w",
                           fill=TEXT if player.get("connected") else MUTED,
                           font=("Segoe UI", 10, "bold"))
        label = f"{player.get('score', 0)} ILS"
        if player.get("id") == self.state.get("yourId"):
            label += "  ·  YOU"
        canvas.create_text(x0+52, y0+39, text=label, anchor="w", fill=GOLD if player.get("connected") else MUTED,
                           font=("Segoe UI", 9))
        details = []
        if player.get("allIn"):
            details.append("ALL IN")
        elif player.get("folded"):
            details.append("FOLDED")
        elif not player.get("connected"):
            details.append("OFFLINE")
        if player.get("currentBet", 0):
            details.append(f"Bet {player.get('currentBet')} ILS")
        if details:
            canvas.create_text(x0+52, y0+55, text=" · ".join(details),
                               anchor="w", fill="#c9d7cc", font=("Segoe UI", 8))
        if player.get("active") and player.get("id") != self.state.get("yourId"):
            self._draw_card(x1-40, y0-38, 27, 38, "", back=True)
            self._draw_card(x1-17, y0-34, 27, 38, "", back=True)

    def _draw_card(self, x: float, y: float, width: float, height: float,
                   label: str, red: bool = False, back: bool = False) -> None:
        canvas = self.table
        if back:
            canvas.create_rectangle(x, y, x+width, y+height, fill="#e8dfc9",
                                    outline="#fff7e8", width=1)
            canvas.create_rectangle(x+3, y+3, x+width-3, y+height-3,
                                    fill="#2e6450", outline="#b4c3a6", width=1)
            canvas.create_line(x+5, y+height/2, x+width-5, y+height/2, fill="#78a081")
            return
        canvas.create_rectangle(x, y, x+width, y+height, fill="#f4efdf",
                                outline="#fffaf0", width=1)
        color = "#bf4b4b" if red else "#202923"
        if label and width >= 22:
            canvas.create_text(x+width/2, y+height/2, text=label, fill=color,
                               font=("Segoe UI", min(16, max(8, int(width*0.29))), "bold"))

    def _select_seat(self, event: tk.Event) -> None:
        if not self.state or not self.state.get("isAdmin"):
            return
        self.selected_player_id = next(
            (player_id for x0, y0, x1, y1, player_id in getattr(self, "_seat_bounds", [])
             if x0 <= event.x <= x1 and y0 <= event.y <= y1 and
             player_id != self.state.get("yourId")),
            None,
        )
        self._render_state()

    def _start_round(self) -> None:
        self._send({"type": "start"})

    def _send_action(self, action: str) -> None:
        self._send({"type": "action", "action": action})

    def _call_or_check(self) -> None:
        if not self.state:
            return
        action = "call" if "call" in self.state.get("availableActions", []) else "check"
        self._send_action(action)

    def _raise(self) -> None:
        try:
            amount = int(self.raise_amount.get())
        except ValueError:
            self._set_status("Enter a whole-number raise amount in ILS.")
            return
        available = self.state.get("availableActions", []) if self.state else []
        action = "bet" if "bet" in available else "raise"
        self._send({"type": "action", "action": action, "amount": amount})

    def _send_chat(self) -> None:
        if not hasattr(self, "chat_entry"):
            return
        text = self.chat_entry.get().strip()
        if text:
            self._send({"type": "chat", "text": text})
            self.chat_entry.delete(0, "end")

    def _send(self, message: dict[str, Any]) -> None:
        try:
            if not self.client:
                raise ConnectionError("Not connected to a room.")
            self.client.send(message)
        except (OSError, ValueError, ConnectionError) as exc:
            self._set_status(str(exc))

    def _remove_selected(self) -> None:
        if self.selected_player_id:
            self._send({"type": "remove", "playerId": self.selected_player_id})
            self.selected_player_id = None

    def _leave_room(self) -> None:
        if self.client:
            self.client.close()
            self.client = None
        if self.server:
            self.server.stop()
            self.server = None
        self.state = None
        self.last_connection = None
        self._show_home()

    def _reconnect_last(self) -> None:
        if not self.last_connection:
            return
        last = self.last_connection
        self._connect(last["name"], last["host"], last["port"],
                      reconnect_token=last.get("token"))

    def _connection_lost(self, reason: str) -> None:
        host_was_running = self.server is not None
        self.client = None
        self.pending_client = None
        if self.server:
            self.server.stop()
            self.server = None
        if host_was_running:
            self.last_connection = None
        self.state = None
        self._show_home()
        messagebox.showwarning("Room disconnected", f"{reason}\n\nThe connection has closed.", parent=self.root)
        if host_was_running:
            LOG.info("Hosted room stopped after its client connection was lost.")

    def _render_chat(self) -> None:
        if not hasattr(self, "chat_list") or not self.chat_list.winfo_exists():
            return
        self.chat_list.delete(0, "end")
        for name, text in self.chat_lines[-100:]:
            self.chat_list.insert("end", f"{name}: {text}")
        if self.chat_lines:
            self.chat_list.see("end")

    def _set_status(self, text: str) -> None:
        if hasattr(self, "scan_status") and self.scan_status.winfo_exists():
            self.scan_status.configure(text=text)
        if hasattr(self, "status_label") and self.status_label.winfo_exists():
            self.status_label.configure(text=text)
        if hasattr(self, "event_banner_label") and self.event_banner_label.winfo_exists():
            self.event_banner_label.configure(text=text)

    def _clear(self) -> None:
        if self._draw_job is not None:
            try:
                self.root.after_cancel(self._draw_job)
            except tk.TclError:
                pass
            self._draw_job = None
        for child in self.root.winfo_children():
            child.destroy()

    def _on_close(self) -> None:
        if self.client:
            self.client.close()
        if self.server:
            self.server.stop()
        self.root.destroy()


def run_app() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        filename="lanpoker.log",
        encoding="utf-8",
    )
    root = tk.Tk()
    PokerApp(root)
    root.mainloop()
