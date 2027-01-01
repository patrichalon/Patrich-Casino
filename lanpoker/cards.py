"""Standard playing cards and Texas Hold'em hand evaluation."""

from collections import Counter
from dataclasses import dataclass
from itertools import combinations
import random


SUITS = ("S", "H", "D", "C")
SUIT_SYMBOLS = {"S": "\u2660", "H": "\u2665", "D": "\u2666", "C": "\u2663"}
RANK_LABELS = {
    2: "2", 3: "3", 4: "4", 5: "5", 6: "6", 7: "7",
    8: "8", 9: "9", 10: "10", 11: "J", 12: "Q", 13: "K", 14: "A",
}
HAND_NAMES = (
    "High card", "One pair", "Two pair", "Three of a kind",
    "Straight", "Flush", "Full house", "Four of a kind", "Straight flush",
)


@dataclass(frozen=True, slots=True)
class Card:
    rank: int
    suit: str

    @property
    def label(self) -> str:
        return f"{RANK_LABELS[self.rank]}{SUIT_SYMBOLS[self.suit]}"

    @property
    def color(self) -> str:
        return "red" if self.suit in ("H", "D") else "black"

    def as_dict(self) -> dict[str, object]:
        return {"rank": self.rank, "suit": self.suit, "label": self.label}


def new_deck(rng: random.Random | random.SystemRandom | None = None) -> list[Card]:
    deck = [Card(rank, suit) for suit in SUITS for rank in range(2, 15)]
    (rng or random.SystemRandom()).shuffle(deck)
    return deck


def _evaluate_five(cards: tuple[Card, ...]) -> tuple[int, ...]:
    ranks = sorted((card.rank for card in cards), reverse=True)
    counts = Counter(ranks)
    groups = sorted(((count, rank) for rank, count in counts.items()), reverse=True)
    flush = len({card.suit for card in cards}) == 1
    unique = sorted(counts, reverse=True)
    straight_high = 0
    if len(unique) == 5:
        if unique[0] - unique[-1] == 4:
            straight_high = unique[0]
        elif unique == [14, 5, 4, 3, 2]:
            straight_high = 5

    if flush and straight_high:
        return (8, straight_high)
    if groups[0][0] == 4:
        return (7, groups[0][1], groups[1][1])
    if groups[0][0] == 3 and groups[1][0] == 2:
        return (6, groups[0][1], groups[1][1])
    if flush:
        return (5, *ranks)
    if straight_high:
        return (4, straight_high)
    if groups[0][0] == 3:
        return (3, groups[0][1], *sorted((rank for rank in counts if rank != groups[0][1]), reverse=True))
    if groups[0][0] == 2 and groups[1][0] == 2:
        pairs = sorted((groups[0][1], groups[1][1]), reverse=True)
        kicker = next(rank for rank in counts if rank not in pairs)
        return (2, *pairs, kicker)
    if groups[0][0] == 2:
        pair = groups[0][1]
        return (1, pair, *sorted((rank for rank in counts if rank != pair), reverse=True))
    return (0, *ranks)


def evaluate_hand(cards: list[Card] | tuple[Card, ...]) -> tuple[int, ...]:
    """Return a comparable tuple; higher values represent stronger five-card hands."""
    if len(cards) < 5 or len(cards) > 7:
        raise ValueError("A Hold'em hand must contain between five and seven cards.")
    return max(_evaluate_five(candidate) for candidate in combinations(cards, 5))


def hand_name(score: tuple[int, ...]) -> str:
    return HAND_NAMES[score[0]]
