#!/usr/bin/env python
"""Write the left/right tables in src/simulation/data/ from Retrosheet.

The engine must run without the 1 GB play-by-play file, so what it needs to know
about left/right matchups is worked out once and committed. Re-run after a new
season, with a data/lahman.sqlite that has it.

Each season's archive (about 7 MB) is downloaded into --downloads unless it is
already there. How the numbers are worked out: docs/adr/003-left-right-matchups.md

Usage:
    python scripts/build_platoon_splits.py --downloads downloads --end 2025

The information used here was obtained free of charge from and is copyrighted by
Retrosheet. Interested parties may contact Retrosheet at "www.retrosheet.org".
"""

import argparse
import csv
import gzip
import io
import sqlite3
import sys
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from itertools import repeat
from pathlib import Path
from typing import Dict, List, NamedTuple, Set, Tuple

import numpy as np

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from src.data.retro_games import download_season  # noqa: E402
from src.simulation.platoon import (  # noqa: E402
    BATTING, DEVIATION_SCALE, GROUPS, LEAGUE_TABLE, PAIRINGS, PITCHING,
    PLAYER_TABLE, batting_side,
)
from src.simulation.season_averages import EVENTS  # noqa: E402

FIRST_YEAR = 1907  # the first season with regular-season play-by-play
# Retrosheet's indicator columns, in the order of EVENTS.
COLUMNS = ("k", "walk", "hbp", "single", "double", "triple", "hr")
# League figures pool this many seasons either side, to steady the rare events.
WINDOW = 3

# (role, player, hand he bats or throws with, hand of the opponent)
Key = Tuple[str, str, str, str]
Counts = Dict[Key, np.ndarray]  # plate appearances, then each of EVENTS


class SeasonCounts(NamedTuple):
    players: Counts
    pairings: Dict[str, np.ndarray]


def season_archive(year: int, downloads: Path) -> Path:
    """The season's Retrosheet archive, downloaded if it isn't there yet."""
    archive = downloads / f"{year}csvs.zip"
    if not archive.exists():
        # Renamed once complete, so an interrupted run never leaves half a file.
        partial = archive.with_suffix(".part")
        partial.write_bytes(download_season(year))
        partial.replace(archive)
    return archive


def lahman_players(year: int, lahman: Path) -> Tuple[Dict[str, tuple], Set[str], Set[str]]:
    """Everyone by Retrosheet id, as (player id, bats, throws), and the ids of those
    who batted and who pitched that season."""
    with sqlite3.connect(lahman) as conn:
        rows = conn.execute(
            "SELECT retroID, playerID, bats, throws FROM People "
            "WHERE retroID IS NOT NULL AND retroID <> ''").fetchall()
        people = {retro: (pid, bats, throws) for retro, pid, bats, throws in rows}
        if len(people) < len(rows):
            ids = Counter(row[0] for row in rows)
            shared = sorted(retro for retro, count in ids.items() if count > 1)
            raise SystemExit(
                f"{lahman}: Retrosheet ids shared by several players "
                f"({', '.join(shared[:5])}); rebuild it with build_lahman_db.py")
        batted, pitched = (
            {row[0] for row in conn.execute(
                f"SELECT DISTINCT playerID FROM {table} WHERE yearID = ?", (year,))}
            for table in ("Batting", "Pitching")
        )
    if not batted:
        raise SystemExit(f"{lahman} has no {year} season")
    return people, batted, pitched


def count_season(year: int, downloads: Path, lahman: Path) -> SeasonCounts:
    """Tally one regular season's plate appearances by hand."""
    archive = season_archive(year, downloads)
    people, batted, pitched = lahman_players(year, lahman)

    tallies: Dict[Tuple[str, str], List[int]] = defaultdict(
        lambda: [0] * (1 + len(EVENTS)))
    with zipfile.ZipFile(archive) as zf:
        name = next(n for n in zf.namelist() if n.endswith("plays.csv"))
        with zf.open(name) as raw:
            reader = csv.reader(io.TextIOWrapper(raw, "utf-8", errors="replace"))
            header = next(reader)
            pa, gametype, batter, pitcher, *events = (
                header.index(c)
                for c in ("pa", "gametype", "batter", "pitcher", *COLUMNS))
            for row in reader:
                if row[pa] == "1" and row[gametype] == "regular":
                    tally = tallies[row[batter], row[pitcher]]
                    tally[0] += 1
                    for i, column in enumerate(events, 1):
                        tally[i] += row[column] == "1"

    players: Counts = defaultdict(lambda: np.zeros(1 + len(EVENTS)))
    pairings = {p: np.zeros(1 + len(EVENTS)) for p in PAIRINGS}
    for (batter, pitcher), tally in tallies.items():
        if batter not in people or pitcher not in people:
            continue
        batter_id, bats, _ = people[batter]
        pitcher_id, _, throws = people[pitcher]
        side = batting_side(bats, throws)
        # Negro League games share the files but not Lahman's season totals.
        if side is None or batter_id not in batted or pitcher_id not in pitched:
            continue
        players[BATTING, batter_id, bats, throws] += tally
        players[PITCHING, pitcher_id, throws, side] += tally
        pairings[side + throws] += tally
    return SeasonCounts(dict(players), pairings)


def split_rates(rate, share, log_ratio):
    """platoon.split_rate for whole arrays."""
    ratio = np.exp(log_ratio)
    a = (1 - share) * (ratio - 1)
    b = share * ratio + 1 - share - rate * (ratio - 1)
    right = 2 * rate / (b + np.sqrt(b * b + 4 * a * rate))
    return ratio * right / (1 - right + ratio * right), right


class PlayerSeasons:
    """Every player-season of one group, as columns, for one event at a time."""

    def __init__(self, group: Tuple[str, str], seasons: Dict[int, SeasonCounts]):
        role, hand = group
        rows = []
        for year, counts in seasons.items():
            ids = {k[1] for k in counts.players if (k[0], k[2]) == group}
            empty = np.zeros(1 + len(EVENTS))
            for pid in sorted(ids):
                left = counts.players.get((role, pid, hand, "L"), empty)
                right = counts.players.get((role, pid, hand, "R"), empty)
                rows.append((year, pid, left, right))
        self.years = np.array([r[0] for r in rows])
        self.names, self.player = np.unique([r[1] for r in rows], return_inverse=True)
        self.left = np.array([r[2] for r in rows])
        self.right = np.array([r[3] for r in rows])
        self.pa = self.left[:, 0] + self.right[:, 0]
        self.share = self.left[:, 0] / self.pa

    def surprise(self, event: int, log_ratio, pick=slice(None)):
        """How many more events came against left-handers than ``log_ratio``
        predicts, given each season's total, and the variance of that number."""
        left, right, share = self.left[pick], self.right[pick], self.share[pick]
        total = left[:, event] + right[:, event]
        p_left, p_right = split_rates(total / self.pa[pick], share, log_ratio)
        v_left = left[:, 0] * p_left * (1 - p_left)
        v_right = right[:, 0] * p_right * (1 - p_right)
        both = v_left + v_right
        variance = np.divide(v_left * v_right, both, np.zeros_like(both), where=both > 0)
        return left[:, event] - left[:, 0] * p_left, variance


def solve(gradient, start):
    """Newton's method; ``gradient(x)`` returns the slope and the curvature."""
    x = start
    for _ in range(50):
        slope, curvature = gradient(x)
        step = np.divide(slope, curvature, np.zeros_like(slope), where=curvature > 0)
        x = x + step
        if np.max(np.abs(step)) < 1e-9:
            return x
    raise RuntimeError("did not converge")


def typical_split(rows: PlayerSeasons, event: int, every: np.ndarray) -> np.ndarray:
    """The split, by season, that fits players' own left/right differences.

    Comparing each player only with himself keeps out differences in who gets
    to face whom (weak left-handed bats are rested against left-handers).
    """
    def fit(year: int) -> float:
        near = np.flatnonzero(abs(rows.years - year) <= WINDOW)

        def gradient(x):
            surprise, variance = rows.surprise(event, x, near)
            return surprise.sum(keepdims=True), variance.sum(keepdims=True)

        return solve(gradient, np.zeros(1))[0]

    return np.array([fit(year) for year in every])


def spread(rows: PlayerSeasons, event: int, typical: np.ndarray) -> float:
    """Variance of true splits between players: what chance does not explain."""
    surprise, variance = rows.surprise(event, typical)
    surprise = np.bincount(rows.player, surprise)
    variance = np.bincount(rows.player, variance)
    return max(0.0, float((surprise ** 2 - variance).sum() / (variance ** 2).sum()))


def deviations(
    rows: PlayerSeasons, event: int, typical: np.ndarray, between: float
) -> np.ndarray:
    """Each player's departure from the typical split over his career, pulled
    toward zero when his record is short."""
    if between == 0:
        return np.zeros(len(rows.names))

    def gradient(x):
        surprise, variance = rows.surprise(event, typical + x[rows.player])
        return (np.bincount(rows.player, surprise) - x / between,
                np.bincount(rows.player, variance) + 1 / between)

    return solve(gradient, np.zeros(len(rows.names)))


def pairing_ratios(seasons: Dict[int, SeasonCounts], every: np.ndarray) -> np.ndarray:
    """Log odds ratio of each pairing to its whole league: [season, pairing, event]."""
    counts = np.array([[seasons[y].pairings[p] for p in PAIRINGS] for y in every])
    league = counts.sum(axis=1)
    odds = league[:, 1:] / (league[:, :1] - league[:, 1:])
    result = np.zeros((len(every), len(PAIRINGS), len(EVENTS)))
    for i, year in enumerate(every):
        near = abs(every - year) <= WINDOW
        for p in range(len(PAIRINGS)):
            pa, events = counts[near, p, :1], counts[near, p, 1:]

            def gradient(x):
                paired = odds[near] * np.exp(x)
                expected = paired / (1 + paired)
                return ((events - pa * expected).sum(axis=0),
                        (pa * expected * (1 - expected)).sum(axis=0))

            result[i, p] = solve(gradient, np.zeros(len(EVENTS)))
    return result


class Tables(NamedTuple):
    years: np.ndarray
    pairings: np.ndarray  # [season, pairing, event]
    splits: Dict[Tuple[str, str], np.ndarray]  # [season, event]
    shares: Dict[Tuple[str, str], np.ndarray]  # [season]
    spreads: Dict[Tuple[str, str], List[float]]
    players: Dict[Tuple[str, str], np.ndarray]  # [event]
    player_shares: Dict[Tuple[str, str], Dict[int, float]]


def work_out(seasons: Dict[int, SeasonCounts]) -> Tables:
    every = np.array(sorted(seasons))
    tables = Tables(every, pairing_ratios(seasons, every), {}, {}, {}, {}, {})
    for group in GROUPS:
        rows = PlayerSeasons(group, seasons)
        at = np.searchsorted(every, rows.years)
        splits, own, spreads = [], [], []
        for event in range(1, 1 + len(EVENTS)):
            typical = typical_split(rows, event, every)
            between = spread(rows, event, typical[at])
            splits.append(typical)
            spreads.append(between)
            own.append(deviations(rows, event, typical[at], between))
        tables.splits[group] = np.array(splits).T
        tables.spreads[group] = spreads
        near = abs(every[:, None] - rows.years[None, :]) <= WINDOW
        tables.shares[group] = (near @ rows.left[:, 0]) / (near @ rows.pa)
        for i, name in enumerate(rows.names):
            tables.players[group[0], name] = np.array([e[i] for e in own])
        for year, player, share in zip(rows.years, rows.player, rows.share):
            tables.player_shares.setdefault(
                (group[0], rows.names[player]), {})[int(year)] = share
    return tables


def write_tables(tables: Tables, league_path: Path, player_path: Path) -> None:
    league_path.parent.mkdir(parents=True, exist_ok=True)
    names = {group: "".join(group) for group in GROUPS}
    with open(league_path, "w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(
            ["year"] + [f"{p}_{e}" for p in PAIRINGS for e in EVENTS]
            + [f"{names[g]}_{c}" for g in GROUPS for c in (*EVENTS, "share")])
        for i, year in enumerate(tables.years):
            values = list(tables.pairings[i].ravel())
            for group in GROUPS:
                values += [*tables.splits[group][i], tables.shares[group][i]]
            writer.writerow([year] + [f"{v:.4f}" for v in values])
    # No timestamp or file name inside, so the same numbers give the same bytes.
    with open(player_path, "wb") as raw, gzip.GzipFile(
            filename="", fileobj=raw, mode="wb", mtime=0) as file:
        for (role, name), own in sorted(tables.players.items()):
            shares = tables.player_shares[role, name]
            file.write(",".join([
                role, name, *(str(round(v * DEVIATION_SCALE)) for v in own),
                " ".join(f"{y}:{round(100 * s)}" for y, s in sorted(shares.items())),
            ]).encode("ascii") + b"\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--downloads", type=Path, required=True,
                        help="folder for the season archives (about 900 MB)")
    parser.add_argument("--end", type=int, required=True, help="last season to use")
    parser.add_argument("--lahman", type=Path, default=ROOT / "data" / "lahman.sqlite")
    args = parser.parse_args()

    args.downloads.mkdir(parents=True, exist_ok=True)
    years = range(FIRST_YEAR, args.end + 1)
    with ProcessPoolExecutor() as pool:
        seasons = dict(zip(years, pool.map(
            count_season, years, repeat(args.downloads), repeat(args.lahman))))
    tables = work_out(seasons)
    write_tables(tables, LEAGUE_TABLE, PLAYER_TABLE)
    print(f"Wrote {len(tables.years)} seasons and {len(tables.players):,} players")
    print("Spread of true splits between players (standard deviation, log odds):")
    print(f"{'':10}" + "".join(f"{e:>11}" for e in EVENTS))
    for group, spreads in tables.spreads.items():
        print(f"{' '.join(group):10}" + "".join(f"{v ** 0.5:>11.3f}" for v in spreads))


if __name__ == "__main__":
    main()
