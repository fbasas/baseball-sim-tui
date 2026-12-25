"""The words the broadcast uses.

``WebGame`` reports what happened as structured events and asks an announcer for
the text. This one uses the engine's built-in templates. The AI announcer works
differently: see ``src/web/booth.py``.
"""

from typing import Protocol

from src.game.narrative import (
    NarrativeContext,
    generate_pinch_hitter_text,
    generate_play_text,
    generate_steal_text,
    generate_substitution_text,
)
from src.simulation.engine import AtBatResult

_NUMBERS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
_ORDINALS = {1: "st", 2: "nd", 3: "rd"}


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else _ORDINALS.get(n % 10, "th")
    return f"{n}{suffix}"


def _count(n: int, noun: str) -> str:
    word = _NUMBERS[n] if n < len(_NUMBERS) else str(n)
    return f"{word} {noun}{'' if n == 1 else 's'}"


class Announcer(Protocol):
    def opening(self, away: str, home: str, away_pitcher: str, home_pitcher: str) -> str: ...
    def play(self, result: AtBatResult, ctx: NarrativeContext) -> str: ...
    def steal(self, runner: str, base: str, safe: bool, ends_half: bool) -> str: ...
    def pitching_change(self, old: str, new: str, team: str) -> str: ...
    def pinch_hitter(self, new: str, old: str, team: str) -> str: ...
    def half_over(self, facts: dict) -> str: ...
    def final(self, facts: dict) -> str: ...


class TemplateAnnouncer:
    """Canned play-by-play from ``src.game.narrative``; costs nothing to run."""

    def opening(self, away: str, home: str, away_pitcher: str, home_pitcher: str) -> str:
        return (
            f"Hello again, everybody. It's the {away} visiting the {home}. "
            f"{away_pitcher} goes for the visitors, {home_pitcher} for the home side."
        )

    def play(self, result: AtBatResult, ctx: NarrativeContext) -> str:
        return generate_play_text(result, ctx)

    def steal(self, runner: str, base: str, safe: bool, ends_half: bool) -> str:
        return generate_steal_text(runner, base, safe, ends_half)

    def pitching_change(self, old: str, new: str, team: str) -> str:
        return generate_substitution_text(old, new, team)

    def pinch_hitter(self, new: str, old: str, team: str) -> str:
        return generate_pinch_hitter_text(new, old, team)

    def half_over(self, facts: dict) -> str:
        line = ", ".join([
            _count(facts["runs"], "run"),
            _count(facts["hits"], "hit"),
            _count(facts["errors"], "error"),
            f"{_NUMBERS[facts['left_on']] if facts['left_on'] else 'none'} left on",
        ])
        where = "Middle" if facts["half"] == "top" else "End"
        return (
            f"{line[0].upper()}{line[1:]}. {where} of the {ordinal(facts['inning'])}: "
            f"{facts['away']} {facts['away_score']}, {facts['home']} {facts['home_score']}."
        )

    def final(self, facts: dict) -> str:
        extra = f" in {facts['innings']} innings" if facts["innings"] > 9 else ""
        return (
            f"And that's the ballgame. {facts['winner']} {facts['winner_score']}, "
            f"{facts['loser']} {facts['loser_score']}{extra}."
        )
