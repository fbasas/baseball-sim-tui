#!/usr/bin/env python3
"""
Build data/retrosheet.sqlite: real games, lineups and play-by-play.

Downloads Retrosheet's per-season CSV archives and keeps only the columns that
replaying and re-simulating a game need (see src/data/retro_games.py). Seasons
are imported one at a time and replaced whole, so the script can be re-run or
resumed freely; --skip-existing leaves seasons already in the database alone.

Usage:
    python scripts/build_retro_db.py --year 1975
    python scripts/build_retro_db.py --start 1901 --end 2025 --skip-existing
    python scripts/build_retro_db.py --year 1975 --local-zip downloads/1975csvs.zip

The information used here was obtained free of charge from and is copyrighted by
Retrosheet. Interested parties may contact Retrosheet at "www.retrosheet.org".
"""

import argparse
import csv
import http.client
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.data.retro_games import (  # noqa: E402
    RETROSHEET_NOTICE,
    download_season,
    import_season,
    open_database,
)

# What a bad download or file can raise; it costs that season, not the whole run.
_SEASON_ERRORS = (
    OSError, ValueError, http.client.HTTPException, zipfile.BadZipFile, csv.Error,
)

DEFAULT_DB = Path(__file__).parent.parent / "data" / "retrosheet.sqlite"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--year", type=int)
    parser.add_argument("--start", type=int)
    parser.add_argument("--end", type=int)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--local-zip", type=Path, help="use this file (with --year)")
    parser.add_argument("--skip-existing", action="store_true")
    args = parser.parse_args()

    if args.year is not None and args.start is None and args.end is None:
        years = [args.year]
    elif args.year is None and None not in (args.start, args.end):
        years = list(range(args.start, args.end + 1))
    else:
        parser.error("give either --year, or both --start and --end")
    if args.local_zip and len(years) != 1:
        parser.error("--local-zip needs --year")

    conn = open_database(args.db)
    failed = []
    for year in years:
        if args.skip_existing and conn.execute(
            "SELECT 1 FROM retro_games WHERE season = ? LIMIT 1", (year,)
        ).fetchone():
            print(f"{year}: already imported")
            continue
        started = time.monotonic()
        try:
            data = (
                args.local_zip.read_bytes() if args.local_zip else download_season(year)
            )
            counts = import_season(conn, year, data)
        except _SEASON_ERRORS as exc:
            print(f"{year}: FAILED: {exc}", file=sys.stderr)
            failed.append(year)
            continue
        print(
            f"{year}: {counts['games']:,} games "
            f"({counts['games_with_plays']:,} with play-by-play), "
            f"{counts['plays']:,} plays, {time.monotonic() - started:.0f}s"
        )
    conn.close()
    print(f"{args.db}: {args.db.stat().st_size / 1e6:,.1f} MB")
    print(RETROSHEET_NOTICE)
    if failed:
        print(f"Not imported: {', '.join(map(str, failed))}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
