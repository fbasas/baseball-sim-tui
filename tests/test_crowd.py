"""The crowd noise: what it reacts to, and that it never gives a play away."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
if not shutil.which("node"):
    pytest.skip("needs Node", allow_module_level=True)

from tests.test_web import advance, client, data_dir, lahman, new_game  # noqa: E402,F401
from tests.test_web_screen import rolled_at, show  # noqa: E402

STATIC = Path(__file__).resolve().parents[1] / "src/web/static"


def ask(function, *cases):
    """Call a function of crowd.js once for each case, a list of arguments."""
    code = re.sub(r"^export ", "", (STATIC / "crowd.js").read_text(encoding="utf-8"), flags=re.M)
    code += f"\nprocess.stdout.write(JSON.stringify({json.dumps(cases)}.map((given) => {function}(...given))));"
    done = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, timeout=60,
                          check=True, encoding="utf-8")
    return json.loads(done.stdout)


def board(inning=3, batting="home", outs=0, bases="---", away=0, home=0):
    return {"inning": inning, "half": "top" if batting == "away" else "bottom", "batting": batting,
            "outs": outs, "bases": [None if c == "-" else "Someone" for c in bases], "finished": False,
            "teams": {"away": {"runs": away}, "home": {"runs": home}}}


def sound(before, after, outcome=""):
    [heard] = ask("reaction", [before, after, outcome])
    return heard and heard["sound"]


@pytest.mark.parametrize("batting, expected", [("home", "roar"), ("away", "groan")])
def test_a_home_run_depends_on_who_hit_it(batting, expected):
    before = board(batting=batting)
    assert sound(before, board(batting=batting, **{batting: 1}), "HOME_RUN") == expected


def test_a_home_teams_out_is_quiet_and_a_visitors_out_is_applauded():
    assert sound(board(), board(outs=1), "GROUNDOUT") is None
    assert sound(board(batting="away"), board(batting="away", outs=1), "GROUNDOUT") == "applause"
    # The third out of a quiet half is applauded as well.
    assert sound(board(batting="away", outs=2), board(batting="away", outs=3), "FLYOUT") == "applause"


def test_getting_out_of_trouble_is_cheered():
    jam = {"batting": "away", "bases": "123"}
    assert sound(board(outs=2, **jam), board(outs=3, **jam), "FLYOUT") == "cheer"
    assert sound(board(outs=2, inning=8, **jam), board(outs=3, inning=8, **jam), "STRIKEOUT_SWINGING") == "roar"


def test_a_run_on_an_out_is_cheered():
    assert sound(board(outs=1, bases="--3"), board(outs=2, home=1), "SACRIFICE_FLY") == "cheer"


def test_a_steal_counts_too():
    assert sound(board(outs=1, bases="1--"), board(outs=1, bases="-2-")) == "applause"
    assert sound(board(inning=9, outs=0, bases="1--", away=1), board(inning=9, outs=1, away=1)) == "groan"


def test_the_end_of_the_game():
    late = {"inning": 9, "away": 3}
    walkoff = [board(home=3, **late), board(home=4, **late), "HOME_RUN"]
    held_on = [board(batting="away", outs=2, home=4, **late), board(batting="away", outs=3, home=4, **late), ""]
    lost = [board(outs=2, home=2, **late), board(outs=3, home=2, **late), ""]
    tied = [board(outs=2, home=3, **late), board(outs=3, home=3, **late), ""]
    ends = ask("reaction", walkoff, held_on, lost, tied)
    assert [e and e["sound"] for e in ends] == ["roar", "roar", "groan", None]
    ordinary = ask("reaction", [board(), board(home=1), "HOME_RUN"])[0]
    assert ends[0]["level"] > ordinary["level"]


def test_a_new_half_is_not_a_play():
    assert sound(board(batting="away", outs=3, bases="123"), board()) is None


def test_the_murmur_rises_in_a_tight_spot():
    quiet, threat, tight, rout, over = ask(
        "tension", [board(inning=2)], [board(inning=2, bases="123")], [board(inning=9, bases="123", away=1)],
        [board(inning=9, bases="123", away=9)], [{**board(inning=9), "finished": True}])
    assert 0 <= quiet < threat < tight <= 1
    assert rout == over == 0


def test_no_crowd_unless_it_is_asked_for(client):  # noqa: F811
    game = new_game(client)
    assert show(client, game, [advance(client, game)])["crowd"] == []


def test_the_crowd_never_knows_before_the_listener(client):  # noqa: F811
    game = new_game(client)
    replies = [advance(client, game) for _ in range(25)]
    notes = show(client, game, replies, crowd=True)["crowd"]
    assert notes[0]["what"] == "made"
    reacted = [n for n in notes if n["what"] == "react"]
    assert len(reacted) == len(replies)
    for reply, note in zip(replies, reacted, strict=True):
        line = reply["log"][rolled_at(reply)]
        assert note["said"] == min(line["told"], len(line["text"].split()))
        assert note["given"][1] == line.get("board", {k: reply[k] for k in note["given"][1]})
        assert note["given"][0] != note["given"][1]
    # Between one reaction and the next it sees only boards that have been told.
    told = None
    for note in notes:
        if note["what"] == "react":
            told = note["given"][1]
        elif note["what"] == "see" and told:
            assert note["given"][0]["teams"]["home"]["runs"] == told["teams"]["home"]["runs"]
            assert note["given"][0]["teams"]["away"]["runs"] == told["teams"]["away"]["runs"]


def test_every_sound_is_there_and_has_its_source():
    names = set(re.findall(r'"(\w+)"', re.search(r"const SOUNDS = \[(.*?)\]", (STATIC / "crowd.js").read_text(encoding="utf-8"))[1]))
    assert names == {p.stem for p in (STATIC / "crowd").glob("*.mp3")}
    assert len(names) == 6
    sources = (STATIC / "crowd/SOURCES.md").read_text(encoding="utf-8")
    script = (STATIC.parents[2] / "scripts/build_crowd_sounds.py").read_text(encoding="utf-8")
    assert set(re.findall(r'"(?:dev|eval)/(\d+)"', script)) == set(re.findall(r"freesound\.org/s/(\d+)", sources))
