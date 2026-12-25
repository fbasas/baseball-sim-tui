"""Stolen bases: how often a runner goes, and how often he makes it.

A steal is tried between plate appearances, by a man on first with second open or
a man on second with third open. Whether he goes depends on the runner's own
season, the catcher, the pitcher, the outs and the score; whether he is safe, on
the same men and the season. One roll of the dice decides, as in an at-bat.

The runner's figures are his season's stolen bases and times caught, from Lahman.
Everything else comes from four generated tables, which
scripts/build_steal_tables.py works out from Retrosheet play-by-play, 1907 on:

* ``steal_seasons.csv``: how often the league ran, and how often it was safe.
* ``steal_situations.csv``: how outs, score and other runners change that.
* ``steal_arms.csv``: catchers and pitchers who were run on, or beaten, more or
  less than others, over their careers and pulled toward typical when the
  evidence is thin.
* ``caught_stealing.csv.gz``: times caught from 1907 to 1950, which Lahman has
  only in part.

How it was done and checked: docs/adr/004-stolen-bases.md

The information used here was obtained free of charge from and is copyrighted by
Retrosheet. Interested parties may contact Retrosheet at "www.retrosheet.org".
"""

import csv
import gzip
from dataclasses import dataclass
from functools import lru_cache
from math import exp, log
from pathlib import Path
from typing import Dict, NamedTuple, Optional, Tuple

from ..data.models import BattingStats
from .at_bat import DICE_SIDES
from .game_state import BaseState
from .rng import SimulationRNG

_DATA = Path(__file__).parent / "data"
SEASON_TABLE = _DATA / "steal_seasons.csv"
SITUATION_TABLE = _DATA / "steal_situations.csv"
ARM_TABLE = _DATA / "steal_arms.csv"
CAUGHT_TABLE = _DATA / "caught_stealing.csv.gz"

# The first and last seasons whose times caught come from CAUGHT_TABLE.
CAUGHT_YEARS = (1907, 1950)
# Lahman's stolen bases are blank for these seasons: nobody recorded them.
UNRECORDED = (1876, 1885)
CATCHING, PITCHING = "c", "p"
# Leads of this many runs or more, either way, are treated alike.
MAX_MARGIN = 5

# Worked out by scripts/build_steal_tables.py, which prints them.
# How much runners differ in how often they go: a season is blended with
# HABIT_SHAPE attempts' worth of average running.
HABIT_SHAPE = 1.61
# Men who go more often are safe more often: log odds, by log(habit / average).
SKILL_LEVEL, SKILL_SLOPE = -0.152, 0.475
# A season's success rate is blended with this many attempts at the rate above.
SKILL_ATTEMPTS = 64.0

# Nobody is sent more often than this, whatever a handful of games suggests.
_MOST_OFTEN = 0.75


class Season(NamedTuple):
    """One row of the season table. ``habit`` is steal attempts per time on first."""

    habit: float
    go: Tuple[float, float]  # chance to go per unit of habit: for second, third
    safe: float  # share of attempts that were stolen bases
    safe_at: Tuple[float, float]  # log odds of being safe at second, third


class Situation(NamedTuple):
    go: Tuple[float, ...]  # times the usual chance, by lead from -5 to 5
    go_corner: float  # and again when another man is on the base behind or ahead
    safe: float  # added log odds
    safe_corner: float


class Arm(NamedTuple):
    go: float = 1.0  # times the usual chance that a runner goes
    safe: float = 0.0  # added log odds that he is safe


_AVERAGE_ARM = Arm()


def _logit(p: float) -> float:
    return log(p / (1 - p))


def _chance(log_odds: float) -> float:
    return 1 / (1 + exp(-log_odds))


@lru_cache(maxsize=None)
def _seasons() -> Dict[int, Season]:
    with open(SEASON_TABLE, newline="") as file:
        return {
            int(row["year"]): Season(
                float(row["habit"]), (float(row["go_second"]), float(row["go_third"])),
                float(row["safe"]), (float(row["safe_second"]), float(row["safe_third"])))
            for row in csv.DictReader(file)
        }


def season(year: int) -> Season:
    seasons = _seasons()
    return seasons[min(max(year, min(seasons)), max(seasons))]


@lru_cache(maxsize=None)
def _situations() -> Dict[Tuple[int, int, int], Situation]:
    """By first year of the era, base to be stolen, and outs."""
    with open(SITUATION_TABLE, newline="") as file:
        return {
            (int(row["from_year"]), int(row["base"]), int(row["outs"])): Situation(
                tuple(float(row[f"go_{lead}"]) for lead in range(-MAX_MARGIN, MAX_MARGIN + 1)),
                float(row["go_corner"]), float(row["safe"]), float(row["safe_corner"]))
            for row in csv.DictReader(file)
        }


@lru_cache(maxsize=1024)
def _situation(year: int, base: int, outs: int) -> Situation:
    table = _situations()
    starts = [start for start, *_ in table if start <= year]
    return table[max(starts, default=min(start for start, *_ in table)), base, outs]


@lru_cache(maxsize=None)
def _arms() -> Dict[Tuple[str, str], Arm]:
    with open(ARM_TABLE, newline="") as file:
        return {(row["role"], row["player"]): Arm(float(row["go"]), float(row["safe"]))
                for row in csv.DictReader(file)}


@lru_cache(maxsize=None)
def _caught() -> Dict[Tuple[str, int], int]:
    with gzip.open(CAUGHT_TABLE, "rt", encoding="ascii", newline="") as file:
        return {(row["player"], int(row["year"])): int(row["caught"])
                for row in csv.DictReader(file)}


class Runner(NamedTuple):
    habit: float  # attempts per time on first
    skill: float  # log odds of being safe, against the league's average


def rate_runner(steals: int, caught: Optional[int], times_on_first: float, league: Season) -> Runner:
    """What a season says about a runner; ``caught`` is None where nobody counted."""
    def skill_for(habit: float) -> float:
        return SKILL_LEVEL + SKILL_SLOPE * log(habit / league.habit)

    def habit_from(attempts: float) -> float:
        return league.habit * (attempts + HABIT_SHAPE) / (
            times_on_first * league.habit + HABIT_SHAPE)

    average = _logit(league.safe)
    if caught is None:
        habit = habit_from(steals / league.safe)
        return Runner(habit, skill_for(habit))
    attempts = steals + caught
    habit = habit_from(attempts)
    expected = _chance(average + skill_for(habit))
    safe = (steals + SKILL_ATTEMPTS * expected) / (attempts + SKILL_ATTEMPTS)
    return Runner(habit, _logit(safe) - average)


@lru_cache(maxsize=4096)
def _runner(player_id: str, year: int, steals: int, caught: int, times_on_first: int) -> Runner:
    if UNRECORDED[0] <= year <= UNRECORDED[1]:  # not a man who never ran
        return Runner(season(year).habit, 0.0)
    counted: Optional[int] = caught
    if year < CAUGHT_YEARS[0]:
        counted = None
    elif year <= CAUGHT_YEARS[1]:
        counted = _caught().get((player_id, year), 0)
    return rate_runner(steals, counted, times_on_first, season(year))


def runner_from(stats: BattingStats) -> Runner:
    return _runner(
        stats.player_id, stats.year, stats.stolen_bases, stats.caught_stealing,
        stats.singles + stats.walks + stats.hit_by_pitch)


@dataclass(frozen=True)
class StealChance:
    """A steal that could be tried now."""

    runner_id: str
    base: int  # the base he would steal: 2 or 3
    go: float  # how often a manager of the day would send him here
    safe: int  # he is safe on a roll below this, of 1000
    normal: int  # the same for an average runner and battery, this season

    @property
    def base_name(self) -> str:
        return {2: "second", 3: "third"}[self.base]


@dataclass(frozen=True)
class StealResult:
    """A steal that was tried."""

    chance: StealChance
    roll: int  # the dice, 0 to 999

    @property
    def runner_id(self) -> str:
        return self.chance.runner_id

    @property
    def base(self) -> int:
        return self.chance.base

    @property
    def is_safe(self) -> bool:
        return self.roll < self.chance.safe

    def bases_after(self, bases: BaseState) -> BaseState:
        """``bases`` with the runner moved up, or gone."""
        there = self.runner_id if self.is_safe else None
        if self.base == 2:
            return BaseState(None, there, bases.third)
        return BaseState(bases.first, None, there)


def candidate(bases: BaseState) -> Optional[Tuple[str, int]]:
    """Who could steal, and which base. Only the lead man with an open base ahead
    of him counts, and nobody steals home."""
    if bases.second and not bases.third:
        return bases.second, 3
    if bases.first and not bases.second:
        return bases.first, 2
    return None


def steal_chance(
    bases: BaseState,
    outs: int,
    lead: int,
    runner: BattingStats,
    pitcher_id: str,
    pitcher_year: int,
    catcher_id: Optional[str],
) -> StealChance:
    """The odds for ``candidate(bases)``, who must be ``runner``.

    Args:
        lead: runs by which the runner's team is ahead (negative: behind)
        pitcher_year: season of the team in the field. Between two seasons the
            chance of being safe meets halfway, as at-bats do.
    """
    _, base = candidate(bases)
    corner = bool(bases.third if base == 2 else bases.first)
    habit, skill = runner_from(runner)
    own, theirs = season(runner.year), season(pitcher_year)
    now = _situation(runner.year, base, outs)
    pitcher = _arms().get((PITCHING, pitcher_id), _AVERAGE_ARM)
    catcher = _arms().get((CATCHING, catcher_id or ""), _AVERAGE_ARM)

    go = habit * own.go[base - 2] * pitcher.go * catcher.go
    go *= now.go[max(-MAX_MARGIN, min(MAX_MARGIN, lead)) + MAX_MARGIN]
    log_odds = (own.safe_at[base - 2] + theirs.safe_at[base - 2]) / 2 + now.safe
    if corner:
        go *= now.go_corner
        log_odds += now.safe_corner
    return StealChance(
        bases.second if base == 3 else bases.first, base, min(go, _MOST_OFTEN),
        safe=round(DICE_SIDES * _chance(log_odds + skill + pitcher.safe + catcher.safe)),
        normal=round(DICE_SIDES * _chance(log_odds)),
    )


def resolve_steal(chance: StealChance, rng: SimulationRNG) -> StealResult:
    """Roll the dice once."""
    return StealResult(chance, int(rng.random() * DICE_SIDES))
