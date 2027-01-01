"""Server-side room state and validated Texas Hold'em round progression."""

from __future__ import annotations

from dataclasses import dataclass, field
import secrets
from typing import Any

from .cards import Card, evaluate_hand, hand_name, new_deck


BETTING_PHASES = ("preflop", "flop", "turn", "river")
ANTE = 1


@dataclass
class Player:
    player_id: str
    name: str
    reconnect_token: str
    score: int
    connected: bool = True
    cards: list[Card] = field(default_factory=list)


class GameEngine:
    def __init__(self, room_name: str, max_players: int, starting_score: int, admin_key: str):
        if starting_score < 1:
            raise ValueError("Starting balance must be at least 1 ILS.")
        self.room_name = room_name
        self.max_players = max_players
        self.starting_score = starting_score
        self.admin_key = admin_key
        self.players: list[Player] = []
        self.admin_id: str | None = None
        self.phase = "lobby"
        self.community: list[Card] = []
        self.turn_id: str | None = None
        self.active_ids: set[str] = set()
        self.pending_ids: set[str] = set()
        self.raise_rights: set[str] = set()
        self.all_in_ids: set[str] = set()
        self.folded_ids: set[str] = set()
        self.round_ids: list[str] = []
        self.street_bets: dict[str, int] = {}
        self.contributions: dict[str, int] = {}
        self.current_bet = 0
        self.minimum_raise = ANTE
        self.pot = 0
        self.results: list[dict[str, Any]] = []
        self.status = "Waiting for players"
        self.round_number = 0

    def join(self, name: str, admin_key: str | None = None,
             reconnect_token: str | None = None) -> tuple[Player, bool]:
        clean_name = " ".join(name.split())[:20]
        if len(clean_name) < 1:
            raise ValueError("Enter a player name.")
        if reconnect_token:
            player = next((p for p in self.players if p.reconnect_token == reconnect_token), None)
            if player:
                if player.connected:
                    raise ValueError("That player is already connected.")
                player.connected = True
                if self.phase not in ("lobby", "round_over") and player.player_id in self.active_ids:
                    self._fold_player(player.player_id)
                    self._advance_after_disconnect(player.player_id)
                self.status = f"{player.name} reconnected"
                return player, player.player_id == self.admin_id
        if self.phase not in ("lobby", "round_over"):
            raise ValueError("New players can join between rounds.")
        if len([player for player in self.players if player.connected]) >= self.max_players:
            raise ValueError("This room is full.")
        if any(p.name.casefold() == clean_name.casefold() for p in self.players):
            raise ValueError("That player name is already in use; reconnect with your token or choose another.")
        is_admin = secrets.compare_digest(admin_key or "", self.admin_key)
        if is_admin and self.admin_id is not None:
            raise ValueError("The room already has an administrator.")
        if not is_admin and self.admin_id is None:
            raise ValueError("The room administrator has not joined yet.")
        player = Player(
            player_id=secrets.token_hex(8),
            name=clean_name,
            reconnect_token=secrets.token_urlsafe(24),
            score=self.starting_score,
        )
        self.players.append(player)
        if is_admin:
            self.admin_id = player.player_id
        self.status = f"{player.name} joined the room"
        return player, is_admin

    def disconnect(self, player_id: str) -> None:
        player = self.player(player_id)
        if not player or not player.connected:
            return
        player.connected = False
        self.status = f"{player.name} disconnected"
        if player_id in self.active_ids:
            self._fold_player(player_id)
            self._advance_after_disconnect(player_id)
        if self.admin_id == player_id:
            self.status = "The room host disconnected"

    def remove_player(self, player_id: str, target_id: str) -> None:
        if player_id != self.admin_id:
            raise ValueError("Only the room administrator can remove players.")
        if target_id == self.admin_id:
            raise ValueError("The administrator cannot remove themselves.")
        target = self.player(target_id)
        if not target:
            raise ValueError("That player is no longer in the room.")
        if self.phase not in ("lobby", "round_over"):
            raise ValueError("Players can only be removed between rounds.")
        target.connected = False
        target.cards = []
        self.status = f"{target.name} was removed by the host"
        if target_id in self.active_ids:
            self._fold_player(target_id)
            self._advance_after_disconnect(target_id)
        self.players.remove(target)
        if self.phase in ("lobby", "round_over") and target_id in self.round_ids:
            self.round_ids.remove(target_id)

    def player(self, player_id: str) -> Player | None:
        return next((p for p in self.players if p.player_id == player_id), None)

    def start_round(self, player_id: str) -> None:
        if player_id != self.admin_id:
            raise ValueError("Only the room administrator can start a round.")
        if self.phase not in ("lobby", "round_over"):
            raise ValueError("A round is already in progress.")
        eligible = [p for p in self.players if p.connected and p.score > 0]
        if len(eligible) < 2:
            raise ValueError("At least two connected players with points are needed.")
        self.round_number += 1
        deck = new_deck()
        for player in self.players:
            player.cards = []
        for _ in range(2):
            for player in eligible:
                player.cards.append(deck.pop())
        self.community = []
        self._deck = deck
        self.round_ids = [p.player_id for p in eligible]
        self.active_ids = set(self.round_ids)
        self.pending_ids.clear()
        self.raise_rights.clear()
        self.all_in_ids.clear()
        self.folded_ids.clear()
        self.street_bets = {p.player_id: 0 for p in eligible}
        self.contributions = {p.player_id: 0 for p in eligible}
        self.current_bet = 0
        self.minimum_raise = ANTE
        self.pot = 0
        for player in eligible:
            self._commit(player.player_id, min(ANTE, player.score), street=False)
        self.pending_ids = self.active_ids - self.all_in_ids
        self.raise_rights = set(self.pending_ids)
        self.results = []
        self.phase = "preflop"
        self.turn_id = self._next_pending(self.round_ids[-1])
        self.status = f"Round {self.round_number} started — {ANTE} ILS ante"
        first_to_act = self.player(self.turn_id) if self.turn_id else None
        if first_to_act:
            self.status += f" · Waiting for {first_to_act.name}"
        self._ensure_host_progress()

    def act(self, player_id: str, action: str, amount: int | None = None) -> None:
        if self.phase not in BETTING_PHASES:
            raise ValueError("There is no active turn right now.")
        if player_id != self.turn_id:
            raise ValueError("It is not your turn.")
        player = self.player(player_id)
        if not player or not player.connected or player_id not in self.pending_ids:
            raise ValueError("You are not active in this round.")

        available = self.available_actions(player_id)
        if action not in available:
            raise ValueError(f"That action is not available. Choose from: {', '.join(available)}.")
        if action == "fold":
            self._fold_player(player_id)
            self.status = f"{player.name} folded"
        elif action == "check":
            self.status = f"{player.name} checked"
        elif action == "call":
            call_amount = min(self.current_bet - self.street_bets[player_id], player.score)
            self._commit(player_id, call_amount)
            self.status = f"{player.name} called {call_amount} ILS"
        elif action in ("bet", "raise"):
            if isinstance(amount, bool) or not isinstance(amount, int):
                raise ValueError("Bet amount must be a whole number of ILS.")
            maximum_to = self.street_bets[player_id] + player.score
            if amount <= self.current_bet:
                raise ValueError("Bet-to amount must be greater than the current bet.")
            if amount > maximum_to:
                raise ValueError("Bet-to amount exceeds your available balance.")
            all_in_raise = amount == maximum_to
            raise_size = amount - self.current_bet
            if raise_size < self.minimum_raise and not all_in_raise:
                raise ValueError(f"Minimum bet is to {self.current_bet + self.minimum_raise} ILS.")
            full_raise = raise_size >= self.minimum_raise
            self._commit(player_id, amount - self.street_bets[player_id])
            self.current_bet = amount
            if full_raise:
                self.minimum_raise = raise_size
                self.raise_rights = {
                    pid for pid in self.active_ids
                    if pid != player_id and pid not in self.all_in_ids
                }
            self.pending_ids.update(
                pid for pid in self.active_ids
                if pid != player_id and pid not in self.all_in_ids
                and self.street_bets[pid] < self.current_bet
            )
            if action == "bet":
                self.status = f"{player.name} bet {amount} ILS"
            else:
                self.status = f"{player.name} raised by {raise_size} ILS to {amount} ILS"

        self.pending_ids.discard(player_id)
        self.raise_rights.discard(player_id)
        if len(self.active_ids) == 1:
            self._finish_round([next(iter(self.active_ids))], "won by fold")
            return
        if not self.pending_ids:
            self._advance_street()
            return
        self.turn_id = self._next_pending(player_id)
        next_player = self.player(self.turn_id) if self.turn_id else None
        if next_player:
            self.status += f" · Waiting for {next_player.name}"

    def available_actions(self, player_id: str) -> list[str]:
        if (self.phase not in BETTING_PHASES or player_id != self.turn_id
                or player_id not in self.pending_ids):
            return []
        actions = ["fold"]
        if self.current_bet == self.street_bets.get(player_id, 0):
            actions.append("check")
        else:
            actions.append("call")
        can_bet_against = len(self.active_ids - self.all_in_ids) > 1
        player = self.player(player_id)
        maximum_to = self.street_bets.get(player_id, 0) + (player.score if player else 0)
        if player_id in self.raise_rights and can_bet_against and maximum_to > self.current_bet:
            actions.append("bet" if self.current_bet == 0 else "raise")
        return actions

    def reenter(self, player_id: str) -> None:
        if self.phase not in ("lobby", "round_over"):
            raise ValueError("Players can only re-enter between rounds.")
        player = self.player(player_id)
        if not player or not player.connected:
            raise ValueError("You must be connected to re-enter.")
        if player.score > 0:
            raise ValueError("You still have a balance and cannot re-enter.")
        player.score = self.starting_score
        self.status = f"{player.name} re-entered with {self.starting_score} ILS"

    def chat(self, player_id: str, text: str) -> dict[str, str]:
        player = self.player(player_id)
        if not player or not player.connected:
            raise ValueError("You are no longer connected.")
        clean_text = " ".join(text.split())[:300]
        if not clean_text:
            raise ValueError("Chat message cannot be empty.")
        return {"player": player.name, "text": clean_text}

    def snapshot(self, player_id: str | None, is_admin: bool) -> dict[str, Any]:
        self._ensure_host_progress()
        own = self.player(player_id) if player_id else None
        own_bet = self.street_bets.get(player_id or "", 0)
        maximum_to = own_bet + (own.score if own else 0)
        return {
            "room": self.room_name,
            "maxPlayers": self.max_players,
            "startingBalance": self.starting_score,
            "phase": self.phase,
            "status": self.status,
            "round": self.round_number,
            "players": [
                {
                    "id": p.player_id,
                    "name": p.name,
                    "score": p.score,
                    "currentBet": self.street_bets.get(p.player_id, 0),
                    "connected": p.connected,
                    "active": p.player_id in self.active_ids,
                    "allIn": p.player_id in self.all_in_ids,
                    "folded": p.player_id in self.folded_ids,
                    "isAdmin": p.player_id == self.admin_id,
                    "isTurn": p.player_id == self.turn_id,
                }
                for p in self.players
            ],
            "community": [card.as_dict() for card in self.community],
            "yourCards": [card.as_dict() for card in own.cards] if own else [],
            "yourId": player_id,
            "reconnectToken": own.reconnect_token if own else None,
            "isAdmin": is_admin,
            "turnId": self.turn_id,
            "activeCount": len(self.active_ids),
            "results": [result.copy() for result in self.results],
            "pot": self.pot,
            "currentBet": self.current_bet,
            "yourBet": own_bet,
            "callAmount": min(max(0, self.current_bet - own_bet), own.score if own else 0),
            "minimumRaiseTo": self.current_bet + self.minimum_raise,
            "maximumRaiseTo": maximum_to,
            "availableActions": self.available_actions(player_id or ""),
            "canReenter": bool(
                own and own.connected and own.score == 0 and self.phase in ("lobby", "round_over")
            ),
        }

    def _commit(self, player_id: str, amount: int, street: bool = True) -> None:
        if amount <= 0:
            return
        player = self.player(player_id)
        if not player:
            raise ValueError("That player is no longer in the room.")
        player.score -= amount
        self.contributions[player_id] = self.contributions.get(player_id, 0) + amount
        self.pot += amount
        if street:
            self.street_bets[player_id] = self.street_bets.get(player_id, 0) + amount
        if player.score == 0:
            self.all_in_ids.add(player_id)
            self.pending_ids.discard(player_id)
            self.raise_rights.discard(player_id)

    def _fold_player(self, player_id: str) -> None:
        self.active_ids.discard(player_id)
        self.pending_ids.discard(player_id)
        self.raise_rights.discard(player_id)
        self.all_in_ids.discard(player_id)
        self.folded_ids.add(player_id)
        player = self.player(player_id)
        if player:
            player.cards = []

    def _next_pending(self, after_id: str) -> str | None:
        if not self.round_ids:
            return None
        start = self.round_ids.index(after_id) if after_id in self.round_ids else -1
        for offset in range(1, len(self.round_ids) + 1):
            candidate = self.round_ids[(start + offset) % len(self.round_ids)]
            if candidate in self.pending_ids:
                return candidate
        return None

    def _advance_street(self) -> None:
        if self.phase == "preflop":
            self.community.extend(self._deck.pop() for _ in range(3))
            self.phase = "flop"
        elif self.phase == "flop":
            self.community.append(self._deck.pop())
            self.phase = "turn"
        elif self.phase == "turn":
            self.community.append(self._deck.pop())
            self.phase = "river"
        else:
            self._showdown()
            return
        self.current_bet = 0
        self.minimum_raise = ANTE
        self.street_bets = {player_id: 0 for player_id in self.round_ids}
        self.pending_ids = self.active_ids - self.all_in_ids
        self.raise_rights = set(self.pending_ids)
        self.turn_id = self._next_pending(self.round_ids[-1])
        self.status = f"Progressing to {self.phase.title()}"
        next_player = self.player(self.turn_id) if self.turn_id else None
        if next_player:
            self.status += f" · Waiting for {next_player.name}"
        self._ensure_host_progress()

    def _showdown(self) -> None:
        scores: dict[str, tuple[int, ...]] = {}
        descriptions: dict[str, str] = {}
        for player_id in self.active_ids:
            player = self.player(player_id)
            if player and len(player.cards) == 2:
                score = evaluate_hand(player.cards + self.community)
                scores[player_id] = score
                descriptions[player_id] = hand_name(score)
        if not scores:
            self._finish_round([], "round abandoned")
            return
        payouts: dict[str, int] = {}
        levels = sorted({amount for amount in self.contributions.values() if amount > 0})
        previous = 0
        seat_order = [pid for pid in self.round_ids if pid in self.contributions]
        for level in levels:
            contributors = [
                pid for pid, amount in self.contributions.items() if amount >= level
            ]
            pot_slice = (level - previous) * len(contributors)
            previous = level
            eligible = [pid for pid in contributors if pid in scores]
            if not eligible:
                eligible = contributors
                winners = eligible
            else:
                best = max(scores[pid] for pid in eligible)
                winners = [pid for pid in eligible if scores[pid] == best]
            winners.sort(key=lambda pid: seat_order.index(pid) if pid in seat_order else len(seat_order))
            if not winners:
                continue
            share, remainder = divmod(pot_slice, len(winners))
            for index, winner_id in enumerate(winners):
                payouts[winner_id] = payouts.get(winner_id, 0) + share + (index < remainder)
        self._finish_round(
            [pid for pid in self.round_ids if payouts.get(pid, 0) > 0],
            "showdown",
            descriptions,
            payouts,
        )

    def _finish_round(self, winner_ids: list[str], reason: str,
                      descriptions: dict[str, str] | None = None,
                      payouts: dict[str, int] | None = None) -> None:
        self.phase = "round_over"
        self.turn_id = None
        self.pending_ids.clear()
        self.raise_rights.clear()
        if reason == "round abandoned":
            for player_id, amount in self.contributions.items():
                player = self.player(player_id)
                if player:
                    player.score += amount
            self.pot = 0
            payouts = {}
        elif payouts is None:
            payouts = {}
            if winner_ids:
                share, remainder = divmod(self.pot, len(winner_ids))
                for index, winner_id in enumerate(winner_ids):
                    payouts[winner_id] = share + (index < remainder)
        results = []
        for winner_id in winner_ids:
            player = self.player(winner_id)
            amount = payouts.get(winner_id, 0)
            if player and amount:
                player.score += amount
                results.append({
                    "id": winner_id,
                    "name": player.name,
                    "hand": (descriptions or {}).get(winner_id, reason),
                    "points": amount,
                })
        self.results = results
        if reason == "showdown" and results:
            self.status = " · ".join(
                f"{item['name']} won with hand {item['hand']} (+{item['points']} ILS)"
                for item in results
            )
        elif reason == "won by fold" and results:
            winner = results[0]
            self.status = f"{winner['name']} won by fold (+{winner['points']} ILS)"
        elif winner_ids:
            self.status = f"{', '.join(item['name'] for item in results)} {reason}"
        else:
            self.status = reason

    def _ensure_host_progress(self) -> None:
        if self.phase not in BETTING_PHASES:
            return
        if len(self.active_ids) == 1:
            self._finish_round([next(iter(self.active_ids))], "won by fold")
        elif not self.active_ids:
            self._finish_round([], "round abandoned")
        elif not self.pending_ids:
            self._advance_street()

    def _advance_after_disconnect(self, player_id: str) -> None:
        if self.phase not in BETTING_PHASES:
            return
        self._ensure_host_progress()
        if self.phase not in BETTING_PHASES:
            return
        if self.turn_id not in self.pending_ids:
            self.turn_id = self._next_pending(player_id)
            next_player = self.player(self.turn_id) if self.turn_id else None
            if next_player:
                self.status += f" · Waiting for {next_player.name}"
