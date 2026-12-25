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


def sound(before, after, outcome="", over=False):
    [heard] = ask("reaction", [before, after, outcome, over])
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


def test_a_run_is_never_met_with_silence():
    loaded = board(bases="123"), board(outs=1, bases="12-", home=1)
    assert sound(*loaded, "SACRIFICE_FLY") == "cheer"


def test_the_end_of_the_game():
    late = {"inning": 9, "away": 3}
    walkoff = [board(home=3, **late), board(home=4, **late), "HOME_RUN", True]
    held_on = [board(batting="away", outs=2, home=4, **late), board(batting="away", outs=3, home=4, **late), "", True]
    lost = [board(outs=2, home=2, **late), board(outs=3, home=2, **late), "", True]
    tied = [board(outs=2, home=3, **late), board(outs=3, home=3, **late), "", True]
    short = [board(5, "away", 2, home=1), board(5, "away", 3, home=1), "", True]
    ends = ask("reaction", walkoff, held_on, lost, tied, short)
    assert [e and e["sound"] for e in ends] == ["roar", "roar", "groan", None, "roar"]
    ordinary = ask("reaction", [board(), board(home=1), "HOME_RUN"])[0]
    assert ends[0]["level"] > ordinary["level"]


def test_an_out_that_ends_nothing_gets_no_winners_roar():
    # In a few real games the home team batted first, so it leads with outs to come.
    assert sound(board(9, "home", 2, home=4), board(9, "home", 3, home=4)) is None


def test_a_new_half_is_not_a_play():
    assert sound(board(batting="away", outs=3, bases="123"), board()) is None


def test_the_murmur_rises_in_a_tight_spot():
    quiet, threat, tight, rout, over = ask(
        "tension", [board(inning=2)], [board(inning=2, bases="123")], [board(inning=9, bases="123", away=1)],
        [board(inning=9, bases="123", away=9)], [{**board(inning=9), "finished": True}])
    assert 0 <= quiet < threat < tight <= 1
    assert rout == over == 0


PRETEND_AUDIO = """
const audio = { currentTime: 0, state: "running", sources: [], gains: [], destination: {},
  createGain() {
    const node = { connect: (to) => to, disconnect() {}, gain: { value: 1, cancelScheduledValues() {}, setTargetAtTime(v) { this.value = v; } } };
    this.gains.push(node); return node; },
  createBufferSource() {
    const node = { playbackRate: {}, connect: (to) => to, start: (at) => { node.started = at; }, stop: (at) => { node.stopped = at; } };
    this.sources.push(node); return node; },
  decodeAudioData: async (name) => name };
globalThis.setTimeout = () => {};
"""


def play_sounds(steps):
    """Run ``steps`` on a real crowd with pretend sound. Returns what they give back."""
    code = re.sub(r"^export ", "", (STATIC / "crowd.js").read_text(encoding="utf-8"), flags=re.M)
    code += PRETEND_AUDIO + "(async () => { const crowd = makeCrowd(audio, async (name) => name); await crowd.ready;\n"
    code += f"const boards = {json.dumps([board(), board(home=1)])};\n"
    code += f"process.stdout.write(JSON.stringify((() => {{ {steps} }})())); }})();"
    done = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, timeout=60,
                          check=True, encoding="utf-8")
    return json.loads(done.stdout)


def test_a_reaction_starts_at_once():
    heard = play_sounds("""audio.currentTime = 7; crowd.react(...boards, "HOME_RUN", false);
                           return audio.sources.map((s) => [s.buffer, s.started]);""")
    assert heard == [["murmur", 0], ["buzz", 0], ["roar", 7]]


def test_the_crowd_drops_under_a_voice():
    normal, under, after = play_sounds("""const now = () => audio.gains[0].gain.value; const all = [now()];
        crowd.under(true); all.push(now()); crowd.under(false); all.push(now()); return all;""")
    assert under == normal / 2 and after == normal


def test_leaving_stops_the_loops_and_can_be_hurried():
    slow, fast, level = play_sounds("""const ends = () => audio.sources.map((s) => s.stopped);
        crowd.leave(5, 12); const slow = ends(); crowd.leave(); return [slow, ends(), audio.gains[0].gain.value];""")
    assert slow == [42, 42] and all(end < 1 for end in fast) and level == 0


def test_no_crowd_unless_it_is_asked_for(client):  # noqa: F811
    game = new_game(client)
    screen = show(client, game, [advance(client, game)])
    assert screen["ticked"] is False
    assert (screen["crowd"], screen["files"]) == ([], [])


def test_the_sounds_are_fetched_from_where_they_are(client):  # noqa: F811
    [file] = show(client, new_game(client), crowd=True)["files"]
    assert (STATIC / file).is_file()


SEEN = ("inning", "batting", "outs", "bases", "teams", "finished")


def seen(state):
    return json.dumps({key: state[key] for key in SEEN}, sort_keys=True)


def test_the_crowd_never_knows_before_the_listener(client):  # noqa: F811
    game = new_game(client)
    replies = [advance(client, game) for _ in range(25)]
    notes = show(client, game, replies, crowd=True)["crowd"]
    assert notes[0]["what"] == "made"
    assert len([n for n in notes if n["what"] == "react"]) == len(replies)
    told = {seen(game)}  # every board the listener can have seen by now
    for press, reply in enumerate(replies, start=1):
        at = rolled_at(reply)
        boards = [line.get("board", reply) for line in reply["log"]]
        told |= {seen(b) for b in boards[:at]}
        for note in (n for n in notes if n["press"] == press):
            if note["what"] == "react":
                line = reply["log"][at]
                assert note["said"] == min(line["told"], len(line["text"].split()))
                before, after, _, over = note["given"]
                assert seen(before) in told and seen(after) == seen(boards[at])
                assert over is False
                told |= {seen(b) for b in boards[at:]} | {seen(reply)}
                # First the play just told, and only then a new half.
                follows = notes[notes.index(note) + 1]
                assert follows["what"] == "see" and seen(follows["given"][0]) == seen(boards[at])
            elif note["what"] == "see":
                assert seen(note["given"][0]) in told


def test_a_jump_gets_no_reaction(client):  # noqa: F811
    game = new_game(client)
    notes = show(client, game, [advance(client, game, "half")], press="Finish half", crowd=True)["crowd"]
    assert "react" not in {n["what"] for n in notes}


def test_the_crowd_makes_room_for_a_voice_and_comes_back(client):  # noqa: F811
    game = new_game(client)
    notes = show(client, game, [advance(client, game) for _ in range(3)], crowd=True, aloud=True)["crowd"]
    for press in (1, 2, 3):
        under = [n["given"][0] for n in notes if n["what"] == "under" and n["press"] == press]
        assert True in under and under[-1] is False


@pytest.mark.parametrize("how", ["untick", "leave"])
def test_the_crowd_goes_when_told_to(client, how):  # noqa: F811
    last = show(client, new_game(client), crowd=True, then=how)["after"][-1]
    assert (last["what"], last["given"]) == ("leave", [])


@pytest.mark.parametrize("how", ["untick", "leave"])
def test_after_the_last_out_the_crowd_can_still_be_turned_off(client, how):  # noqa: F811
    game = new_game(client)
    replies = []
    while not replies or not replies[-1]["finished"]:
        replies.append(advance(client, game))
    for last in replies[:-1]:
        game["log"] += last["log"]
    game = {**replies[-2], "log": game["log"], "id": game["id"]}
    screen = show(client, game, replies[-1:], crowd=True, then=how)
    assert screen["offered"]
    [reaction] = [n for n in screen["crowd"] if n["what"] == "react"]
    assert reaction["given"][3] is True
    [slow] = [n for n in screen["crowd"] if n["what"] == "leave"]
    assert slow["given"] == [5, 12]
    last = screen["after"][-1]
    assert (last["what"], last["given"]) == ("leave", [])


def test_every_sound_is_there_and_has_its_source():
    names = set(re.findall(r'"(\w+)"', re.search(r"const SOUNDS = \[(.*?)\]", (STATIC / "crowd.js").read_text(encoding="utf-8"))[1]))
    assert names == {p.stem for p in (STATIC / "crowd").glob("*.mp3")}
    assert len(names) == 6
    sources = (STATIC / "crowd/SOURCES.md").read_text(encoding="utf-8")
    script = (STATIC.parents[2] / "scripts/build_crowd_sounds.py").read_text(encoding="utf-8")
    assert set(re.findall(r'"(?:dev|eval)/(\d+)"', script)) == set(re.findall(r"freesound\.org/s/(\d+)", sources))
