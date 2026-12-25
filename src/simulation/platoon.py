"""Left/right matchups: how a batter and a pitcher do against each hand.

Season statistics mix every opponent together. This module splits a player's
season rates into "against left-handers" and "against right-handers", and gives
the league rate for the same pairing of hands, so the odds-ratio method can
compare like with like.

Two generated tables supply the numbers (scripts/build_platoon_splits.py works
them out from Retrosheet play-by-play, 1907 on):

* ``platoon_league.csv``: by season, what each pairing of hands did, and how
  much better or worse a typical left-handed, right-handed or switch-hitting
  batter (or left- or right-handed pitcher) did against each side.
* ``platoon_players.csv.gz``: how far each player's own career results differ
  from the typical split, already pulled toward typical according to how little
  evidence there is, and how much of each season he spent against left-handers.

Splitting never changes a season: the two halves, weighted by how often he
really faced each hand, add back up to the season rate. Seasons before 1907 use
the earliest table row, and a player without play-by-play gets the typical split.

The information used here was obtained free of charge from and is copyrighted by
Retrosheet. Interested parties may contact Retrosheet at "www.retrosheet.org".
"""

import csv
import gzip
from functools import lru_cache
from math import exp, sqrt
from pathlib import Path
from typing import Dict, NamedTuple, Optional, Tuple

from .odds_ratio import odds_to_probability, probability_to_odds
from .season_averages import EVENTS

_DATA = Path(__file__).parent / "data"
LEAGUE_TABLE = _DATA / "platoon_league.csv"
PLAYER_TABLE = _DATA / "platoon_players.csv.gz"

BATTING, PITCHING = "b", "p"
# Batters by how they bat, pitchers by how they throw.
GROUPS = ((BATTING, "L"), (BATTING, "R"), (BATTING, "B"), (PITCHING, "L"), (PITCHING, "R"))
# Side the batter stands on, then the hand the pitcher throws with.
PAIRINGS = ("LL", "LR", "RL", "RR")
# Player deviations are stored in thousandths of a log odds ratio.
DEVIATION_SCALE = 1000

Rates = Dict[str, float]


class _Season(NamedTuple):
    """One row of the league table. Every value is a natural logarithm of an
    odds ratio, except the shares."""

    pairings: Dict[str, Tuple[float, ...]]  # against the whole league
    splits: Dict[Tuple[str, str], Tuple[float, ...]]  # against lefties v. righties
    shares: Dict[Tuple[str, str], float]  # of the season spent against lefties


@lru_cache(maxsize=None)
def _seasons() -> Dict[int, _Season]:
    seasons = {}
    with open(LEAGUE_TABLE, newline="") as file:
        for row in csv.DictReader(file):
            seasons[int(row["year"])] = _Season(
                {p: tuple(float(row[f"{p}_{e}"]) for e in EVENTS) for p in PAIRINGS},
                {g: tuple(float(row[f"{g[0]}{g[1]}_{e}"]) for e in EVENTS)
                 for g in GROUPS},
                {g: float(row[f"{g[0]}{g[1]}_share"]) for g in GROUPS},
            )
    return seasons


def _season(year: int) -> _Season:
    seasons = _seasons()
    return seasons[min(max(year, min(seasons)), max(seasons))]


@lru_cache(maxsize=None)
def _player_lines() -> Dict[Tuple[str, str], str]:
    # Kept as text: a game needs a few dozen of the 20,000-odd players.
    with gzip.open(PLAYER_TABLE, "rt", encoding="ascii") as file:
        lines = {}
        for line in file:
            role, player_id, rest = line.rstrip("\n").split(",", 2)
            lines[role, player_id] = rest
        return lines


@lru_cache(maxsize=4096)
def _player(role: str, player_id: str) -> Tuple[Tuple[float, ...], Dict[int, float]]:
    """His deviations from the typical split, and his share of each season
    against left-handers."""
    line = _player_lines().get((role, player_id))
    if line is None:
        return (0.0,) * len(EVENTS), {}
    *deviations, shares = line.split(",")
    return (
        tuple(int(d) / DEVIATION_SCALE for d in deviations),
        {int(year): int(percent) / 100
         for year, percent in (s.split(":") for s in shares.split())},
    )


def split_rate(rate: float, share: float, log_ratio: float) -> Tuple[float, float]:
    """Split ``rate`` into (against left-handers, against right-handers).

    ``share`` is the part of the season against left-handers and ``log_ratio``
    the log of the odds against them over the odds against right-handers. The
    results satisfy ``share * left + (1 - share) * right == rate``.
    """
    if rate <= 0 or rate >= 1:
        return rate, rate
    ratio = exp(log_ratio)
    # With left = ratio * right / (1 - right + ratio * right), the condition
    # above is a quadratic in ``right``; this is its root between 0 and 1.
    a = (1 - share) * (ratio - 1)
    b = share * ratio + 1 - share - rate * (ratio - 1)
    right = 2 * rate / (b + sqrt(b * b + 4 * a * rate))
    return ratio * right / (1 - right + ratio * right), right


def batting_side(bats: str, throws: str) -> Optional[str]:
    """The side a batter stands on: switch hitters take the one opposite the
    pitcher's arm. None when either player's hand is unknown."""
    if throws not in ("L", "R"):
        return None
    if bats == "B":
        return "R" if throws == "L" else "L"
    return bats if bats in ("L", "R") else None


def rates_against(
    role: str, player_id: str, hand: str, year: int, rates: Rates, opponent: str
) -> Rates:
    """A player's season ``rates``, narrowed to opponents of one hand.

    Args:
        role: BATTING or PITCHING.
        player_id: Lahman playerID.
        hand: How he bats ("L", "R" or "B") or throws ("L" or "R").
        year: The season the rates come from.
        rates: Season rate of each event.
        opponent: "L" or "R": the pitcher's arm, or the side the batter stands on.
    """
    season, group = _season(year), (role, hand)
    deviations, shares = _player(role, player_id)
    share = shares.get(year, season.shares[group])
    index = 0 if opponent == "L" else 1
    return {
        event: split_rate(rates[event], share, typical + own)[index]
        for event, typical, own in zip(EVENTS, season.splits[group], deviations)
    }


def pairing_baseline(
    league: Rates, side: str, throws: str, batter_year: int, pitcher_year: int
) -> Rates:
    """League rates for one pairing of hands, from the rates for all of them.

    Across seasons it takes the midpoint of the two, as get_matchup_baseline does.
    """
    pairing = side + throws
    first = _season(batter_year).pairings[pairing]
    second = _season(pitcher_year).pairings[pairing]
    return {
        event: odds_to_probability(
            probability_to_odds(league[event]) * exp((one + two) / 2))
        for event, one, two in zip(EVENTS, first, second)
    }
