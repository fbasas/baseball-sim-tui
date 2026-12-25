#!/usr/bin/env python
"""Write the stolen-base tables in src/simulation/data/ from Retrosheet.

What the engine needs to know about steals is worked out once and committed.
Re-run after a new season, with a data/lahman.sqlite that has it.

Each season's archive (about 7 MB) is downloaded into --downloads unless it is
already there. How the numbers are worked out: docs/adr/004-stolen-bases.md

It ends by printing the constants that src/simulation/steals.py holds. If they
have moved, change them there and run this again.

Usage:
    python scripts/build_steal_tables.py --downloads downloads --end 2025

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
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from itertools import repeat
from pathlib import Path
from typing import Dict, List, NamedTuple, Tuple

import numpy as np

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(Path(__file__).parent)]

from build_platoon_splits import FIRST_YEAR, lahman_players, season_archive  # noqa: E402
from src.simulation import steals  # noqa: E402
from src.simulation.steals import (  # noqa: E402
    ARM_TABLE, CATCHING, CAUGHT_TABLE, CAUGHT_YEARS, MAX_MARGIN, PITCHING,
    SEASON_TABLE, SITUATION_TABLE,
)

# Running changed character about here; each era has its own situation table.
ERAS = (1907, 1920, 1950, 1975, 2000, 2023)
MARGINS = 2 * MAX_MARGIN + 1
_COLUMNS = (
    "gid inning top_bot pitcher pa outs_pre br1_pre br2_pre br3_pre sb2 sb3 sbh cs2 cs3 csh "
    "sb2_id cs2_id sb3_id cs3_id csh_id score_v score_h gametype f2").split()


class Count(NamedTuple):
    """Everything counted in one season."""

    # (base, runner, pitcher, catcher, outs, lead, corner) -> [stayed, stole, caught]
    chances: Dict[tuple, List[int]]
    caught: Counter  # player id -> times caught stealing
    attempts: int  # all of them, at any time and for any base


def count_season(year: int, downloads: Path, lahman: Path) -> Count:
    """Go through a season's plays, one plate appearance at a time.

    A chance is a plate appearance that starts with a man who could steal, and it
    is taken if he tries before it ends. That is the choice the engine makes.
    """
    people, batted, _ = lahman_players(year, lahman)
    ids = {retro: person[0] for retro, person in people.items() if person[0] in batted}
    chances: Dict[tuple, List[int]] = {}
    caught: Counter = Counter()
    attempts = 0
    chance, result, half, ended = None, 0, None, True

    def close() -> None:
        if chance:
            chances.setdefault(chance, [0, 0, 0])[result] += 1

    with zipfile.ZipFile(season_archive(year, downloads)) as zf:
        name = next(n for n in zf.namelist() if n.endswith("plays.csv"))
        with zf.open(name) as raw:
            reader = csv.reader(io.TextIOWrapper(raw, "utf-8", errors="replace"))
            header = next(reader)
            places = [header.index(c) for c in _COLUMNS]
            for row in reader:
                (gid, inning, side, pitcher, pa, outs, first, second, third,
                 sb2, sb3, sbh, cs2, cs3, csh, sb2_id, cs2_id, sb3_id, cs3_id, csh_id,
                 away, home, gametype, catcher) = [row[i] for i in places]
                if gametype != "regular":
                    continue
                if ended or (gid, inning, side) != half:
                    close()
                    half, result, chance, ended = (gid, inning, side), 0, None, False
                    base, runner = (3, second) if second and not third else \
                        (2, first) if first and not second else (0, "")
                    # Negro League games share the files but not Lahman's totals.
                    if base and runner in ids and pitcher in people:
                        lead = int(away or 0) - int(home or 0)
                        if side != "0":
                            lead = -lead
                        chance = (
                            base, runner, pitcher, catcher, min(int(outs), 2),
                            max(-MAX_MARGIN, min(MAX_MARGIN, lead)),
                            bool(third if base == 2 else first))
                if "1" in (sb2, sb3, sbh, cs2, cs3, csh) and pitcher in people:
                    attempts += (sb2, sb3, sbh, cs2, cs3, csh).count("1")
                    for flag, who in ((cs2, cs2_id), (cs3, cs3_id), (csh, csh_id)):
                        if flag == "1" and who in ids:
                            caught[ids[who]] += 1
                    if chance and not result:
                        stole, out = ((sb2, sb2_id), (cs2, cs2_id)) if chance[0] == 2 \
                            else ((sb3, sb3_id), (cs3, cs3_id))
                        result = 1 if stole == ("1", chance[1]) else \
                            2 if out == ("1", chance[1]) else 0
                ended = pa == "1"
            close()
    named: Dict[tuple, List[int]] = {}
    for (base, runner, pitcher, catcher, *rest), tally in chances.items():
        key = (base, ids[runner], people[pitcher][0],
               people[catcher][0] if catcher in people else "", *rest)
        named[key] = [a + b for a, b in zip(named.get(key, (0, 0, 0)), tally)]
    return Count(named, caught, attempts)


def logit(p):
    return np.log(p / (1 - p))


def chance_of(log_odds):
    return 1 / (1 + np.exp(-log_odds))


class RunnerSeasons:
    """Lahman's steals and times on first, with times caught filled in."""

    def __init__(self, lahman: Path, counts: Dict[int, Count]):
        with sqlite3.connect(lahman) as conn:
            rows = conn.execute(
                "SELECT playerID, yearID, SUM(SB), SUM(CS), SUM(H) - SUM(COALESCE(\"2B\", 0)) "
                "- SUM(COALESCE(\"3B\", 0)) - SUM(COALESCE(HR, 0)) + SUM(COALESCE(BB, 0)) "
                "+ SUM(COALESCE(HBP, 0)) FROM Batting GROUP BY playerID, yearID").fetchall()
        self.by_player = {}
        totals: Dict[int, np.ndarray] = {}
        for player, year, stole, out, on_first in rows:
            if CAUGHT_YEARS[0] <= year <= CAUGHT_YEARS[1]:
                out = counts[year].caught[player]
            totals[year] = totals.get(year, 0) + np.array(
                [stole or 0, out or 0, on_first or 0, stole is None], float)
            self.by_player[player, year] = (stole or 0, out or 0, on_first or 0)
        self.totals = totals


def season_rows(runners: RunnerSeasons, end: int) -> Dict[int, dict]:
    """How often each league ran and was safe, 1871 on; ``go`` comes later."""
    rows = {}
    years = [y for y in sorted(runners.totals) if y <= end]
    # Before 1907 nobody counted the times caught: use the first years that did.
    first = sum(runners.totals[y] for y in range(FIRST_YEAR, FIRST_YEAR + 5))
    for year in years:
        stole, out, on_first, unknown = runners.totals[year]
        safe = stole / (stole + out) if year >= FIRST_YEAR else first[0] / (first[0] + first[1])
        rows[year] = {"habit": stole / safe / on_first if stole else None, "safe": safe}
    # Steals went unrecorded from 1876 to 1885: draw a line across the gap.
    known = [y for y in years if rows[y]["habit"]]
    for year in years:
        if not rows[year]["habit"]:
            rows[year]["habit"] = float(np.interp(year, known, [rows[y]["habit"] for y in known]))
    return rows


class Chances:
    """Every tally as columns."""

    def __init__(self, counts: Dict[int, Count]):
        keys = [(year, *key) for year, count in counts.items() for key in count.chances]
        columns = list(zip(*keys))
        self.year, self.base = (np.array(c, int) for c in columns[:2])
        self.runners, self.pitchers, self.catchers = columns[2:5]
        self.outs, self.lead, self.corner = (np.array(c, int) for c in columns[5:8])
        tallies = np.array([t for count in counts.values() for t in count.chances.values()], float)
        self.n = tallies.sum(axis=1)
        self.stole, self.out = tallies[:, 1], tallies[:, 2]
        self.tries = self.stole + self.out
        self.era = np.searchsorted(ERAS, self.year, side="right") - 1


def codes(values) -> Tuple[list, np.ndarray]:
    names, at = np.unique(np.array(values), return_inverse=True)
    return list(names), at


def gamma_blend(seen: np.ndarray, expected: np.ndarray, middle: np.ndarray) -> Tuple[np.ndarray, float]:
    """Rates against expectation, pulled toward ``middle`` by how much luck explains."""
    mean = expected * middle
    spread = ((seen - mean) ** 2 - mean).sum() / (mean ** 2).sum()
    shape = 1 / max(spread, 1e-6)
    return middle * (seen + shape) / (mean + shape), shape


def fit_skill(at: np.ndarray, size: int, stole, tries, log_odds, middle):
    """Each man's added log odds of a safe steal, pulled toward ``middle``."""
    base = log_odds + middle[at]
    p = chance_of(base)
    slope = np.bincount(at, stole - tries * p, size)
    weight = np.bincount(at, tries * p * (1 - p), size)
    spread = max(1e-6, float((slope ** 2 - weight).sum() / (weight ** 2).sum()))
    x = np.zeros(size)
    for _ in range(30):
        p = chance_of(base + x[at])
        slope = np.bincount(at, stole - tries * p, size) - x / spread
        x += slope / (np.bincount(at, tries * p * (1 - p), size) + 1 / spread)
    return middle + x, spread


def group_shift(at: np.ndarray, size: int, stole, tries, log_odds) -> np.ndarray:
    """The added log odds that make each group's steals come out right."""
    x = np.zeros(size)
    for _ in range(30):
        p = chance_of(log_odds + x[at])
        weight = np.bincount(at, tries * p * (1 - p), size)
        slope = np.bincount(at, stole - tries * p, size)
        x += np.clip(np.divide(slope, weight, np.zeros(size), where=weight > 0), -2, 2)
    return x


def fit_runners(runners: RunnerSeasons, rows: Dict[int, dict]) -> Tuple[float, float, float, float]:
    """HABIT_SHAPE, SKILL_LEVEL, SKILL_SLOPE and SKILL_ATTEMPTS."""
    data = np.array([
        (stole, out, on_first, rows[year]["habit"], rows[year]["safe"])
        for (_, year), (stole, out, on_first) in runners.by_player.items()
        if year >= FIRST_YEAR and year in rows and on_first > 0])
    stole, out, on_first, habit, safe = data.T
    tries, mean = stole + out, on_first * habit
    shape = float((mean ** 2).sum() / ((tries - mean) ** 2 - mean).sum())
    x = np.log((tries + shape) / (mean + shape))
    level = slope = 0.0
    for _ in range(30):
        p = chance_of(logit(safe) + level + slope * x)
        w = tries * p * (1 - p)
        gradient = np.array([(stole - tries * p).sum(), ((stole - tries * p) * x).sum()])
        level, slope = np.array([level, slope]) + np.linalg.solve(
            np.array([[w.sum(), (w * x).sum()], [(w * x).sum(), (w * x * x).sum()]]), gradient)
    # Beta-binomial: how much men's true rates vary about that line.
    p = chance_of(logit(safe) + level + slope * x)
    luck = tries * p * (1 - p)
    share = float((((stole - tries * p) ** 2 - luck)).sum() / (luck * (tries - 1)).sum())
    return shape, level, slope, 1 / share - 1


def work_out(counts: Dict[int, Count], lahman: Path, end: int):
    runners = RunnerSeasons(lahman, counts)
    rows = season_rows(runners, end)
    constants = fit_runners(runners, rows)
    steals.HABIT_SHAPE, steals.SKILL_LEVEL, steals.SKILL_SLOPE, steals.SKILL_ATTEMPTS = constants

    every = sorted(counts)
    t = Chances(counts)
    who = [steals.rate_runner(*runners.by_player[p, y], steals.Season(
        rows[y]["habit"], (0, 0), rows[y]["safe"], (0, 0))) for p, y in zip(t.runners, t.year)]
    habit, skill = np.array(who).T

    # What each tally belongs to. The base is part of all but the men's own.
    b = t.base - 2
    season_at = 2 * (t.year - every[0]) + b
    spot = 6 * t.era + 3 * b + t.outs  # [era, base, outs]
    situation_at = MARGINS * spot + t.lead + MAX_MARGIN
    corner_at = 2 * spot + t.corner
    spots = 6 * len(ERAS)
    with sqlite3.connect(lahman) as conn:
        throws = dict(conn.execute("SELECT playerID, throws FROM People"))
    pitcher_names, pitcher_at = codes(t.pitchers)
    catcher_names, catcher_at = codes(t.catchers)
    left = np.array([throws.get(p) == "L" for p in pitcher_names], int)
    nobody = np.array([not c for c in catcher_names])  # the catcher isn't known

    # How often they go: every factor in turn, against what the others predict.
    go = {"season": np.ones(2 * len(every)), "situation": np.ones(MARGINS * spots),
          "corner": np.ones(2 * spots), "pitcher": np.ones(len(pitcher_names)),
          "catcher": np.ones(len(catcher_names))}
    at = {"season": season_at, "situation": situation_at, "corner": corner_at,
          "pitcher": pitcher_at, "catcher": catcher_at}
    shapes = {}
    for _ in range(12):
        for name, where in at.items():
            others = t.n * habit
            for other in at:
                if other != name:
                    others = others * go[other][at[other]]
            size = len(go[name])
            seen, expected = np.bincount(where, t.tries, size), np.bincount(where, others, size)
            if name == "pitcher":
                hands = np.bincount(left, seen, 2) / np.bincount(left, expected, 2)
                go[name], shapes[name] = gamma_blend(seen, expected, hands[left])
            elif name == "catcher":
                go[name], shapes[name] = gamma_blend(seen, expected, np.ones(size))
                go[name][nobody] = 1.0
            else:
                # Two attempts' worth of "no difference" steadies the rare leads.
                steady = 2.0 if name == "situation" else 0.0
                go[name] = (seen + steady) / (expected + steady)
            if name == "corner":  # relative to nobody else being on
                go[name] = go[name] / np.repeat(go[name][::2], 2)
        # Keep the men and the situations about 1 on average, and the level in the season.
        weight = t.n * habit
        for name, group, size in (("situation", spot // 3, spots // 3), ("pitcher", None, 1)):
            each = go[name][at[name]]
            g = np.zeros(len(each), int) if group is None else group
            mean = np.bincount(g, weight * each, size) / np.bincount(g, weight, size)
            if group is None:
                go[name] = go[name] / mean[0]
            else:
                go[name] = go[name] / np.repeat(mean, 3 * MARGINS)

    # How often they are safe, the same way in log odds. Only the tries say anything.
    tried = t.tries > 0
    stole, tries, skills = t.stole[tried], t.tries[tried], skill[tried]
    at_safe = {name: where[tried] for name, where in {**at, "situation": spot}.items()}
    throws_left = left[at_safe["pitcher"]]
    safe = {"season": np.zeros(2 * len(every)), "situation": np.zeros(spots),
            "corner": np.zeros(2 * spots), "pitcher": np.zeros(len(pitcher_names)),
            "catcher": np.zeros(len(catcher_names))}
    spreads = {}

    def but(name):
        return skills + sum(safe[o][at_safe[o]] for o in safe if o != name)

    for _ in range(12):
        for name, where in at_safe.items():
            others, size = but(name), len(safe[name])
            if name in ("pitcher", "catcher"):
                hands = group_shift(throws_left, 2, stole, tries, others)[left] \
                    if name == "pitcher" else np.zeros(size)
                safe[name], spreads[name] = fit_skill(where, size, stole, tries, others, hands)
                if name == "catcher":
                    safe[name][nobody] = 0.0
            else:
                safe[name] = group_shift(where, size, stole, tries, others)
            if name == "corner":
                safe[name] = safe[name] - np.repeat(safe[name][::2], 2)
        shift = safe["situation"][at_safe["situation"]]
        group = at_safe["situation"] // 3
        mean = np.bincount(group, tries * shift, spots // 3) / np.bincount(group, tries, spots // 3)
        safe["situation"] = safe["situation"] - np.repeat(mean, 3)
        safe["pitcher"] = safe["pitcher"] - np.average(safe["pitcher"][at_safe["pitcher"]], weights=tries)
    # Level the seasons once more after the last averaging.
    others = t.n * habit
    for name in ("situation", "corner", "pitcher", "catcher"):
        others = others * go[name][at[name]]
    go["season"] = np.bincount(season_at, t.tries) / np.bincount(season_at, others)
    safe["season"] = group_shift(at_safe["season"], 2 * len(every), stole, tries, but("season"))

    # The engine has no steals of home, double steals or second tries, so those it
    # has are a little more frequent, to give each season its real total.
    taken = np.bincount(t.year - every[0], t.tries)
    for i, year in enumerate(every):
        rows[year]["go"] = go["season"][2 * i:2 * i + 2] * counts[year].attempts / taken[i]
        rows[year]["safe_at"] = safe["season"][2 * i:2 * i + 2]
    for year in rows:
        if year < every[0]:  # no play-by-play: the first five seasons that have it
            rows[year]["go"] = np.mean([rows[y]["go"] for y in every[:5]], axis=0)
            rows[year]["safe_at"] = np.mean([rows[y]["safe_at"] for y in every[:5]], axis=0)

    arms = {}
    for role, names, name in ((CATCHING, catcher_names, "catcher"), (PITCHING, pitcher_names, "pitcher")):
        tries = np.bincount(at[name], t.n)
        for i, player in enumerate(names):
            if player and tries[i]:
                arms[role, player] = (go[name][i], safe[name][i])
    print("Constants:", "HABIT_SHAPE = %.2f, SKILL_LEVEL = %.3f, SKILL_SLOPE = %.3f, "
          "SKILL_ATTEMPTS = %.0f" % constants)
    for name in ("pitcher", "catcher"):
        print(f"True spread between {name}s: {shapes[name] ** -0.5:.0%} in how often men go, "
              f"{spreads[name] ** 0.5:.2f} log odds in how often they are safe")
    print("Left-handers against right-handers: %.2f times the attempts" % (hands_ratio(go["pitcher"], left, pitcher_at, t.n)))
    return rows, go, safe, arms


def hands_ratio(rates, left, at, n):
    weight = np.bincount(at, n)
    return np.average(rates[left == 1], weights=weight[left == 1]) / \
        np.average(rates[left == 0], weights=weight[left == 0])


def write_csv(path: Path, header: List[str], lines) -> None:
    with open(path, "w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(lines)


def write_tables(rows, go, safe, arms, counts: Dict[int, Count]) -> None:
    write_csv(SEASON_TABLE, ["year", "habit", "go_second", "go_third", "safe", "safe_second", "safe_third"], (
        [year, f"{r['habit']:.5f}", *(f"{v:.4f}" for v in r["go"]), f"{r['safe']:.4f}",
         *(f"{v:.4f}" for v in r["safe_at"])] for year, r in sorted(rows.items())))
    lines = []
    for spot in range(6 * len(ERAS)):
        era, base, outs = spot // 6, spot % 6 // 3, spot % 3
        lines.append([
            ERAS[era], base + 2, outs,
            *(f"{v:.3f}" for v in go["situation"][MARGINS * spot:MARGINS * (spot + 1)]),
            f"{go['corner'][2 * spot + 1]:.3f}", f"{safe['situation'][spot]:.3f}",
            f"{safe['corner'][2 * spot + 1]:.3f}"])
    write_csv(SITUATION_TABLE, [
        "from_year", "base", "outs", *(f"go_{m}" for m in range(-MAX_MARGIN, MAX_MARGIN + 1)),
        "go_corner", "safe", "safe_corner"], lines)
    write_csv(ARM_TABLE, ["role", "player", "go", "safe"], (
        [role, player, f"{often:.3f}", f"{odds:.3f}"]
        for (role, player), (often, odds) in sorted(arms.items())))
    # No timestamp or file name inside, so the same numbers give the same bytes.
    with open(CAUGHT_TABLE, "wb") as raw, gzip.GzipFile(
            filename="", fileobj=raw, mode="wb", mtime=0) as file:
        file.write(b"player,year,caught\n")
        for player, year, caught in sorted(
                (player, year, n) for year in range(CAUGHT_YEARS[0], CAUGHT_YEARS[1] + 1)
                for player, n in counts[year].caught.items()):
            file.write(f"{player},{year},{caught}\n".encode("ascii"))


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
        counts = dict(zip(years, pool.map(
            count_season, years, repeat(args.downloads), repeat(args.lahman))))
    write_tables(*work_out(counts, args.lahman, args.end), counts)
    print(f"Wrote {len(counts)} seasons of play-by-play")


if __name__ == "__main__":
    main()
