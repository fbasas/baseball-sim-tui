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


@pytest.mark.parametrize("moment, marked", [
    (play("SINGLE"), "Now it's Ruth, looking for a hit. He lines a single| to center, his second."),
    (play("FLYOUT"), "Ruth sends a fly ball to deep center, Snider drifts back, and he makes the catch.| One away."),
    (play("GROUNDOUT", outs_after=2), "One out for Ruth. He grounds to short, and Reese throws| him out."),
    (play("GROUNDOUT", outs_after=2), "Ruth hits it on the ground to Hodges. Two out| in the 5th."),
    (play("STRIKEOUT_LOOKING"), "Ruth, looking for his first hit, takes strike three.| He can't believe it."),
    # Home runs that are only talked about.
    (play("HOME_RUN", 1), "Ruth has 60 home runs this year, and a home run would tie it. High drive to right, and it's gone!| 3 to 2."),
    (play("HOME_RUN", 1), "Ruth homered in the 1st. Here's another drive, deep, into the seats!| 3 to 2, Yankees."),
    # The runs are part of the news.
    (play("SINGLE", 1), "A single for Gehrig, and here comes Ruth, he'll try for the plate, and he scores!| 3 to 2 now."),
    (play("DOUBLE", 2), "Ruth is around third and he scores, Combs scores, and Gehrig has a double!| Yankees by one."),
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
