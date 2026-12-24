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
| `ALLOW_NO_PASSWORD` | none | On Railway the app won't start without a password unless this is `1` |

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

## The computer manager

Start a game as "Computer vs computer" and it runs both teams, or manage one
team yourself against it.

It pulls pitchers who are tired, who have gone about as far as they really did
that season, or who are hit hard early. The call of the game says who came out
and why.

In a game you play, it never changes your team's pitchers. The screen shows
whether the pitcher is fresh, tiring or tired, which is how much easier he is to
hit, and says when he is near his usual limit, which is how far he really went
that season.

In a league it runs every other team. It also runs yours in any of your games
that you simulate instead of playing ("Sim one day", "Sim the rest"). "Sim up to
your game" stops before your next game so that you can play it.

## Limits

- 200 single games and 50 leagues can be saved. After that the app asks you to
  delete some; it never deletes a save by itself.
- One league is simulated at a time. A second request is told to try again.
- Requests over 16 KB are refused.

## Not in this version

- Editing the lineup before a game, best-of series, historical-schedule
  seasons and playoffs. The terminal app still has the first three.
- Full separation of one player on two teams. The 1927 and 1928 Yankees can
  meet and each Ruth has his own line, but once one of them leaves the game the
  other can't come in as a substitute.
- Choosing whether to use a designated hitter. Every game has one.
- Separate accounts. Everyone with the password sees the same games.
