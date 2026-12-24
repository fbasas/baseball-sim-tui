# The web app

A browser version of the simulator, laid out like the old *Radio Baseball*: a
linescore, the batter and pitcher, both lineups, and the call of the game in
words. It uses the same game and season code as the terminal app.

## Run it on your computer

```sh
pip install -r requirements-web.txt
python scripts/build_lahman_db.py      # once, if data/lahman.sqlite is missing
python -m uvicorn --factory src.web.app:create_app
```

Then open <http://localhost:8000>. If the Lahman download is unavailable, use a
prebuilt copy (seasons 1871-2022), which is also what CI and the container use:

```sh
python scripts/build_lahman_db.py --sqlite-url https://github.com/jknecht/baseball-archive-sqlite/releases/download/2022/lahman_1871-2022.sqlite
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `LAHMAN_DB` | `data/lahman.sqlite` | Player database, only ever read |
| `APP_DATA_DIR` | `data/web` | Folder for `app.sqlite`, which holds games and leagues |
| `APP_PASSWORD` | none | If set, the browser asks for it (any user name works) |

Or run the container that Railway would run:

```sh
docker build -t baseball-radio .
docker run -p 8000:8000 -v baseball-saves:/data baseball-radio
```

## How it is put together

- `src/web/game.py` drives one game, one plate appearance at a time.
- `src/web/service.py` holds the operations on teams, games and leagues.
- `src/web/app.py` turns them into HTTP endpoints.
- `src/web/store.py` saves each game and league as a JSON document in SQLite.
- `src/web/announcer.py` is where an AI announcer plugs in. Today it uses the
  existing canned lines.
- `src/web/static/` is the screen: plain HTML, CSS and JavaScript, no build step.

Run one server process only. A lock inside the process stops two requests from
changing the same game at once.

## Not in this version

- Editing the lineup before a game, best-of series, historical-schedule
  seasons and playoffs. The terminal app still has the first three.
- Two teams that would start the same player, such as the 1927 and 1928
  Yankees. Box scores are kept per player, so the app declines the matchup.
- Every game uses a designated hitter, and no park factor is applied.
- Separate accounts. Everyone with the password sees the same games.
