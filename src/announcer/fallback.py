"""Template commentary, used when the model is unavailable or keeps erring."""

import random
import re
from typing import Any, Dict

from src.announcer import checker
from src.announcer.facts import _score, ordinal
from src.game import narrative
from src.simulation.outcomes import AtBatOutcome

Moment = Dict[str, Any]

# Templates that name a place, a fielder, a kind of pitch or a play on the bases
# are guesses, so they are never used. The facts give the place when it is known.
_GUESS = re.compile(
    r"\b(?:left|right|center|short(?:stop)?|second(?! with)|third(?! strike| with)|first base(?:man)?|to first|at first"
    r"|baseman|infield(?:er)?|outfield(?:er)?s?|catcher|mound|pitcher|fielder|wall|fence|gap|corner|line|hole|middle|seats|deck"
    r"|fastball|curveball|slider|breaking|corner|black|inside|ribs|low one|pitches|chases|throw|dugout|zone|bench"
    r"|sacrifice bunt|flip|hopper|the bag|bases)\b|E-\d", re.I)
_SPOTS = {"P": "pitcher", "C": "catcher", "1B": "first baseman", "2B": "second baseman", "3B": "third baseman",
          "SS": "shortstop", "LF": "left fielder", "CF": "center fielder", "RF": "right fielder"}


# Lines that are true whatever else happened. {who} is the fielder, when known.
_SAFE = {
    "GROUNDOUT": ["{batter} hits it on the ground, and he's out.", "A ground ball from {batter}. Out."],
    "FLYOUT": ["{batter} hits it in the air, and it's caught.", "A fly ball from {batter}. Caught."],
    "POPUP": ["{batter} pops it up, and it's caught.", "A pop-up from {batter}. That's an out."],
    "LINEOUT": ["{batter} lines it hard, and it's caught.", "A line drive from {batter}, and it's caught."],
    "SINGLE": ["{batter} singles!", "Base hit for {batter}!"],
    "DOUBLE": ["{batter} doubles!", "That's a double for {batter}!"],
    "TRIPLE": ["{batter} triples!", "That's a triple for {batter}!"],
}
_FIELDED = {
    "GROUNDOUT": ["On the ground to {who}, and {batter} is out.", "{batter} grounds it to {who}. Out."],
    "FLYOUT": ["{batter} flies out to {who}.", "In the air to {who}, and {batter} is out."],
    "POPUP": ["{batter} pops it up to {who}. Caught.", "A pop-up from {batter}, caught by {who}."],
    "LINEOUT": ["{batter} lines out to {who}.", "A line drive from {batter}, caught by {who}."],
    "FOUL_OUT": ["{batter} pops it foul, and it's caught by {who}.", "A foul ball from {batter}, caught by {who}."],
}


def _plain(m: Moment) -> str:
    text = m["what"]
    if m["scored"]:
        text += f" {' and '.join(m['scored'])} scored." if len(m["scored"]) < 3 else f" {m['runs']} runs scored."
        text += f" {_score(m['teams'], m['score_after'])}."
    if m["game_over"]:
        text += " And that's the ball game."
    return text


def _setup(m: Moment, rng: random.Random) -> str:
    """Brings up a new batter, with a space after, or nothing if he is up already."""
    if m.get("first_of_half"):
        team = m["batting_team"]
        then = " and ".join(m.get("coming_up", [])[1:])
        then = f", then {then}" if then else ""
        return rng.choice([
            f"{m['half'].capitalize()} of the {ordinal(m['inning'])}, {team} batting. {m['batter']} leads off{then}. ",
            f"{m['pitcher']} on the mound in the {m['half']} of the {ordinal(m['inning'])}. {m['batter']} leads off for {team}{then}. ",
        ])
    if not m.get("new_batter", True):
        return ""
    outs = ("Nobody out", "One out", "Two outs")[m["outs_before"]]
    return rng.choice([
        f"{m['batter']} is up next. ", f"Here's {m['batter']}. ", f"Now {m['batter']} steps in. ",
        f"{outs}, and {m['batter']} is up. ",
    ])


def _lead_in(m: Moment, rng: random.Random) -> str:
    """Says that the ball is on its way, with a space after."""
    return rng.choice(["The pitch... ", "Here's the pitch... ", f"{m['pitcher']} delivers... ", f"{m['pitcher']} deals... "])


def call(m: Moment, seed: str) -> str:
    """A line for ``m`` that passes the checker.

    Templates that guess at details are skipped, the rest are checked, and a
    plain sentence built from the facts is the last resort.
    ``seed`` makes the choice repeatable for a given game.
    """
    rng = random.Random(seed)
    if m["kind"] == "intro":
        away, home = m["cast"]["away"], m["cast"]["home"]
        now = m.get("joining")
        if now:
            return (f"Hello, everyone. We join this one in the {now['half']} of the {ordinal(now['inning'])}: "
                    f"{_score(now['teams'], now['score'])}.")
        where = f" at {m['park']}" if m["park"] else ""
        return f"Good day, everyone. The {away['year']} {away['team']} meet the {home['year']} {home['team']}{where}."
    if m["kind"] == "signoff":
        return f"The final: {_score(m['teams'], m['score'])}. Good night, everyone."
    if m["kind"] == "steal":
        text = _setup(m, rng) + rng.choice(narrative.STEAL_TEMPLATES[m["safe"]]).format(runner=m["runner"], base=m["base"])
        if m["game_over"]:
            return f"{text} And that's the ball game. {_score(m['teams'], m['score'])}."
        return text + (" That ends the inning." if m["half_over"] else "")
    if m["kind"] == "substitution":
        if m["sub"] == "pitching_change":
            return f"Pitching change for {m['team']}: {m['in']} comes in for {m['out']}."
        return f"{m['in']} will bat for {m['out']}."

    setup, lead_in = _setup(m, rng), _lead_in(m, rng)
    who = ""
    if m["fielder"] in _SPOTS and m["outcome"] in _FIELDED:
        spot = _SPOTS[m["fielder"]]
        who = f"{m['fielder_name']}, the {spot}" if m.get("fielder_name") else f"the {spot}"
        options = list(_FIELDED[m["outcome"]])
    else:
        options = [t for t in narrative._TEMPLATES.get(AtBatOutcome[m["outcome"]], []) if not _GUESS.search(t)]
        options += _SAFE.get(m["outcome"], [])
    known = checker.Known(m)
    rng.shuffle(options)
    for option in options:
        if option.startswith("He ") and m["pitcher"] in lead_in:
            continue  # he would be the pitcher
        # "Here's Ruth. The pitch... He singles!": the setup has just named him, and
        # nobody has been named since.
        just_named = setup and m["pitcher"] not in lead_in and len(m.get("coming_up", [])) < 2
        named = "He" + option[len("{batter}"):] if just_named and option.startswith("{batter} ") else option
        text = setup + lead_in + named.format(batter=m["batter"], pitcher=m["pitcher"], who=who)
        if m["runs"]:
            text += f" {_score(m['teams'], m['score_after'])}."
        if m["game_over"]:
            text += " And that's the ball game." + ("" if m["runs"] else f" {_score(m['teams'], m['score_after'])}.")
        if not checker.check(text, m, known):
            return text
    return setup + lead_in + _plain(m)
