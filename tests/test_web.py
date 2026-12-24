"""The web app end to end over HTTP, on a small invented database."""

import base64
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from src.data.lahman import LahmanRepository  # noqa: E402
from src.game.manager_adapter import TeamManagerContext  # noqa: E402
from src.game.team import Team  # noqa: E402
from src.season.rehydrate import ensure_manager  # noqa: E402
from src.web.app import create_app  # noqa: E402
from src.web.game import WebGame  # noqa: E402
from tests.support.web_lahman import TEAMS, YEAR, build_web_lahman  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def lahman(tmp_path_factory):
    return build_web_lahman(tmp_path_factory.mktemp("lahman") / "lahman.sqlite")


@pytest.fixture
def data_dir(tmp_path):
    return tmp_path / "web"


@pytest.fixture
def client(lahman, data_dir, monkeypatch):
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    return TestClient(create_app(lahman, data_dir))


def pick(index):
    return {"team_id": TEAMS[index][0], "year": YEAR}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def new_game(client, manage=None, **extra):
    return ok(client.post("/api/games", json={
        "away": pick(0), "home": pick(1), "manage": manage, **extra,
    }), 201)


def advance(client, game, until="play"):
    return ok(client.post(f"/api/games/{game['id']}/advance", json={"until": until}))


def new_season(client, manage=0, count=4):
    return ok(client.post("/api/seasons", json={
        "name": "Test league", "teams": [pick(i) for i in range(count)],
        "games_per_opponent": 2, "manage": manage,
    }), 201)


# --- Layering ----------------------------------------------------------------


def test_saving_games_and_the_web_app_do_not_need_the_terminal_ui():
    code = (
        "import sys, src.game.persistence, src.web.app; "
        "assert not [m for m in sys.modules if m.startswith(('src.tui', 'textual'))]"
    )
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True)


# --- One game ----------------------------------------------------------------


def test_a_game_plays_to_the_end_and_its_box_score_adds_up(client):
    game = new_game(client)
    assert game["log"][0]["type"] == "opening"
    game = advance(client, game, "end")
    game = ok(client.get(f"/api/games/{game['id']}"))

    assert game["finished"]
    assert game["log"][-1]["type"] == "final"
    assert game["teams"]["away"]["runs"] != game["teams"]["home"]["runs"]
    for team in game["teams"].values():
        assert sum(runs or 0 for runs in team["innings"]) == team["runs"]
        assert sum(b["R"] for b in team["batters"]) == team["runs"]
        assert sum(b["H"] for b in team["batters"]) == team["hits"]
    again = client.post(f"/api/games/{game['id']}/advance", json={"until": "play"})
    assert again.status_code == 409


def test_advance_returns_only_the_new_log_lines(client):
    game = new_game(client)
    after = advance(client, game)
    assert [e["type"] for e in after["log"]].count("play") == 1
    assert after["log_size"] == len(game["log"]) + len(after["log"])


def test_half_stops_at_the_next_half_inning(client):
    game = advance(client, new_game(client), "half")
    assert (game["inning"], game["half"], game["outs"]) == (1, "bottom", 0)
    assert game["log"][-1]["type"] == "half"


def test_a_game_survives_a_restart_and_continues_identically(lahman, tmp_path):
    """Saving and loading between every play changes nothing."""
    def play(reload_each_time):
        with LahmanRepository(str(lahman)) as repo:
            def load():
                sides = []
                for index in (0, 1):
                    team = Team.load_from_repository(repo, TEAMS[index][0], YEAR)
                    sides.append((team, TeamManagerContext(
                        manager=ensure_manager(repo, team, tmp_path / "roles"))))
                (away, away_ctx), (home, home_ctx) = sides
                return away, home, away_ctx, home_ctx

            game = WebGame.start(*load(), seed=7)
            while not game.finished:
                game.advance()
                if reload_each_time:
                    game = WebGame.from_doc(game.to_doc(), *load())
            return [
                {k: v for k, v in entry.items() if k != "text"} for entry in game.log
            ], game.view()["teams"]

    assert play(True) == play(False)


def test_the_user_picks_a_starter(client):
    starters = ok(client.get(f"/api/teams/{YEAR}/BBB/starters"))
    game = new_game(client, manage="home", starter_id=starters[3]["id"])
    assert game["at_bat"]["pitcher"]["id"] == starters[3]["id"]


def test_the_user_changes_pitchers_and_pinch_hits(client):
    game = new_game(client, manage="home")
    assert game["options"]["kind"] == "pitcher"
    url = f"/api/games/{game['id']}/substitute"
    starter, reliever = game["at_bat"]["pitcher"]["id"], game["options"]["players"][0]["id"]
    game = ok(client.post(url, json={"player_in": reliever}))
    assert game["at_bat"]["pitcher"]["id"] == reliever
    assert [p["id"] for p in game["teams"]["home"]["pitchers"]] == [starter, reliever]
    # Out of the game means out of the game.
    assert client.post(url, json={"player_in": starter}).status_code == 409

    game = advance(client, game, "half")
    assert game["options"]["kind"] == "hitter"
    hitter = game["options"]["players"][0]["id"]
    game = ok(client.post(url, json={"player_in": hitter}))
    assert game["at_bat"]["batter"]["id"] == hitter
    assert game["teams"]["home"]["batters"][1]["position"] == "PH"


def test_the_manager_ai_leaves_the_users_team_alone(client):
    game = advance(client, new_game(client, manage="home"), "end")
    game = ok(client.get(f"/api/games/{game['id']}"))
    assert len(game["teams"]["home"]["pitchers"]) == 1


def test_listeners_cannot_substitute(client):
    game = new_game(client)
    assert game["options"] == {"kind": None, "players": []}
    response = client.post(f"/api/games/{game['id']}/substitute", json={"player_in": "x"})
    assert response.status_code == 409


@pytest.mark.parametrize("body, status", [
    ({"away": pick(0), "home": pick(0)}, 400),
    ({"away": {"team_id": "ZZZ", "year": YEAR}, "home": pick(0)}, 404),
    ({"away": pick(0), "home": pick(1), "manage": "umpire"}, 422),
    ({"away": pick(0), "home": pick(1), "manage": "home", "starter_id": "nobody"}, 400),
])
def test_bad_matchups_are_refused(client, body, status):
    assert client.post("/api/games", json=body).status_code == status


def test_deleting_a_game(client):
    game = new_game(client)
    assert client.delete(f"/api/games/{game['id']}").status_code == 204
    assert client.get(f"/api/games/{game['id']}").status_code == 404
    assert ok(client.get("/api/games")) == []


# --- A league ----------------------------------------------------------------


def test_a_season_sims_to_a_champion(client):
    season = new_season(client, manage=None)
    season = ok(client.post(f"/api/seasons/{season['id']}/sim", json={"through": "end"}))
    assert season["finished"] and season["champion"]
    assert sum(row["W"] for row in season["standings"]) == 12
    assert season["leaders"]["HR"]
    key = season["standings"][0]["key"]
    team = ok(client.get(f"/api/seasons/{season['id']}/teams/{key}"))
    assert team["batting"] and team["pitching"]
    again = client.post(f"/api/seasons/{season['id']}/sim", json={"through": "day"})
    assert again.status_code == 409


def test_the_users_season_game_counts_once(client):
    season = new_season(client)
    url = f"/api/seasons/{season['id']}"
    game = ok(client.post(f"{url}/play"))
    assert game["user_side"] and game["season_id"] == season["id"]
    # The season waits, and asking to play again returns to the same game.
    assert client.post(f"{url}/sim", json={"through": "day"}).status_code == 409
    assert ok(client.post(f"{url}/play"))["id"] == game["id"]

    game = advance(client, game, "end")
    season = ok(client.get(url))
    assert season["open_game"] is None
    mine = [r for r in season["results"] if season["user_team"] in (r["away"], r["home"])]
    assert [(r["away_score"], r["home_score"]) for r in mine] == [
        (game["teams"]["away"]["runs"], game["teams"]["home"]["runs"])
    ]


def test_sim_up_to_my_game_leaves_it_to_play(client):
    season = new_season(client)
    url = f"/api/seasons/{season['id']}"
    ok(client.post(f"{url}/sim", json={"through": "day"}))
    season = ok(client.post(f"{url}/sim", json={"through": "my_game"}))
    assert season["next_game"]["day"] == 1


def test_a_league_needs_a_legal_size(client):
    response = client.post("/api/seasons", json={
        "teams": [pick(0), pick(1)], "games_per_opponent": 2,
    })
    assert response.status_code == 400


# --- The server --------------------------------------------------------------


def test_the_screen_is_served(client):
    assert "Baseball Radio" in client.get("/").text


def test_health_needs_the_player_database(client, tmp_path):
    assert ok(client.get("/api/health")) == {"ok": True}
    broken = TestClient(create_app(tmp_path / "missing.sqlite", tmp_path / "web"))
    assert broken.get("/api/health").status_code == 503


def test_a_password_covers_everything_but_the_health_check(lahman, data_dir):
    client = TestClient(create_app(lahman, data_dir, password="nohitter"))
    assert client.get("/api/health").status_code == 200
    for path in ("/", "/app.js", "/api/games"):
        assert client.get(path).status_code == 401
    wrong = base64.b64encode(b"me:guess").decode()
    assert client.get("/", headers={"Authorization": f"Basic {wrong}"}).status_code == 401
    assert client.get("/", auth=("me", "nohitter")).status_code == 200
