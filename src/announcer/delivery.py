"""How each part of a call should be said, for a voice that speaks it.

When a call will be spoken, the model puts a mark such as ``[rising]`` before each
part. ``split`` takes the marks out for the screen and the checker, and ``script``
turns the call into what the speech service reads. A call without marks, such as a
canned line, gets them from ``guess``.
"""

import re
from typing import Dict, List, Tuple

# What the speech service is told for each mark, chosen by listening tests. "hushed" must
# ask for a full voice: told only "hushed, suspenseful", the voice sinks to a murmur.
MARKS = {
    "easy": "relaxed, conversational radio announcer",
    "rising": "urgent, voice rising",
    "hushed": "tense, slow, building suspense, full voice",
    "shout": "shouting with excitement",
    "thrilled": "thrilled",
    "settle": "settling down, warm",
}

RULES = """
SPOKEN DELIVERY
- Your call will be spoken aloud. Show how to say it by putting one of these marks just before the words it applies to: [easy] relaxed; [rising] urgent, as the ball is in flight or the runner goes; [hushed] suspense; [shout] the big moment itself; [thrilled] delight just after it; [settle] coming back down to give the score.
- Begin every call with a mark. Add another only where the delivery changes. A routine play needs only [easy]. A big play usually takes three to five.
- Choose marks that suit your voice below: one who never shouts uses [hushed] or [thrilled] in the big moment.
- These marks are the only stage directions allowed. They are not words: nobody hears them, so they don't count toward the length and the call must make sense without them.
"""

_MARK = re.compile(r"\[([^\]\n]*)\][ \t]*")
_AVERAGE = re.compile(r"(\W*)\.(\d)(\d\d)(\W*)")  # .314
_UNITS = ("oh one two three four five six seven eight nine ten eleven twelve thirteen "
          "fourteen fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()


def split(text: str) -> Tuple[str, Dict[int, str]]:
    """The call as listeners read it, and the marks by the word they come before.

    Anything else in square brackets is dropped: it was never meant to be said.
    """
    clean, marks, at = "", {}, 0
    for found in _MARK.finditer(text):
        clean += text[at:found.start()]
        at = found.end()
        if clean and not clean[-1].isspace() and text[at:at + 1].isalnum():
            clean += " "  # "Deep.[shout] Gone" is two words
        name = found.group(1).strip().lower()
        if name in MARKS:
            marks[len(clean.split())] = name
    clean += text[at:]
    clean = re.sub(r"[ \t]+(?=\n|$)|(?<=\n)[ \t]+", "", clean).strip()
    words = len(clean.split())
    return clean, {word: mark for word, mark in marks.items() if word < words}


def guess(text: str, told: int, lively: bool) -> Dict[int, str]:
    """Marks for a call that has none, from ``told``, the number of words up to
    and including its news (see ``reveal.told_after``)."""
    words = text.split()
    if not lively or not words:
        return {0: "easy"}
    starts = [0] + [i for i in range(1, len(words)) if re.search(r"[.!?\u2026][\"')\u201d]*$", words[i - 1])]
    news = max(start for start in starts if start < max(told, 1))
    after = [start for start in starts if start > news]
    return {0: "easy", news: "rising", **dict(zip(after, ("thrilled", "settle")))}


def script(text: str, marks: Dict[int, str]) -> Tuple[str, List[str]]:
    """What the speech service reads, and each word of ``text`` as spelled there."""
    said, spoken = "", []
    for i, found in enumerate(re.finditer(r"(\S+)(\s*)", text)):
        word = _say(found.group(1))
        if i in marks:
            said += f"[{MARKS[marks[i]]}] "
        said += word + ("\n\n" if "\n" in found.group(2) else " " if found.group(2) else "")
        spoken.append(word)
    return said.strip(), spoken


def _say(word: str) -> str:
    """A batting average as an announcer says it: .314 is "three fourteen"."""
    average = _AVERAGE.fullmatch(word)
    if not average:
        return word
    before, first, rest, after = average.groups()
    n = int(rest)
    if n == 0:
        tail = "hundred" if first != "0" else "oh oh"
    elif n < 10:
        tail = f"oh {_UNITS[n]}"
    elif n < 20:
        tail = _UNITS[n]
    else:
        tail = _TENS[n // 10 - 2] + (f"-{_UNITS[n % 10]}" if n % 10 else "")
    return f"{before}{_UNITS[int(first)]} {tail}{after}"
