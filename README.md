# ⚾ Baseball Time Machine

A terminal baseball simulator: pick any team from any era and play — single
games, best-of series, or a full season — with rosters, stats, and park factors
drawn from real historical data. Games are simulated by the engine, so the
matchups are history but the outcomes are freshly played.

## Running

```sh
./play.sh
```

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
announcer = Announcer("storyteller", ClaudeModel(), CommentaryStore(), budget=1.50)
line = announcer.call(reporter.play(before, result, after, batter_id, pitcher_id)).text
```

- **The simulator has the last word.** Each call is checked against the facts
  (result, runs, outs, runners, score, location, fielder, statistics). A call that
  fails gets one retry, then a template. The rules catch most contradictions,
  not every possible one.
- **Replays are free.** Finished calls are saved in `data/commentary.sqlite`.
- **It never blocks a game.** With no key, no network or no budget left, the
  templates in `src/game/narrative.py` take over.

The terminal screens still use the templates directly: a request takes long
enough that it would freeze them. `docs/samples/announcer` has a recorded game
and its template commentary to compare against.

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

> **Note:** the Lahman `Teams` import now includes the `teamIDretro` column —
> the key that joins Retrosheet schedule team ids to Lahman rosters/stats. A
> `lahman.sqlite` built before this column was added **must be rebuilt** with
> `build_lahman_db.py` for historical season mode to resolve teams.

## Data sources & attribution

**Lahman Baseball Database** — player, team, and season statistics.
Maintained by SABR (Society for American Baseball Research):
<https://sabr.org/lahman-database>.

**Retrosheet** — historical schedule data (the day-by-day slate of games).
The following notice is required by Retrosheet and also appears in-product:

> The information used here was obtained free of charge from and is
> copyrighted by Retrosheet. Interested parties may contact Retrosheet at
> "www.retrosheet.org".
