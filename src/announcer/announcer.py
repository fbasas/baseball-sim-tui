"""Calls a game one moment at a time."""

import hashlib
import json
import logging
import sqlite3
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from . import checker, delivery, fallback
from .facts import render
from .model import ClaudeModel, ModelError, Reply
from .store import CommentaryStore
from .styles import STYLES, system_prompt

_log = logging.getLogger(__name__)

_MAX_OUTAGES = 3       # failed requests in a row before resting the model
_REST = 30             # seconds, doubled each time it fails again
_LONGEST_REST = 600    # also the rest after an error that will not mend itself


class _NotAsked(Exception):
    """No request was sent."""


class Outages:
    """Stops asking a model that keeps failing, and tries it again later.

    Share one between the games of a server, since they share the model.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._until = 0.0

    def resting(self) -> bool:
        with self._lock:
            return self._clock() < self._until

    def failed(self, fatal: bool) -> None:
        with self._lock:
            self._failures += 1
            if fatal:
                rest = _LONGEST_REST
            elif self._failures >= _MAX_OUTAGES:
                rest = min(_LONGEST_REST, _REST * 2 ** (self._failures - _MAX_OUTAGES))
            else:
                return
            self._until = self._clock() + rest

    def answered(self) -> None:
        with self._lock:
            self._failures = 0


@dataclass
class Call:
    """One line of commentary. ``text`` is for listeners; ``problems``, ``rejected``
    and ``error`` are for logs, so do not send those to a browser."""

    text: str
    source: str                 # "model", "template" (see Announcer.call)
    saved: bool = False         # True when it came from the store, so it was free
    cost: float = 0.0
    problems: List[List[str]] = field(default_factory=list)  # per rejected try
    rejected: List[str] = field(default_factory=list)  # the text of those tries
    error: Optional[str] = None
    over_budget: bool = False
    marked: str = ""  # the text with its delivery marks, for ``recall`` and the voice


class Announcer:
    """The voice for one game. Give it that game's moments in order.

    Each call joins the conversation, which is how the model remembers what it
    has said. ``game`` names the game being called, and is needed with a store:
    the store adds up spending under it, so ``budget`` holds however many times or
    by however many listeners the game is opened. Without a store the cap covers
    this object alone.

    With ``spoken``, the model also marks how each part should be said: see
    ``delivery``.

    ``budget`` caps the dollars spent on this game (an 11-inning game cost
    $0.77 with the default model, so the cap leaves room for a long one). Past it,
    the templates take over. A request is sent only if its worst case still fits.
    Not safe to share between threads.
    """

    def __init__(
        self, style: str = "storyteller", model: Optional[ClaudeModel] = None,
        store: Optional[CommentaryStore] = None, budget: float = 1.50,
        game: Optional[str] = None, outages: Optional[Outages] = None, spoken: bool = False,
    ):
        if store and not game:
            raise ValueError("Give the game a name, so that its spending can be added up.")
        self.style = STYLES[style]
        self.model = model or ClaudeModel()
        self.store = store
        self.game = game
        self.budget = budget
        self.spent = 0.0  # by this object
        self._system = system_prompt(self.style, spoken)
        self._messages: List[dict] = []
        self._known = checker.Known()
        self._outages = outages or Outages()
        self._key = self._hash(
            "", json.dumps([self._system, checker.CHECKER_VERSION, self.model.name, self.model.effort])
        )

    @staticmethod
    def _hash(previous: str, text: str) -> str:
        return hashlib.sha256(f"{previous}\n{text}".encode()).hexdigest()

    def recall(self, moment: Dict[str, Any], text: str) -> None:
        """Take up a moment already announced as ``text``, marks and all, at no cost.

        A server rebuilds the announcer this way for each new play. Also use it
        for plays that are to be remembered but not called by the model.
        """
        self._hear(moment)
        self._remember(render(moment), text)

    def _hear(self, moment: Dict[str, Any]) -> None:
        self._key = self._hash(self._key, render(moment))
        self._known.add(moment)

    def _remember(self, facts: str, text: str) -> None:
        self._messages += [
            {"role": "user", "content": facts}, {"role": "assistant", "content": text},
        ]

    def call(self, moment: Dict[str, Any], backup: Optional[str] = None) -> Call:
        """Announce ``moment``, with ``backup`` as the line if the model gives none.
        Never raises for trouble with the model or the store.

        A model call, and a template used because the model got the play wrong
        twice, are saved. A template used because of an outage or the budget is
        not, so a later replay can still get the real call.
        """
        facts = render(moment)
        self._hear(moment)

        result = self._saved()
        if not result:
            with self.store.making(self._key) if self.store else nullcontext():
                # Another listener may have made it while this one waited.
                result = self._saved()
                if not result:
                    result = self._generate(moment, facts, backup)
                    if not result.error:
                        self._save(result)
        result.marked = result.marked or result.text
        self._remember(facts, result.marked)
        return result

    def _saved(self) -> Optional[Call]:
        try:
            row = self.store.get(self._key) if self.store else None
        except sqlite3.Error as exc:
            _log.warning("Could not read saved commentary: %s", exc)
            return None
        return Call(delivery.split(row[0])[0], row[1], saved=True, marked=row[0]) if row else None

    def _save(self, call: Call) -> None:
        try:
            if self.store:
                self.store.put(self._key, call.marked or call.text, call.source)
        except sqlite3.Error as exc:
            _log.warning("Could not save commentary: %s", exc)

    def _ask(self, attempt: List[dict]) -> Reply:
        """One request, paid for within the caps."""
        most = self.model.ceiling(self._system, attempt)
        reservation = None
        if self.store:
            try:
                reservation = self.store.reserve(self.game, most, self.budget)
            except sqlite3.Error as exc:  # cannot count it, so do not spend it
                raise _NotAsked(f"spending could not be recorded: {exc}") from exc
        if reservation is None and (self.store or self.spent + most > self.budget):
            raise _NotAsked("budget reached")
        cost = most
        try:
            reply = self.model.reply(self._system, attempt)
            cost = reply.cost
            return reply
        except ModelError as exc:
            cost = exc.cost
            raise
        finally:
            self.spent += cost
            if reservation is not None:
                try:
                    self.store.settle(reservation, cost)
                except sqlite3.Error as exc:  # the higher, reserved figure stands
                    _log.warning("Could not settle spending: %s", exc)

    def _generate(self, moment: Dict[str, Any], facts: str, backup: Optional[str]) -> Call:
        result = Call("", "template")
        attempt = self._messages + [{"role": "user", "content": facts}]
        for _ in range(2):
            if self._outages.resting():
                result.error = "the model is resting after repeated failures"
                break
            try:
                reply = self._ask(attempt)
            except _NotAsked as exc:
                result.error, result.over_budget = str(exc), True
                break
            except ModelError as exc:
                result.cost += exc.cost
                self._outages.failed(exc.fatal)
                result.error = str(exc)
                break
            self._outages.answered()
            result.cost += reply.cost
            text = delivery.split(reply.text)[0]
            problems = checker.check(text, moment, self._known)
            if not problems:
                result.text, result.marked, result.source = text, reply.text, "model"
                return result
            result.problems.append(problems)
            result.rejected.append(reply.text)
            # The rejected try is shown to the model once, then forgotten.
            attempt = attempt + [
                {"role": "assistant", "content": reply.text or "(silence)"},
                {"role": "user", "content": "That call was not accepted. " + " ".join(problems)
                 + " Say the whole call again in your own voice. Change what is wrong, keep what was good, "
                 "and do not copy the wording of this note. Reply with only the call."},
            ]
        result.text = backup or fallback.call(moment, self._key)
        return result
