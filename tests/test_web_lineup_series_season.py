"""Setting a lineup, best-of series and real seasons in the web app."""

import io
import json
import shutil
import sqlite3
import threading
import time
import urllib.error
import zipfile

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from src.data import schedule_ingest  # noqa: E402
from src.season.state import LeagueTeam, SeasonState  # noqa: E402
from src.web import game as web_game  # noqa: E402
from src.web import service as web_service  # noqa: E402
from tests.support.web_lahman import TEAMS, YEAR  # noqa: E402
from tests.test_web import (  # noqa: E402,F401
    advance, client, data_dir, lahman, new_season, ok, pick, play_ball,
)

# --- The lineup ----------------------------------------------------------------


def waiting_game(client, manage="home"):  # noqa: F811
    return ok(client.post("/api/games", json={
        "away": pick(0), "home": pick(1), "manage": manage}), 201)


def test_a_managed_game_waits_for_the_users_lineup(client):  # noqa: F811
    game = waiting_game(client)
    assert game["log"] == [] and game["options"]["kind"] is None
    choices = game["pregame"]
    assert ok(client.get(f"/api/games/{game['id']}"))["pregame"] == choices
    order = choices["order"][::-1]
    order[0]["position"], order[1]["position"] = order[1]["position"], order[0]["position"]
    playing = {slot["id"] for slot in order}
    order[4]["id"] = next(b["id"] for b in choices["batters"] if b["id"] not in playing)
    starter = next(p["id"] for p in choices["pitchers"] if p["id"] != choices["starter"])

    game = play_ball(client, game, starter=starter, order=order)
    assert game["pregame"] is None
    assert [line["type"] for line in game["log"]] == ["opening"]
    mine = game["teams"]["home"]
    assert [{"id": b["id"], "position": b["position"]} for b in mine["batters"]] == order
    assert [p["id"] for p in mine["pitchers"]] == [starter]
    assert game["at_bat"]["pitcher"]["id"] == starter
    name = next(p["name"] for p in choices["pitchers"] if p["id"] == starter)
    assert name in game["log"][0]["text"]

    assert client.post(f"/api/games/{game['id']}/play-ball", json={}).status_code == 409
    advance(client, game, "end")
    game = ok(client.get(f"/api/games/{game['id']}"))
    for team in game["teams"].values():
        assert sum(b["R"] for b in team["batters"]) == team["runs"]


def test_playing_on_accepts_the_suggested_lineup(client):  # noqa: F811
    game = waiting_game(client)
    after = advance(client, game)
    assert after["pregame"] is None
    assert [line["type"] for line in after["log"]][0] == "opening"
    assert [b["id"] for b in after["teams"]["home"]["batters"]] == \
        [slot["id"] for slot in game["pregame"]["order"]]


def _twice(order):
    order[1]["id"] = order[0]["id"]


def _two_catchers(order):
    order[0]["position"] = order[1]["position"]


def _stranger(order):
    order[0]["id"] = "aaab00"  # he plays for the other team


@pytest.mark.parametrize("spoil", [_twice, _two_catchers, _stranger])
def test_an_impossible_lineup_is_refused_and_the_game_still_waits(client, spoil):  # noqa: F811
    game = waiting_game(client)
    order = json.loads(json.dumps(game["pregame"]["order"]))
    spoil(order)
    url = f"/api/games/{game['id']}"
    assert client.post(f"{url}/play-ball", json={"order": order}).status_code == 400
    assert client.post(f"{url}/play-ball", json={"starter": "nobody"}).status_code == 400
    assert client.post(f"{url}/play-ball", json={"order": order[:8]}).status_code == 422
    assert ok(client.get(url))["pregame"] == game["pregame"]


def test_a_game_saved_before_lineups_could_be_set_carries_on(client, data_dir):  # noqa: F811
    game = play_ball(client, waiting_game(client))
    with sqlite3.connect(data_dir / "app.sqlite") as conn:
        [text] = conn.execute("SELECT doc FROM games").fetchone()
        doc = json.loads(text)
        del doc["pregame"]
        conn.execute("UPDATE games SET doc = ?", (json.dumps(doc),))
    conn.close()
    assert ok(client.get(f"/api/games/{game['id']}"))["pregame"] is None
    advance(client, game)


def test_a_pitcher_the_computer_would_not_use_can_still_start(client, data_dir):  # noqa: F811
    game = waiting_game(client)
    [card] = (data_dir / "roles").glob("BBB*.json")
    cards = json.loads(card.read_text())
    starter = game["pregame"]["pitchers"][3]["id"]
    del cards["pitchers"][starter]
    card.write_text(json.dumps(cards))
    game = ok(client.get(f"/api/games/{game['id']}"))
    assert all(p["rested"] for p in game["pregame"]["pitchers"])
    game = play_ball(client, game, starter=starter)
    assert game["at_bat"]["pitcher"]["id"] == starter
    advance(client, game, "end")

    # In a series he needs days off like anyone else.
    url = f"/api/seasons/{new_series(client, manage='home')['id']}"
    advance(client, play_ball(client, ok(client.post(f"{url}/play")), starter=starter), "end")
    game = ok(client.post(f"{url}/play"))
    assert starter in {p["id"] for p in game["pregame"]["pitchers"] if not p["rested"]}


def test_the_computer_answers_the_users_starter(client, monkeypatch):  # noqa: F811
    game = waiting_game(client)
    real, seen = web_game.ai_pregame, {}

    def spy(team, ctx, opposing_throws=None):
        seen[team.info.team_id] = opposing_throws
        return real(team, ctx, opposing_throws=opposing_throws)

    monkeypatch.setattr(web_game, "ai_pregame", spy)
    hands = set()
    for number in (0, 1):  # a right-hander and a left-hander
        play_ball(client, waiting_game(client), starter=f"bbbp0{number}")
        hands.add(seen["AAA"])
    assert hands == {"L", "R"}


# --- Series ----------------------------------------------------------------------


def new_series(client, best_of=7, manage=None):  # noqa: F811
    return ok(client.post("/api/series", json={
        "away": pick(0), "home": pick(1), "best_of": best_of, "manage": manage}), 201)


@pytest.mark.parametrize("best_of, parks", [(3, "HAH"), (5, "HHAAH"), (7, "HHAAAHH")])
def test_a_series_is_over_when_one_team_cannot_be_caught(client, best_of, parks):  # noqa: F811
    series = new_series(client, best_of)
    names = [f"{YEAR} {name}" for _, name in TEAMS]
    series = ok(client.post(f"/api/seasons/{series['id']}/sim", json={"through": "end"}))
    winner, loser = series["standings"]
    assert winner["W"] == best_of // 2 + 1 > loser["W"]
    assert series["finished"] and not series["more"] and series["next_game"] is None
    assert series["outcome"] == \
        f"The {winner['team']} win the series, {winner['W']}-{loser['W']}."
    played = series["results"][::-1]
    assert len(played) == winner["W"] + loser["W"]
    assert [r["home"] for r in played] == \
        [names[1] if park == "H" else names[0] for park in parks[:len(played)]]
    for path, body in (("sim", {"through": "day"}), ("play", None)):
        assert client.post(f"/api/seasons/{series['id']}/{path}", json=body).status_code == 409


def test_the_user_plays_a_series_and_tired_pitchers_cannot_start(client):  # noqa: F811
    series = new_series(client, manage="home")
    url = f"/api/seasons/{series['id']}"
    game = ok(client.post(f"{url}/play"))
    assert game["label"].startswith("Game 1: ") and game["user_side"] == "home"
    first = game["pregame"]["starter"]
    assert all(p["rested"] for p in game["pregame"]["pitchers"])
    advance(client, play_ball(client, game), "end")
    series = ok(client.get(url))
    assert len(series["results"]) == 1 and "lead 1-0" in series["status"]

    game = ok(client.post(f"{url}/play"))
    assert game["label"].startswith("Game 2: ")
    assert first in {p["id"] for p in game["pregame"]["pitchers"] if not p["rested"]}
    refused = client.post(f"/api/games/{game['id']}/play-ball", json={"starter": first})
    assert refused.status_code == 400


def test_rest_is_counted_to_the_day_of_the_game(client, retrosheet):  # noqa: F811
    season = ok(new_real_season(client, manage="AAA"), 201)
    url = f"/api/seasons/{season['id']}"
    for _ in range(8):
        ok(client.post(f"{url}/sim", json={"through": "day"}))
    game = ok(client.post(f"{url}/play"))
    with client.app.state.service.store.session() as db:
        ledger = db.get_season(season["id"])["doc"]["ledgers"][f"AAA-{YEAR}"]
    started = {pid for pid, days in ledger["outings"].items() if max(days.values()) > 15}
    rested = {p["id"] for p in game["pregame"]["pitchers"] if p["rested"]}
    assert started & rested and started - rested


def test_a_long_simulation_lets_others_have_a_turn(client):  # noqa: F811
    season = new_season(client)
    service = client.app.state.service
    with service._simulating():
        waiting = threading.Thread(target=client.post, args=(f"/api/seasons/{season['id']}/play",))
        waiting.start()
        time.sleep(0.2)
    waiting.join(10)
    assert ok(client.get(f"/api/seasons/{season['id']}"))["open_game"]


def test_a_listener_hears_each_game_of_a_computer_series(client):  # noqa: F811
    series = new_series(client, 3)
    url = f"/api/seasons/{series['id']}"
    for number in (1, 2):
        game = ok(client.post(f"{url}/play"))
        assert game["user_side"] is None and game["pregame"] is None
        advance(client, game, "end")
        assert len(ok(client.get(url))["results"]) == number


def test_regulars_are_not_rested_in_a_series(client):  # noqa: F811
    series = new_series(client)
    ok(client.post(f"/api/seasons/{series['id']}/sim", json={"through": "end"}))
    with client.app.state.service.store.session() as db:
        doc = db.get_season(series["id"])["doc"]
    assert all(not ledger["starts"] for ledger in doc["batter_ledgers"].values())


def test_bad_series_are_refused(client):  # noqa: F811
    body = {"away": pick(0), "home": pick(1)}
    assert client.post("/api/series", json={**body, "best_of": 4}).status_code == 422
    assert client.post("/api/series", json={**body, "home": pick(0), "best_of": 3}).status_code == 400


def test_a_series_state_survives_saving_and_older_states_have_none():
    away, home = LeagueTeam("AAA", 1950, "A"), LeagueTeam("BBB", 1950, "B")
    state = SeasonState.series(away, home, 5, home.key)
    assert SeasonState.from_dict(state.to_dict()) == state
    old = state.to_dict()
    del old["best_of"]
    assert SeasonState.from_dict(old).best_of is None
    with pytest.raises(ValueError):
        SeasonState.series(away, home, 9)


# --- Real seasons ------------------------------------------------------------------


@pytest.fixture
def retrosheet(monkeypatch):
    """Stands in for the web site: a season of 60 games a team, one a day."""
    ids = [team for team, _ in TEAMS]
    rounds = [((0, 1), (2, 3)), ((2, 0), (3, 1)), ((0, 3), (1, 2))]
    lines = []
    for day in range(60):
        date = YEAR * 10000 + (4 + day // 28) * 100 + 1 + day % 28
        for away, home in rounds[day % 3]:
            lines.append(f"{date},0,Mon,{ids[away]},AL,1,{ids[home]},AL,1,D,,")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(f"{YEAR}schedule.csv", "\n".join(lines))
    asked = []

    def download(url, *, timeout):
        asked.append(url)
        return archive.getvalue()

    monkeypatch.setattr(schedule_ingest, "download_zip", download)
    return asked


def new_real_season(client, **body):  # noqa: F811
    return client.post("/api/real-seasons", json={"year": YEAR, **body})


def test_a_real_season_follows_its_schedule(client, retrosheet, lahman):  # noqa: F811
    before = lahman.read_bytes()
    season = ok(new_real_season(client, manage="BBB"), 201)
    assert (season["label"], season["days"]) == (f"{YEAR} season", 60)
    assert season["next_game"] == {"day": 0, "away": "Akron Aces", "home": "Boise Bears"}
    assert [g["name"] for g in season["groups"]] == ["American League"]
    assert [r["team"] for r in season["groups"][0]["rows"] if r["mine"]] == ["Boise Bears"]
    ok(new_real_season(client), 201)
    assert len(retrosheet) == 1  # the second one used the file it kept
    assert lahman.read_bytes() == before


def test_a_shuffled_season_has_the_same_games(client, retrosheet):  # noqa: F811
    def schedule(**body):
        season = ok(new_real_season(client, **body), 201)
        with client.app.state.service.store.session() as db:
            days = db.get_season(season["id"])["doc"]["state"]["schedule"]
        return [(g["away_key"], g["home_key"]) for day in days for g in day]

    real, shuffled = schedule(), schedule(shuffled=True)
    assert real != shuffled and sorted(real) == sorted(shuffled)


def test_a_long_simulation_comes_in_pieces(client, retrosheet, monkeypatch):  # noqa: F811
    monkeypatch.setattr(web_service, "SIM_SECONDS", 0.2)
    season = ok(new_real_season(client), 201)
    url, days = f"/api/seasons/{season['id']}/sim", [0]
    while not season["finished"]:
        season = ok(client.post(url, json={"through": "end"}))
        assert season["more"] != season["finished"]
        days.append(season["day"])
    assert days == sorted(days) and len(days) > 2 and days[-1] == 60
    assert sum(row["W"] for row in season["standings"]) == 120
    assert season["outcome"].startswith("The season is over. Best records: American League, ")


def test_one_day_is_never_cut_short_or_overrun(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(web_service, "SIM_SECONDS", 0)
    season = new_season(client, manage=None)
    season = ok(client.post(f"/api/seasons/{season['id']}/sim", json={"through": "day"}))
    assert (season["day"], len(season["results"]), season["more"]) == (1, 2, False)


def test_a_real_season_says_what_is_wrong(client, retrosheet, monkeypatch, data_dir):  # noqa: F811
    refused = new_real_season(client, manage="ZZZ")
    assert refused.status_code == 400 and "wasn't in" in refused.json()["detail"]
    assert new_real_season(client, year=1870).status_code == 404

    kept = data_dir / "schedules" / f"{YEAR}.zip"
    kept.write_bytes(b"PK\x03\x04 damaged")
    ok(new_real_season(client), 201)  # fetched again
    assert len(retrosheet) == 2

    def offline(url, *, timeout):
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(schedule_ingest, "download_zip", offline)
    ok(new_real_season(client), 201)
    shutil.rmtree(kept.parent)
    refused = new_real_season(client)
    assert refused.status_code == 503 and "Retrosheet" in refused.json()["detail"]
    monkeypatch.setattr(schedule_ingest, "download_zip", lambda url, *, timeout: b"PK\x03\x04??")
    assert new_real_season(client).status_code == 503
    assert not kept.exists()
