"""AI radio announcer: turns a simulated game into spoken-style commentary.

Flow: ``GameReporter`` (facts.py) watches a game and writes one *moment* per
thing worth saying. ``Announcer`` (announcer.py) asks a model to call each
moment, checks the call against the facts (checker.py), saves it (store.py),
and falls back to the templates in ``src/game/narrative.py`` when the model is
unavailable or keeps getting the play wrong.
"""

from .announcer import Announcer, Call, Outages
from .facts import GameReporter
from .store import CommentaryStore
from .styles import STYLES

__all__ = ["Announcer", "Call", "CommentaryStore", "GameReporter", "Outages", "STYLES"]
