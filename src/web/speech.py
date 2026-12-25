"""Speaks calls aloud in the announcer's voice, through ElevenLabs.

The sound is passed on to the browser as it is made, with the moment each word
begins, so that the screen can hold the score back until the voice gives it away.
Nothing is kept: a call is spoken once. Money is spent only here, only for a call
a listener asked to hear, and within a cap for each game and one for each day.
"""

import base64
import http.client
import json
import logging
import os
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

from src.announcer import CommentaryStore
from src.announcer.delivery import script
from src.web.booth import dollars_a_day, safe_to_spend
from src.web.errors import NoSpeech

_log = logging.getLogger(__name__)

# "Ballpark Radio Announcer 1950s", which Fred picked. It was designed from a
# description, imitates nobody and exists only in Fred's ElevenLabs account, so
# another account needs ELEVENLABS_VOICE_ID.
VOICE_ID = "wUpC3t4TQT2YF4946CVl"
MODEL = "eleven_v4"
PRICE = 0.08 / 1000   # dollars a character, marks included; list price on 2026-12-24
GAME_CAP = 4.00       # dollars; a nine-inning game is about 25,000 characters, or $2
DAILY_CAP = 6.00      # dollars over all games, unless SPEECH_DAILY_CAP says otherwise
RATE = 24000          # samples a second, 16-bit mono
_TIMEOUT = 20         # seconds without hearing anything
_REACH = 40           # how far ahead to look for a word before giving up on timing


def _key() -> str:
    """Without line breaks, which would put it in an error message and so in the log."""
    return "".join(os.environ.get("ELEVENLABS_API_KEY", "").split())


def configured() -> bool:
    return safe_to_spend() and bool(_key())


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never carry the key to another address."""

    def redirect_request(self, *_):
        return None


def elevenlabs(text: str) -> Iterator[dict]:
    """Yield {audio_base64, alignment} as the service makes them."""
    voice = os.environ.get("ELEVENLABS_VOICE_ID", "").strip() or VOICE_ID
    request = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice}/stream/with-timestamps"
        f"?output_format=pcm_{RATE}",
        json.dumps({
            "text": text, "model_id": MODEL,
            "voice_settings": {"stability": 0.0, "similarity_boost": 0.75},  # the most expressive
        }).encode(),
        {"xi-api-key": _key(), "Content-Type": "application/json"},
    )
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=_TIMEOUT) as reply:
        for line in reply:
            if line.strip():
                yield json.loads(line)


class WordClock:
    """Finds when each word begins, from the times the service gives for letters.

    It counts them from the start of the line, not of the chunk (heard 2026-12-24).
    """

    def __init__(self, words: List[str]) -> None:
        self._words = words
        self._letters = ""
        self._times: List[float] = []
        self._at = 0          # where in _letters to look for the next word
        self._found = 0
        self._in_mark = False

    @property
    def cut_off(self) -> bool:
        """Whether the last word is missing. Without any letters there is no telling."""
        last = self._words[-1] if self._words else ""
        return bool(self._letters) and last not in self._letters[-len(last) - _REACH:]

    def hear(self, alignment: Optional[dict]) -> List[float]:
        """The words that can now be placed, in order, in seconds from the start."""
        if alignment:
            for letter, start in zip(alignment["characters"], alignment["character_start_times_seconds"]):
                if letter == "[":
                    self._in_mark = True
                if not self._in_mark:
                    self._letters += letter
                    self._times.append(start)
                if letter == "]":
                    self._in_mark = False
        begun = []
        while self._found < len(self._words):
            word = self._words[self._found]
            at = self._letters.find(word, self._at, self._at + len(word) + _REACH)
            if at < 0:
                break
            begun.append(round(self._times[at], 3))
            self._at = at + len(word)
            self._found += 1
        return begun


class Speech:
    """``send(text)`` yields the service's chunks; None turns the voice off."""

    def __init__(
        self, spending: Path, send: Optional[Callable[[str], Iterator[dict]]] = None,
        *, game_cap: float = GAME_CAP, cap_a_day: float = DAILY_CAP,
    ) -> None:
        self._send = send
        self._game_cap = game_cap
        self._spending = CommentaryStore(spending, daily_cap=cap_a_day) if send else None

    @classmethod
    def from_environment(cls, spending: Path) -> "Speech":
        return cls(spending, elevenlabs if configured() else None,
                   cap_a_day=dollars_a_day("SPEECH_DAILY_CAP", DAILY_CAP))

    @property
    def open(self) -> bool:
        return self._send is not None

    def close(self) -> None:
        if self._spending:
            self._spending.close()

    def speak(self, game: str, text: str, marks: Dict[int, str]) -> Iterator[dict]:
        """Yield {audio, words}: sound, and when the next words begin; then {done}.

        Raises ``NoSpeech`` if it can't begin. Trouble later ends it without {done}.
        """
        if not self._send:
            raise NoSpeech("The announcer's voice isn't set up on this server.")
        said, words = script(text, marks)
        cost = len(said) * PRICE
        try:
            paid = self._spending.reserve(game, cost, self._game_cap)
        except sqlite3.Error as exc:  # cannot count it, so do not spend it
            _log.warning("Speech spending could not be recorded: %s", exc)
            raise NoSpeech("The announcer's voice isn't available right now.") from exc
        if paid is None:
            raise NoSpeech("The announcer's voice has reached its spending limit.")
        clock, begun, heard, odd = WordClock(words), [], False, b""
        try:
            for chunk in self._send(said):
                if "audio_base64" not in chunk:
                    raise ValueError(f"no sound in {str(chunk)[:300]}")
                audio = odd + base64.b64decode(chunk.get("audio_base64") or "")
                whole = len(audio) // 2 * 2
                begun += clock.hear(chunk.get("alignment"))
                audio, odd = audio[:whole], audio[whole:]
                if audio:
                    heard = True
                    yield {"audio": base64.b64encode(audio).decode(), "words": begun}
                    begun = []
            if not heard or clock.cut_off:
                raise ValueError("the reply ended early")
        except (OSError, http.client.HTTPException, ValueError, LookupError, TypeError, AttributeError) as exc:
            _log.warning("The announcer's voice failed on game %s: %s", game, _reason(exc))
            if heard:
                return
            if isinstance(exc, urllib.error.HTTPError):  # refused, so not charged
                self._refund(paid)
            raise NoSpeech("The announcer's voice can't be reached.") from exc
        if begun:
            yield {"audio": "", "words": begun}
        yield {"done": True}

    def _refund(self, paid: int) -> None:
        try:
            self._spending.settle(paid, 0.0)
        except sqlite3.Error as exc:  # the higher figure stands
            _log.warning("Could not settle speech spending: %s", exc)


def _reason(exc: Exception) -> str:
    """For the server's log. The service explains itself in the body."""
    if isinstance(exc, urllib.error.HTTPError):
        try:
            return f"{exc} {exc.read(500).decode(errors='replace')}"
        except OSError:
            pass
    return f"{type(exc).__name__}: {exc}"
