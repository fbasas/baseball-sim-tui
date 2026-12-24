"""Checks a generated call against the facts before anyone hears it.

This is a net of plain rules, not proof. It is built to catch the ways a call
can contradict the simulator: wrong result, runs, outs, runners, score, or a
number, field or fielder that was never given. It errs toward rejecting, since
a rejected call only costs one retry.
"""

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Set

Moment = Dict[str, Any]

_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_NUM = r"(?:\d+|" + "|".join(sorted([*_UNITS, "nothing", "nil"], key=len, reverse=True)) + r")"

_HR = r"home run|homer|grand slam|gone\b|over the (?:wall|fence)|into the (?:seats|stands|bleachers)|out of (?:here|the (?:park|yard|ballpark))|goodbye|circle[sd]? the bases|leaves the (?:park|yard)|round-tripper"

# What must be said, by outcome, for a listener to know what happened.
_MUST = {
    "HOME_RUN": _HR,
    "STRIKEOUT_SWINGING": r"str(?:ike|ikes|uck|ikeout)|whiff|fan(?:s|ned)\b|swing.{0,30}miss",
    "STRIKEOUT_LOOKING": r"str(?:ike|ikes|uck|ikeout)|r[iu]ngs? (?:him )?up|caught looking|frozen|looking",
    "WALK": r"walk|ball four|base on balls|free pass|four balls",
    "HIT_BY_PITCH": r"\bhits?\b|plunk|drill|struck by|nick|clip|caught him|wears",
    "SINGLE": r"singl|base hit|base knock|\bhits?\b",
    "INFIELD_SINGLE": r"singl|infield hit|base hit|beats? (?:it|the throw)|\bhits?\b",
    "DOUBLE": r"doubl|two-bag|two-base|two bases|(?:into|at|to) second",
    "TRIPLE": r"tripl|three-bag|three-base|three bases|(?:into|at|to) third",
    "REACHED_ON_ERROR": r"error|misplay|miscue|boot|bobbl|mishandl|muff",
    "GIDP": r"double play|two outs? on|get two|turn(?:s|ed)? two|two for",
    "SACRIFICE_FLY": r"sac(?:rifice)?\b",
    "SACRIFICE_HIT": r"sac(?:rifice)?\b|bunt",
    "FIELD_CHOICE": r"fielder's choice|force",
}
_OUT = r"\bouts?\b|caught|retired|\bair\b|grabbed|hauled in|put away|\baway\b|\bdown\b|squeezed|\bend(?:s|ed)?\b|gloved|snared"
_CONTACT = {
    "GROUNDOUT": r"ground|bounc|roll|chop|hopper|tapp|bunt|on the ground|dribbl",
    "FLYOUT": r"\bfl(?:y|ies|ied|ew)\b|lift|\bair\b|loft|high|sk(?:y|ies|ied)|under it",
    "LINEOUT": r"lin(?:e|es|ed|er)\b|rope|hard|scorch|smok|shot|sting|stung",
    "POPUP": r"pop",
    "FOUL_OUT": r"foul",
}

# Phrases that announce a result as happening now. Each belongs to some outcomes
# only. Past mentions ("he homered in the 3rd") are worded differently.
_ONLY = [
    (r"\b(?:it is|it's|that ball is|that one is|and it's) (?:gone|outta here|out of here)|home run!|gone!|goodbye|leaves the (?:yard|park)", {"HOME_RUN"}),
    (r"\bstrike three|strikes? him out|got him swinging|goes down swinging|down on strikes|caught looking|rung up|rings him up",
     {"STRIKEOUT_SWINGING", "STRIKEOUT_LOOKING"}),
    (r"called (?:third )?strike|strike three called|caught looking", {"STRIKEOUT_LOOKING"}),
    (r"swing and a miss|goes down swinging|swings and misses|strikes out swinging", {"STRIKEOUT_SWINGING"}),
    (r"\bball four|takes? his base|draws? a walk|\bworks? (?:a|the) walk", {"WALK", "HIT_BY_PITCH"}),
    (r"\bturns? two\b|\bdouble play!|into a double play|two for the price", {"GIDP"}),
    (r"\btags? up|sacrifice fly|sac fly", {"SACRIFICE_FLY"}),
    (r"\berror!|\bit's an error|\bthat's an error|\bboots it|\bbobbles", {"REACHED_ON_ERROR"}),
]

_SCORING = r"scores\b|score!|comes? (?:in|home|around) to score|crosses the plate|across the plate|runs? (?:is|are|comes?|came) in|brings? (?:him|them|\w+) (?:in|home)|drives? (?:him|them|\w+) (?:in|home)|runs? score\b"
_LOCATION = r"\b(?:left|right|center|left-center|right-center|centre)[- ]field\b|\b(?:to|into|toward|towards|in|through|down) (?:deep |shallow |straightaway |the )*(?:left|right|center|left-center|right-center)\b(?! (?:hand|now|away|here|there|off|back|on base|side of the ledger))|\b(?:left|right)-center\b|up the middle|down the line|\bthe gap\b|\bthe hole\b|\boff the wall|\bthe corner\b|(?:left|right|first-base|third-base) side\b"
_FIELDER = r"\b(?:shortstop|(?:first|second|third) baseman|(?:left|right|center) fielder|back to the mound)\b|\bto (?:short|the catcher)\b"
_POSITION = {
    "P": "pitcher|mound", "C": "catcher", "1B": "first baseman", "2B": "second baseman",
    "3B": "third baseman", "SS": "short(?:stop)?", "LF": "left fielder",
    "CF": "center fielder", "RF": "right fielder",
}
_COUNT = r"\b(?:full count|payoff pitch|on (?:three|four|five|six|seven|eight|nine|ten|\d+) (?:straight )?pitches|first pitch\b|(?:two|three)-(?:and-)?(?:nothing|one|two) (?:pitch|count)|(?:oh|nothing)[- ]and[- ](?:one|two)|(?:one|two|three)[- ]and[- ](?:oh|nothing|one|two))\b"
_PITCH = r"\b(?:fastball|curveball|curve|slider|change-?up|knuckle(?:ball|r)|sinker|cutter|splitter|spitball|screwball|forkball|miles an hour|mph)\b"
_OVER = r"\bball ?game is over|\bgame is over|\bball ?game!|\bwalk-?off|\bthat's the ball ?game|\bwins? it!|\bfinal score"


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text.replace("\u2019", "'").replace("\u2014", " - ")).strip().lower()


def _value(word: str) -> int:
    if word in ("nothing", "nil"):
        return 0
    return int(word) if word.isdigit() else _UNITS[word]


def numbers_in(text: str) -> Set[str]:
    """Numbers of ten or more, and decimals, as canonical strings."""
    t = normalize(text)
    found: Set[str] = set()
    for m in re.finditer(r"\d*\.\d+|\d+", t):
        raw = m.group().lstrip("0") if "." in m.group() else m.group()
        if "." in raw or int(raw) >= 10:
            found.add(raw)
    words = re.findall(r"[a-z]+", t)
    i = 0
    while i < len(words):
        w = words[i]
        if w in _TENS:
            n = _TENS[w]
            if i + 1 < len(words) and 1 <= _UNITS.get(words[i + 1], 0) <= 9:
                n += _UNITS[words[i + 1]]
                i += 1
            found.add(str(n))
        elif _UNITS.get(w, 0) >= 10:
            found.add(str(_UNITS[w]))
        i += 1
    return found


def _outs_said(t: str) -> List[int]:
    said = []
    for m in re.finditer(r"\b(no|nobody|none|one|two|three|1|2|3)[ -](outs?|away|down|gone)\b(?! on)", t):
        word = m.group(1)
        said.append(0 if word in ("no", "nobody", "none") else _value(word))
    return said


def _occupied(bases: Iterable) -> tuple:
    return tuple(bool(b) for b in bases)


def _check_bases(t: str, allowed: List[tuple]) -> List[str]:
    problems = []
    names = {"first": 0, "second": 1, "third": 2}
    if re.search(r"bases (?:are |is |still )?(?:loaded|full|jammed)|bags are full", t) and (True,) * 3 not in allowed:
        problems.append("The bases are not loaded.")
    if re.search(r"bases (?:are |still )?empty|nobody on\b", t) and (False,) * 3 not in allowed:
        problems.append("The bases are not empty.")
    for m in re.finditer(r"(?:runners|men|two on,?|yankees|\bon) (?:are |at |on |now )*(first|second) and (second|third)\b", t):
        want = [False] * 3
        want[names[m.group(1)]] = want[names[m.group(2)]] = True
        if tuple(want) not in allowed:
            problems.append(f"There are not runners on {m.group(1)} and {m.group(2)}.")
    for m in re.finditer(r"(?:a runner|a man|one man|runner) (?:at|on) (first|second|third)\b(?! and)", t):
        if not any(a[names[m.group(1)]] for a in allowed):
            problems.append(f"There is no runner on {m.group(1)}.")
    return problems


def _check_scores(t: str, allowed: List[List[int]]) -> List[str]:
    pairs = {tuple(sorted(s)) for s in allowed}
    problems = []
    for m in re.finditer(rf"\b({_NUM}) to ({_NUM})\b|\b(\d{{1,2}})-(\d{{1,2}})\b", t):
        a, b = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        if tuple(sorted((_value(a), _value(b)))) not in pairs:
            problems.append(f'The score is not "{m.group()}".')
    return problems


def _areas(phrase: str) -> Set[str]:
    """The parts of the field a phrase names, plus any landmark in it."""
    areas = set(re.findall(r"left|center|right|gap|wall|corner|line|hole", phrase.replace("centre", "center")))
    if "middle" in phrase:
        areas.add("center")
    if re.search(r"third|short", phrase):
        areas.add("left")
    if re.search(r"first|second base", phrase):
        areas.add("right")
    return areas


def _check_where(t: str, m: Moment) -> List[str]:
    """Location and fielder may be named only if given, and must agree."""
    problems = []
    location, fielder = m["hit_location"], m["fielder"]
    for hit in re.finditer(_LOCATION, t):
        if not location:
            problems.append(f'The hit location is not known, so drop "{hit.group()}".')
        elif not _areas(hit.group()) <= _areas(location):
            problems.append(f'"{hit.group()}" is wrong: the ball went to {location}.')
    if re.search(r"\bpulls? (?:it|one|that)|\bpulled\b|opposite[- ]field|the other way", t):
        problems.append("Do not say the ball was pulled or hit the other way.")

    allowed = {fielder}
    if fielder and m["outcome"] in ("GROUNDOUT", "GIDP", "REACHED_ON_ERROR", "INFIELD_SINGLE"):
        allowed.add("1B")  # takes the throw
    if fielder and m["outcome"] == "GIDP":
        allowed |= {"SS", "2B"}  # makes the pivot
    fine = "|".join(_POSITION[p] for p in allowed if p in _POSITION) or "$^"
    for hit in re.finditer(_FIELDER, t):
        if not re.search(fine, hit.group()):
            given = f"The fielder was {fielder}" if fielder else "The fielder is not known"
            problems.append(f'{given}, so drop "{hit.group()}".')
    return problems


def check(text: str, m: Moment, known_numbers: Set[str]) -> List[str]:
    """Return what is wrong with ``text`` as a call of ``m``; empty means fine.

    ``known_numbers`` holds every number given so far this game (see
    ``numbers_in``), so callbacks to earlier moments are allowed.
    """
    t = normalize(text)
    if not t:
        return ["The call was empty."]
    problems: List[str] = []

    limit = {"routine": 55, "notable": 95, "big": 140}[m["weight"]]
    if m["kind"] in ("intro", "signoff"):
        limit = 190
    if len(t.split()) > limit:
        problems.append(f"Too long. Keep it under {limit} words.")
    if re.search(r"[*#\[\]{}]|^\(", text):
        problems.append("Use plain spoken words only, with no formatting or stage directions.")

    # A runner on third is "ninety feet away": geometry, not a statistic.
    strange = numbers_in(re.sub(r"\b(?:90|ninety) feet\b", "", t)) - known_numbers
    if strange:
        problems.append("These numbers were not in the facts: " + ", ".join(sorted(strange)) + ".")
    if re.search(_PITCH, t):
        problems.append("Do not name a pitch type or speed; none was given.")
    if m["kind"] != "intro" and re.search(_COUNT, t):
        problems.append("Do not give a ball-strike count or number of pitches; none was given.")

    if m["kind"] == "intro":
        return problems
    if m["kind"] == "signoff":
        problems += _check_scores(t, [m["score"], m["hits"], m["errors"]])
        if not re.search(rf"\b{m['score'][0]}\b|\b{m['score'][1]}\b|{_NUM} to {_NUM}", t):
            problems.append("Give the final score.")
        return problems
    if m["kind"] == "substitution":
        problems += _check_scores(t, [m["score"]])
        problems += _check_bases(t, [_occupied(m["bases"])])
        if any(o != m["outs"] for o in _outs_said(t)):
            problems.append(f"There are {m['outs']} outs.")
        if normalize(m["in"]) not in t:
            problems.append(f"Name the new player, {m['in']}.")
        return problems

    outcome = m["outcome"]
    if normalize(m["batter"]) not in t:
        problems.append(f"Name the batter, {m['batter']}.")
    must = _MUST.get(outcome)
    if must and not re.search(must, t):
        problems.append(f"Make the result clear: {m['what']}")
    if outcome in _CONTACT and not (re.search(_OUT, t) and re.search(_CONTACT[outcome], t)):
        problems.append(f"Make the result clear: {m['what']}")
    for pattern, allowed in _ONLY:
        hit = re.search(pattern, t)
        if hit and outcome not in allowed:
            problems.append(f'"{hit.group()}" is wrong. {m["what"]}')

    if m["runs"]:
        if not re.search(_SCORING + "|" + _HR + r"|\bscored\b|\brun|\blead|\btie|\bahead|\bhome\b|" + rf"{_NUM} to {_NUM}", t):
            problems.append(f"Say that {m['runs']} scored.")
        for said in re.finditer(r"\b(two|three|four)[- ]run (?:home run|homer|shot|blast|double|triple|single)|\b(two|three|four) runs? (?:score|come|in\b)", t):
            if _UNITS[said.group(1) or said.group(2)] != m["runs"]:
                problems.append(f"{m['runs']} scored on the play.")
        if "solo" in t and m["runs"] != 1:
            problems.append("It was not a solo home run.")
        if "grand slam" in t and m["runs"] != 4:
            problems.append("It was not a grand slam.")
    elif re.search(_SCORING, t):
        problems.append("No run scored on the play.")

    if any(o not in (m["outs_before"], m["outs_after"]) for o in _outs_said(t)):
        problems.append(f"There were {m['outs_before']} outs before the play and {m['outs_after']} after.")
    if not m["half_over"] and not m["game_over"] and re.search(
            r"side is retired|retire the side|that's the inning|inning is over|ends the inning|end of the inning|three away", t):
        problems.append("The inning is not over.")
    if not m["game_over"] and re.search(_OVER, t):
        problems.append("The game is not over.")

    problems += _check_bases(t, [_occupied(m["bases_before"]), _occupied(m["bases_after"])])
    problems += _check_scores(t, [m["score_before"], m["score_after"]])

    problems += _check_where(t, m)
    return problems
