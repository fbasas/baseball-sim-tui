"""Plain-English descriptions of Retrosheet event text.

A Python take on ``eventTranslation`` in fbasas/bball-playback, with one
difference in approach: *what happened* (hit, out, double play...) comes from
Retrosheet's own parsed indicators, stored as the play's outcome, and the event
text supplies only the detail - who fielded it, where it went, who advanced.
That avoids guessing a double play from the number of fielders ("643").

Event grammar: https://www.retrosheet.org/eventfile.htm
"""

import re
from typing import Dict, List, Optional

POSITION_NAMES = {
    1: "pitcher", 2: "catcher", 3: "first baseman", 4: "second baseman",
    5: "third baseman", 6: "shortstop", 7: "left fielder", 8: "center fielder",
    9: "right fielder", 10: "designated hitter",
}
_AREAS = {
    "1": "back to the mound", "2": "in front of the plate", "3": "to first",
    "4": "to second", "5": "to third", "6": "to short", "7": "to left",
    "8": "to center", "9": "to right", "78": "to left-center",
    "87": "to left-center", "89": "to right-center", "98": "to right-center",
    "13": "to the right side", "34": "through the right side",
    "56": "through the left side", "15": "to the left side",
    "46": "up the middle", "64": "up the middle", "16": "up the middle",
    "14": "up the middle", "25": "up the third-base line",
    "23": "up the first-base line",
}
_BASES = {"1": "first", "2": "second", "3": "third", "H": "home", "B": "home"}
_HIT_VERBS = {
    "SINGLE": "singles", "DOUBLE": "doubles", "TRIPLE": "triples",
    "HOME_RUN": "homers",
}
_BALL_TYPES = {
    "BG": "bunt", "BP": "bunt pop-up", "BL": "bunt line drive", "BF": "bunt pop-up",
    "G": "ground ball", "L": "line drive", "P": "pop-up", "F": "fly ball",
}
_UNKNOWN_FIELDERS = "99"  # Retrosheet's code for an unrecorded fielding play
_BALL_RE = re.compile(r"^(BG|BP|BL|BF|G|L|P|F)(\d*)")


def _split(event: str):
    """(basic play, modifiers, advances) with Retrosheet's !?#+- marks removed."""
    main, _, advances = event.partition(".")
    # '/' inside parentheses belongs to an error or throw, not a modifier.
    parts = re.split(r"/(?![^(]*\))", main)
    basic = re.sub(r"[!?#]|[+-]$", "", parts[0])
    return basic, [re.sub(r"[!?#+-]", "", p) for p in parts[1:]], [
        a for a in re.sub(r"[!?#]", "", advances).split(";") if a
    ]


def _ball(modifiers: List[str]):
    """(ball type, area code) from the first batted-ball modifier, if any."""
    for modifier in modifiers:
        match = _BALL_RE.match(modifier)
        # FL (foul), FO (force) and FINT start like a fly ball but are not one.
        if match and not modifier.startswith(("FL", "FO", "FI", "FD", "PASS", "GDP", "LDP", "LP", "BINT", "BOOT")):
            return _BALL_TYPES[match.group(1)], match.group(2)
        if modifier in ("GDP", "LDP"):
            return ("ground ball" if modifier == "GDP" else "line drive"), ""
        location = re.match(r"\d+", modifier)  # a bare location, as in HR/7LD
        if location:
            return None, location.group()
    return None, ""


def _fielders(basic: str) -> str:
    """'64(1)3' -> '6-4-3'; '' when Retrosheet does not know (99)."""
    digits = re.sub(r"\([^)]*\)|E\d", "", basic)
    digits = re.match(r"\d*", digits).group()
    return "" if _UNKNOWN_FIELDERS in digits else "-".join(digits)


def _error_by(text: str) -> Optional[str]:
    match = re.search(r"E(\d)", text)
    return POSITION_NAMES.get(int(match.group(1))) if match else None


def _running(play: str, runners: Dict[str, str]) -> List[str]:
    """Clauses for steals, pickoffs and the like, which may share a play."""
    clauses = []
    for part in play.split(";"):
        match = re.match(r"(SB|POCS|CS|PO)([123H])(.*)", part)
        if match:
            kind, base, detail = match.groups()
            origin = base if kind == "PO" else {"2": "1", "3": "2", "H": "3"}[base]
            who = runners.get(origin, "the runner")
            safe = "E" in detail
            if kind == "SB":
                text = f"{who} steals {_BASES[base]}"
            elif safe:
                fielder = _error_by(detail)
                text = f"{who} is safe on an error by the {fielder}"
            elif kind == "PO":
                text = f"{who} is picked off {_BASES[base]}"
            elif kind == "POCS":
                text = f"{who} is picked off and caught stealing {_BASES[base]}"
            else:
                text = f"{who} is caught stealing {_BASES[base]}"
            clauses.append(text)
        elif part.startswith("WP"):
            clauses.append("wild pitch")
        elif part.startswith("PB"):
            clauses.append("passed ball")
        elif part.startswith("BK"):
            clauses.append("balk")
        elif part.startswith("DI"):
            clauses.append("defensive indifference")
        elif part.startswith("OA"):
            clauses.append("the runners move")
        elif part.startswith("FLE"):
            clauses.append(f"foul ball dropped by the {_error_by(part)}")
    return clauses


def describe_play(
    event: str, outcome: str, batter: str, runners: Dict[str, str],
    scorers: List[str],
) -> str:
    """One or two sentences saying what happened.

    Args:
        event: Retrosheet event text, e.g. ``"64(1)3/GDP/G6.3-H"``.
        outcome: Name from ``retro_games.OUTCOMES``.
        batter: Batter's display name.
        runners: Display names keyed by base (``"1"``, ``"2"``, ``"3"``).
        scorers: Display names of everyone who scored, batter included.
    """
    basic, modifiers, advances = _split(event)
    ball, area = _ball(modifiers)
    fielders = _fielders(basic)
    credit = f" ({fielders})" if fielders else ""
    where = _AREAS.get(area) or _AREAS.get(area[:2]) or _AREAS.get(area[:1])

    if outcome in _HIT_VERBS:
        hit = re.match(r"(?:DGR|HR|H|[SDT])(\d*)", basic)
        fielder = hit.group(1)[:1] if hit and hit.group(1) != _UNKNOWN_FIELDERS else ""
        # A ball past the infield is logged where it was hit (S8/G4) but is
        # better described by the outfielder who picked it up.
        if len(area) < 2 and (fielder in ("7", "8", "9") or not where):
            where = _AREAS.get(fielder)
        elif len(area) == 1 and area < "7" and outcome != "SINGLE":
            where = None
        verb = "hits a ground-rule double" if basic.startswith("DGR") else _HIT_VERBS[outcome]
        text = f"{batter} {verb}"
        if where:
            text += f" {where}"
        if ball:
            text += f" on a {ball}"
        if outcome == "HOME_RUN" and len(scorers) > 1:
            text += ", a grand slam" if len(scorers) == 4 else f", a {len(scorers)}-run homer"
    elif outcome == "STRIKEOUT":
        text = f"{batter} strikes out"
    elif outcome == "WALK":
        text = f"{batter} walks"
    elif outcome == "INTENTIONAL_WALK":
        text = f"{batter} is walked intentionally"
    elif outcome == "HIT_BY_PITCH":
        text = f"{batter} is hit by a pitch"
    elif outcome == "INTERFERENCE":
        text = f"{batter} reaches on interference"
    elif outcome == "REACHED_ON_ERROR":
        fielder = _error_by(basic) or _error_by(event)
        text = f"{batter} reaches on an error" + (f" by the {fielder}" if fielder else "")
    elif outcome == "SACRIFICE_HIT":
        text = f"{batter} lays down a sacrifice bunt{credit}"
    elif outcome == "SACRIFICE_FLY":
        text = f"{batter} hits a sacrifice fly {where or ''}".rstrip()
    elif "FO" in modifiers and outcome in ("GROUNDOUT", "OUT", "FIELD_CHOICE"):
        verb = "bunts" if ball and "bunt" in ball else "grounds"
        text = f"{batter} {verb} into a force out{credit}"
    elif outcome == "FIELD_CHOICE":
        text = f"{batter} reaches on a fielder's choice{credit}"
    elif outcome == "GIDP":
        text = f"{batter} grounds into a double play{credit}"
    elif outcome in ("DOUBLE_PLAY", "TRIPLE_PLAY"):
        verb = {"fly ball": "flies", "line drive": "lines", "pop-up": "pops"}.get(ball, "hits")
        text = f"{batter} {verb} into a {outcome.lower().replace('_', ' ')}{credit}"
    elif outcome in ("GROUNDOUT", "FLYOUT", "LINEOUT", "OUT"):
        verb = {
            "GROUNDOUT": "grounds out", "LINEOUT": "lines out", "OUT": "is out",
            "FLYOUT": "pops out" if ball and "pop" in ball else "flies out",
        }[outcome]
        if fielders and "-" not in fielders and outcome != "OUT":
            text = f"{batter} {verb} to the {POSITION_NAMES[int(fielders)]}"
        else:
            text = f"{batter} {verb}{credit}"
        if "FL" in modifiers or any(m.endswith("F") and m[:1] in "FP" and len(m) > 1 for m in modifiers):
            text += " in foul territory"
    elif outcome == "OTHER_PA":
        text = f"{batter} completes the plate appearance"
    else:
        clauses = _running(basic, runners)
        text = ", ".join(clauses) or "No play"
        text = text[0].upper() + text[1:]

    # A strikeout or walk can carry a second play: K+SB2, W+WP.
    if outcome in ("STRIKEOUT", "WALK", "INTENTIONAL_WALK") and "+" in basic:
        # OA (other advance) adds nothing here: the advances below say who.
        extra = _running(basic.split("+", 1)[1].replace("OA", ""), runners)
        if extra:
            text += "; " + ", ".join(extra)
    sentences = [text + "."]

    # Runners thrown out on the bases, e.g. '1X3(85)'. An error undoes the out.
    for advance in advances:
        match = re.match(r"([B123])X([123H])(.*)", advance)
        if match and "E" not in match.group(3):
            origin, base, detail = match.groups()
            who = batter if origin == "B" else runners.get(origin, "The runner")
            throw = re.match(r"\((\d+)", detail)
            relay = _fielders(throw.group(1)) if throw else ""
            by = f" ({relay})" if relay else ""
            place = "at home" if base == "H" else f"at {_BASES[base]}"
            sentences.append(f"{who} is out {place}{by}.")

    others = [name for name in scorers if name != batter or outcome != "HOME_RUN"]
    if others and "grand slam" not in text:
        names = " and ".join([", ".join(others[:-1]), others[-1]]) if len(others) > 1 else others[0]
        sentences.append(f"{names} score{'' if len(others) > 1 else 's'}.")
    return " ".join(sentences)
