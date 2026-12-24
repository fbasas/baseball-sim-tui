"""Calls a game one moment at a time."""

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from . import checker, fallback
from .facts import render
from .model import ClaudeModel, ModelError
from .store import CommentaryStore
from .styles import PROMPT_VERSION, STYLES, system_prompt

_MAX_OUTAGES = 3  # failed requests in a row before giving up on the model


@dataclass
class Call:
    text: str
    source: str                 # "model", "template" (see Announcer.call)
    saved: bool = False         # True when it came from the store, so it was free
    cost: float = 0.0
    problems: List[List[str]] = field(default_factory=list)  # per rejected try
    rejected: List[str] = field(default_factory=list)  # the text of those tries
    error: Optional[str] = None


class Announcer:
    """The voice for one game. Give it that game's moments in order.

    Each call joins the conversation, which is how the model remembers what it
    has said. ``budget`` caps the dollars spent on this game (an 11-inning game cost
    $0.77 with the default model, so the cap leaves room for a long one). Past it, the
    templates take over. Not safe to share between threads.
    """

    def __init__(
        self, style: str = "storyteller", model: Optional[ClaudeModel] = None,
        store: Optional[CommentaryStore] = None, budget: float = 1.50,
    ):
        self.style = STYLES[style]
        self.model = model or ClaudeModel()
        self.store = store
        self.budget = budget
        self.spent = 0.0
        self._system = system_prompt(self.style)
        self._messages: List[dict] = []
        self._numbers: Set[str] = set()
        self._outages = 0
        self._key = self._hash(
            "", json.dumps([PROMPT_VERSION, self.style.key, self.model.name, self.model.effort])
        )

    @staticmethod
    def _hash(previous: str, text: str) -> str:
        return hashlib.sha256(f"{previous}\n{text}".encode()).hexdigest()

    def call(self, moment: Dict[str, Any]) -> Call:
        """Announce ``moment``. Never raises for model trouble.

        A model call, and a template used because the model got the play wrong
        twice, are saved. A template used because of an outage or the budget is
        not, so a later replay can still get the real call.
        """
        facts = render(moment)
        self._key = self._hash(self._key, facts)
        self._numbers |= checker.numbers_in(facts)

        saved = self.store.get(self._key) if self.store else None
        if saved:
            result = Call(saved[0], saved[1], saved=True)
        else:
            result = self._generate(moment, facts)
            if self.store and not result.error:
                self.store.put(self._key, result.text, result.source)
        self._messages += [
            {"role": "user", "content": facts},
            {"role": "assistant", "content": result.text},
        ]
        return result

    def _generate(self, moment: Dict[str, Any], facts: str) -> Call:
        result = Call("", "template")
        attempt = self._messages + [{"role": "user", "content": facts}]
        for _ in range(2):
            if self._outages >= _MAX_OUTAGES:
                result.error = "model switched off after repeated failures"
                break
            if self.spent >= self.budget:
                result.error = "game budget reached"
                break
            try:
                reply = self.model.reply(self._system, attempt)
            except ModelError as exc:
                self.spent += exc.cost
                result.cost += exc.cost
                self._outages = _MAX_OUTAGES if exc.fatal else self._outages + 1
                result.error = str(exc)
                break
            self._outages = 0
            self.spent += reply.cost
            result.cost += reply.cost
            problems = checker.check(reply.text, moment, self._numbers)
            if not problems:
                result.text, result.source = reply.text, "model"
                return result
            result.problems.append(problems)
            result.rejected.append(reply.text)
            # The rejected try is shown to the model once, then forgotten.
            attempt = attempt + [
                {"role": "assistant", "content": reply.text or "(silence)"},
                {"role": "user", "content": "That call was not accepted. " + " ".join(problems)
                 + " Say the whole call again, corrected. Reply with only the call."},
            ]
        result.text = fallback.call(moment, self._key)
        return result
