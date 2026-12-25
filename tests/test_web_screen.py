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

from tests.test_web import advance, client, data_dir, lahman, new_game, ok  # noqa: E402,F401

RUNNER = Path(__file__).parent / "support" / "screen.js"


def watch(client, count):  # noqa: F811
    """Play ``count`` plays, then show them on the screen. Returns (reply, states)."""
    game = new_game(client)
    replies = [advance(client, game) for _ in range(count)]
    done = subprocess.run(
        ["node", str(RUNNER)], capture_output=True, text=True, timeout=60, check=True,
        encoding="utf-8",
        input=json.dumps({"game": game, "options": ok(client.get("/api/options")), "replies": replies}))
    return list(zip(replies, json.loads(done.stdout), strict=True))


def test_the_board_changes_at_the_word_that_tells_the_result_and_not_before(client):  # noqa: F811
    changed = 0
    for reply, states in watch(client, 25):
        at = [line["type"] for line in reply["log"]].index("play")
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
        at = [line["type"] for line in reply["log"]].index("play")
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
