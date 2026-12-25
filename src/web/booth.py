"""The booth: has the AI announcer call plays, behind the scenes.

``WebGame`` writes a canned line for every play at once. When a listener has
turned an AI voice on, the play's facts are saved too, as a *call* waiting to be
made. A worker here makes a game's calls one at a time and in order, outside the
service's lock, and saves each one; the browser asks for them and swaps the
words in. A call that waits through a restart is made when the browser next asks.

Money is spent only here, only for plays a listener asked for, and within a cap
for each game and one for each day.
"""

import functools
import importlib.util
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Optional

from src.announcer import STYLES, Announcer, CommentaryStore, Outages
from src.announcer.delivery import split
from src.announcer.model import ClaudeModel
from src.web.store import Store

_log = logging.getLogger(__name__)

GAME_CAP = 1.50   # dollars; a nine-inning game with 23 runs cost $1.03
DAILY_CAP = 5.00  # dollars over all games, unless ANNOUNCER_DAILY_CAP says otherwise
_WORKERS = 4      # games that can be called at the same moment

# A gap that nearly outlives the model's five-minute cache.
_SLOW_SECONDS = 240


def safe_to_spend() -> bool:
    """Not on a Railway server that anyone can open."""
    on_railway = any(name.startswith("RAILWAY_") for name in os.environ)
    return not on_railway or bool(os.environ.get("APP_PASSWORD", "").strip())


def configured() -> bool:
    """Whether this server has what the AI announcer needs.

    Only ANNOUNCER_API_KEY counts, never a key meant for another tool, and never
    on a Railway server that anyone can open.
    """
    return safe_to_spend() and bool(os.environ.get("ANNOUNCER_API_KEY")) and \
        importlib.util.find_spec("anthropic") is not None


def dollars_a_day(setting: str, default: float) -> float:
    text = os.environ.get(setting, "").strip()
    if not text:
        return default
    try:
        cap = float(text)
    except ValueError:
        cap = -1.0
    if not 0 <= cap < float("inf"):
        raise RuntimeError(f"{setting} must be a number of dollars, such as 5.")
    return cap


def daily_cap() -> float:
    return dollars_a_day("ANNOUNCER_DAILY_CAP", DAILY_CAP)


class Booth:
    """``make_model(slow_game)`` returns the model; None turns the booth off."""

    def __init__(
        self, store: Store, commentary: Path, make_model: Optional[Callable] = None,
        *, game_cap: float = GAME_CAP, cap_a_day: float = DAILY_CAP,
    ) -> None:
        self.spoken = False  # whether calls should be marked for a voice to say
        self._games = store
        self._make_model = make_model
        self._game_cap = game_cap
        self._saved = CommentaryStore(commentary, daily_cap=cap_a_day) if make_model else None
        self._outages = Outages()
        self._lock = threading.Lock()
        self._busy: Dict[str, bool] = {}  # game id -> whether more came in meanwhile
        self._closing = False
        self._pool = ThreadPoolExecutor(_WORKERS, thread_name_prefix="booth")

    @classmethod
    def from_environment(cls, store: Store, commentary: Path) -> "Booth":
        on = configured()
        if os.environ.get("ANNOUNCER_API_KEY") and not on:
            _log.warning("ANNOUNCER_API_KEY is set, but the AI announcer is off: it needs the "
                         "anthropic package and, on Railway, APP_PASSWORD.")
        # One of each kind for all games, so that its connection stays open.
        make_model = functools.lru_cache(lambda slow: ClaudeModel(slow_game=slow)) \
            if on else None
        return cls(store, commentary, make_model, cap_a_day=daily_cap())

    @property
    def open(self) -> bool:
        return self._make_model is not None

    def voices(self) -> list:
        """What the listener can choose from."""
        if not self.open:
            return []
        return [{"key": s.key, "name": s.label, "about": s.blurb} for s in STYLES.values()]

    def wake(self, game_id: str) -> None:
        """Start on a game's waiting calls, unless someone already is."""
        with self._lock:
            if self._closing or not self.open:
                return
            if game_id in self._busy:
                self._busy[game_id] = True
                return
            self._busy[game_id] = False
            self._pool.submit(self._work, game_id)

    def close(self) -> None:
        """Let calls in progress finish, so that what they cost is recorded."""
        with self._lock:
            self._closing = True
        self._pool.shutdown(wait=True)
        if self._saved:
            self._saved.close()

    def _work(self, game_id: str) -> None:
        while True:
            try:
                self._call_waiting(game_id)
            except Exception:  # a worker that dies must not leave the game stuck
                _log.exception("The announcer stopped on game %s", game_id)
                self._give_up(game_id)
            with self._lock:
                if self._closing or not self._busy[game_id]:
                    del self._busy[game_id]
                    return
                self._busy[game_id] = False

    def _give_up(self, game_id: str) -> None:
        try:
            with self._games.session() as db:
                db.drop_waiting_calls(game_id, "trouble")
        except Exception:
            _log.exception("Could not release the calls of game %s", game_id)

    def _call_waiting(self, game_id: str) -> None:
        with self._games.session() as db:
            calls = db.announcer_calls(game_id)
        if not any(c["state"] == "waiting" for c in calls):
            return
        announcer = Announcer(
            calls[0]["style"], self._make_model(_is_slow(calls)), self._saved,
            self._game_cap, game=game_id, outages=self._outages, spoken=self.spoken,
        )
        for call in calls:
            if call["state"] != "waiting":
                # Marks would teach a model that wasn't asked for them to write them.
                announcer.recall(call["moment"], call["text"] if self.spoken else split(call["text"])[0])
                continue
            if self._closing:
                return
            made = announcer.call(call["moment"], backup=call["text"])
            if made.error:
                _log.warning("Game %s, entry %s: %s", game_id, call["entry"], made.error)
            for text, problems in zip(made.rejected, made.problems):
                _log.warning("Game %s, entry %s: rejected %r because %s",
                             game_id, call["entry"], text, problems)
            state = "over_budget" if made.over_budget else "trouble" if made.error \
                else "ai" if made.source == "model" else "canned"
            with self._games.session() as db:
                if not db.finish_call(game_id, call["entry"], made.marked, state):
                    return  # deleted or turned off meanwhile


def _is_slow(calls: list) -> bool:
    """Whether this game has already paused for longer than the cache lasts."""
    times = [datetime.fromisoformat(c["asked_at"]) for c in calls]
    return any((b - a).total_seconds() > _SLOW_SECONDS for a, b in zip(times, times[1:]))
