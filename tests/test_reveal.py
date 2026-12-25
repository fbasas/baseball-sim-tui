"""Which word of a call gives the result away. "|" marks the place."""

import json
from pathlib import Path

import pytest

from src.announcer.reveal import told_after
from src.game import narrative

MOMENTS = json.loads(
    (Path(__file__).parents[1] / "docs/samples/announcer/game.json").read_text(encoding="utf-8"))


def play(outcome, runs=0, **facts):
    return {"kind": "play", "outcome": outcome, "inning": 5, "runs": runs,
            "outs_after": 1, "score_after": [2, 3], **facts}


MEN = {name: name for name in ("Ruth", "Gehrig", "Combs", "Amoros", "Gilliam", "Reese", "Hoyt")}


def at_bat(outcome, runs=0, **facts):
    """Gehrig bats with Ruth on first; he is moved to second unless told otherwise."""
    return play(outcome, runs, **{
        "batter_last": "Gehrig", "last_names": MEN, "outs_before": 1, "outs_after": 2,
        "bases_before": ["Ruth", None, None], "bases_after": ["Ruth", None, None], "scored": [], **facts})


ON_SECOND = {"bases_after": ["Gehrig", "Ruth", None], "outs_after": 1}
TWO_SCORE = {"outs_after": 1, "scored": ["Combs", "Ruth"], "bases_before": [None, "Ruth", "Combs"]}


@pytest.mark.parametrize("moment, marked", [
    (at_bat("SINGLE", bases_before=[None] * 3), "Now it's Gehrig, looking for a hit. He lines a single| to center, his second."),
    (at_bat("GROUNDOUT"), "One out for Gehrig. He grounds to short, and Reese throws him out|, and that's two."),
    (at_bat("GROUNDOUT"), "Gehrig hits it on the ground to Gilliam, over to first. Two out| in the 5th."),
    (at_bat("STRIKEOUT_LOOKING"), "Gehrig, looking for his first hit, watches strike three.| He can't believe it."),
    # Words that only lead up to an out.
    (at_bat("FLYOUT"), "Gehrig sends a fly ball out to left. Amoros is waiting, he looks up, and he's got it.| Two away."),
    (at_bat("GROUNDOUT"), "Ground ball to Gilliam. He throws to first, it's a close one, and Gehrig is out!| Two down."),
    (at_bat("STRIKEOUT_SWINGING"), "Strike three is what Hoyt wants, and Gehrig goes down swinging.| Two away."),
    # Results that are only talked about.
    (at_bat("HOME_RUN", 2), "Gehrig has 47 home runs this year, and a home run would tie it. High drive to right, and it's gone!| 3 to 2."),
    (at_bat("HOME_RUN", 2), "Gehrig homered in the 1st. Here's another drive, into the seats, but foul! Again, deep, and it's gone!| 3 to 2, Yankees."),
    (at_bat("SINGLE", **ON_SECOND), "Ruth is on first with a single. Gehrig swings, a drive to center, and it's a base hit! Ruth stops at second.| Two on."),
    # A setup that recalls another result, or has numbers like a score.
    (at_bat("HOME_RUN", 2), "Last time up, Gehrig homered. He hits one high and deep to right, and it's gone!| 3 to 2, Yankees."),
    (at_bat("STRIKEOUT_SWINGING"), "Hoyt got a strikeout for the first out, and here's Gehrig. He swings and misses, strike three.| Two away."),
    (at_bat("SINGLE", **ON_SECOND), "Ruth's single brings up Gehrig. He lines one to right, a base hit. Ruth stops at second.| Two on."),
    (at_bat("HOME_RUN", 1, score_after=[1, 1]), "One on and one out for Gehrig. He drives one to right, and that ball is gone!| All even."),
    (at_bat("HOME_RUN", 1, score_after=[1, 4]), "Gehrig is one for four today. He drives one to right, and that ball is gone!| 4 to 1."),
    # The runs, and what the runners do, are part of the news.
    (at_bat("SINGLE", 1, scored=["Ruth"], outs_after=1), "A single for Gehrig, and here comes Ruth, he'll try for the plate, and he scores!| 3 to 2 now."),
    (at_bat("DOUBLE", 2, **TWO_SCORE), "Gehrig doubles to left! Combs scores, and here comes Ruth, the throw to the plate, and he scores too!| Yankees by one."),
    (at_bat("SINGLE", 2, **TWO_SCORE), "Gehrig singles! Combs scores, and here comes Ruth, the throw, and he's in there! It's 3 to 2,| New York."),
    (at_bat("SINGLE", **ON_SECOND), "Gehrig singles to center! Ruth rounds second, he's thinking about third, and he holds up there.| One out."),
    (at_bat("DOUBLE", 1, scored=["Ruth"], outs_after=1), "Hoyt comes home with it... Gehrig doubles! Ruth comes home.| 3 to 2 now."),
    # Names that sound like results.
    (at_bat("WALK", batter_last="Walker", **{**ON_SECOND, "bases_after": ["Walker", "Ruth", None]}), "Walker shows patience and draws a free pass.| Two on."),
    ({"kind": "substitution", "in_last": "Thomas"}, "Hoyt is done for the day. The new man is Myles Thomas,| a right-hander."),
])
def test_the_board_waits_for_the_word_that_tells_it(moment, marked):
    before, after = marked.split("|")
    assert told_after(before + after, moment) == len(before.split())


def test_when_nothing_tells_the_result_the_board_waits_for_the_whole_call():
    text = "Ruth had no chance on that one, and he knows it."
    assert told_after(text, play("STRIKEOUT_SWINGING")) == len(text.split())
    assert told_after("Five words, but no facts.", None) == 5
    assert told_after("", play("SINGLE")) == 0


def test_runs_that_are_never_mentioned_hold_the_board_to_the_end():
    text = "Gehrig singles to left. That was hit hard."
    assert told_after(text, play("SINGLE", 1)) == len(text.split())


def test_marks_and_accents_do_not_move_the_place():
    text = "Pedro Mart\u00ednez \u2014 the batter\u2019s up \u2026 and he singles to left."
    assert told_after(text, play("SINGLE")) == text.split().index("singles") + 1


def test_every_canned_line_has_a_place_inside_it():
    for outcome, lines in narrative._TEMPLATES.items():
        for line in lines:
            text = line.format(batter="Ruth", pitcher="Hoyt")
            assert 1 <= told_after(text, play(outcome.name)) <= len(text.split())


def test_every_moment_of_a_real_recording_can_be_read():
    for moment in MOMENTS:
        assert told_after("Two words", moment) == 2
