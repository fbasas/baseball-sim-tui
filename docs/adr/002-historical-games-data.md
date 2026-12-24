# 2. Import real games from Retrosheet into a separate, trimmed SQLite file

**Date:** 2026-12-24 · **Status:** proposed

## Context

Any real game with available data should be replayable as it happened, or
re-simulated from its real lineups. Retrosheet publishes parsed play-by-play
with about 160 columns per play: 88 MB of CSV for the 1975 season alone, and
about 17 million plays in all. The data has to fit, with everything else, in a
5 GB volume.

## Decision

- `scripts/build_retro_db.py` downloads one ZIP per season
  (`/downloads/{year}/{year}csvs.zip`) and writes `data/retrosheet.sqlite`.
  Each season is replaced in one transaction, so runs are repeatable and can be
  resumed. Neither the ZIPs nor the database are committed.
- It is a separate file from `lahman.sqlite` because `build_lahman_db.py`
  deletes and rebuilds that one.
- Storage is trimmed by using integer player keys, storing lineups only when
  they change, collapsing the indicator columns into one outcome code, and
  leaving out anything derivable (such as the running score).
- `src/game/historical.py` is the interface: `RetroGameRepository.find/load`,
  `replay(game)` and `resimulate(game, lahman, seed)`. The last two produce the
  same `GamePlay` records, so a web page or announcer handles both alike.

## Size

| Season | Plays | Database | Bytes per play |
| ------ | ----- | -------- | -------------- |
| 1911 | 102,080 | 6.1 MB | 60 |
| 1925 | 104,205 | 6.5 MB | 62 |
| 1944 | 113,446 | 7.0 MB | 62 |
| 1956 | 99,965 | 6.2 MB | 62 |
| 1975 | 157,926 | 9.8 MB | 62 |
| 2023 | 194,348 | 13.8 MB | 71 |

**Estimate** for every season: 17.06 million plays at 62-71 bytes is
**1.1-1.2 GB**. This is extrapolated, not measured. Lahman adds 69 MB.

## Coverage

From Retrosheet's `gameinfo` file, downloaded 2026-12-24:

- **1876-1894:** not in Retrosheet's CSV downloads. 1871-1875 is offered as
  separate files that this work did not examine.
- **1895-1906:** no regular-season play-by-play. Postseason games from 1900 and
  1903-1906 mostly have it.
- **1907 on:** nearly every major-league game has play-by-play. The index marks
  11 as lacking it, seven of them the 1956 World Series, whose plays are in the
  1956 season file; the importer goes by the plays themselves.
- **Deduced accounts:** about 3,400 major-league games between 1907 and 1968,
  about 1,470 of them in the 1940s, were reconstructed by Retrosheet from box scores
  and newspaper stories. They are stored as `pbp = 'deduced'` and should be
  labelled when shown.
- **Negro Leagues and exhibitions:** patchy. 5,806 of about 8,300 such games
  have no play-by-play, and most that do are deduced.

## Limits

- Re-simulation needs both teams in Lahman, so All-Star, Negro League and most
  exhibition games can only be replayed. The pre-built Lahman fallback ends at
  2022; later seasons need the newer Lahman CSV build.
- The engine holds the ninth bat as a DH. When pitchers bat, `play_ai_game` is
  told which slot is the pitcher's and keeps it in step with pitching changes.
- After the first pitch, substitutions in a re-simulation are the manager AI's.
- Pitchers' batting lines are blended with 100 plate appearances of how pitchers
  of that period hit, because the engine treats a player with no plate
  appearances as a league-average hitter.
- A player who was on both teams that season goes to the side he really played
  for in that game, or sits out if he did not play in it.
- Re-simulated games always go nine innings, have no automatic extra-inning
  runner, treat the listed home team as home even at a neutral site, and always
  bat the visitors first. Replays follow the real game in all of these.
