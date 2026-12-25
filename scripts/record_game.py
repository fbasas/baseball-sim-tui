#!/usr/bin/env python
"""Simulate one game and save its moments for the radio announcer.

    python scripts/record_game.py BRO 1955 NYA 1927 --seed 7 --out game.json

The first team is the visitor. Needs data/lahman.sqlite.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from src.announcer.facts import GameReporter, load_background  # noqa: E402
from src.data.lahman import LahmanRepository  # noqa: E402
from src.game.autoplay import play_ai_game  # noqa: E402
from src.game.manager_adapter import TeamManagerContext  # noqa: E402
from src.game.team import Team  # noqa: E402
from src.manager.inference import build_role_card  # noqa: E402
from src.manager.manager import ManagerAI  # noqa: E402


def record(repo: LahmanRepository, away_id, away_year, home_id, home_year, seed):
    """Return (AutoGameResult, moments)."""
    teams, contexts = [], []
    for team_id, year in ((away_id, away_year), (home_id, home_year)):
        team = Team.load_from_repository(repo, team_id, year)
        card = build_role_card(
            team.info, team.roster, team.batting_stats, team.pitching_stats,
            repo.get_appearances(team_id, year),
        )
        teams.append(team)
        contexts.append(TeamManagerContext(ManagerAI(card)))
    reporter = GameReporter(*teams, background=load_background(repo.conn, *teams))
    result = play_ai_game(*teams, *contexts, rng_seed=seed,
                          on_play=reporter.on_play, on_steal=reporter.on_steal)
    reporter.finish()
    return result, reporter.moments


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("away_team")
    parser.add_argument("away_year", type=int)
    parser.add_argument("home_team")
    parser.add_argument("home_year", type=int)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--db", default=str(ROOT / "data" / "lahman.sqlite"))
    parser.add_argument("--out", default="game.json")
    args = parser.parse_args()

    with LahmanRepository(args.db) as repo:
        result, moments = record(
            repo, args.away_team, args.away_year, args.home_team, args.home_year, args.seed
        )
    Path(args.out).write_text(json.dumps(moments, indent=1) + "\n", encoding="utf-8")
    print(f"{args.away_team} {result.away_score}, {args.home_team} {result.home_score} "
          f"in {result.innings}; {len(moments)} moments saved to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
