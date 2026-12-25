#!/usr/bin/env python
"""Compare simulated league-wide rates with what really happened that season.

Plays a full-league round robin for each requested year with the manager AI in
both dugouts, then prints per-team-game rates beside the real ones from the
Lahman database. Use it before and after an engine change to check that the
results still look like real baseball.

Usage:
    python scripts/league_rates.py                       # 1927 1968 1985 2019
    python scripts/league_rates.py 2016 --rounds 4       # more games, one year
    python scripts/league_rates.py 2019 --json out.json
"""

import argparse
import json
import sqlite3
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from itertools import repeat
from pathlib import Path
from typing import Dict, List, Tuple

# Allow running as `python scripts/league_rates.py` from the repo root
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.data.lahman import LahmanRepository  # noqa: E402
from src.game.autoplay import play_ai_game  # noqa: E402
from src.game.engine import GameEngine  # noqa: E402
from src.game.manager_adapter import TeamManagerContext  # noqa: E402
from src.game.team import Team  # noqa: E402
from src.manager.inference import build_role_card  # noqa: E402
from src.manager.manager import ManagerAI  # noqa: E402
from src.manager.rest import RestLedger  # noqa: E402
from src.simulation.outcomes import AtBatOutcome as O  # noqa: E402

DEFAULT_DB = Path(__file__).parent.parent / "data" / "lahman.sqlite"
DEFAULT_YEARS = [1927, 1968, 1985, 2019]

HITS = (O.SINGLE, O.INFIELD_SINGLE, O.DOUBLE, O.TRIPLE, O.HOME_RUN)

# (label, key, decimals); every value is per team per game except the averages.
ROWS = [
    ("Runs", "R", 2), ("Hits", "H", 2), ("Doubles", "2B", 2),
    ("Triples", "3B", 2), ("Home runs", "HR", 2), ("Walks", "BB", 2),
    ("Strikeouts", "SO", 2), ("Batting average", "AVG", 3),
    ("Double plays (GIDP)", "GIDP", 2), ("Sacrifice flies", "SF", 2),
    ("Reached on error", "ROE", 2), ("Stolen bases", "SB", 2),
    ("Caught stealing", "CS", 2), ("Innings per start", "IP_START", 1),
    ("Complete games / starts", "CG", 2),
]


def round_robin(teams: List[str], rounds: int) -> List[List[Tuple[str, str]]]:
    """Circle-method schedule: one list of (away, home) pairs per day.

    Rounds come in home/away mirrored pairs, so an even ``rounds`` gives every
    team the same number of home games in every park.
    """
    ring = list(teams) + ([""] if len(teams) % 2 else [])
    half = len(ring) // 2
    days = []
    for rnd in range(rounds):
        for _ in range(len(ring) - 1):
            pairs = list(zip(ring[:half], reversed(ring[half:])))
            if rnd % 2:
                pairs = [(b, a) for a, b in pairs]
            days.append([p for p in pairs if all(p)])
            ring = [ring[0], ring[-1]] + ring[1:-1]
    return days


def tally(counts: Counter, state, result) -> None:
    """Add one plate appearance to the running totals."""
    outcome = result.outcome
    counts["R"] += result.runs_scored
    counts["H"] += outcome in HITS
    counts["2B"] += outcome == O.DOUBLE
    counts["3B"] += outcome == O.TRIPLE
    counts["HR"] += outcome == O.HOME_RUN
    counts["BB"] += outcome == O.WALK
    counts["SO"] += outcome.is_strikeout
    counts["GIDP"] += outcome == O.GIDP
    counts["SF"] += outcome == O.SACRIFICE_FLY
    counts["ROE"] += outcome == O.REACHED_ON_ERROR
    counts["AB"] += outcome not in (
        O.WALK, O.HIT_BY_PITCH, O.SACRIFICE_FLY, O.SACRIFICE_HIT)
    counts["two_out_GIDP"] += outcome == O.GIDP and state.outs == 2
    counts["two_out_SF"] += outcome == O.SACRIFICE_FLY and state.outs == 2


class CountingEngine:
    """Context manager that tallies every play GameEngine applies."""

    def __enter__(self) -> Counter:
        self._original = original = GameEngine._apply_result
        self._original_steal = original_steal = GameEngine.apply_steal
        self.counts = counts = Counter()

        def counting(engine, state, result):
            tally(counts, state, result)
            return original(engine, state, result)

        def counting_steal(state, result):
            counts["SB" if result.is_safe else "CS"] += 1
            return original_steal(state, result)

        GameEngine._apply_result = counting
        GameEngine.apply_steal = staticmethod(counting_steal)
        return counts

    def __exit__(self, *exc) -> None:
        GameEngine._apply_result = self._original
        GameEngine.apply_steal = staticmethod(self._original_steal)


def simulate_year(db: Path, year: int, rounds: int) -> Dict[str, float]:
    """Play the round robin for ``year`` and return per-team-game rates."""
    teams, contexts = {}, {}
    with LahmanRepository(str(db)) as repo:
        for tid, *_ in repo.get_teams_for_year(year):
            team = Team.load_from_repository(repo, tid, year)
            card = build_role_card(
                team.info, team.roster, team.batting_stats,
                team.pitching_stats, repo.get_appearances(tid, year))
            teams[tid] = team
            contexts[tid] = TeamManagerContext(
                manager=ManagerAI(card), ledger=RestLedger())

    games = 0
    with CountingEngine() as counts:
        for day, pairs in enumerate(round_robin(sorted(teams), rounds), start=1):
            for away, home in pairs:
                contexts[away].day = contexts[home].day = day
                game = play_ai_game(
                    teams[away], teams[home], contexts[away], contexts[home],
                    rng_seed=year * 100_000 + games)
                contexts[away].ledger.record(day, game.away_workloads)
                contexts[home].ledger.record(day, game.home_workloads)
                for starter, workloads, outs in (
                    (game.away_starter, game.away_workloads, game.away_pitcher_outs),
                    (game.home_starter, game.home_workloads, game.home_pitcher_outs),
                ):
                    counts["IP_START"] += outs[starter] / 3
                    counts["CG"] += len(workloads) == 1
                counts["home_wins"] += game.home_score > game.away_score
                games += 1

    rates = {key: value / (2 * games) for key, value in counts.items()}
    rates["AVG"] = counts["H"] / counts["AB"]
    rates["home_win_pct"] = counts["home_wins"] / games
    rates["games"] = games
    return rates


def real_year(db: Path, year: int) -> Dict[str, float]:
    """Real per-team-game rates; stats not recorded that year are left out."""
    with sqlite3.connect(db) as conn:
        games = conn.execute(
            "SELECT SUM(G) FROM Teams WHERE yearID = ?", (year,)).fetchone()[0]
        columns = ["R", "H", "2B", "3B", "HR", "BB", "SO", "AB", "GIDP", "SF", "SB", "CS"]
        sums = conn.execute(
            "SELECT %s FROM Batting WHERE yearID = ?"
            % ", ".join(f'SUM("{c}")' for c in columns), (year,)).fetchone()
        complete = conn.execute(
            "SELECT SUM(CG) * 1.0 / SUM(GS) FROM Pitching WHERE yearID = ?",
            (year,)).fetchone()[0]
        # Relief innings are not listed separately, so use regular starters who
        # rarely relieved.
        innings = conn.execute(
            "SELECT SUM(IPouts) / 3.0 / SUM(GS) FROM Pitching"
            " WHERE yearID = ? AND GS > 5 AND G <= GS * 1.1", (year,)).fetchone()[0]
    rates = {c: s / games for c, s in zip(columns, sums) if s}
    rates["AVG"] = rates["H"] / rates["AB"]
    rates["CG"] = complete
    if innings:
        rates["IP_START"] = innings
    return rates


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("years", nargs="*", type=int, default=DEFAULT_YEARS)
    parser.add_argument("--rounds", type=int, default=2,
                        help="round robins per year (default 2: home and away)")
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB)
    parser.add_argument("--json", type=Path, help="also write the rates here")
    args = parser.parse_args()

    output = {}
    with ProcessPoolExecutor() as pool:
        sims = pool.map(simulate_year, repeat(args.db_path), args.years,
                        repeat(args.rounds))
        for year, sim in zip(args.years, sims):
            real = real_year(args.db_path, year)
            output[year] = {"sim": sim, "real": real}
            print(f"\n{year}: {sim['games']} games, per team per game")
            print(f"{'':24}{'simulated':>10}{'real':>10}")
            for label, key, places in ROWS:
                actual = f"{real[key]:.{places}f}" if key in real else "-"
                print(f"{label:24}{sim.get(key, 0):>10.{places}f}{actual:>10}")
            print(f"With two out: {sim['two_out_GIDP']:.3f} double plays, "
                  f"{sim['two_out_SF']:.3f} sacrifice flies")
    if args.json:
        args.json.write_text(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
