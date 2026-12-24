#!/usr/bin/env python3
"""
Find a real game, then replay it as it happened or re-simulate it.

Usage:
    python scripts/play_historical_game.py find --date 19751021
    python scripts/play_historical_game.py find --season 1975 --team BOS
    python scripts/play_historical_game.py replay BOS197510210
    python scripts/play_historical_game.py resim BOS197510210 --seed 7
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.data.lahman import LahmanRepository  # noqa: E402
from src.data.retro_games import RETROSHEET_NOTICE  # noqa: E402
from src.game.historical import (  # noqa: E402
    HistoricalGameError,
    RetroGameRepository,
    replay,
    resimulate,
)

DATA = Path(__file__).parent.parent / "data"


def show(plays, summary) -> None:
    half = None
    for play in plays:
        if (play.inning, play.half) != half:
            half = (play.inning, play.half)
            print(f"\n{play.half.title()} {play.inning}")
        for line in play.substitutions:
            print(f"  * {line}")
        if play.outcome == "NO_PLAY":
            continue
        score = f"  [{play.vis_score}-{play.home_score}]" if play.runs else ""
        print(f"  {play.description}{score}")
    print(f"\nFinal: {summary.vis_team} {play.vis_score}, {summary.home_team} {play.home_score}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--db", type=Path, default=DATA / "retrosheet.sqlite")
    parser.add_argument("--lahman", type=Path, default=DATA / "lahman.sqlite")
    commands = parser.add_subparsers(dest="command", required=True)
    find = commands.add_parser("find")
    find.add_argument("--season", type=int)
    find.add_argument("--date", type=int, help="yyyymmdd")
    find.add_argument("--team", help="Retrosheet team id, e.g. BOS")
    commands.add_parser("replay").add_argument("gid")
    resim = commands.add_parser("resim")
    resim.add_argument("gid")
    resim.add_argument("--seed", type=int)
    args = parser.parse_args()

    if not args.db.exists():
        print(f"{args.db} not found; run scripts/build_retro_db.py", file=sys.stderr)
        return 1
    with RetroGameRepository(str(args.db)) as games:
        if args.command == "find":
            for g in games.find(season=args.season, date=args.date, team=args.team):
                print(
                    f"{g.gid}  {g.vis_team} {g.vis_runs} at {g.home_team} "
                    f"{g.home_runs}  {g.gametype}, play-by-play: {g.pbp}"
                )
        else:
            try:
                game = games.load(args.gid)
                if args.command == "replay":
                    show(replay(game), game.summary)
                else:
                    with LahmanRepository(str(args.lahman)) as lahman:
                        show(resimulate(game, lahman, args.seed).plays, game.summary)
            except HistoricalGameError as exc:
                print(exc, file=sys.stderr)
                return 1
    print(f"\n{RETROSHEET_NOTICE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
