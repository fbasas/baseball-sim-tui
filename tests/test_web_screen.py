"""The browser screen itself, run in Node on a pretend page (tests/support/screen.js)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
if not shutil.which("node"):
    pytest.skip("needs Node", allow_module_level=True)

from src.game.engine import steal_available  # noqa: E402
from tests.test_web import advance, always_go, client, data_dir, lahman, new_game, ok  # noqa: E402,F401

RUNNER = Path(__file__).parent / "support" / "screen.js"


def show(client, game, replies=(), press=None, **more):  # noqa: F811
    """Open ``game`` and press a button for each reply. Returns {opened, plays}."""
    done = subprocess.run(
        ["node", str(RUNNER)], capture_output=True, text=True, timeout=60, check=True,
        encoding="utf-8",
        input=json.dumps({"game": game, "options": ok(client.get("/api/options")),
                          "replies": list(replies), "press": press, **more}))
    return json.loads(done.stdout)


def watch(client, count):  # noqa: F811
    """Play ``count`` plays, then show them on the screen. Returns (reply, states)."""
    game = new_game(client)
    replies = [advance(client, game) for _ in range(count)]
    return list(zip(replies, show(client, game, replies)["plays"], strict=True))


ROLLED = ("play", "steal")


def rolled_at(reply):
    [at] = [i for i, line in enumerate(reply["log"]) if line["type"] in ROLLED]
    return at


def last_roll(game):
    facts = [line["facts"] for line in game["log"] if line["type"] in ROLLED][-1]
    return f"Last roll {facts['roll']:03d}, {facts['landed'].lower()}"


def test_a_game_under_way_opens_with_its_story_and_last_roll(client):  # noqa: F811
    game = new_game(client)
    for _ in range(4):
        advance(client, game)
    game = ok(client.get(f"/api/games/{game['id']}"))
    opened = show(client, game)["opened"]
    assert opened["problem"] == ""
    assert opened["lines"] and set(opened["lines"]) == {-1}
    assert last_roll(game) in opened["last"]
    assert (opened["roll"], opened["hit"]) == ("", [])  # the next batter's table


def test_a_finished_game_opens_without_a_table(client):  # noqa: F811
    game = new_game(client)
    advance(client, game, "end")
    opened = show(client, ok(client.get(f"/api/games/{game['id']}")))["opened"]
    assert (opened["problem"], opened["roll"]) == ("", None)
    assert opened["lines"]


@pytest.mark.parametrize("button, until", [("Finish half", "half"), ("Finish game", "end")])
def test_a_jump_shows_everything_at_once(client, button, until):  # noqa: F811
    game = new_game(client)
    reply = advance(client, game, until)
    [states] = show(client, game, [reply], press=button)["plays"]
    assert {s["problem"] for s in states} == {""}
    assert set(states[-1]["lines"]) == {-1}
    assert states[-1]["board"] != states[0]["board"]
    if until == "half":
        assert last_roll(reply) in states[-1]["last"]


def test_the_board_changes_at_the_word_that_tells_the_result_and_not_before(client):  # noqa: F811
    changed = 0
    for reply, states in watch(client, 25):
        at = rolled_at(reply)
        told = reply["log"][at]["told"]
        before = states[0]
        final = states[-1]
        for state in states[1:]:
            lines = state["lines"]
            if len(lines) <= at or not 0 <= lines[at] < told:
                continue
            if at == 0:  # with a pitching change first, the names on the cards may change
                assert state["cards"] == before["cards"]
                assert state["situation"] == before["situation"]
            assert state["board"] == before["board"]
        after = [s for s in states if len(s["lines"]) > at and s["lines"][at] >= told]
        assert all(s["cards"] == after[0]["cards"] for s in after)
        if after and after[0]["cards"] != before["cards"]:
            changed += 1
        assert final["button"] == "Next play"
        assert set(final["lines"]) == {-1}
    assert changed > 15  # nearly every play adds to somebody's line


def test_every_word_comes_on_its_own(client):  # noqa: F811
    for reply, states in watch(client, 5):
        first = [s["lines"][0] for s in states if s["lines"] and s["button"] == "Skip ahead"]
        steps = [n for n in dict.fromkeys(first) if n >= 0]
        assert steps == sorted(steps)
        assert set(range(1, len(reply["log"][0]["text"].split()))) <= set(steps)


def test_the_roll_waits_for_the_end_of_the_description(client):  # noqa: F811
    for reply, states in watch(client, 25):
        at = rolled_at(reply)
        play = reply["log"][at]
        shown = f"{play['facts']['roll']:03d}"
        during = [s for s in states[1:] if len(s["lines"]) > at and s["lines"][at] >= 0]
        assert during
        for state in during:
            assert (state["roll"], state["hit"]) == ("", [])
        # After a third out it stays up while the half-inning is summed up.
        rolled = [s for s in states if s["roll"]]
        assert rolled[0]["button"] == "Next play"
        for state in rolled:
            assert state["roll"] == shown
            [hit] = state["hit"]
            assert hit.startswith(play["facts"]["landed"])
            assert state["lines"][at] == -1  # told in full
        # Then the next batter's table is up, with nothing rolled on it yet.
        assert (states[-1]["roll"], states[-1]["hit"]) == ("", [])
        assert f"Roll {shown}, {play['facts']['landed'].lower()}." in rolled[0]["heard"]


def test_a_press_ends_the_roll_early_but_not_a_double_press(client):  # noqa: F811
    game = new_game(client)
    replies = [advance(client, game), advance(client, game)]  # nobody is out three times yet
    for again, plays in (100, 1), (600, 2):
        [states] = show(client, game, replies, again=again, presses=1)["plays"]
        first = replies[0]["log"][-1]["facts"]["roll"]
        up = [s["clock"] for s in states if s["roll"] == f"{first:03d}"][0]
        gone = [s["clock"] for s in states if s["clock"] > up and s["roll"] != f"{first:03d}"][0]
        assert (gone - up >= 2400) == (plays == 1)
        assert len({s["heard"] for s in states if "Roll " in s["heard"]}) == plays


def test_the_table_marks_each_range(client):  # noqa: F811
    game = new_game(client)
    kinds = [("bigger", False, "\u25b2"), ("smaller", False, "\u25bc"), ("same", False, "="),
             ("bigger", True, "\u25b2\u25b2"), ("smaller", True, "\u25bc\u25bc")]
    for row, (size, extreme, _) in zip(game["at_bat"]["chart"], kinds):
        row.update(size=size, extreme=extreme)
    table = show(client, game)["opened"]["table"]
    for cell, (size, extreme, mark) in zip(table, kinds):
        assert cell["text"].split()[-1] == mark
        assert cell["class"] == (f"extreme {size}" if extreme else "")


def test_a_steal_shows_its_own_two_rows_once_it_has_been_told(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr("src.game.engine.steal_available", always_go(steal_available))
    def rows(state):
        return " ".join(row["text"] for row in state["table"])

    told = 0
    for reply, states in watch(client, 25):
        line = reply["log"][rolled_at(reply)]
        if line["type"] != "steal":
            continue
        told += 1
        rolled = [s for s in states if s["roll"]]
        assert rolled and all("Safe 000" in rows(s) for s in rolled)
        assert all("Caught" not in rows(s) for s in states if not s["roll"])
    assert told


def test_the_user_sends_a_runner_from_the_screen(client):  # noqa: F811
    game = new_game(client, manage="home")
    while not game["steal"]:
        game = advance(client, game)
    game = ok(client.get(f"/api/games/{game['id']}"))
    option = game["steal"]
    reply = ok(client.post(f"/api/games/{game['id']}/steal",
                           json={"runner": option["runner"], "base": option["base"]}))
    [states] = show(client, game, [reply], press=f"Send {option['name']} to steal {option['base']}")["plays"]
    assert {s["problem"] for s in states} == {""}
    # Once the call begins there is nothing left to press, until he may go again.
    assert states[0]["offer"].startswith("Send ")
    begun = next(i for i, s in enumerate(states) if s["button"] == "Skip ahead")
    assert {s["offer"] for s in states[begun:]} == {""}
    assert f"{reply['log'][0]['facts']['roll']:03d}" in {s["roll"] for s in states}
