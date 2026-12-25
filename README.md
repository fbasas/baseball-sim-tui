# ⚾ Baseball Time Machine

A terminal baseball simulator: pick any team from any era and play — single
games, best-of series, or a full season — with rosters, stats, and park factors
drawn from real historical data. Games are simulated by the engine, so the
matchups are history but the outcomes are freshly played.

## Running

```sh
./play.sh
```

To play in a browser instead, see [the web app](docs/web-app.md). To put it
online, see [deploying to Railway](docs/deploy-railway.md).

## AI radio announcer

`src/announcer` calls a simulated game the way a radio announcer would. One
model request per play gets the facts of that play, both teams' season
statistics, and everything the announcer has already said, so a story can run
through a game. There are four styles in `src/announcer/styles.py`.

```sh
pip install "anthropic>=2,<3"
export ANNOUNCER_API_KEY=...      # or ANTHROPIC_API_KEY

# Simulate a game and save its facts, then announce it with each model.
python scripts/record_game.py BRO 1955 NYA 1927 --seed 16 --out game.json
python scripts/compare_announcers.py game.json --moments 5   # cheap trial
python scripts/compare_announcers.py game.json --budget 5
```

To use it in an app:

```python
reporter = GameReporter(away_team, home_team, background)
announcer = Announcer("storyteller", ClaudeModel(), CommentaryStore(daily_cap=10), budget=1.50, game=game_id)
line = announcer.call(reporter.play(before, result, after, batter_id, pitcher_id, rbi)).text
```

- **The simulator has the last word.** Each call is checked against the facts
  (result, runs, outs, inning, named runners, score, who leads or wins,
  location, fielder, and whose statistics they are). A call that fails gets one
  retry, then a template. These are word rules, not proof: a false detail in
  unusual words, or about an earlier play, can still get through. In a review
  that set out to fool them, 69 of 164 false calls passed. They also refuse some
  true calls, which costs a second request. Before changing them, run old and new
  rules over saved calls, both on their own play and on other plays.
- **Spending is capped.** `budget` is dollars per `game`, added up in the store
  over every listener and restart. `daily_cap` limits all games together. A
  request goes out only if its worst case fits, and one that times out counts as
  its worst case.
- **Replays are free.** Finished calls are saved in `data/commentary.sqlite`.
- **It never blocks a game.** With no key, no network or no budget left, the
  templates in `src/game/narrative.py` take over.

In the web app, a listener can turn it on for a game; see
[the web app](docs/web-app.md#the-ai-announcer). The terminal screens still use
the templates. `docs/samples/announcer` has a recorded game
and its template commentary to compare against.

## Checking realism

```sh
# Simulated league-wide rates beside the real ones (needs data/lahman.sqlite).
python scripts/league_rates.py 1968 2019
```

At-bats depend on which hand the batter and pitcher use. The numbers behind that
are committed; [ADR 003](docs/adr/003-left-right-matchups.md) says how they were
found and how to rebuild them for a new season. Stolen bases work the same way: see
[ADR 004](docs/adr/004-stolen-bases.md).

## Data setup

The app reads a local SQLite database at `data/lahman.sqlite`. Two build
scripts populate it:

```sh
# Rosters, stats, park factors, league/division (Lahman database).
python scripts/build_lahman_db.py

# Day-by-day historical schedules (Retrosheet), for historical season mode.
python scripts/build_schedule_db.py --years 1927,1969,2016,2020
```

`build_schedule_db.py` adds a `Schedules` table to the same `lahman.sqlite`
file; re-running for a year is idempotent (it clears and reinserts that year).
Running `build_lahman_db.py` again starts a new file, so load the schedules again
afterwards.

> **Note:** the Lahman `Teams` import now includes the `teamIDretro` column —
> the key that joins Retrosheet schedule team ids to Lahman rosters/stats. A
> `lahman.sqlite` built before this column was added **must be rebuilt** with
> `build_lahman_db.py` for historical season mode to resolve teams.

## Real games

Any game with Retrosheet data can be replayed as it happened, or re-simulated
from its real starting lineups:

```sh
# Import seasons into data/retrosheet.sqlite (about 10 MB each; not committed).
python scripts/build_retro_db.py --year 1975

python scripts/play_historical_game.py find --date 19751021
python scripts/play_historical_game.py replay BOS197510210
python scripts/play_historical_game.py resim BOS197510210 --seed 7
```

The [web app](docs/web-app.md#real-games) has the same games under "Real games".
Regular-season play-by-play starts in 1907. See
[ADR 002](docs/adr/002-historical-games-data.md) for coverage and size.

## Data sources & attribution

**Lahman Baseball Database** — player, team, and season statistics.
Copyright SABR (Society for American Baseball Research), by donation from Sean
Lahman, and used under [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/):
<https://sabr.org/lahman-database>. The build keeps the major leagues only and
corrects two Retrosheet player ids.

**Retrosheet** — historical schedules, lineups and play-by-play, and the
left/right matchup and stolen-base tables in `src/simulation/data/` worked out from it.
The following notice is required by Retrosheet and also appears in-product:

> The information used here was obtained free of charge from and is
> copyrighted by Retrosheet. Interested parties may contact Retrosheet at
> "www.retrosheet.org".
