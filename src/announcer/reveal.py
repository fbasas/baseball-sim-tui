"""Finds the word of a call that gives its news away.

The screen speaks a call word by word, and must not show the result before the
announcer does. ``told_after`` says how many words have to be spoken first.

It leans late: a scoreboard that waits a few words too long spoils nothing. When
nothing in the call clearly tells the result, the answer is the whole call.
"""

import re
from typing import Any, Dict, List, Optional

from src.announcer import checker as c

# What each result is called while it happens. Words such as "looking" or
# "swinging" pass the checker but are also said of a man who is only waiting.
_NAMED = {
    **c._MUST,
    "STRIKEOUT_SWINGING": r"\bstr(?:ikes|uck) (?:\w+ )?out|\bstrikeout|\bstrike three|\bwhiffs|\bfan(?:s|ned)\b|\bswing.{0,30}miss(?:es)?\b"
                          r"|\bgoes down swinging|\bdown on strikes|\bpunch(?:es)? (?:him |[\w-]+ )?out",
    "STRIKEOUT_LOOKING": r"\bstr(?:ikes|uck) (?:\w+ )?out|\bstrikeout|\bstrike three|\bthird strike|\br[iu]ngs? (?:[\w-]+ )?up|\bcaught (?:looking|staring)"
                         r"|\bfrozen\b|\b(?:down|out) looking|\bpunch(?:es)? (?:him |[\w-]+ )?out",
}
_OUT = "|".join([
    r"\bouts?\b", c._CAUGHT, c._THROWN, c._RETIRED, c._GOT, c._ENDED,
    r"\b(?:one|two|three) (?:away|down|gone)\b", r"\b(?:that's|that is|that makes) (?:one|two|three)\b",
    r"\bput away\b", r"\bgloved?\b", r"\btracks? (?:it|this one|that one) down\b", r"\bends it\b",
])
_RUNS_IN = "|".join([c._SCORING, c._SCORED, r"\bruns? in\b", r"\ball the way around\b", r"\bties (?:it|the game)\b"])
# "a home run would tie it", "the home run king", "looking for a hit"
_NOT_YET = r" (?:would|could|might|can|ties|king|champion|hitter|leader|title|crown|record|away|here|or)\b"
_SCORE = rf"\b({c._NUM})(?: to |-)({c._NUM})\b"


def _told(pattern: str, t: str, start: int = 0) -> Optional[int]:
    """Where the first mention of ``pattern`` as a fact ends."""
    for hit in c._claims(pattern, t):
        if hit.start() >= start and not re.match(_NOT_YET, t[hit.end():]):
            return hit.end()
    return None


def _result_told(t: str, m: Dict[str, Any]) -> Optional[int]:
    outcome = m["outcome"]
    if outcome in c._CONTACT:  # how it was hit is no secret; that it was an out is
        contact = re.search(c._CONTACT[outcome], t)
        start = contact.start() if contact else 0
        found = [_told(_OUT, t, start)] + [
            count.end() for count in re.finditer(c._MEN_OUT, t)
            if count.start() >= start and c._UNITS.get(count.group(2)) == m["outs_after"]]
        return min((at for at in found if at is not None), default=None)
    # A verb that can only be the play itself beats a looser word before it.
    for pattern, fits in c._ONLY:
        if outcome in fits and len(fits) <= 2 and (at := _told(pattern, t)):
            return at
    named = _told(_NAMED.get(outcome, "$^"), t)
    if named is None and outcome in c._OWN:
        named = _told(c._EVIDENCE[c._OWN[outcome][0]], t)
    if named is None:  # "loses him to a walk" reads like a wish: take the last such word
        named = max((hit.end() for hit in re.finditer(_NAMED.get(outcome, "$^"), t)), default=None)
    return named


def _runs_told(t: str, m: Dict[str, Any]) -> Optional[int]:
    if m["outcome"] == "HOME_RUN":
        return 0
    found = [_told(_RUNS_IN, t)]
    for hit in re.finditer(_SCORE, t):
        if sorted((c._value(hit.group(1)), c._value(hit.group(2)))) == sorted(m["score_after"]):
            found.append(hit.end())
            break
    return min((at for at in found if at is not None), default=None)


def told_after(text: str, m: Optional[Dict[str, Any]]) -> int:
    """How many words of ``text`` must be spoken before its news is out."""
    words = text.split()
    everything = len(words)
    if not m or m["kind"] not in ("play", "substitution"):
        return everything

    # Each word as the checker reads it, less what it says about the past, with
    # the place where each word ends.
    spoken: List[str] = [c.normalize(word) for word in words]
    t = " ".join(spoken)
    ends, at = [], 0
    for word in spoken:
        at += len(word)
        ends.append(at)
        at += 1

    if m["kind"] == "substitution":
        name = c._find(m["in_last"], t)
        news = name and name.end()
    else:
        t = _without_past(t, m["inning"])
        news = _result_told(t, m)
        if news is not None and m["runs"]:
            runs = _runs_told(t, m)
            news = None if runs is None else max(news, runs)
    if news is None:
        return everything
    return next(i for i, end in enumerate(ends, 1) if end >= news)


def _without_past(t: str, inning: int) -> str:
    """``t`` with its clauses about the past blanked out, so places stay put."""
    kept = []
    for clause in re.split(r"(?<=[^\d])([.;!?,](?=\s|$)| - )", t):
        now = c._present(clause, inning)  # the clause, the start of it, or nothing
        kept.append(now + " " * (len(clause) - len(now)))
    return "".join(kept)
