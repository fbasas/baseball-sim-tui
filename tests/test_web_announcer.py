"""The AI announcer in the web app, with a stand-in model. Nothing here is paid for."""

import json
import sqlite3
import threading
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from src.announcer import checker  # noqa: E402
from src.announcer.model import ModelError, Reply  # noqa: E402
from src.data.lahman import LahmanRepository  # noqa: E402
from src.web import booth as web_booth  # noqa: E402
from src.web.app import create_app  # noqa: E402
from src.web.booth import Booth, configured, daily_cap  # noqa: E402
from src.web.game import MAX_OPENINGS, WebGame  # noqa: E402
from tests.test_web import (  # noqa: E402,F401
    advance, data_dir, lahman, load_two, new_game, new_season, ok, pick,
)


class StandIn:
    """Answers "Call 1", "Call 2" and so on; the facts it was sent are kept."""

    name, effort = "stand-in", "low"

    def __init__(self, cost=0.01):
        self.cost = cost
        self.asked = []
        self.error = None
        self.gate = threading.Event()
        self.gate.set()

    def ceiling(self, system, messages):
        return self.cost

    def reply(self, system, messages):
        self.asked.append([dict(m) for m in messages])
        number = len(self.asked)
        assert self.gate.wait(10)
        if self.error:
            raise self.error
        return Reply(f"Call {number}", self.cost, {})


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setattr(checker, "check", lambda *_: [])  # tested in test_announcer.py
    return StandIn()


@pytest.fixture
def serve(lahman, data_dir):  # noqa: F811
    """Start a server on the same saved data; earlier ones are closed at the end."""
    running = []

    def start(model, **caps):
        client = TestClient(create_app(
            lahman, data_dir, make_booth=lambda store, path: Booth(
                store, path, model and (lambda slow: model), **caps)))
        client.__enter__()
        running.append(client)
        return client

    yield start
    for client in running:
        client.__exit__(None, None, None)


def calls(client, game, since=0):
    return ok(client.get(f"/api/games/{game['id']}/calls", params={"since": since}))["calls"]


def settled(client, game, since=0):
    """The calls, once none is waiting."""
    for _ in range(500):
        found = calls(client, game, since)
        if not any(c["state"] == "waiting" for c in found):
            return found
        time.sleep(0.01)
    raise AssertionError(f"still waiting: {found}")


def choose(client, game, voice):
    return ok(client.post(f"/api/games/{game['id']}/voice", json={"voice": voice}))


def until_asked(model, times):
    for _ in range(500):
        if len(model.asked) >= times:
            return
        time.sleep(0.01)
    raise AssertionError(f"asked {len(model.asked)} times, not {times}")


# --- Off unless asked for ------------------------------------------------------


def test_no_model_is_called_unless_a_listener_turns_it_on(serve, model):
    client = serve(model)
    game = new_game(client)
    assert game["voice"] is None and game["can_announce"]
    done = advance(client, game, "end")
    assert calls(client, game) == [] and model.asked == []
    assert all(line["state"] is None for line in done["log"])


def test_a_server_without_a_key_offers_no_voices(serve):
    client = serve(None)
    assert ok(client.get("/api/options"))["voices"] == []
    game = new_game(client)
    assert client.post(f"/api/games/{game['id']}/voice", json={"voice": "storyteller"}).status_code == 409
    body = {"away": pick(0), "home": pick(1), "voice": "storyteller"}
    assert client.post("/api/games", json=body).status_code == 409
    assert advance(client, game)["log"]


@pytest.mark.parametrize("env,expected", [
    ({}, False),
    ({"ANTHROPIC_API_KEY": "x"}, False),
    ({"ANNOUNCER_API_KEY": "x"}, True),
    ({"ANNOUNCER_API_KEY": "x", "RAILWAY_SERVICE_ID": "s"}, True),
])
def test_only_its_own_key_turns_it_on(monkeypatch, env, expected):
    for name in list(web_booth.os.environ):
        if name.startswith("RAILWAY_") or name in (
                "ANTHROPIC_API_KEY", "ANNOUNCER_API_KEY"):
            monkeypatch.delenv(name)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(web_booth.importlib.util, "find_spec", lambda _: object())
    assert configured() is expected
    monkeypatch.setattr(web_booth.importlib.util, "find_spec", lambda _: None)
    assert configured() is False


def test_the_daily_cap_setting(monkeypatch):
    monkeypatch.delenv("ANNOUNCER_DAILY_CAP", raising=False)
    assert daily_cap() == web_booth.DAILY_CAP
    monkeypatch.setenv("ANNOUNCER_DAILY_CAP", "2.5")
    assert daily_cap() == 2.5
    for bad in ("lots", "-1", "nan", "inf"):
        monkeypatch.setenv("ANNOUNCER_DAILY_CAP", bad)
        with pytest.raises(RuntimeError, match="ANNOUNCER_DAILY_CAP"):
            daily_cap()


# --- Calling a game --------------------------------------------------------------


def test_the_canned_line_comes_first_and_the_call_replaces_it(serve, model):
    client = serve(model)
    model.gate.clear()
    game = new_game(client, voice="storyteller")
    opening = game["log"][0]
    assert opening["state"] == "waiting" and opening["text"]
    model.gate.set()
    assert settled(client, game) == [{"entry": 0, "text": "Call 1", "state": "ai", "told": 2}]
    saved = ok(client.get(f"/api/games/{game['id']}"))["log"][0]
    assert (saved["text"], saved["state"]) == ("Call 1", "ai")


def test_each_call_says_how_far_in_its_result_comes(serve, model):
    client = serve(model)
    game = advance(client, new_game(client, voice="storyteller"))
    for call in settled(client, game):  # "Call 2" tells nothing, so all of it
        assert call["told"] == len(call["text"].split())


def test_calls_are_made_in_order_and_remember_the_earlier_ones(serve, model):
    client = serve(model)
    model.gate.clear()
    game = new_game(client, voice="bleachers")
    for _ in range(4):
        advance(client, game)
    model.gate.set()
    done = settled(client, game)
    assert [c["text"] for c in done] == [f"Call {i + 1}" for i in range(len(done))]
    assert [c["entry"] for c in done] == sorted(c["entry"] for c in done)
    said = [m["content"] for m in model.asked[-1] if m["role"] == "assistant"]
    assert said == [f"Call {i + 1}" for i in range(len(done) - 1)]
    assert [len(a) for a in model.asked] == list(range(1, 2 * len(done), 2))
    assert calls(client, game, since=done[-1]["entry"]) == done[-1:]


def test_the_game_goes_on_while_the_model_thinks(serve, model):
    client = serve(model)
    model.gate.clear()
    game = new_game(client, voice="storyteller")
    until_asked(model, 1)
    before = time.monotonic()
    advance(client, game)
    new_game(client)
    assert calls(client, game)[0]["state"] == "waiting"
    assert time.monotonic() - before < 5  # the gate is still shut
    model.gate.set()
    settled(client, game)


def test_after_a_jump_only_the_last_play_is_called(serve, model):
    client = serve(model)
    game = new_game(client, voice="storyteller")
    settled(client, game)
    advance(client, game, "half")
    half = settled(client, game, since=1)
    assert [c["state"] for c in half] == ["canned"] * (len(half) - 1) + ["ai"]
    done = advance(client, game, "end")
    assert done["finished"]
    states = [c["state"] for c in settled(client, game, since=1 + len(half))]
    assert set(states[:-1]) == {"canned"} and states[-1] == "ai"
    assert len(model.asked) == 3
    assert "signing off" in model.asked[-1][-1]["content"]


def test_turning_a_voice_on_changing_it_and_turning_it_off(serve, model):
    client = serve(model)
    game = new_game(client)
    advance(client, game, "half")
    joined = choose(client, game, "storyteller")
    assert joined["voice"] == "storyteller" and len(joined["log"]) == 1
    settled(client, game)
    assert len(model.asked) == 1 and len(model.asked[0]) == 1
    assert "taking over" in model.asked[0][0]["content"]

    assert choose(client, game, "storyteller")["log"] == []  # nothing new to pay for
    choose(client, game, "bleachers")
    settled(client, game)
    assert len(model.asked) == 2 and len(model.asked[1]) == 1  # does not recall the other's

    assert choose(client, game, None)["voice"] is None
    advance(client, game)
    settled(client, game)
    assert len(model.asked) == 2


def test_the_announcer_can_be_changed_only_so_often(serve, model):
    client = serve(model)
    game = new_game(client)
    other = {"storyteller": "bleachers", "bleachers": "storyteller"}
    voice = "bleachers"
    for _ in range(MAX_OPENINGS - 1):  # the game's own opening is the first
        voice = other[voice]
        choose(client, game, voice)
    url = f"/api/games/{game['id']}/voice"
    assert client.post(url, json={"voice": other[voice]}).status_code == 409
    after = ok(client.get(f"/api/games/{game['id']}"))
    assert after["voice"] == voice and after["log_size"] == MAX_OPENINGS
    assert choose(client, game, None)["voice"] is None  # off always works
    assert client.post(url, json={"voice": voice}).status_code == 409
    assert advance(client, game)["log"]


def test_turning_it_off_leaves_the_canned_line_on_calls_in_progress(serve, model):
    client = serve(model)
    model.gate.clear()
    game = new_game(client, voice="storyteller")
    canned = game["log"][0]["text"]
    advance(client, game)
    until_asked(model, 1)
    choose(client, game, None)
    model.gate.set()
    client.app.state.service.booth.close()
    assert {c["state"] for c in calls(client, game)} == {"off"}
    assert calls(client, game)[0]["text"] == canned
    assert len(model.asked) == 1


def test_a_finished_game_takes_no_new_announcer(serve, model):
    client = serve(model)
    game = new_game(client)
    assert not advance(client, game, "end")["can_announce"]
    assert client.post(f"/api/games/{game['id']}/voice", json={"voice": "storyteller"}).status_code == 409


def test_unknown_voices_and_places_are_refused(serve, model):
    client = serve(model)
    game = new_game(client)
    path = f"/api/games/{game['id']}"
    assert client.post(f"{path}/voice", json={"voice": "nobody"}).status_code == 422
    assert client.post(f"{path}/voice", json={}).status_code == 422
    assert client.get(f"{path}/calls", params={"since": -1}).status_code == 422


def test_deleting_a_game_deletes_its_calls_even_in_progress(serve, model, data_dir):  # noqa: F811
    client = serve(model)
    model.gate.clear()
    game = new_game(client, voice="storyteller")
    until_asked(model, 1)
    assert client.delete(f"/api/games/{game['id']}").status_code == 204
    model.gate.set()
    client.app.state.service.booth.close()
    db = sqlite3.connect(data_dir / "app.sqlite")
    assert db.execute("SELECT COUNT(*) FROM calls").fetchone() == (0,)
    db.close()


def test_a_league_game_can_be_announced(serve, model):
    client = serve(model)
    season = new_season(client)
    game = ok(client.post(f"/api/seasons/{season['id']}/play"))
    choose(client, game, "storyteller")
    advance(client, game)
    assert {c["state"] for c in settled(client, game)} == {"ai"}


# --- When things go wrong ----------------------------------------------------------


def test_waiting_calls_are_made_after_a_restart(serve, model):
    client = serve(model)
    client.app.state.service.booth.close()  # as when the server stops
    game = new_game(client, voice="storyteller")
    advance(client, game)
    assert {c["state"] for c in calls(client, game)} == {"waiting"}
    again = serve(model)
    done = settled(again, game)
    assert {c["state"] for c in done} == {"ai"} and len(model.asked) == len(done)


def test_restarting_does_not_pay_twice_for_a_call(serve, model):
    client = serve(model)
    game = new_game(client, voice="storyteller")
    settled(client, game)
    again = serve(model)
    advance(again, game)
    done = settled(again, game)
    assert len(model.asked) == len(done)
    assert model.asked[-1][1]["content"] == "Call 1"


def test_past_the_game_cap_the_canned_lines_stay(serve, model):
    client = serve(model, game_cap=0.015)
    game = new_game(client, voice="storyteller")
    canned = advance(client, game)["log"][0]["text"]
    done = settled(client, game)
    assert [c["state"] for c in done][:2] == ["ai", "over_budget"]
    assert done[1]["text"] == canned and len(model.asked) == 1


def test_the_daily_cap_covers_every_game(serve, model):
    client = serve(model, cap_a_day=0.015)
    first = new_game(client, voice="storyteller")
    assert settled(client, first)[0]["state"] == "ai"
    second = new_game(client, voice="storyteller")
    advance(client, second)
    done = settled(client, second)
    assert done[0]["state"] == "ai"  # the same matchup's opening was saved, so it is free
    assert done[-1]["state"] == "over_budget"
    assert len(model.asked) == 1


def test_an_outage_keeps_the_canned_line_and_the_model_is_tried_again(serve, model):
    client = serve(model)
    model.error = ModelError("RateLimitError: secret details")
    game = new_game(client, voice="storyteller")
    canned = game["log"][0]["text"]
    assert settled(client, game) == [{"entry": 0, "text": canned, "state": "trouble", "told": len(canned.split())}]
    assert "secret" not in client.get(f"/api/games/{game['id']}").text
    model.error = None
    advance(client, game)
    assert settled(client, game, since=1)[0]["state"] == "ai"


def test_a_model_that_is_down_is_rested_for_every_game(serve, model):
    client = serve(model)
    model.error = ModelError("AuthenticationError", fatal=True)
    first = new_game(client, voice="storyteller")
    settled(client, first)
    second = new_game(client, voice="storyteller")
    advance(client, second)
    assert {c["state"] for c in settled(client, second)} == {"trouble"}
    assert len(model.asked) == 1
    client.app.state.service.booth._outages._until = 0  # its rest is over
    model.error = None
    advance(client, second)
    assert settled(client, second)[-1]["state"] == "ai"


def test_a_rejected_call_is_logged_and_never_shown(serve, model, monkeypatch, caplog):
    client = serve(model)
    monkeypatch.setattr(checker, "check", lambda *_: ["wrong score"])
    game = new_game(client, voice="storyteller")
    canned = game["log"][0]["text"]
    assert settled(client, game) == [{"entry": 0, "text": canned, "state": "canned", "told": len(canned.split())}]
    assert len(model.asked) == 2  # one retry
    page = client.get(f"/api/games/{game['id']}").text
    assert "Call 1" not in page and "wrong score" not in page
    assert "Call 1" in caplog.text and "wrong score" in caplog.text


def test_a_failing_worker_releases_the_game(serve, model):
    client = serve(model)
    booth = client.app.state.service.booth
    make, booth._make_model = booth._make_model, lambda slow: 1 / 0
    game = new_game(client, voice="storyteller")
    assert settled(client, game)[0]["state"] == "trouble"
    booth._make_model = make
    advance(client, game)
    assert settled(client, game, since=1)[0]["state"] == "ai"


def test_a_slow_game_switches_to_the_longer_cache():
    def at(*times):
        return [{"asked_at": f"2026-01-01T{t}+00:00"} for t in times]

    assert not web_booth._is_slow(at("12:00:00", "12:01:00", "12:04:00", "12:07:00"))
    assert web_booth._is_slow(at("12:00:00", "12:01:00", "12:06:00", "12:06:10"))


# --- Saved games ---------------------------------------------------------------


def edit_saved(data_dir, game, change):  # noqa: F811
    db = sqlite3.connect(data_dir / "app.sqlite")
    doc = json.loads(db.execute("SELECT doc FROM games WHERE id = ?", (game["id"],)).fetchone()[0])
    change(doc)
    db.execute("UPDATE games SET doc = ? WHERE id = ?", (json.dumps(doc), game["id"]))
    db.commit()
    db.close()


def test_a_game_saved_before_the_ai_announcer_still_plays(serve, model, data_dir):  # noqa: F811
    client = serve(model)
    game = new_game(client)
    advance(client, game, "half")
    edit_saved(data_dir, game, lambda doc: (doc.pop("voice"), doc.pop("reporter")))
    assert not ok(client.get(f"/api/games/{game['id']}"))["can_announce"]
    assert client.post(f"/api/games/{game['id']}/voice", json={"voice": "storyteller"}).status_code == 409
    assert advance(client, game, "end")["finished"]


def test_saving_between_plays_loses_no_facts(lahman, tmp_path):  # noqa: F811
    def facts(reload_each_time):
        with LahmanRepository(str(lahman)) as repo:
            def load():
                return load_two(repo, tmp_path / "roles")

            game = WebGame.start(*load(), seed=7, voice="storyteller")
            told = []
            while not game.finished:
                game.advance()
                told += game.new_calls
                game.new_calls = []
                if reload_each_time:
                    game = WebGame.from_doc(json.loads(json.dumps(game.to_doc())), *load())
            return json.loads(json.dumps(told))

    straight = facts(False)
    assert len(straight) > 50 and straight[-1][1]["kind"] == "signoff"
    assert facts(True) == straight


# --- A key that comes and goes, and a second tab ----------------------------------


def test_a_game_with_a_voice_plays_on_without_the_key_and_leaves_no_bill(serve, model):
    client = serve(model)
    model.gate.clear()
    game = new_game(client, voice="storyteller")
    until_asked(model, 1)
    advance(client, game)  # waiting when the key goes away
    keyless = serve(None)
    advance(keyless, game)
    assert calls(keyless, game)[-1]["state"] == "off"
    assert not any(c["state"] == "waiting" for c in calls(keyless, game))
    model.gate.set()
    client.app.state.service.booth.close()
    assert advance(keyless, game, "end")["finished"]
    asked = len(model.asked)
    again = serve(model)
    assert {c["state"] for c in settled(again, game)} == {"off"}
    assert len(model.asked) == asked


def test_the_calls_of_a_deleted_game_are_not_found(serve, model):
    client = serve(model)
    game = new_game(client)
    client.delete(f"/api/games/{game['id']}")
    assert client.get(f"/api/games/{game['id']}/calls").status_code == 404


def test_closing_stops_after_the_call_in_progress(serve, model):
    client = serve(model)
    booth = client.app.state.service.booth
    model.gate.clear()
    game = new_game(client, voice="storyteller")
    for _ in range(3):
        advance(client, game)
    until_asked(model, 1)
    closing = threading.Thread(target=booth.close)
    closing.start()
    while not booth._closing:
        time.sleep(0.01)
    model.gate.set()
    closing.join(10)
    states = [c["state"] for c in calls(client, game)]
    assert states[0] == "ai" and set(states[1:]) == {"waiting"} and len(model.asked) == 1


# --- How it is wired up -------------------------------------------------------------


def test_the_environment_sets_the_cap_and_the_model(monkeypatch, tmp_path):
    monkeypatch.setattr(web_booth, "configured", lambda: True)
    monkeypatch.setenv("ANNOUNCER_DAILY_CAP", "2.5")
    made = []
    monkeypatch.setattr(web_booth, "ClaudeModel", lambda **options: made.append(options) or object())
    booth = Booth.from_environment(None, tmp_path / "commentary.sqlite")
    assert booth._saved.daily_cap == 2.5 and booth._game_cap == web_booth.GAME_CAP
    assert booth._make_model(False) is booth._make_model(False)
    booth._make_model(True)
    assert made == [{"slow_game": False}, {"slow_game": True}]
    booth.close()


def test_a_key_that_is_ignored_is_logged(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(web_booth, "configured", lambda: False)
    monkeypatch.setenv("ANNOUNCER_API_KEY", "do-not-log-me")
    assert not Booth.from_environment(None, tmp_path / "commentary.sqlite").open
    assert "ANNOUNCER_API_KEY is set" in caplog.text and "do-not-log-me" not in caplog.text


def test_a_long_pause_changes_the_model_asked_for(serve, model, data_dir):  # noqa: F811
    client = serve(model)
    booth = client.app.state.service.booth
    slow = []
    booth._make_model = lambda s: slow.append(s) or model
    game = new_game(client, voice="storyteller")
    settled(client, game)
    db = sqlite3.connect(data_dir / "app.sqlite")
    db.execute("UPDATE calls SET asked_at = '2026-01-01T00:00:00+00:00'")
    db.commit()
    db.close()
    advance(client, game)
    settled(client, game)
    assert slow[0] is False and slow[-1] is True


@pytest.mark.parametrize("text,state", [
    ("Hello, friends. Here comes {batter}.", "ai"),
    ("Hello, friends. Here comes {other}.", "canned"),
    ("Hello, friends. We are in the {half} of the 1st.", "ai"),
    ("Hello, friends. We are in the {half} of the 7th.", "canned"),
])
def test_an_opening_in_mid_game_is_checked(serve, text, state):
    model = StandIn()  # with the real checker
    client = serve(model)
    game = new_game(client)
    view = advance(client, game)
    batter = view["at_bat"]["batter"]["name"]
    other = next(b["name"] for b in view["teams"][view["batting"]]["batters"] if b["name"] != batter)
    said = text.format(batter=batter, other=other, half=view["half"])
    model.reply = lambda *_: Reply(said, 0.01, {})
    choose(client, game, "storyteller")
    assert settled(client, game)[-1]["state"] == state
