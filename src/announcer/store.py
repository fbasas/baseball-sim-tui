"""Saves finished calls so that replaying a game costs nothing.

One SQLite file, one table. Keys come from ``Announcer`` and cover the prompt
version, model, style and every fact so far, so a saved call is reused only for
the identical game told the identical way.
"""

import sqlite3
import threading
from pathlib import Path
from typing import Optional, Tuple, Union

DEFAULT_PATH = Path(__file__).parents[2] / "data" / "commentary.sqlite"


class CommentaryStore:
    def __init__(self, path: Union[str, Path] = DEFAULT_PATH):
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
        self._db.commit()

    def get(self, key: str) -> Optional[Tuple[str, str]]:
        """Return (text, source), or None if this call was never saved."""
        with self._lock:
            return self._db.execute(
                "SELECT text, source FROM calls WHERE key = ?", (key,)
            ).fetchone()

    def put(self, key: str, text: str, source: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO calls (key, text, source) VALUES (?, ?, ?)",
                (key, text, source),
            )
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()
