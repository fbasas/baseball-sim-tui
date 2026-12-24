"""Saves finished calls so that replaying a game costs nothing, and records
what each game has spent so that its cap holds however often it is opened.

One SQLite file. Keys come from ``Announcer`` and cover the prompt,
checker, model, style and every fact so far, so a saved call is reused only for
the identical game told the identical way.
"""

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple, Union

DEFAULT_PATH = Path(__file__).parents[2] / "data" / "commentary.sqlite"


class CommentaryStore:
    """``daily_cap`` limits the dollars spent through this file per UTC day, over
    all games. A server that strangers can reach should set it."""

    def __init__(self, path: Union[str, Path] = DEFAULT_PATH, daily_cap: Optional[float] = None):
        self.daily_cap = daily_cap
        self._making: Dict[str, List] = {}  # key -> [lock, how many hold or want it]
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # A web server may call from worker threads, so guard one connection.
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS calls ("
            "key TEXT PRIMARY KEY, text TEXT NOT NULL, source TEXT NOT NULL, "
            "created TEXT DEFAULT CURRENT_TIMESTAMP)"
        )
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS spending ("
            "id INTEGER PRIMARY KEY, game TEXT NOT NULL, dollars REAL NOT NULL, "
            "day TEXT NOT NULL DEFAULT CURRENT_DATE)"
        )
        self._db.execute("CREATE INDEX IF NOT EXISTS spending_game ON spending (game)")
        self._db.commit()

    def get(self, key: str) -> Optional[Tuple[str, str]]:
        """Return (text, source), or None if this call was never saved."""
        with self._lock:
            return self._db.execute(
                "SELECT text, source FROM calls WHERE key = ?", (key,)
            ).fetchone()

    def put(self, key: str, text: str, source: str) -> None:
        with self._lock:
            with self._db:  # commits, or rolls back on an error
                self._db.execute(
                    "INSERT OR REPLACE INTO calls (key, text, source) VALUES (?, ?, ?)",
                    (key, text, source),
                )

    @contextmanager
    def making(self, key: str) -> Iterator[None]:
        """Hold ``key`` while generating it, so that two listeners reaching the
        same moment pay once. Covers the threads of one process."""
        with self._lock:
            entry = self._making.setdefault(key, [threading.Lock(), 0])
            entry[1] += 1
        try:
            with entry[0]:
                yield
        finally:
            with self._lock:
                entry[1] -= 1
                if not entry[1]:
                    del self._making[key]

    def spent(self, game: str) -> float:
        with self._lock:
            return self._sum("game = ?", game)

    def _sum(self, where: str, *values) -> float:
        return self._db.execute(
            f"SELECT COALESCE(SUM(dollars), 0) FROM spending WHERE {where}", values
        ).fetchone()[0]

    def reserve(self, game: str, dollars: float, cap: float) -> Optional[int]:
        """Set aside the most a request can cost. None means a cap forbids it.

        Reserving first keeps the caps true when several requests run at once,
        and a crash before ``settle`` leaves the higher figure standing.
        """
        with self._lock:
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                if self._sum("game = ?", game) + dollars > cap:
                    return None
                if self.daily_cap is not None and \
                        self._sum("day = CURRENT_DATE") + dollars > self.daily_cap:
                    return None
                return self._db.execute(
                    "INSERT INTO spending (game, dollars) VALUES (?, ?)", (game, dollars)
                ).lastrowid

    def settle(self, reservation: int, dollars: float) -> None:
        """Replace a reservation with what the request really cost."""
        with self._lock:
            with self._db:
                self._db.execute(
                    "UPDATE spending SET dollars = ? WHERE id = ?", (dollars, reservation))

    def close(self) -> None:
        with self._lock:
            self._db.close()
