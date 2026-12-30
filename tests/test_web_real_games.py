"""Finding, replaying and re-simulating real games in the web app."""

import json
import shutil
import sqlite3
import subprocess
import threading
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from src.data.retro_games import import_season  # noqa: E402
from src.game.historical import RetroGameRepository, real_sides, resimulate  # noqa: E402
from src.web.app import create_app  # noqa: E402
from src.web.game import WebGame  # noqa: E402
from src.web.real_games import long_date  # noqa: E402
from tests.test_retro_games import (  # noqa: E402, F401
    GID,
    HOM,
    HOM_P,
    PINCH,
    RELIEVER,
    VIS,
    VIS_P,
    YEAR,
    db,
    default_plays,
    lahman,
    make_play,
    season_zip,
)

NO_PLAYS = "HHH197504020"  # a game with a score and nothing else


@pytest.fixture
def client(db, lahman, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    return TestClient(create_app(tmp_path / "lahman.sqlite", tmp_path / "web", retro_path=db))


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def play_real(client, mode, **extra):
    return ok(client.post(f"/api/real-games/{GID}/play", json={"mode": mode, **extra}), 201)


def advance(client, game, until="play"):
    return ok(client.post(f"/api/games/{game['id']}/advance", json={"until": until}))


def texts(game, kind):
    return [entry["text"] for entry in game["log"] if entry["type"] == kind]


# --- Finding a game ------------------------------------------------------------


def test_find_by_season_team_and_date(client):
    assert ok(client.get("/api/real-games/seasons"))["seasons"] == [{"season": YEAR, "games": 2}]
    assert [t["team_id"] for t in ok(client.get(f"/api/real-games/seasons/{YEAR}/teams"))] == ["HHH", "VVV"]

    def find(**query):
        found = ok(client.get("/api/real-games", params={"season": YEAR, **query}))
        return [game["gid"] for game in found["games"]]

    assert find() == find(team="VVV") == [GID, NO_PLAYS]
    assert find(date="1975-04-01") == [GID]
    assert find(team="XXX") == find(date="1976-04-01") == []
    assert client.get("/api/real-games", params={"season": YEAR, "date": "soon"}).status_code == 422


def test_long_searches_come_in_pages(client, monkeypatch):
    monkeypatch.setattr("src.web.service.REAL_GAMES_PAGE", 1)
    first = ok(client.get(f"/api/real-games?season={YEAR}"))
    second = ok(client.get(f"/api/real-games?season={YEAR}&offset=1"))
    assert [g["gid"] for g in first["games"] + second["games"]] == [GID, NO_PLAYS]
    assert (first["more"], second["more"]) == (True, False)


def test_a_game_says_what_can_be_done_with_it(client):
    game = ok(client.get(f"/api/real-games/{GID}"))
    assert game["can_replay"] and not game["resim_problem"]
    assert game["teams"]["home"]["lineup"][0] == "Home 1"
    bare = ok(client.get(f"/api/real-games/{NO_PLAYS}"))
    assert not bare["can_replay"] and "incomplete" in bare["resim_problem"]
    for mode in ("replay", "resim"):
        refused = client.post(f"/api/real-games/{NO_PLAYS}/play", json={"mode": mode})
        assert refused.status_code in (400, 409)
    assert client.get("/api/real-games/NOPE").status_code == 404


def test_team_names_beyond_the_player_database(lahman):  # noqa: F811
    assert lahman.retro_team_name("HOM", 1944) == "Homestead Grays"
    assert lahman.retro_team_name("HHH", YEAR + 3) == "HHH"  # borrowed from its last season
    assert lahman.retro_team_name("ZZZ", YEAR) == "ZZZ"


def test_dates_retrosheet_is_unsure_of():
    assert long_date(19751021) == "October 21, 1975"
    assert long_date(19440700) == "July 1944"
    assert long_date(19440000) == "1944"


# --- Without the data ----------------------------------------------------------


@pytest.mark.parametrize("content", [None, b"", b"not a database, by any means"])
def test_the_app_runs_without_real_games(client, tmp_path, content):
    path = tmp_path / "missing.sqlite"
    if content is not None:
        path.write_bytes(content)
    bare = TestClient(create_app(tmp_path / "lahman.sqlite", tmp_path / "web", retro_path=path))
    assert ok(bare.get("/api/health"))["ok"]
    found = ok(bare.get("/api/real-games/seasons"))
    assert found["seasons"] == [] and found["problem"]
    assert bare.get(f"/api/real-games?season={YEAR}").status_code == 409
    assert content is not None or not path.exists()


def test_a_season_added_later_needs_no_restart(lahman, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    path = tmp_path / "later.sqlite"
    client = TestClient(create_app(tmp_path / "lahman.sqlite", tmp_path / "web", retro_path=path))
    assert ok(client.get("/api/real-games/seasons"))["problem"]
    conn = sqlite3.connect(path)
    import_season(conn, YEAR, season_zip())
    conn.close()
    assert ok(client.get("/api/real-games/seasons"))["seasons"]


def test_a_saved_replay_whose_data_is_gone_says_so(client, db):  # noqa: F811
    game = play_real(client, "replay")
    db.unlink()
    gone = client.get(f"/api/games/{game['id']}")
    assert gone.status_code == 409 and "installed" in gone.json()["detail"]
    assert ok(client.get("/api/games"))[0]["id"] == game["id"]


# --- As it happened --------------------------------------------------------------


def test_a_replay_tells_the_real_game(client):
    game = play_real(client, "replay")
    assert game["real"]["replay"] and not game["can_announce"]
    assert game["at_bat"]["batter"]["name"] == "Visi 1"
    assert game["at_bat"]["batter"]["avg"] == ".280"  # his season, from Lahman
    seen = [game]
    while not seen[-1]["finished"]:
        seen.append(advance(client, game))
    assert [texts(view, "play")[0] for view in seen[1:3]] == [
        "Visi 1 singles to center on a line drive.",
        "Visi 2 homers to left-center on a fly ball, a 2-run homer. Visi 1 scores.",
    ]
    # New players are announced before they do anything.
    assert texts(seen[3], "change") == ["Vpin 1 pinch-hits for Visi 9."]
    assert seen[3]["at_bat"]["batter"]["name"] == "Vpin 1"

    whole = ok(client.get(f"/api/games/{game['id']}"))
    assert whole["log"] == [
        {key: value for key, value in entry.items() if key != "board"}
        for view in seen for entry in view["log"]]
    away, home = whole["teams"]["away"], whole["teams"]["home"]
    assert (away["runs"], away["hits"], home["runs"], home["hits"]) == (2, 2, 1, 1)
    lines = {b["name"]: b for b in away["batters"]}
    assert (lines["Visi 2"]["AB"], lines["Visi 2"]["RBI"]) == (1, 2)
    assert not lines["Visi 9"]["active"] and lines["Vpin 1"]["position"] == "PH"
    # The run belongs to the pitcher who left, not the one it scored on.
    assert [(p["name"], p["R"]) for p in away["pitchers"]] == [("Visi 9", 1), ("Vrel 1", 0)]
    assert client.post(f"/api/games/{game['id']}/advance", json={}).status_code == 409


def test_a_replay_keeps_its_news_until_it_is_told(client):
    game = play_real(client, "replay")
    for _ in range(3):
        reply = advance(client, game)
    # Visi 3 strikes out, and then a pinch hitter is announced.
    play, change = reply["log"]
    assert (play["type"], change["type"]) == ("play", "change")
    assert play["told"] == len(play["text"].split())
    assert (play["board"]["outs"], play["board"]["at_bat"]["batter"]["name"]) == (1, "Visi 3")
    assert "Vpin 1" not in [b["name"] for b in play["board"]["teams"]["away"]["batters"]]
    assert "board" not in change  # the last line's is the screen itself
    assert reply["at_bat"]["batter"]["name"] == "Vpin 1"

    reply = advance(client, game)  # a double play, the end of the half, a new pitcher
    assert [entry["type"] for entry in reply["log"]] == ["play", "half", "change"]
    for entry in reply["log"][:2]:
        assert (entry["board"]["half"], entry["board"]["outs"]) == ("top", 3)
        assert [p["name"] for p in entry["board"]["teams"]["away"]["pitchers"]] == ["Visi 9"]
    assert (reply["half"], reply["outs"]) == ("bottom", 0)
    while not reply["finished"]:
        reply = advance(client, game)
    assert not reply["log"][0]["board"]["finished"]


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_the_screen_shows_a_replay_as_it_is_told(client):
    game = play_real(client, "replay")
    replies = [advance(client, game)]
    while not replies[-1]["finished"]:
        replies.append(advance(client, game))
    done = subprocess.run(
        ["node", str(Path(__file__).parent / "support" / "screen.js")],
        capture_output=True, text=True, timeout=60, check=True, encoding="utf-8",
        input=json.dumps({"game": game, "options": ok(client.get("/api/options")), "replies": replies}))
    changed = 0
    for reply, states in zip(replies, json.loads(done.stdout)["plays"], strict=True):
        told = reply["log"][0]["told"]
        for state in states[1:]:
            if state["lines"] and 0 <= state["lines"][0] < told:
                assert (state["board"], state["cards"]) == (states[0]["board"], states[0]["cards"])
        changed += states[-1]["cards"] != states[0]["cards"]
    assert changed == len(replies)


def test_a_replay_cannot_be_changed(client):
    game = play_real(client, "replay")
    url = f"/api/games/{game['id']}"
    assert client.post(f"{url}/substitute", json={"player_in": "x"}).status_code == 409
    assert client.post(f"{url}/steal", json={"runner": "x", "base": "second"}).status_code == 409
    assert client.post(f"{url}/play-ball", json={}).status_code == 409
    assert ok(client.post(f"{url}/voice", json={"voice": None}))["voice"] is None


def test_finish_half_and_finish_game(client):
    game = play_real(client, "replay")
    half = advance(client, game, "half")
    assert (half["inning"], half["half"], half["outs"]) == (1, "bottom", 0)
    assert texts(half, "half")[0].startswith("Two runs, two hits, no errors")
    end = advance(client, game, "end")
    assert end["finished"] and end["log"][-1]["type"] == "final"


def replay_of(client, db, plays=None, **zip_options):  # noqa: F811
    conn = sqlite3.connect(db)
    import_season(conn, YEAR, season_zip(plays, **zip_options))
    conn.close()
    return advance(client, play_real(client, "replay"), "end")


def test_a_tie_and_a_deduced_game(client, db):  # noqa: F811
    plays = [make_play(0, VIS[0], "K", 0, 1, ("pa", "k"), pbp="deduced")]
    game = replay_of(client, db, plays)
    assert "all even" in game["log"][-1]["text"]
    assert "pieced" in game["real"]["caution"]


def test_bookkeeping_rows_are_not_read_out(client, db):  # noqa: F811
    plays = default_plays()
    plays.insert(1, make_play(0, VIS[1], "NP", 0, 0, br1_pre=VIS[0], br1_post=VIS[0]))
    game = replay_of(client, db, plays)
    assert len(texts(game, "play")) == 6


def test_a_replay_credits_steals(client, db):  # noqa: F811
    plays = default_plays()[:2]
    first, second, third = VIS[0], VIS[1], VIS[2]
    plays[1:] = [
        make_play(0, second, "SB2", 0, 0, br1_pre=first, br2_post=first),
        make_play(0, second, "W", 0, 0, ("pa", "walk"), br2_pre=first, br1_post=second, br2_post=first),
        make_play(0, third, "SB3;SB2", 0, 0, br1_pre=second, br2_pre=first, br2_post=second, br3_post=first),
        make_play(0, third, "K+POCS3(1E5).2-3", 0, 1, ("pa", "k"), br2_pre=second, br3_pre=first,
                  br3_post=first),
    ]
    batters = replay_of(client, db, plays)["teams"]["away"]["batters"]
    assert [(b["SB"], b["CS"]) for b in batters[:3]] == [(2, 0), (1, 1), (0, 0)]


def test_a_pitcher_who_comes_back_is_listed_once(client, db):  # noqa: F811
    # The starter leaves for one batter and returns to give up another run.
    plays = default_plays() + [
        make_play(1, HOM[2], "D7/L7.2-H", 0, 0, ("pa", "double"), pitcher=VIS_P,
                  br2_pre=HOM[1], br2_post=HOM[2], run2=HOM[1], prun2=VIS_P, rbi="1"),
    ]
    teams = replay_of(client, db, plays)["teams"]
    pitchers = teams["away"]["pitchers"]
    assert [(p["name"], p["active"]) for p in pitchers] == [("Visi 9", True), ("Vrel 1", False)]
    assert sum(p["R"] for p in pitchers) == teams["home"]["runs"] == 2
    assert sum(p["H"] for p in pitchers) == teams["home"]["hits"] == 2


def test_a_forfeit_goes_to_the_team_it_was_given_to(client, db):  # noqa: F811
    # The visitors were ahead 2-1.
    game = replay_of(client, db, header={"forfeit": "Y", "wteam": "HHH"})
    assert "forfeited to the HHH" in game["log"][-1]["text"]
    again = advance(client, play_real(client, "resim"), "end")
    assert again["real"]["result"] == (
        "The real game was forfeited to the HHH, with the score VVV 2, HHH 1.")


def test_a_file_from_before_forfeits_were_kept_still_works(client, db):  # noqa: F811
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE retro_games DROP COLUMN forfeit_to")
    conn.commit()
    assert advance(client, play_real(client, "replay"), "end")["finished"]
    assert ok(client.get(f"/api/real-games?season={YEAR}"))["games"]
    import_season(conn, YEAR, season_zip(header={"forfeit": "Y", "wteam": "HHH"}))
    conn.close()
    assert "forfeited" in advance(client, play_real(client, "replay"), "end")["log"][-1]["text"]


def test_waiting_for_the_real_games_file_holds_up_no_other_game(client, monkeypatch):
    game = play_real(client, "replay")
    service = client.app.state.service
    load, free = service._load_real, []

    def watched(gid):
        # The lock is reentrant, so ask from another thread.
        def ask():
            got = service._lock.acquire(blocking=False)
            free.append(got)
            if got:
                service._lock.release()
        thread = threading.Thread(target=ask)
        thread.start()
        thread.join()
        return load(gid)

    monkeypatch.setattr(service, "_load_real", watched)
    advance(client, game)
    advance(client, play_real(client, "resim"))
    assert free and all(free)


# --- Played again ------------------------------------------------------------------


def start(db, repo, seed, user_side=None):  # noqa: F811
    with RetroGameRepository(str(db)) as games:
        sides = real_sides(games.load(GID), repo)
    return WebGame.start(
        *sides.teams, *sides.managers, seed=seed, user_side=user_side,
        real={"gid": GID, "title": "A game", "date": "a day", "result": ""},
        pitcher_slots=sides.pitcher_slots,
    )


def test_a_resimulation_uses_the_real_lineups(client):
    game = play_real(client, "resim")
    assert "(re-simulated)" in game["label"] and game["real"]["result"] == ""
    away, home = game["teams"]["away"], game["teams"]["home"]
    assert [b["id"] for b in away["batters"]] == [f"L{p}" for p in VIS]
    # The visitors' pitcher bats; the home side has a designated hitter.
    assert (away["batters"][8]["position"], home["batters"][8]["position"]) == ("P", "DH")
    assert home["pitchers"][0]["id"] == f"L{HOM_P}"
    # He is shown with his own average, not the one the engine is given.
    assert away["batters"][8]["avg"] == ".083"
    advance(client, game)
    game = advance(client, game, "end")
    assert game["real"]["result"] == "In the real game it was VVV 2, HHH 1."
    for team in game["teams"].values():
        assert sum(b["R"] for b in team["batters"]) == team["runs"]


@pytest.mark.parametrize("seed", range(8))
def test_playing_in_the_browser_matches_the_headless_game(db, lahman, seed):  # noqa: F811
    with RetroGameRepository(str(db)) as games:
        expected = resimulate(games.load(GID), lahman, seed=seed).result
    game = start(db, lahman, seed)
    game.advance("end")
    assert (game.state.away_score, game.state.home_score) == (
        expected.away_score, expected.home_score)
    assert game.box.batting_lines == expected.box_score.batting_lines


def test_a_lifted_pitcher_waits_for_the_user_to_choose_another(client, tmp_path):
    game = play_real(client, "resim", manage="away")
    url = f"/api/games/{game['id']}"
    while game["at_bat"]["batter"]["id"] != f"L{VIS_P}" or game["batting"] != "away":
        game = advance(client, game)
        assert not game["finished"]
    game = ok(client.post(f"{url}/substitute", json={"player_in": f"L{PINCH}"}))
    assert not game["needs_pitcher"]  # not until the side takes the field

    game = advance(client, game, "end")
    assert game["needs_pitcher"] and not game["finished"]
    assert (game["half"], game["outs"]) == ("bottom", 0)
    refused = client.post(f"{url}/advance", json={"until": "play"})
    assert refused.status_code == 409 and "pinch hitter" in refused.json()["detail"]

    game = ok(client.post(f"{url}/substitute", json={"player_in": f"L{RELIEVER}"}))
    assert not game["needs_pitcher"]
    slot = [(b["id"], b["position"]) for b in game["teams"]["away"]["batters"] if b["slot"] == 8]
    assert slot == [(f"L{VIS_P}", "P"), (f"L{PINCH}", "PH"), (f"L{RELIEVER}", "P")]
    assert advance(client, game, "end")["finished"]


def test_a_change_of_pitcher_is_never_taken_for_a_pinch_hitter(client):
    """The pitcher who ends a half can be the first man up in the next."""
    game = play_real(client, "resim", manage="away")
    url = f"/api/games/{game['id']}/substitute"
    while game["at_bat"]["batter"]["id"] != f"L{VIS_P}" or game["batting"] != "away":
        game = advance(client, game)
    options = game["options"]
    assert (options["kind"], options["replaces"]) == ("hitter", f"L{VIS_P}")
    choice = {"player_in": f"L{PINCH}", "replaces": f"L{VIS_P}"}
    late = client.post(url, json={**choice, "kind": "pitcher"})
    assert late.status_code == 409 and "Nobody was replaced" in late.json()["detail"]
    assert ok(client.post(url, json={**choice, "kind": "hitter"}))


def test_the_computer_replaces_its_lifted_pitcher(db, lahman):  # noqa: F811
    game = start(db, lahman, seed=1)
    while game.batting_side != "away" or game.state.current_batting_index % 9 != 8:
        game.advance()
    game._pinch_hit("away", f"L{PINCH}", "a test")
    game.advance("half")
    game.advance()
    change = [e for e in game.log if e["facts"].get("move") == "pitcher"][-1]
    assert change["facts"]["why"] == "lifted for a pinch hitter"
    assert game._pitcher("away") == f"L{RELIEVER}"


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_a_replay_under_way_opens_on_the_screen(client):
    game = play_real(client, "replay")
    advance(client, game)
    done = subprocess.run(
        ["node", str(Path(__file__).parent / "support" / "screen.js")],
        capture_output=True, text=True, timeout=60, check=True, encoding="utf-8",
        input=json.dumps({"game": ok(client.get(f"/api/games/{game['id']}")),
                          "options": ok(client.get("/api/options")), "replies": []}))
    opened = json.loads(done.stdout)["opened"]
    assert (opened["problem"], opened["roll"]) == ("", None)  # and no outcome table
    assert opened["lines"]
