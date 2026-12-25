"""SQLite storage for games and seasons.

One small file, separate from the read-only Lahman database, so it can sit on a
volume by itself. Each row keeps a JSON document plus the few columns the list
screens need. Nothing is cached in memory: the server can stop between any two
requests without losing a play.
"""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from src.announcer.delivery import split
from src.announcer.reveal import told_after
from src.web.errors import NotFound

_NO_GAME = "That game doesn't exist. It may have been deleted."

_SCHEMA = """
CREATE TABLE IF NOT EXISTS seasons (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    status TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    doc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS games (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    finished INTEGER NOT NULL,
    season_id TEXT REFERENCES seasons(id) ON DELETE CASCADE,
    updated_at TEXT NOT NULL,
    doc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS games_season ON games(season_id, finished);
CREATE TABLE IF NOT EXISTS calls (
    game_id TEXT NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    entry INTEGER NOT NULL,   -- index in the game's log
    style TEXT NOT NULL,
    opening INTEGER NOT NULL, -- 1 where an announcer takes the microphone
    moment TEXT NOT NULL,     -- the facts, as JSON
    text TEXT NOT NULL,       -- the canned line until the call is made; may hold delivery marks
    state TEXT NOT NULL,      -- waiting, ai, canned, over_budget, trouble or off
    asked_at TEXT NOT NULL,
    PRIMARY KEY (game_id, entry)
);
"""


_NO_SEASON = "That season doesn't exist. It may have been deleted."


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    """Opens a connection per unit of work; ``session()`` is one transaction."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self.session() as db:
            db.conn.executescript(_SCHEMA)

    @contextmanager
    def session(self) -> Iterator["StoreSession"]:
        conn = sqlite3.connect(self._path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield StoreSession(conn)
        finally:
            conn.close()


class StoreSession:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    # --- Games ---------------------------------------------------------------

    def put_game(
        self,
        game_id: str,
        doc: dict,
        *,
        label: str,
        finished: bool,
        season_id: Optional[str] = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO games (id, label, finished, season_id, updated_at, doc) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "label = excluded.label, finished = excluded.finished, "
            "updated_at = excluded.updated_at, doc = excluded.doc",
            (game_id, label, int(finished), season_id, _now(), json.dumps(doc)),
        )

    def require_game(self, game_id: str) -> None:
        if not self.conn.execute("SELECT 1 FROM games WHERE id = ?", (game_id,)).fetchone():
            raise NotFound(_NO_GAME)

    def get_game(self, game_id: str) -> dict:
        row = self.conn.execute(
            "SELECT doc FROM games WHERE id = ?", (game_id,)
        ).fetchone()
        if row is None:
            raise NotFound(_NO_GAME)
        return json.loads(row["doc"])

    def list_games(self) -> List[dict]:
        """Games for the front page: single games, and league games in progress."""
        return self._games("season_id IS NULL OR finished = 0")

    def season_games(self, season_id: str) -> List[dict]:
        """The games of one season that were played in the browser."""
        return self._games("season_id = ?", season_id)

    def _games(self, where: str, *values) -> List[dict]:
        rows = self.conn.execute(
            "SELECT id, label, finished, season_id, updated_at FROM games "
            f"WHERE {where} ORDER BY updated_at DESC, rowid DESC",
            values,
        )
        return [{**dict(row), "finished": bool(row["finished"])} for row in rows]

    def count_single_games(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM games WHERE season_id IS NULL"
        ).fetchone()[0]

    def open_season_game(self, season_id: str) -> Optional[str]:
        """The id of the season's game in progress, if there is one."""
        row = self.conn.execute(
            "SELECT id FROM games WHERE season_id = ? AND finished = 0", (season_id,)
        ).fetchone()
        return row["id"] if row else None

    def delete_game(self, game_id: str) -> None:
        self.conn.execute("DELETE FROM games WHERE id = ?", (game_id,))

    # --- The AI announcer's calls ----------------------------------------------

    def add_call(
        self, game_id: str, entry: int, style: str, moment: dict, text: str, state: str
    ) -> None:
        self.conn.execute(
            "INSERT INTO calls (game_id, entry, style, opening, moment, text, state, asked_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (game_id, entry, style, int(moment["kind"] == "intro"),
             json.dumps(moment), text, state, _now()),
        )

    def announcer_calls(self, game_id: str) -> List[dict]:
        """In order, everything since the present announcer took over."""
        rows = self.conn.execute(
            "SELECT entry, style, moment, text, state, asked_at FROM calls "
            "WHERE game_id = ? AND entry >= "
            "(SELECT MAX(entry) FROM calls WHERE game_id = ? AND opening) ORDER BY entry",
            (game_id, game_id),
        )
        return [{**dict(row), "moment": json.loads(row["moment"])} for row in rows]

    def call_texts(self, game_id: str, since: int = 0) -> Dict[int, dict]:
        """What the listener needs of each call, by log entry."""
        rows = self.conn.execute(
            "SELECT entry, moment, text, state FROM calls WHERE game_id = ? AND entry >= ? "
            "ORDER BY entry", (game_id, since),
        )
        texts = {}
        for row in rows:
            text, _ = split(row["text"])
            texts[row["entry"]] = {
                "text": text, "state": row["state"],
                "told": told_after(text, json.loads(row["moment"])),
            }
        return texts

    def call_marks(self, game_id: str, entry: int) -> Dict[int, str]:
        """How to say a call: see ``delivery``. Empty when nobody has marked it."""
        row = self.conn.execute(
            "SELECT text FROM calls WHERE game_id = ? AND entry = ?", (game_id, entry)
        ).fetchone()
        return split(row["text"])[1] if row else {}

    def finish_call(self, game_id: str, entry: int, text: str, state: str) -> bool:
        """Save a call, unless it is no longer wanted."""
        return self.conn.execute(
            "UPDATE calls SET text = ?, state = ? "
            "WHERE game_id = ? AND entry = ? AND state = 'waiting'",
            (text, state, game_id, entry),
        ).rowcount > 0

    def drop_waiting_calls(self, game_id: str, state: str) -> None:
        """Leave the canned line on every call not made yet."""
        self.conn.execute(
            "UPDATE calls SET state = ? WHERE game_id = ? AND state = 'waiting'",
            (state, game_id),
        )

    # --- Seasons -------------------------------------------------------------

    def put_season(self, season_id: str, doc: dict, *, label: str, status: str) -> None:
        self.conn.execute(
            "INSERT INTO seasons (id, label, status, updated_at, doc) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "label = excluded.label, status = excluded.status, "
            "updated_at = excluded.updated_at, doc = excluded.doc",
            (season_id, label, status, _now(), json.dumps(doc)),
        )

    def get_season(self, season_id: str) -> dict:
        row = self.conn.execute(
            "SELECT label, doc FROM seasons WHERE id = ?", (season_id,)
        ).fetchone()
        if row is None:
            raise NotFound(_NO_SEASON)
        return {"label": row["label"], "doc": json.loads(row["doc"])}

    def season_text(self, season_id: str) -> str:
        """The stored document as is, to tell whether it has changed."""
        row = self.conn.execute(
            "SELECT doc FROM seasons WHERE id = ?", (season_id,)
        ).fetchone()
        if row is None:
            raise NotFound(_NO_SEASON)
        return row["doc"]

    def count_seasons(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM seasons").fetchone()[0]

    def list_seasons(self) -> List[dict]:
        rows = self.conn.execute(
            "SELECT id, label, status, updated_at FROM seasons "
            "ORDER BY updated_at DESC, rowid DESC"
        )
        return [dict(row) for row in rows]

    def delete_season(self, season_id: str) -> None:
        self.conn.execute("DELETE FROM seasons WHERE id = ?", (season_id,))
