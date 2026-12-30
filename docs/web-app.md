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

Then open <http://localhost:8000>.

The player database covers 1871 to 2025. If yours stops earlier, stop the app,
run `python scripts/build_lahman_db.py` again and start the app; saved games and
leagues are kept.

| Setting | Default | Meaning |
| --- | --- | --- |
| `LAHMAN_DB` | `data/lahman.sqlite` | Player database, only ever read |
| `RETRO_DB` | `data/retrosheet.sqlite` | Real games, optional and only ever read. In the container, `/data/retrosheet.sqlite` |
| `APP_DATA_DIR` | `data/web` | Folder for `app.sqlite` (games and leagues), `commentary.sqlite` (AI calls and what they cost) and `speech.sqlite` (what the voice cost), `roles` (how each team used its players) and `schedules` (real seasons' schedules) |
| `APP_PASSWORD` | none | If set, the browser asks for it (any user name works) |
| `ALLOW_NO_PASSWORD` | none | On Railway the app won't start without a password unless this is `1` |
| `ANNOUNCER_API_KEY` | none | A Claude API key. With one, listeners can turn on the AI announcer |
| `ANNOUNCER_DAILY_CAP` | `5` | The most the AI announcer may spend in a day over all games, in dollars |
| `ELEVENLABS_API_KEY` | none | An ElevenLabs key. With one, listeners can hear the announcer's voice |
| `ELEVENLABS_VOICE_ID` | Fred's designed voice | The voice to use. The default exists only in Fred's account, so another account needs its own |
| `SPEECH_DAILY_CAP` | `6` | The most the voice may spend in a day over all games, in dollars |

Or run the container that Railway would run:

```sh
docker build -t baseball-radio .
docker run -p 8000:8000 -v baseball-saves:/data baseball-radio
```

## How it is put together

- `src/web/game.py` drives one game, one plate appearance at a time.
- `src/web/service.py` holds the operations on teams, games and leagues.
- `src/web/app.py` turns them into HTTP endpoints.
- `src/web/real_games.py` plays a real game back through the same screen.
- `src/web/schedules.py` fetches a real season's schedule.
- `src/web/store.py` saves each game and league as a JSON document in SQLite.
- `src/web/announcer.py` writes the canned line for each play.
- `src/web/booth.py` has the AI announcer (`src/announcer`) call plays, in the
  background.
- `src/web/static/` is the screen: plain HTML, CSS and JavaScript, no build step.

Run one server process only. A lock inside the process stops two requests from
changing the same game at once.

## Your lineup

A game you manage opens on your lineup and waits there. Change your starting
pitcher, the batting order, who plays and where, or leave your manager's choices
as they are, then press "Play ball". Changes aren't saved before that. Real games
that you manage start with their real lineups instead.

- Anyone who batted for the team that season can play any position. The list says
  where he really played, and playing out of position costs nothing yet.
- In a league or series, a pitcher who needs rest can't start, by the same rule the
  computer follows. A man who hardly pitched that season needs four days off. If none
  of the regular pitchers is rested, anyone can start.
- The computer sees your starter, and sets its own lineup against him.

## Series

Under "How many games?", choose best of 3, 5 or 7. You can manage one team, or
listen to the computer play both. The home team gets the extra home game: the
parks go 1-1-1, 2-2-1 and 2-3-2. There are no days off, so pitchers' rest matters.
A series is saved like a league, with its own standings and leaders.

## Real seasons

"New league", then "A real season", starts a whole year: every major-league team
on its real schedule, from 1877 to 2025. You can also play the same games
in a new order. Manage one team, or let the computer run them all.

- The first league of a year fetches its schedule from Retrosheet, about 15 KB, and
  keeps it. Nothing has to be installed.
- A few makeup games are missing, where Retrosheet lists more than one date. Some
  teams of 1884, 1890 and 1891 aren't in its schedules, so they can't be managed.
- Standings are by league and division. There are no playoffs.
- Every game uses a designated hitter, whatever the real rule was.
- "Sim the rest" of a 30-team season takes about a minute on a laptop, and longer on
  a small server. It saves every five seconds or so and can be stopped.
- A finished 30-team season takes about 1.2 MB, plus the games you played in it.

## Real games

"Real games" finds a game by season, team and date. You can hear it as it
happened, or play it again from its real starting lineups, with the computer
running both teams or with you managing one.

The games are not part of the app. Without them it runs as usual and that page
says none are installed. To add some, in the app's folder:

```sh
python scripts/build_retro_db.py --year 1975                              # one season
python scripts/build_retro_db.py --start 1970 --end 1979 --skip-existing  # several
```

A season is a download of about 6.5 MB and takes 6 to 14 MB on disk and 4 to 14
seconds to import. All of 1901 to 2025 is an estimated 1.1 to 1.2 GB; that has
not been run. The app sees new seasons without a restart,
though real games may answer slowly, or ask you to try again, while one is being
added. If an import is cut off, run it again: until then no real game can be read.

- Final scores are hidden in the list until you ask for them.
- A replay reads its plays from the file each time and saves only your place in
  it, so removing the season makes the saved replay unreadable. The same goes
  for a re-simulation, which gets its rosters from there.
- Replays use plain descriptions of each play. The AI announcer can't call them
  yet; it can call re-simulated games.
- Regular-season play-by-play starts in 1907. Some games, mostly from the 1940s,
  were pieced together by Retrosheet, and the screen says so.
- Playing a game again needs both teams in the player database, so not All-Star
  or Negro League games.
- When pitchers bat and you pinch-hit for yours, the game waits for you to choose
  a new one before your team takes the field.

## The pace of a call

A play is told word by word, at about 170 words a minute. With "Read aloud" on it
keeps step with the voice; if the voice doesn't report each word, the
result waits until it has finished. The scoreboard, bases, outs and box score
wait for the word that gives the result away. The batter and pitcher stay up
until the call is over. The dice roll waits for that too, and stays up for two
and a half seconds before the next batter, or until you press "Next play". "Skip ahead" (or Space) finishes a call at once. "Finish
half" and "Finish game" show everything at once.

The server plays the whole plate appearance first. For each line it sends `told`,
how many words must be spoken before the result is out, and `board`, the screen
as it stood after that line. `src/announcer/reveal.py` finds the word from
phrases that settle the play, or from what follows it, such as the new score. On
a hit it also waits for the runners' part of the story. If it isn't sure, the
board waits for the end of the call, as it always does in a replay of a real
game. The speed is set by `wordMs` in `src/web/static/app.js`.

## The outcome table

Each at-bat is decided as on a tabletop card. The engine lays out every result
this batter can have against this pitcher, in this park, with these runners and
outs, on the numbers 000 to 999, and rolls once. The screen shows that table
before the play, and the roll when the whole description is over. It is the
engine's own table and roll (`build_chart` and `resolve_at_bat` in
`src/simulation/at_bat.py`), not a picture made afterwards.

- Each range is marked bigger than normal, smaller, or about normal. Normal is the
  average of a sample of that season's at-bats (batters from one season against
  pitchers from the other, if they differ), in a neutral park with the same runners
  and outs. Pitchers' own at-bats are left out. It covers all hands together, so a
  left/right advantage shows as a difference from normal. A mark needs a range 15%
  off normal and at least 3 numbers wide of it.
- A boxed range with a double mark is extreme: wider, or narrower, than in 99% of
  the same sample (`src/web/era_norms.py`). In five test games
  that was 1.5% of ranges.
- A dash means the result can't happen now, such as a double play with nobody on
  first, or is less likely than about one in a thousand.
- A few details are drawn separately and aren't in the table: whether a strikeout
  was swinging, whether a single stayed in the infield, where the ball went, and
  how far the runners got.
- Replays of real games have no table, because nothing is rolled.
- Click "Outcome table" to fold it away or open it; the browser remembers. On a
  phone it starts folded, with the dice still showing.

## Stolen bases

A steal is a step of its own before an at-bat. Computer teams send runners about
as often as that season's teams did. Yours go only when you send them: when your
lead runner has an open base ahead of him, a button under the call offers it, with
the rolls on which he is safe and what is normal for the season. "Finish half" and
"Finish game" send none of your runners.

- One roll decides, on a table with two rows, Safe and Caught. It replaces the
  outcome table for a moment once the call is over.
- The odds come from the runner's season, the pitcher's and catcher's careers, the
  outs and the season. Whether a computer team goes also depends on the score.
  [ADR 004](adr/004-stolen-bases.md) says how they were found.
- One try to a batter. There are no steals of home, double steals, pickoffs or
  throwing errors.
- A man caught for the third out ends the inning, and the batter leads off the next.
- Stolen bases and times caught are listed under each team's batters, and in league
  statistics. Games and leagues from before this feature carry on, with none so far.
- Replays of real games count their real steals.

## The AI announcer

It is off until a listener picks an AI voice, in the new-game form or during a
game. The choice belongs to the game, so everyone who opens that game hears it.
The menu appears only if `ANNOUNCER_API_KEY` is set. On Railway it also needs
`APP_PASSWORD`, so that strangers can't spend your money. `ANTHROPIC_API_KEY` is
ignored, because it may be there for another tool.

The screen waits up to nine seconds for the model's words, which usually take two,
and then makes do with a canned line. The words are saved with the game. If you
finish a half or a game at once, the AI calls only the last play. A voice turned on in mid-game is told the score, the
bases and each player's day so far.

Spending:

- Expect about $1 a game. One nine-inning, 23-run game played in the web app
  with one long pause cost $1.03 (Opus 5.6). A quarter of its calls needed a
  second try, which costs extra. More long pauses cost more, because the model's
  memory of the game expires and must be sent again. After the first pause of
  more than four minutes, the app asks for a longer memory to limit that.
- A game stops at $1.50, and all games together stop at `ANNOUNCER_DAILY_CAP` a
  day. Past either, the canned lines go on and the screen says why.
- A request that times out counts at the most it could have cost, and so does
  one that was under way when the server was killed. A normal stop waits for it,
  which can take a minute; Railway is set to allow that, but `docker stop` needs
  `--time 65`.
- A day starts at midnight UTC.
- If the model can't be reached, the canned lines go on and it is tried again
  after 30 seconds, then after longer waits of up to 10 minutes.

Each call first brings up a new batter in a few words. In a new half-inning it
names the side coming to bat and its first three hitters. Then a few words such
as "Hoyt delivers..." lead into the play. The facts sent with a play say when that is needed:
not when he has been brought up already, by a steal during his turn or as a
pinch hitter. Canned lines do the same while an AI voice is on.

Every call is checked against the result of the play before it is shown. The
checks are word rules, not proof, so a false detail can still get through.
Rejected calls and the reasons go to the server's log. The score and box score on
the screen always come from the simulator.

Games started before this feature can't turn it on.

## The announcer's voice

"Read aloud" offers the browser's own voice, which is free, and, if
`ELEVENLABS_API_KEY` is set, the ballpark announcer. On Railway that also needs
`APP_PASSWORD`. It is off each time a game is opened, because it costs money.

- When the server has this key, the AI announcer marks how each part of a call
  should be said, such as `[rising]` or `[hushed]`. `src/announcer/delivery.py`
  lists the marks. They are taken out before the call is checked and shown. Canned
  lines, and calls made before this, get marks from where their news is.
- `src/web/speech.py` sends the call to ElevenLabs (Eleven v4) and passes the sound
  on as it is made, with the moment each word begins. The words appear as they are
  spoken, so the scoreboard waits for the voice.
- If the voice can't be reached, stops partway or has reached its limit, or the
  browser has stopped the sound, the screen says so and the words go on at the
  usual pace. A line isn't asked for, or paid for, while the sound is stopped.
- Expect about $2 a game at ElevenLabs' list price of $0.08 per 1,000 characters,
  on top of the AI announcer. Two innings used 4,296 characters, or $0.34. The voice
  began about a second after it was asked, once the words were written. Only lines
  you hear are paid for; one you skip is paid for in full. Your plan's credits
  may work out differently.
- A game stops at $4, and all games together stop at `SPEECH_DAILY_CAP` a day,
  which starts at midnight UTC.
- The summary after each half-inning is shown but not said when the AI has just
  called the last out, because it gives the score too.
- The sound isn't saved. Who changed a pitcher and why is shown but not said.

## Crowd noise

Tick "Crowd noise" beside "Read aloud" to hear the ballpark. It is off each time a
game is opened, costs nothing, and works with either voice or none. The sounds, 1 MB
in all, are fetched only when it is ticked.

- A murmur runs through the game. It tightens when runners are on in a close game,
  and from the 6th inning on.
- Each play gets applause, a cheer, a roar or a groan, or nothing. It depends on how
  much the play helped or hurt the home team: the runs, and what the bases and outs
  are worth. Late in a close game everything counts for more, and in a rout for less.
  A win gets the biggest roar. After bad news the murmur drops until the next play.
- The reaction comes at the word that opens the scoreboard, so it can't give a play
  away. The murmur, too, follows only the board on the screen.
- It drops to half while a voice is speaking.
- "Finish half" and "Finish game" get no reactions.
- When the game ends the crowd fades away over about half a minute. Unticking the box
  or leaving the page stops it at once.
- `src/web/static/crowd.js` holds the rules and the mixing. The six sounds in
  `src/web/static/crowd/` are mixed from public-domain recordings by
  `scripts/build_crowd_sounds.py`; `SOURCES.md` there lists them.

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

- 200 single games and 50 leagues and series can be saved. After that the app asks you to
  delete some; it never deletes a save by itself.
- One league is simulated at a time. Others wait their turn, and after a while are
  told to try again.
- Requests over 16 KB are refused.

## Not in this version

- Playoffs after a season.
- Full separation of one player on two teams. The 1927 and 1928 Yankees can
  meet and each Ruth has his own line, but once one of them leaves the game the
  other can't come in as a substitute.
- Choosing whether to use a designated hitter. Every game has one, except real
  games in which the pitchers batted.
- Separate accounts. Everyone with the password sees the same games.
