"""Finds the word of a call that gives its news away.

The screen speaks a call word by word, and must not show the result before the
announcer does. ``told_after`` says how many words have to be spoken first.

The checker's rules can't serve here: they ask whether a whole call names the
right result, and accept words that only lead up to it ("he throws to first").
These patterns are words that settle it. Early is a fault and late is not, so a
phrase that could still turn out otherwise is left out. What follows a play also
settles it: the new score, the new number of outs, the next man up. When none of
that is said, the answer is the whole call.
"""

import re
from typing import Any, Dict, List, Optional, Tuple

from src.announcer import checker as c

# Names are read as "he" (the man at bat) and "xx" (anyone or anything else).
_BAT = r"(?:him|he)"
_AT_REST = r"(?=[,.!;:]|$| -)"  # a noun is news only when nothing is said of it
_NOUN = rf"(?=[,.!;:]|$| -| (?:for (?!xx)|by (?!xx)|to (?!xx)|off|from|into|down|up|over|through|past|and|called|swinging|looking|issued|scores|brings)\b)"

_COUNT = (r"(?:(?<=[,.!;:] )|(?<=^)|(?<=\band )|(?<=\bwith )|(?<=\bis )|(?<=\bare )|(?<=\bnow )|(?<='s )|(?<=\bmakes ))"
          r"(one|two|three) (?:outs?|away|down|gone)(?=[,.!;]|$| (?:in|on|for|and|now|with)\b)")
_OVER = (r"\bretires? the side\b|\bside is retired\b|\b(?:inning|half)(?:'s| is) over\b|\bthat's the (?:inning|side|half)\b"
         r"|\bends (?:it|the (?:inning|threat|half))\b|\bball ?game(?: is)? over\b|\bto end the (?:inning|game)\b")
_IS_OUT = (r"\b(?:he's|he is|and|and is|is) (?:out|retired)(?=[,.!;]|$| (?:by|at first|on a|for the)\b)|\b(?:that's|for) (?:an|the) (?:easy |\w+ )?out\b"
           r"|\b(?:easy|routine|quick) out\b|(?<=[.!] )out(?=[.!]|$)|\bretires " + _BAT + r"\b|" + _OVER)
_CAUGHT = (r"\b(?:flies|flied|lines|lined|pops|popped|fouls|fouled|pop|foul) out\b(?! (?:of|toward))|\blineout\b"
           r"|\b(?:makes?|making|made) (?:the|a \w+|the \w+) (?:catch|grab|play)\b|\bcaught\b(?! (?:up|looking|between|in a))"
           r"|(?:\bhas|'s got) (?:it|this one|that one)(?=[,.!;]|$| for\b)|\b(?:squeezes|grabs|snares|spears|snags|gloves) (?:it|this one|that one)\b"
           r"|\b(?:hauls?|hauled|pulls|pulled|gathers|gathered|reels|takes) (?:it|this one|that one) in\b|\b(?:puts?) (?:it|this one|that one) away\b"
           r"|\b(?:tracks|runs|ran) (?:it|this one|that one) down\b|\b(?:in|into) his glove\b|\btakes? care of (?:it|this one|that one)\b|\bit's (?:snared|snagged|grabbed)\b"
           r"|\bcan of corn\b|" + _IS_OUT)
_THROWN = (r"\b(?:grounds|grounded|bounces|bounced|rolls|rolled|taps|tapped) out\b(?! (?:toward|in front))|\b(?:throws?|threw|thrown) (?:him |he )?out\b"
           rf"|\b(?:gets?|got|nips|nipped|beats) {_BAT}(?=[,.!;]|$| (?:by|at first)\b)|\bin time(?=[,.!;]|$| (?:for|to get)\b)"
           r"|\b(?:makes?|making|made) the (?:play|out)\b|\btakes? care of (?:it|him)\b|\bretired at first\b|" + _IS_OUT)
_FANNED = (rf"\b(?:strikes?|struck) (?:{_BAT} )?out\b|\bstruck out (?:swinging|looking)\b|\bstrikeout{_NOUN}|\b(?:strike three|third strike){_AT_REST}"
           rf"|\bstrike three (?:called|looking|swinging)\b|\b(?:watches|takes) strike three\b|\bcalled (?:strike three|third strike)\b"
           rf"|\bgoes down (?:swinging|looking|on strikes)\b|\b(?:out|down) on strikes\b|\b(?:gets?|got) {_BAT} (?:swinging|looking)\b|\br[iu]ngs? {_BAT} up\b|\brung up\b"
           rf"|\bpunch(?:es)? {_BAT} out\b|\bcaught (?:looking|staring|swinging)\b|\bhe whiffs\b|\bstrike three\b(?= (?:past|by|go)\b)|\bswings (?:through|over) strike three\b")
_HIT = r"(?:an? |the |another |that's |it's |he |[.!,] |^)(?:[\w-]+ ){0,2}?"  # how a hit is brought in
_SAFE = r"\bhe (?:beats|legs) (?:it out|the throw|it)\b|\bhe(?:'s| is) safe\b|\bsafe at first\b"
_ONE_BASE = rf"\bhe singled\b|\bhe singles\b|{_HIT}(?:single|base hit|base knock){_NOUN}"

_SETTLED = {
    "GROUNDOUT": _THROWN, "FLYOUT": _CAUGHT, "LINEOUT": _CAUGHT, "POPUP": _CAUGHT, "FOUL_OUT": _CAUGHT,
    "STRIKEOUT_SWINGING": _FANNED, "STRIKEOUT_LOOKING": _FANNED,
    "WALK": (rf"\bhe walk(?:s|ed)\b(?! (?:up|to|a lot|back|in|over|around|slowly|away|out|off)\b)|\bwalks he\b|\bball four{_NOUN}|\bbase on balls{_NOUN}|\bfour balls and\b"
             rf"|\b(?:draws|works|takes|earns|coaxes|gets|issues) (?:a|the|another|his \w+) (?:leadoff )?(?:walk|free pass)\b(?! around)|\bloses {_BAT} to a walk\b"
             rf"|(?:\ba |\banother |[.!] |^)walk{_NOUN}|\bwith a walk of his own\b|\bhe takes his base\b"),
    "HIT_BY_PITCH": (rf"\bhit by (?:the |a )?pitch\b|\b(?:plunks|drills|nicks|clips|hits) {_BAT}\b(?! hard)|\b(?:gets|is|got) (?:plunked|drilled|nicked|clipped)\b|\bhe is hit(?=[,.!]|$)"
                     rf"|\b(?:gets|hits|catches|caught) {_BAT} (?:right )?(?:in|on) the \w+\b|\bin the ribs\b|\bhe wears it\b|\bhe takes his base\b"),
    "SINGLE": _ONE_BASE,
    "INFIELD_SINGLE": rf"{_ONE_BASE}|{_HIT}infield hit{_NOUN}|{_SAFE}",
    "DOUBLE": rf"\bhe doubled\b|\bhe doubles\b|{_HIT}(?:double|two-bagger|two-base hit){_NOUN}",
    "TRIPLE": rf"\bhe tripled\b|\bhe triples\b|{_HIT}(?:triple|three-bagger|three-base hit){_NOUN}",
    "HOME_RUN": (rf"\bhe homer(?:s|ed)\b|{_HIT}(?:home run|homer|grand slam|no-doubter){_NOUN}|(?:\bis |'s |\band |[.!] |\bthere |^)gone(?=[,.!]|$)"
                 r"|\bover the (?:\w+ )?(?:wall|fence)\b|\binto the (?:[\w-]+ ){0,3}(?:seats|stands|bleachers|deck)\b|\bout(?:ta| of) (?:here|the (?:park|yard|ballpark))\b"
                 r"|\bleaves the (?:park|yard)\b|\bhe goes yard\b|\bis history\b"),
    "REACHED_ON_ERROR": (r"(?:\ban |\banother |\bthe |[.!] |^)error(?=[,.!;]|$| on\b)|\b(?:boots|booted|misplays|muffs|drops|dropped) (?:it|the ball)\b|\bit's booted\b"
                         r"|\bthrows? (?:it |the ball )?away\b|\bcan't (?:handle|hold) it\b|\boff his glove\b|\bmiscue\b|\bmishandles\b"),
    "GIDP": rf"\bdouble play{_NOUN}|\b(?:turns?|turned) two\b|\b(?:gets?|got) (?:them )?both\b|\btwin killing\b|\bfor two(?=[,.!]|$)",
    "SACRIFICE_FLY": rf"\bsac(?:rifice)? fly{_NOUN}",
    "SACRIFICE_HIT": rf"\bsacrifice(?=[,.!]|$)|\bsac(?:rifice)? bunt{_NOUN}|\bbunts {_BAT} over\b|{_THROWN}",
    "FIELD_CHOICE": rf"\bfielder's choice{_NOUN}|\bforced (?:at|out)\b|\bforce out\b|\b(?:gets?|got|forces?) xx(?=[,.!;]|$| (?:at|by)\b)|\bxx is (?:out|forced)\b",
}
# An attempted steal, where "he" is the runner.
_STOLE = (r"\bhe(?:'s| is)? (?:(?:easily|just|also|then|and) )?(?:steals|stole|swipes)\b(?: (?:second|third|the base|it))?|\bstolen base(?=[,.!;]|$| for\b)|\bsafe(?:ly)?\b(?! (?:lead|distance))|(?<!throw is )(?<!ball is )\bin there(?=[,.!;]|$| (?:safely|standing|easily))"
          r"|\bhe makes it(?=[,.!;]|$)|\bnot in time\b|\btoo late\b|\bbeats the (?:throw|tag)\b|\b(?:and|[.!] |^)steals (?:second|third)\b")
_NAILED = (r"\bcaught stealing\b|\bthrown out\b|\b(?:throws?|cuts?|guns?|tags?) (?:him|he) (?:out|down)\b|\b(?:gets?|got|nabs?|nails?|erases?) (?:him|he)(?=[,.!;]|$| (?:at|by|easily)\b)"
           r"|\bhe(?:'s| is) (?:caught|nabbed|nailed|cut down|gunned down|erased|tagged out)\b|" + _IS_OUT)
# When he sets off. Until then he may be "safe" at first on a throw over, or "caught
# leaning", so nothing said before the last of these is news.
_GOES = (r"\b(?:goes|going|running|runs|breaks|bolts|sprints|takes off|lights out|on the move|on his way|(?:off|away) (?:he|with)|tries (?:it|for|to steal))\b"
         r"|\bhe(?:'s| is) (?:off|away)\b")
# What makes a phrase a wish, a rule or a memory, by the few words before it.
_NOT_NOW = re.compile(
    r"(?:\b(?:could|would|might|may|can|should|will|if|not|never|rarely|seldom|no|needs?|wants?|like|when|until|unless|without|after|before|since|maybe|allowed|(?:gave|given|giving) up"
    r"|looking for|hoping for|chance for|chance at|waiting for|(?<=back )for|depth for|try for|tries for|try|tries|working on|one more|every|any)|n't|'ll)(?: [\w'-]+){0,3} $"
    r"|\b(?:to|has|have|had|having|who|been|the only)(?: \w+ly)? $|\bto (?:get|make|be) (?:\w+ )?$"
    r"|(?:\d|" + "|".join([*c._UNITS, *c._TENS]) + r"|\bmany|\bseveral)(?: more)? $"
)
# "Into the seats, but foul." "Double play? That's what he wants."
_TAKEN_BACK = re.compile(r"\?|[,.!;]*(?: -)? (?:(?:but|and|just|no|oh|it's|is|that's|goes|went|barely)[, ]+)*(?:foul|no|wait|not|what)\b")
_RUN_IN = r"\bscores\b|\bscored\b|\bscore(?=[,.!]| too)|\bcross(?:es)? the plate\b|\bacross the plate\b|\bcomes? (?:all the way )?(?:in|home|around) to score\b|\b(?:comes|trots|walks|races) home\b|\bruns? (?:is|are|comes?) in\b"
_ALL_IN = {2: r"\b(?:both|two) (?:runs?|men|runners) (?:score|scored|in|come in|cross)\b|\bboth (?:score|scored)\b|\btwo runs(?: are)? in\b",
           3: r"\bthree runs?(?: are)? (?:score|scored|in|come in)\b|\bclears the bases\b|\ball three (?:score|scored)\b"}


def _last(places: List[int], t: str) -> Optional[int]:
    """Which of several mentions of the result is the result. What is said while
    the batter is brought up may recall another one, so it is the first after the
    play gets under way or, when that can't be seen, the last."""
    begun = re.search(c.under_way("he"), t)
    after = [at for at in places if begun and at > begun.start()]
    return after[0] if after else places[-1] if places else None


def _news(pattern: str, t: str, start: int = 0) -> Optional[int]:
    """Where the mention of ``pattern`` as something happening now ends."""
    places = []
    for hit in re.finditer(pattern, t):
        lead = t[:hit.start()] + re.match(r"[,.!;:]? ?", hit.group()).group()
        if hit.start() < start or _NOT_NOW.search(lead) or _TAKEN_BACK.match(t, hit.end()):
            continue
        # "Ruth on first with a single": about someone else.
        clause = re.split(r"[,.!;:]", t[:hit.end()])[-1]
        if re.search(r"\b(?:with|after|on) (?:a|an|the)\b", clause) and "xx" in clause and not re.search(r"\bhe\b|\bhim\b", clause):
            continue
        places.append(hit.end())
    return _last(places, t)


def _earliest(*places: Optional[int]) -> Optional[int]:
    return min((p for p in places if p is not None), default=None)


def _sentence_end(t: str, at: int) -> int:
    end = re.compile(r"[.!?](?=\s|$)").search(t, at)
    return end.end() if end else len(t)


def _new_score(t: str, score: List[int]) -> Optional[int]:
    # Not "one for four", "one on and one out", or a pitcher who is "6 and 5".
    word = r"(?:(?!(?:for|on|outs?|away|down|men|aboard|and) )[a-z]+ )"
    for hit in re.finditer(rf"\b({c._NUM})(?: to |-)({c._NUM})\b|\b({c._NUM}),? (?:and )?{word}{{1,3}}({c._NUM})\b", t):
        said = [c._value(n) for n in hit.groups() if n]
        if sorted(said) == sorted(score):
            return hit.end()
    return None


def _result_told(t: str, m: Dict[str, Any]) -> Optional[int]:
    outcome = m["outcome"]
    start = 0
    if outcome in c._CONTACT:  # nothing said before he hits it can be the out
        contact = re.search(c._CONTACT[outcome], t)
        start = contact.start() if contact else 0
    count = None
    if m.get("outs_before") != m["outs_after"]:
        count = _last([hit.end() for hit in re.finditer(_COUNT, t)
                       if hit.start() >= start and c._UNITS[hit.group(1)] == m["outs_after"]], t)
    return _earliest(_news(_SETTLED.get(outcome, "$^"), t, start), count)


def _runs_told(t: str, m: Dict[str, Any], names: Dict[str, List[int]], result: int) -> Optional[int]:
    """Where the last of the runs is in."""
    runs, home = m["runs"], []
    for hit in re.finditer(_RUN_IN, t):
        if hit.end() < result and "home" in hit.group():
            continue  # "Hoyt comes home with the pitch"
        if not _NOT_NOW.search(t[:hit.start()]):
            home.append(hit.end())
    counted = home[runs - 1] if len(home) >= runs else None
    if runs in _ALL_IN and (at := _news(_ALL_IN[runs], t)):
        return at
    if counted is not None and runs > 1:  # each man's own story has to be over
        for who in m["scored"]:
            later = [at for at in names.get(_surname(who, m), []) if at >= result]
            if later:
                counted = max(counted, _sentence_end(t, later[0]))
    return counted


def _surname(who: str, m: Dict[str, Any]) -> str:
    return c.normalize(m.get("last_names", {}).get(who, who))


def _moved(m: Dict[str, Any]) -> List[str]:
    """The men who were on base and are on another one now."""
    before, after = m.get("bases_before") or [], m.get("bases_after") or []
    return [_surname(who, m) for i, who in enumerate(before) if who and who in after and after.index(who) != i]


def _read(words: List[str], m: Dict[str, Any]) -> Tuple[str, List[int], Dict[str, List[int]]]:
    """The call as the patterns read it, where each word ends, and where each
    player is named. Names are taken out, because Walker isn't a walk."""
    batter = set(c.normalize(m.get("batter_last") or "").split())
    known = {part for name in [*m.get("last_names", {}).values(), m.get("fielder_last") or "", m.get("pitcher_last") or ""]
             for part in c.normalize(name).split()}
    spoken, named = [], []
    fresh = True  # at the start of a sentence, where any word has a capital
    for i, word in enumerate(words):
        plain = c.normalize(word)
        core = re.match(r"[\"'(]*(.*?)('s|')?([^\w']*)$", plain)
        name, owner, marks = core.group(1), core.group(2) or "", core.group(3)
        capital = word.lstrip("\"'(\u201c\u2018")[:1].isupper() and not (len(name) > 1 and name.isalpha() and word.strip("\"'(.,!?;:-").isupper())
        following = c.normalize(words[i + 1]).strip(".,!?;:'") if i + 1 < len(words) else ""
        first_name = words[i + 1][:1].isupper() and following in known | batter if following else False
        if capital and name in batter:
            plain = "he" + owner + marks
        elif capital and name not in ("i", "i'm", "i'll") and (name in known or not fresh or first_name):
            plain = "xx" + owner + marks
        named.append(name if capital else "")
        spoken.append(plain)
        fresh = bool(re.search(r"[.!?:\u2026]['\"\u201d)]*$|^-+$|\u2014$", word)) and name not in ("st", "mr", "jr", "dr")
    ends, places, at = [], {}, 0
    for word, name in zip(spoken, named):
        if name:
            places.setdefault(name, []).append(at)
        at += len(word)
        ends.append(at)
        at += 1
    return " ".join(spoken), ends, places


def told_after(text: str, m: Optional[Dict[str, Any]]) -> int:
    """How many words of ``text`` must be spoken before its news is out."""
    words = text.split()
    if not words or not m or m["kind"] not in ("play", "steal", "substitution"):
        return len(words)

    if m["kind"] == "substitution":
        t = " ".join(map(c.normalize, words))
        ends = [len(" ".join(map(c.normalize, words[:i]))) for i in range(1, len(words) + 1)]
        name = c._find(m["in_last"], t)
        news = name and name.end()
    elif m["kind"] == "steal":
        t, ends, _ = _read(words, {**m, "batter_last": m["runner_last"]})
        t = _without_past(t, m["inning"])
        off = [hit.end() for hit in re.finditer(_GOES, t)]
        news = _news(_STOLE if m["safe"] else _NAILED, t, off[-1] if off else 0)
    else:
        t, ends, names = _read(words, m)
        t = _without_past(t, m["inning"])
        news = result = _result_told(t, m)
        if news is not None:
            if m["runs"] and m["outcome"] != "HOME_RUN":
                runs = _runs_told(t, m, names, result)
                news = None if runs is None else max(news, runs)
            if news is not None:
                for who in _moved(m):  # "Ruth rounds second, and he holds up there"
                    later = [at for at in names.get(who, []) if at >= result]
                    if later:
                        news = max(news, _sentence_end(t, later[0]))
        if m["runs"]:  # the new score settles everything
            news = _earliest(news, _new_score(t, m["score_after"]))
    if news is None:
        return len(words)
    return next((i for i, end in enumerate(ends, 1) if end >= news), len(words))


def _without_past(t: str, inning: int) -> str:
    """``t`` with its clauses about the past blanked out, so places stay put."""
    kept = []
    for clause in re.split(r"(?<=[^\d])([.;!?,](?=\s|$)| - )", t):
        now = c._present(clause, inning)  # the clause, the start of it, or nothing
        kept.append(now + " " * (len(clause) - len(now)))
    return "".join(kept)
