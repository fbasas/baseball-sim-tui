"""Import real games (lineups + play-by-play) from Retrosheet into SQLite.

Retrosheet publishes one ZIP per season (``{year}csvs.zip``) holding, among
others, ``gameinfo``, ``teamstats``, ``allplayers`` and ``plays`` CSVs. The
``plays`` file has ~160 columns per row; this module keeps only what replaying
and re-simulating a game needs, and drops the rest at import time:

* player ids become integers (``retro_players``);
* the 26 lineup/fielder columns repeated on *every* play become rows in
  ``retro_lineups`` written only when something changes;
* the outcome indicator columns collapse into one ``outcome`` code;
* scores are not stored (they are the running sum of ``scored``).

The data lives in its own file (``data/retrosheet.sqlite``), not in
``lahman.sqlite``: it is far larger, and ``build_lahman_db.py`` deletes and
rebuilds the Lahman file.

Importing a season replaces that season in one transaction, so a re-run is
idempotent and an interrupted run leaves the previous copy intact. Columns are
read by header name, and a missing one is an error rather than a silent blank.

Importing this module has no side effects and touches no network.

The information used here was obtained free of charge from and is copyrighted by
Retrosheet. Interested parties may contact Retrosheet at "www.retrosheet.org".
"""

import csv
import io
import sqlite3
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

RETROSHEET_NOTICE = (
    "The information used here was obtained free of charge from and is "
    "copyrighted by Retrosheet. Interested parties may contact Retrosheet at "
    '"www.retrosheet.org".'
)

SEASON_URL = "https://www.retrosheet.org/downloads/{year}/{year}csvs.zip"
DOWNLOAD_TIMEOUT = 300
_ZIP_MAGIC = b"PK\x03\x04"

# Stored as the list index, so only ever append.
OUTCOMES = (
    "NO_PLAY",
    "SINGLE", "DOUBLE", "TRIPLE", "HOME_RUN",
    "STRIKEOUT", "WALK", "INTENTIONAL_WALK", "HIT_BY_PITCH",
    "SACRIFICE_HIT", "SACRIFICE_FLY", "INTERFERENCE",
    "REACHED_ON_ERROR", "FIELD_CHOICE",
    "GIDP", "DOUBLE_PLAY", "TRIPLE_PLAY",
    "GROUNDOUT", "FLYOUT", "LINEOUT", "OUT", "OTHER_PA",
    "STOLEN_BASE", "CAUGHT_STEALING", "PICKOFF",
    "WILD_PITCH", "PASSED_BALL", "BALK", "DEFENSIVE_INDIFFERENCE",
    "FOUL_ERROR", "OTHER_ADVANCE",
)
_CODE = {name: i for i, name in enumerate(OUTCOMES)}

# retro_lineups.kind
BATTING_SLOT = 0   # idx = batting-order slot 1-9, pos = Retrosheet position
FIELD_POSITION = 1  # idx = fielding position 1-9 (1 = pitcher), pos = idx

_SCHEMA = """
CREATE TABLE IF NOT EXISTS retro_players (
    id INTEGER PRIMARY KEY,
    retro_id TEXT NOT NULL UNIQUE,
    first TEXT, last TEXT, bats TEXT, throws TEXT
);
CREATE TABLE IF NOT EXISTS retro_games (
    id INTEGER PRIMARY KEY,
    gid TEXT NOT NULL UNIQUE,
    season INTEGER NOT NULL,
    date INTEGER NOT NULL,
    number INTEGER NOT NULL,
    vis_team TEXT NOT NULL,
    home_team TEXT NOT NULL,
    site TEXT, gametype TEXT,
    pbp TEXT NOT NULL,           -- 'full', 'deduced' or 'none'
    home_bats_first INTEGER NOT NULL,
    uses_dh INTEGER NOT NULL,
    innings INTEGER, vis_runs INTEGER, home_runs INTEGER,
    daynight TEXT, attendance INTEGER, minutes INTEGER,
    temp INTEGER, sky TEXT, winddir TEXT, windspeed INTEGER,
    win_pitcher INTEGER, loss_pitcher INTEGER, save_pitcher INTEGER,
    forfeit_to INTEGER           -- 0 visitors, 1 home; NULL when not forfeited
);
CREATE INDEX IF NOT EXISTS retro_games_season ON retro_games (season, date);
CREATE TABLE IF NOT EXISTS retro_lineups (
    game INTEGER NOT NULL,
    seq INTEGER NOT NULL,        -- 0 = starters, else in force from this play
    side INTEGER NOT NULL,       -- 0 visitors, 1 home
    kind INTEGER NOT NULL,
    idx INTEGER NOT NULL,
    player INTEGER NOT NULL,
    pos INTEGER,
    PRIMARY KEY (game, seq, side, kind, idx)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS retro_plays (
    game INTEGER NOT NULL,
    seq INTEGER NOT NULL,        -- 1-based order within the game
    inning INTEGER NOT NULL,
    half INTEGER NOT NULL,       -- 0 top, 1 bottom
    outs INTEGER NOT NULL,       -- before the play
    outs_after INTEGER NOT NULL,
    batter INTEGER NOT NULL,
    pitcher INTEGER NOT NULL,
    r1 INTEGER, r2 INTEGER, r3 INTEGER,            -- runners before
    r1_after INTEGER, r2_after INTEGER, r3_after INTEGER,
    outcome INTEGER NOT NULL,    -- index into OUTCOMES
    scored INTEGER NOT NULL,     -- bits: 1 batter, 2/4/8 runner on 1st/2nd/3rd
    unearned INTEGER,            -- same bits; NULL when all runs are earned
    charged TEXT,                -- 'bit:player ...' for runs charged to an
                                 -- earlier pitcher; NULL otherwise
    rbi INTEGER NOT NULL,
    balls INTEGER, strikes INTEGER,
    pitches TEXT,
    event TEXT NOT NULL,         -- Retrosheet event text, for description
    PRIMARY KEY (game, seq)
) WITHOUT ROWID;
"""


class RetrosheetImportError(ValueError):
    """The source file is not what the importer expects."""


def create_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(retro_games)")}
    if "forfeit_to" not in columns:  # a file from before it was kept
        conn.execute("ALTER TABLE retro_games ADD COLUMN forfeit_to INTEGER")


def download_season(year: int, timeout: int = DOWNLOAD_TIMEOUT) -> bytes:
    """Fetch one season's CSV ZIP."""
    url = SEASON_URL.format(year=year)
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (baseball-sim-tui build script)"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        data = response.read()
    if data[:4] != _ZIP_MAGIC:
        raise RetrosheetImportError(f"{url}: not a ZIP archive")
    return data


class _Table:
    """Streams a CSV member of the season ZIP, addressed by column name."""

    def __init__(self, zf: zipfile.ZipFile, name: str, columns: Iterable[str]):
        members = [m for m in zf.namelist() if m.lower().endswith(f"{name}.csv")]
        if len(members) != 1:
            raise RetrosheetImportError(
                f"expected one {name}.csv in the ZIP, found {members or 'none'}"
            )
        self._zf, self._member, self._columns = zf, members[0], list(columns)

    def __iter__(self) -> Iterator[Tuple[str, ...]]:
        with self._zf.open(self._member) as raw:
            reader = csv.reader(io.TextIOWrapper(raw, "utf-8", errors="replace"))
            header = [h.strip().lower() for h in next(reader)]
            missing = [c for c in self._columns if c not in header]
            if missing:
                raise RetrosheetImportError(f"{self._member}: missing columns {missing}")
            index = [header.index(c) for c in self._columns]
            for row in reader:
                if row:
                    yield tuple(row[i].strip() for i in index)


def _int(value: str) -> Optional[int]:
    """Number, or None for blank/unknown (Retrosheet also uses '?' and -1)."""
    try:
        number = int(value)
    except ValueError:
        return None
    return number if number >= 0 else None


def _minutes(value: str) -> Optional[int]:
    """Game length, whether written as minutes or h:mm."""
    if ":" in value:
        hours, _, minutes = value.partition(":")
        h, m = _int(hours), _int(minutes)
        return None if h is None or m is None else h * 60 + m
    return _int(value) or None


def _yes(value: str) -> bool:
    return value.lower() in ("1", "true", "t", "y", "yes")


_FLAGS = (
    "single", "double", "triple", "hr", "k", "iw", "walk", "hbp", "sh", "sf",
    "xi", "roe", "tp", "gdp", "othdp", "fc", "ground", "fly", "line", "othout",
    "pa", "cs2", "cs3", "csh", "pko1", "pko2", "pko3", "sb2", "sb3", "sbh",
    "wp", "pb", "bk", "di", "fle", "oa",
)
# First match wins, so the more specific indicator of an overlapping pair
# (iw before walk, gdp before ground) comes first.
_PA_RULES = (
    ("hr", "HOME_RUN"), ("triple", "TRIPLE"), ("double", "DOUBLE"),
    ("single", "SINGLE"), ("k", "STRIKEOUT"), ("iw", "INTENTIONAL_WALK"),
    ("walk", "WALK"), ("hbp", "HIT_BY_PITCH"), ("sh", "SACRIFICE_HIT"),
    ("sf", "SACRIFICE_FLY"), ("xi", "INTERFERENCE"), ("roe", "REACHED_ON_ERROR"),
    ("tp", "TRIPLE_PLAY"), ("gdp", "GIDP"), ("othdp", "DOUBLE_PLAY"),
    ("fc", "FIELD_CHOICE"), ("ground", "GROUNDOUT"), ("line", "LINEOUT"),
    ("fly", "FLYOUT"), ("othout", "OUT"), ("pa", "OTHER_PA"),
)
_NON_PA_RULES = (
    ("cs2", "CAUGHT_STEALING"), ("cs3", "CAUGHT_STEALING"),
    ("csh", "CAUGHT_STEALING"), ("pko1", "PICKOFF"), ("pko2", "PICKOFF"),
    ("pko3", "PICKOFF"), ("sb2", "STOLEN_BASE"), ("sb3", "STOLEN_BASE"),
    ("sbh", "STOLEN_BASE"), ("wp", "WILD_PITCH"), ("pb", "PASSED_BALL"),
    ("bk", "BALK"), ("di", "DEFENSIVE_INDIFFERENCE"), ("fle", "FOUL_ERROR"),
    ("oa", "OTHER_ADVANCE"),
)


def _is_set(value: str) -> bool:
    return value not in ("", "0")


def classify_outcome(flags: Dict[str, str]) -> int:
    """Collapse the play's indicator columns into one OUTCOMES code."""
    rules = _PA_RULES if _is_set(flags["pa"]) else _NON_PA_RULES
    for column, name in rules:
        if _is_set(flags[column]):
            return _CODE[name]
    return _CODE["NO_PLAY"]


_SCORER_BITS = (("_b", 1), ("1", 2), ("2", 4), ("3", 8))

_GAME_COLUMNS = (
    "gid", "visteam", "hometeam", "site", "date", "number", "daynight",
    "innings", "usedh", "htbf", "timeofgame", "attendance", "sky", "temp",
    "winddir", "windspeed", "wp", "lp", "save", "gametype", "vruns", "hruns",
    "forfeit", "wteam",
)
_PLAY_COLUMNS = (
    "gid", "event", "inning", "top_bot", "vis_home", "batter", "pitcher",
    "balls", "strikes", "pitches", "outs_pre", "outs_post",
    "br1_pre", "br2_pre", "br3_pre", "br1_post", "br2_post", "br3_post",
    "run_b", "run1", "run2", "run3", "prun_b", "prun1", "prun2", "prun3",
    "ur_b", "ur1", "ur2", "ur3", "rbi", "pbp",
    *(f"l{i}" for i in range(1, 10)), *(f"lf{i}" for i in range(1, 10)),
    *(f"f{i}" for i in range(2, 10)), *_FLAGS,
)


class _Players:
    """Maps Retrosheet ids to the integer keys used everywhere else."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self._ids = dict(conn.execute("SELECT retro_id, id FROM retro_players"))

    def key(self, retro_id: str) -> Optional[int]:
        if not retro_id:
            return None
        found = self._ids.get(retro_id)
        if found is None:
            found = self._conn.execute(
                "INSERT INTO retro_players (retro_id) VALUES (?)", (retro_id,)
            ).lastrowid
            self._ids[retro_id] = found
        return found

    def describe(self, retro_id, first, last, bats, throws) -> None:
        self._conn.execute(
            "UPDATE retro_players SET first=?, last=?, bats=?, throws=? WHERE id=?",
            (first, last, bats or None, throws or None, self.key(retro_id)),
        )


def _delete_season(conn: sqlite3.Connection, year: int) -> None:
    for table in ("retro_plays", "retro_lineups"):
        conn.execute(
            f"DELETE FROM {table} WHERE game IN "
            "(SELECT id FROM retro_games WHERE season = ?)", (year,)
        )
    conn.execute("DELETE FROM retro_games WHERE season = ?", (year,))


def import_season(conn: sqlite3.Connection, year: int, data: bytes) -> Dict[str, int]:
    """Replace one season from its ZIP bytes; returns row counts.

    Raises:
        RetrosheetImportError: the archive or a CSV has an unexpected shape.
            Nothing is changed in that case.
    """
    create_tables(conn)
    if data[:4] != _ZIP_MAGIC:
        raise RetrosheetImportError(f"{year}: not a ZIP archive")
    with zipfile.ZipFile(io.BytesIO(data)) as zf, conn:
        _delete_season(conn, year)
        players = _Players(conn)
        for row in _Table(zf, "allplayers", ("id", "first", "last", "bat", "throw")):
            players.describe(*row)
        games = _import_games(conn, zf, year, players)
        starters = _import_starters(conn, zf, games, players)
        plays = _import_plays(conn, zf, games, starters, players)
        with_plays = conn.execute(
            "SELECT COUNT(*) FROM retro_games WHERE season=? AND pbp<>'none'", (year,)
        ).fetchone()[0]
    return {"games": len(games), "games_with_plays": with_plays, "plays": plays}


def _forfeit_winner(g: Dict[str, str]) -> Optional[int]:
    """The side a forfeited game was given to, whatever its score: 0 or 1."""
    sides = (g["visteam"], g["hometeam"])
    if not _yes(g["forfeit"]) or g["wteam"] not in sides:
        return None
    return sides.index(g["wteam"])


def _import_games(conn, zf, year: int, players: _Players) -> Dict[str, int]:
    games: Dict[str, int] = {}
    for row in _Table(zf, "gameinfo", _GAME_COLUMNS):
        g = dict(zip(_GAME_COLUMNS, row))
        cursor = conn.execute(
            "INSERT INTO retro_games (gid, season, date, number, vis_team, "
            "home_team, site, gametype, pbp, home_bats_first, uses_dh, innings, "
            "vis_runs, home_runs, daynight, attendance, minutes, temp, sky, "
            "winddir, windspeed, win_pitcher, loss_pitcher, save_pitcher, forfeit_to) "
            f"VALUES ({','.join('?' * 25)})",
            (
                g["gid"], year, int(g["date"]), _int(g["number"]) or 0,
                g["visteam"], g["hometeam"], g["site"], g["gametype"],
                "none",  # upgraded below once the game's plays are seen
                _yes(g["htbf"]), _yes(g["usedh"]), _int(g["innings"]),
                _int(g["vruns"]), _int(g["hruns"]), g["daynight"] or None,
                _int(g["attendance"]) or None, _minutes(g["timeofgame"]),
                _int(g["temp"]) or None, _known(g["sky"]), _known(g["winddir"]),
                _int(g["windspeed"]),
                players.key(g["wp"]), players.key(g["lp"]), players.key(g["save"]),
                _forfeit_winner(g),
            ),
        )
        games[g["gid"]] = cursor.lastrowid
    return games


def _known(value: str) -> Optional[str]:
    return None if value.lower() in ("", "unknown") else value


# side -> kind -> idx -> (player key, position)
_LineupState = Dict[Tuple[int, int, int], Tuple[int, Optional[int]]]


def _import_starters(conn, zf, games, players) -> Dict[int, _LineupState]:
    """Store each side's starting order and fielders; returns them by game."""
    slots = [f"start_l{i}" for i in range(1, 10)]
    fielders = [f"start_f{i}" for i in range(1, 11)]
    starters: Dict[int, _LineupState] = {}
    for row in _Table(
        zf, "teamstats", ("gid", "stattype", "vishome", *slots, *fielders)
    ):
        gid, stattype, vishome = row[:3]
        # teamstats can also carry official/lower-bound variants of a line.
        if stattype not in ("", "value") or gid not in games:
            continue
        game = games[gid]
        side = 1 if vishome.lower().startswith("h") or vishome == "1" else 0
        order, field = row[3:12], row[12:22]
        state = starters.setdefault(game, {})
        for idx, pid in enumerate(order, 1):
            if pid:
                # A pitcher who also bats as the DH appears in both start_f1
                # and start_f10; as a batter he is the DH.
                pos = 10 if field[9] == pid else (
                    field.index(pid) + 1 if pid in field else None
                )
                state[(side, BATTING_SLOT, idx)] = (players.key(pid), pos)
        for idx, pid in enumerate(field[:9], 1):
            if pid:
                state[(side, FIELD_POSITION, idx)] = (players.key(pid), idx)
    conn.executemany(
        "INSERT INTO retro_lineups VALUES (?,0,?,?,?,?,?)",
        (
            (game, side, kind, idx, player, pos)
            for game, state in starters.items()
            for (side, kind, idx), (player, pos) in state.items()
        ),
    )
    return starters


def _import_plays(conn, zf, games, starters, players) -> int:
    col = {name: i for i, name in enumerate(_PLAY_COLUMNS)}
    first_flag = col[_FLAGS[0]]
    seqs: Dict[int, int] = {}
    accounts: Dict[int, str] = {}
    plays: List[tuple] = []
    changes: List[tuple] = []
    total = 0

    def flush() -> None:
        conn.executemany(
            f"INSERT INTO retro_plays VALUES ({','.join('?' * 23)})", plays
        )
        conn.executemany("INSERT INTO retro_lineups VALUES (?,?,?,?,?,?,?)", changes)
        plays.clear()
        changes.clear()

    for row in _Table(zf, "plays", _PLAY_COLUMNS):
        def get(name: str) -> str:
            return row[col[name]]

        game = games.get(get("gid"))
        if game is None:
            raise RetrosheetImportError(f"play for unknown game {get('gid')}")
        seq = seqs[game] = seqs.get(game, 0) + 1
        accounts[game] = get("pbp").lower() or "full"

        # Lineups: record only what differs from the state already stored.
        side = int(get("vis_home"))
        state = starters.setdefault(game, {})
        now: _LineupState = {}
        for i in range(1, 10):
            if get(f"l{i}"):
                now[(side, BATTING_SLOT, i)] = (
                    players.key(get(f"l{i}")), _int(get(f"lf{i}"))
                )
            fielder = get("pitcher") if i == 1 else get(f"f{i}")
            if fielder:
                now[(1 - side, FIELD_POSITION, i)] = (players.key(fielder), i)
        for key, value in now.items():
            if state.get(key) != value:
                state[key] = value
                changes.append((game, seq, *key, *value))

        scored = unearned = 0
        charged = []
        for suffix, bit in _SCORER_BITS:
            if get("run" + suffix):
                scored |= bit
                if _is_set(get("ur" + suffix)):
                    unearned |= bit
                if get("prun" + suffix) not in ("", get("pitcher")):
                    charged.append(f"{bit}:{players.key(get('prun' + suffix))}")
        flags = dict(zip(_FLAGS, row[first_flag:]))
        plays.append((
            game, seq, int(get("inning")), int(get("top_bot")),
            int(get("outs_pre")), int(get("outs_post")),
            players.key(get("batter")), players.key(get("pitcher")),
            *(players.key(get(f"br{b}_pre")) for b in (1, 2, 3)),
            *(players.key(get(f"br{b}_post")) for b in (1, 2, 3)),
            classify_outcome(flags), scored, unearned or None,
            " ".join(charged) or None, _int(get("rbi")) or 0,
            _int(get("balls")), _int(get("strikes")),
            get("pitches") or None, get("event"),
        ))
        total += 1
        if len(plays) >= 5000:
            flush()
    flush()
    conn.executemany(
        "UPDATE retro_games SET pbp=? WHERE id=?",
        ((kind, game) for game, kind in accounts.items()),
    )
    return total


def open_database(path: Path) -> sqlite3.Connection:
    """Open (creating if needed) the Retrosheet games database for writing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    create_tables(conn)
    return conn
