"""Template commentary, used when the model is unavailable or keeps erring."""

import random
from typing import Any, Dict

from src.announcer import checker
from src.announcer.facts import _score, ordinal
from src.game import narrative
from src.simulation.outcomes import AtBatOutcome

Moment = Dict[str, Any]


def _plain(m: Moment) -> str:
    text = m["what"]
    if m["scored"]:
        text += f" {' and '.join(m['scored'])} scored." if len(m["scored"]) < 3 else f" {m['runs']} runs scored."
        text += f" {_score(m['teams'], m['score_after'])}."
    if m["game_over"]:
        text += " The game is over."
    return text


def call(m: Moment, seed: str) -> str:
    """A line for ``m`` that passes the checker.

    The templates often name a field or fielder, or claim a run, that the game
    does not support, so each is checked and a plain sentence is the last resort.
    ``seed`` makes the choice repeatable for a given game.
    """
    rng = random.Random(seed)
    if m["kind"] == "intro":
        away, home = m["cast"]["away"], m["cast"]["home"]
        where = f" at {m['park']}" if m["park"] else ""
        return f"Good day, everyone. The {away['year']} {away['team']} meet the {home['year']} {home['team']}{where}."
    if m["kind"] == "signoff":
        return f"The final: {_score(m['teams'], m['score'])}. Good night, everyone."
    if m["kind"] == "substitution":
        if m["sub"] == "pitching_change":
            return f"Pitching change for {m['team']}: {m['in']} comes in for {m['out']}."
        return f"{m['in']} will bat for {m['out']}."

    options = list(narrative._TEMPLATES.get(AtBatOutcome[m["outcome"]], []))
    rng.shuffle(options)
    for option in options:
        text = option.format(batter=m["batter"], pitcher=m["pitcher"])
        if m["runs"]:
            text += f" {_score(m['teams'], m['score_after'])}."
        if m["game_over"]:
            text += f" The game is over in the {ordinal(m['inning'])}."
        if not checker.check(text, m, checker.numbers_in(text)):
            return text
    return _plain(m)
