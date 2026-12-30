"""The web app end to end over HTTP, on a small invented database."""

import asyncio
import dataclasses
import itertools
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from src.data.lahman import LahmanRepository  # noqa: E402
from src.game.autoplay import play_ai_game  # noqa: E402
from src.game.engine import steal_available  # noqa: E402
from src.game.manager_adapter import TeamManagerContext  # noqa: E402
from src.game.team import Team  # noqa: E402
from src.manager.heuristics import should_pull_pitcher  # noqa: E402
from src.manager.view import PitcherView  # noqa: E402
from src.season.rehydrate import ensure_manager  # noqa: E402
from src.simulation.engine import SimulationEngine  # noqa: E402
from src.simulation.game_state import BaseState  # noqa: E402
from src.simulation.outcomes import AtBatOutcome  # noqa: E402
from src.simulation.rng import SimulationRNG  # noqa: E402
from src.simulation.steals import StealResult  # noqa: E402
from src.web import service as web_service  # noqa: E402
from src.web.app import MAX_BODY_BYTES, LimitBody, create_app  # noqa: E402
from src.web.era_norms import EraNorms, Norm  # noqa: E402
from src.web.game import UNKNOWN_REASON, WebGame, compare_size, plain_reason  # noqa: E402
from tests.support.web_lahman import TEAMS, YEAR, build_web_lahman  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def lahman(tmp_path_factory):
    return build_web_lahman(tmp_path_factory.mktemp("lahman") / "lahman.sqlite")


@pytest.fixture
def data_dir(tmp_path):
    return tmp_path / "web"


@pytest.fixture
def client(lahman, data_dir):
    return TestClient(create_app(lahman, data_dir))


def pick(index):
    return {"team_id": TEAMS[index][0], "year": YEAR}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def new_game(client, manage=None, **extra):
    """A game at its first pitch, with the manager's own lineups."""
    game = ok(client.post("/api/games", json={
        "away": pick(0), "home": pick(1), "manage": manage, **extra,
    }), 201)
    return play_ball(client, game) if manage else game


def play_ball(client, game, **changes):
    return ok(client.post(f"/api/games/{game['id']}/play-ball", json=changes))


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


def test_each_line_of_a_play_comes_with_the_board_as_it_stood(client):
    """The screen may not run ahead of the announcer, so it needs every step."""
    game = new_game(client)
    turned = False
    while not game["finished"]:
        before, game = game, advance(client, game)
        *earlier, last = game["log"]
        assert "board" not in last  # that is the reply itself
        assert all(0 < line["told"] <= len(line["text"].split()) for line in game["log"])
        for line in earlier:
            board = line["board"]
            assert not board["finished"]
            if line["type"] == "change":  # nothing has happened yet
                assert [board["outs"], board["teams"]["away"]["runs"]] == \
                    [before["outs"], before["teams"]["away"]["runs"]]
                assert line["facts"]["player_in"] in \
                    {board["at_bat"][job]["name"] for job in ("batter", "pitcher")}
            elif last["type"] == "half":
                turned = True
                assert (board["outs"], game["outs"]) == (3, 0)
                assert board["half"] == before["half"] != game["half"]
    assert turned


def test_each_play_is_the_one_its_roll_gives_on_the_outcome_table_shown_before_it(client, monkeypatch):
    real, rolled_on = SimulationEngine.simulate_at_bat, []

    def spy(*args, **kwargs):
        result = real(*args, **kwargs)
        rolled_on.append([(row.low, row.high) for row in result.chart])
        return result

    monkeypatch.setattr(SimulationEngine, "simulate_at_bat", spy)
    # A fixed seed: about one game in 200 has no walk.
    monkeypatch.setattr("src.simulation.engine.SimulationRNG", lambda: SimulationRNG(7))
    game, landed = new_game(client), set()
    while not game["finished"]:
        chart, game = game["at_bat"]["chart"], advance(client, game)
        for line in game["log"]:
            if line["type"] == "change":  # a new man, so a new table before the play
                chart = line["board"]["at_bat"]["chart"]
            elif line["type"] == "play":
                facts = line["facts"]
                assert [(r["low"], r["high"]) for r in chart] == rolled_on[-1]
                row = next(r for r in chart if r["low"] <= facts["roll"] < r["high"])
                assert row["name"] == facts["landed"]
                landed.add((row["name"], facts["outcome"]))
    assert {("Single", "SINGLE"), ("Ground out", "GROUNDOUT"), ("Walk", "WALK"),
            ("Strikeout", "STRIKEOUT_SWINGING")} <= landed


def test_normal_and_extreme_come_from_the_at_bats_of_the_era(lahman):
    era, base, sim = EraNorms(lahman), BaseState(first="r1"), SimulationEngine()
    norms = era.norms(YEAR, YEAR, base, 0)
    charts = [sim.chart_from(probs, YEAR, YEAR, base, 0) for probs in era._sample(YEAR, YEAR)]
    assert len(charts) == 4000
    for rows in zip(*charts):
        normal, least, most = norms[rows[0].outcome]
        widths = [row.high - row.low for row in rows]
        assert abs(normal - sum(widths) / len(widths)) <= 1
        assert sum(width < least for width in widths) <= 40
        assert sum(width > most for width in widths) <= 40
    # With two out there is no double play to be had.
    assert norms[AtBatOutcome.GIDP].normal > 0
    assert era.norms(YEAR, YEAR, base, 2)[AtBatOutcome.GIDP] == (0, 0, 0)
    assert EraNorms(lahman).norms(YEAR, YEAR, base, 0) == norms  # after a restart too


def test_what_nobody_recorded_is_not_called_unusual(lahman, tmp_path):
    path = tmp_path / "old.sqlite"
    path.write_bytes(lahman.read_bytes())
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE Batting SET HBP = NULL")
        conn.execute("UPDATE Pitching SET HBP = NULL")
    conn.close()
    client = TestClient(create_app(path, tmp_path / "web"))
    [row] = [r for r in new_game(client)["at_bat"]["chart"] if r["name"] == "Hit by pitch"]
    assert (row["high"] - row["low"], row["normal"], row["size"]) == (0, 0, "same")


def test_marks_reach_the_screen_the_right_way_round(client, monkeypatch):
    monkeypatch.setattr(EraNorms, "norms", lambda *_: {
        AtBatOutcome.SINGLE: Norm(10, 5, 20),
        AtBatOutcome.WALK: Norm(10, 5, 900),
        AtBatOutcome.GROUNDOUT: Norm(900, 800, 950),
        AtBatOutcome.FLYOUT: Norm(900, 5, 950),
    })
    at_bat = new_game(client)["at_bat"]
    assert at_bat["chart_era"] == str(YEAR)
    marks = {row["name"]: (row["size"], row["extreme"]) for row in at_bat["chart"]}
    assert marks.pop("Single") == ("bigger", True)
    assert marks.pop("Walk") == ("bigger", False)
    assert marks.pop("Ground out") == ("smaller", True)
    assert marks.pop("Fly out") == ("smaller", False)
    assert set(marks.values()) == {("same", False)}


@pytest.mark.parametrize("size, normal, expected", [
    (70, 10, "bigger"), (6, 13, "smaller"), (155, 145, "same"),
    (0, 5, "smaller"), (5, 0, "bigger"), (0, 0, "same"),
    (4, 2, "same"),  # double, but only two rolls
    (115, 100, "bigger"), (114, 100, "same"), (87, 100, "same"), (86, 100, "smaller"),
])
def test_which_ranges_count_as_unusual(size, normal, expected):
    assert compare_size(size, normal) == expected


def test_a_jump_sends_no_boards_in_between(client):
    game = advance(client, new_game(client), "end")
    assert not any("board" in line for line in game["log"])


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
                {k: v for k, v in entry.items() if k not in ("text", "told")} for entry in game.log
            ], game.view()["teams"]

    assert play(True) == play(False)


def load_two(repo, roles_dir):
    sides = []
    for index in (0, 1):
        team = Team.load_from_repository(repo, TEAMS[index][0], YEAR)
        manager = ensure_manager(repo, team, roles_dir)
        sides.append((team, TeamManagerContext(manager=manager)))
    (away, away_ctx), (home, home_ctx) = sides
    return away, home, away_ctx, home_ctx


def test_web_games_simulate_with_the_same_inputs_as_headless_games(
    lahman, tmp_path, monkeypatch
):
    """An input the engine gains (outs, park factor) must reach web games too."""
    real, seen = SimulationEngine.simulate_at_bat, []

    def spy(self, *args, **kwargs):
        seen.append((len(args), frozenset(kwargs)))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(SimulationEngine, "simulate_at_bat", spy)
    with LahmanRepository(str(lahman)) as repo:
        WebGame.start(*load_two(repo, tmp_path / "roles"), seed=1).advance()
        web, seen[:] = set(seen), []
        play_ai_game(*load_two(repo, tmp_path / "roles"), rng_seed=1)
    assert web == set(seen)


@pytest.fixture
def two_seasons(lahman, tmp_path):
    """The same teams and players again a year later."""
    path = tmp_path / "two-seasons.sqlite"
    path.write_bytes(lahman.read_bytes())
    with sqlite3.connect(path) as conn:
        for table in ("Teams", "Batting", "Pitching", "Appearances"):
            conn.execute(f"CREATE TEMP TABLE next AS SELECT * FROM {table}")
            conn.execute("UPDATE next SET yearID = yearID + 1")
            conn.execute(f"INSERT INTO {table} SELECT * FROM next")
            conn.execute("DROP TABLE next")
    conn.close()
    return path


def test_each_play_reports_its_own_rbi_when_teams_share_players(two_seasons, tmp_path):
    totals = {}

    def on_play(play):
        side = "away" if play.before.half.name == "TOP" else "home"
        assert 0 <= play.rbi <= play.at_bat.runs_scored
        totals[side, play.batter_id] = totals.get((side, play.batter_id), 0) + play.rbi

    with LahmanRepository(str(two_seasons)) as repo:
        sides = []
        for year in (YEAR, YEAR + 1):
            team = Team.load_from_repository(repo, TEAMS[0][0], year)
            manager = ensure_manager(repo, team, tmp_path / "roles")
            sides.append((team, TeamManagerContext(manager=manager)))
        (away, away_ctx), (home, home_ctx) = sides
        result = play_ai_game(away, home, away_ctx, home_ctx, rng_seed=5, on_play=on_play)
    assert {side for side, _ in totals} == {"away", "home"}
    for (side, player_id), rbi in totals.items():
        assert rbi == result.box_score.batting_line(player_id, side)["RBI"]


def test_one_player_on_both_teams_keeps_two_lines(two_seasons, tmp_path):
    """Two seasons of one team share every player, and still add up."""
    client = TestClient(create_app(two_seasons, tmp_path / "web"))
    old, new = pick(0), {**pick(0), "year": YEAR + 1}

    game = ok(client.post("/api/games", json={"away": old, "home": new}), 201)
    advance(client, game, "end")
    teams = ok(client.get(f"/api/games/{game['id']}"))["teams"]
    assert {b["id"] for b in teams["away"]["batters"]} & {
        b["id"] for b in teams["home"]["batters"]}
    for team, rival in (("away", "home"), ("home", "away")):
        assert sum(b["R"] for b in teams[team]["batters"]) == teams[team]["runs"]
        assert sum(b["H"] for b in teams[team]["batters"]) == teams[team]["hits"]
        assert sum(p["R"] for p in teams[rival]["pitchers"]) == teams[team]["runs"]

    season = ok(client.post("/api/seasons", json={
        "teams": [old, new, pick(1), pick(2)], "games_per_opponent": 2,
    }), 201)
    url = f"/api/seasons/{season['id']}"
    season = ok(client.post(f"{url}/sim", json={"through": "end"}))
    for row in season["standings"]:
        lines = ok(client.get(f"{url}/teams/{row['key']}"))
        assert sum(b["R"] for b in lines["batting"]) == row["RS"]
        assert sum(p["R"] for p in lines["pitching"]) == row["RA"]


def test_a_damaged_role_card_is_rebuilt(client, data_dir):
    new_game(client)
    card = next((data_dir / "roles").glob("AAA-*.json"))
    whole = card.read_text()
    card.write_text(whole[:200])
    new_game(client)
    assert json.loads(card.read_text()) == json.loads(whole)
    assert [p.suffix for p in card.parent.iterdir()] == [".json", ".json"]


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


def test_a_change_meant_for_someone_else_is_refused(client):
    """The user can choose while a play is still being told; the server is ahead."""
    game = new_game(client, manage="away")
    batter = game["options"]["replaces"]
    assert batter == game["at_bat"]["batter"]["id"]
    chosen = {"player_in": game["options"]["players"][0]["id"], "replaces": batter}
    after = advance(client, game)
    url = f"/api/games/{game['id']}/substitute"
    refused = client.post(url, json=chosen)
    assert refused.status_code == 409 and "too late" in refused.json()["detail"]
    assert ok(client.get(f"/api/games/{game['id']}"))["log_size"] == after["log_size"]
    chosen["replaces"] = after["options"]["replaces"]
    ok(client.post(url, json=chosen))


def test_the_manager_ai_leaves_the_users_team_alone(client):
    game = new_game(client, manage="home")
    advance(client, game, "end")
    game = ok(client.get(f"/api/games/{game['id']}"))
    assert len(game["teams"]["home"]["pitchers"]) == 1


def changes(game, by_computer=True):
    return [e["facts"] for e in game["log"] if e["type"] == "change"
            and e["facts"].get("by_computer", False) == by_computer]


def test_computer_vs_computer_pulls_pitchers_and_says_why(client):
    pulled = []
    for _ in range(10):  # a good starter may finish, but not every one
        game = new_game(client)
        advance(client, game, "end")
        pulled += changes(ok(client.get(f"/api/games/{game['id']}")))
    assert len(pulled) >= 5
    assert all(facts["why"] and facts["batters_faced"] for facts in pulled)


def test_the_user_sees_a_pitcher_tire_and_makes_the_change(client):
    game = new_game(client, manage="home")
    pitcher = game["at_bat"]["pitcher"]
    seen = [pitcher["condition"]]
    while seen[-1] != "tired":
        game = advance(client, game)
        assert not game["finished"]
        if game["batting"] == "away":
            assert game["at_bat"]["pitcher"]["id"] == pitcher["id"]
            if game["at_bat"]["pitcher"]["condition"] != seen[-1]:
                seen.append(game["at_bat"]["pitcher"]["condition"])
    assert seen == ["fresh", "tiring", "tired"]
    game = ok(client.post(
        f"/api/games/{game['id']}/substitute",
        json={"player_in": game["options"]["players"][0]["id"]},
    ))
    assert game["at_bat"]["pitcher"]["condition"] == "fresh"
    assert changes(game, by_computer=False)


def test_every_reason_the_manager_ai_gives_has_plain_words(lahman, tmp_path):
    """New wording in should_pull_pitcher must be added to plain_reason."""
    with LahmanRepository(str(lahman)) as repo:
        game = WebGame.start(*load_two(repo, tmp_path / "roles"), seed=1)
    view, reasons = game._view("home"), set()
    roles = game.ctxs["home"].card.pitchers.values()
    for role, inning, runs, fatigue, trips, faced in itertools.product(
        roles, (3, 9), (0, 3, 12), (0.1, 0.5, 0.6, 0.7, 0.8, 1.0), (1, 3), (5, 25, 60)
    ):
        reason = should_pull_pitcher(
            dataclasses.replace(view, inning=inning),
            PitcherView(player_id=role.player_id, fatigue=fatigue,
                        times_through_order=trips, batters_faced=faced,
                        runs_allowed=runs),
            role,
        )
        reasons.add(reason and plain_reason(reason))
    assert UNKNOWN_REASON not in reasons
    assert {"tired", "hit hard early", "at his usual limit",
            "tiring in a close game"} <= reasons


def test_tiredness_and_the_usual_limit_are_separate(client):
    game = new_game(client, manage="home")
    reliever = game["options"]["players"][0]["id"]
    game = ok(client.post(
        f"/api/games/{game['id']}/substitute", json={"player_in": reliever}))
    while not game["at_bat"]["pitcher"]["near_limit"]:
        assert game["at_bat"]["pitcher"]["faced"] < 18
        game = advance(client, game)
        while game["batting"] == "home":
            game = advance(client, game, "half")
    assert game["at_bat"]["pitcher"]["condition"] != "tired"


def test_listeners_cannot_substitute(client):
    game = new_game(client)
    assert game["options"] == {"kind": None, "players": [], "replaces": None}
    response = client.post(f"/api/games/{game['id']}/substitute", json={"player_in": "x"})
    assert response.status_code == 409


@pytest.mark.parametrize("body, status", [
    ({"away": pick(0), "home": pick(0)}, 400),
    ({"away": {"team_id": "ZZZ", "year": YEAR}, "home": pick(0)}, 404),
    ({"away": pick(0), "home": pick(1), "manage": "umpire"}, 422),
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


def test_one_season_is_simulated_at_a_time_and_games_go_on(client, monkeypatch):
    monkeypatch.setattr(web_service, "TURN_SECONDS", 0.05)
    season, game = new_season(client), new_game(client)
    url = f"/api/seasons/{season['id']}"
    service = client.app.state.service
    with service._simulating():
        assert client.post(f"{url}/sim", json={"through": "day"}).status_code == 429
        assert client.post(f"{url}/play").status_code == 429
        advance(client, game)
        ok(client.get(url))
    ok(client.post(f"{url}/sim", json={"through": "day"}))


@pytest.mark.parametrize("meanwhile, status", [
    (lambda service, season_id: service.delete_season(season_id), 404),
    (lambda service, season_id: _touch(service, season_id), 409),
])
def test_a_simulation_never_overwrites_a_newer_season(
    client, monkeypatch, meanwhile, status
):
    season = new_season(client)
    service = client.app.state.service
    real = web_service.SeasonController.simulate_ahead

    def slowly(controller, **limits):
        meanwhile(service, season["id"])
        return real(controller, **limits)

    monkeypatch.setattr(web_service.SeasonController, "simulate_ahead", slowly)
    url = f"/api/seasons/{season['id']}"
    assert client.post(f"{url}/sim", json={"through": "day"}).status_code == status


def _touch(service, season_id):
    with service.store.session() as db:
        row = db.get_season(season_id)
        db.put_season(season_id, {**row["doc"], "touched": 1}, label="x", status="x")


def test_a_crowd_on_the_league_pages_leaves_the_rest_working(client):
    season, game = new_season(client), new_game(client)
    url = f"/api/seasons/{season['id']}"
    service = client.app.state.service
    held = [service._slow_slot() for _ in range(web_service.SLOW_REQUESTS)]
    for slot in held:
        slot.__enter__()
    league = {"teams": [pick(i) for i in range(4)], "games_per_opponent": 2}
    assert client.get(url).status_code == 429
    assert client.get(f"{url}/teams/{season['standings'][0]['key']}").status_code == 429
    assert client.post(f"{url}/sim", json={"through": "day"}).status_code == 429
    assert client.post(f"{url}/play").status_code == 429
    assert client.post("/api/seasons", json=league).status_code == 429
    ok(client.get("/api/health"))
    ok(client.get("/api/seasons"))
    advance(client, game)
    for slot in held:
        slot.__exit__(None, None, None)
    for _ in range(web_service.SLOW_REQUESTS + 1):  # each gives its slot back
        ok(client.get(url))
        assert client.get("/api/seasons/nope").status_code == 404


def test_a_full_house_is_refused_before_a_league_is_built(client, monkeypatch):
    monkeypatch.setattr(web_service, "MAX_SEASONS", 0)
    monkeypatch.setattr(web_service.Service, "_load", lambda *_: pytest.fail("built a league"))
    league = {"teams": [pick(i) for i in range(4)], "games_per_opponent": 2}
    assert client.post("/api/seasons", json=league).status_code == 409
    series = {"away": pick(0), "home": pick(1), "best_of": 3}
    assert client.post("/api/series", json=series).status_code == 409


def test_saves_are_capped_and_all_listed(client, monkeypatch):
    monkeypatch.setattr(web_service, "MAX_GAMES", 2)
    monkeypatch.setattr(web_service, "MAX_SEASONS", 1)
    new_season(client)
    games = [new_game(client), new_game(client)]
    assert len(ok(client.get("/api/games"))) == 2
    body = {"away": pick(0), "home": pick(1)}
    assert client.post("/api/games", json=body).status_code == 409
    league = {"teams": [pick(i) for i in range(4)], "games_per_opponent": 2}
    assert client.post("/api/seasons", json=league).status_code == 409
    client.delete(f"/api/games/{games[0]['id']}")
    new_game(client)


def test_finished_season_games_are_listed_with_their_season(client):
    season = new_season(client)
    url = f"/api/seasons/{season['id']}"
    game = ok(client.post(f"{url}/play"))
    assert [g["id"] for g in ok(client.get("/api/games"))] == [game["id"]]
    advance(client, game, "end")
    assert ok(client.get("/api/games")) == []
    assert [g["id"] for g in ok(client.get(url))["my_games"]] == [game["id"]]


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


def test_there_is_no_login_even_with_an_old_password_set(lahman, data_dir, monkeypatch):
    monkeypatch.setenv("RAILWAY_PROJECT_ID", "x")
    for old in (None, "nohitter"):
        if old:
            monkeypatch.setenv("APP_PASSWORD", old)
        client = TestClient(create_app(lahman, data_dir))
        for path in ("/", "/app.js", "/api/games"):
            assert client.get(path).status_code == 200


def test_large_requests_are_refused(client):
    response = client.post("/api/games", content=b"x" * 20_000)
    assert response.status_code == 413


def test_the_body_limit_stops_reading_a_stream_of_unknown_length():
    received, sent = [], []

    async def app(scope, receive, send):
        raise AssertionError("the app saw a request that is too large")

    async def receive():
        received.append(1024)
        return {"type": "http.request", "body": b"x" * 1024, "more_body": True}

    async def send(message):
        sent.append(message)

    asyncio.run(LimitBody(app)({"type": "http"}, receive, send))
    assert sent[0]["status"] == 413
    assert sum(received) <= MAX_BODY_BYTES + 1024


@pytest.mark.parametrize("path, body", [
    ("games", '{"away": {"team_id": "AAA", "year": 19501950195019501950}}'),
    ("games", '{"away": NaN, "home": Infinity}'),
    ("games", '{"away": {"team_id": "\\ud800", "year": 1950},'
              ' "home": {"team_id": "BBB", "year": 1950}}'),
    ("seasons", '{"name": "\\ud800", "teams": [], "games_per_opponent": 2}'),
])
def test_malformed_requests_are_refused_without_an_echo(client, path, body):
    response = client.post(
        f"/api/{path}", content=body, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert all(set(problem) == {"loc", "msg"} for problem in response.json()["detail"])


def test_a_silly_year_is_refused(client):
    assert client.get("/api/teams/19501950195019501950").status_code == 422


def test_every_reply_carries_the_security_headers(client):
    for path in ("/", "/api/games", "/api/games/none"):
        headers = client.get(path).headers
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]


# --- Stolen bases ------------------------------------------------------------


def until_a_steal_is_possible(client, manage):
    game = new_game(client, manage=manage)
    while not game["steal"]:
        assert not game["finished"]
        game = advance(client, game)
    return game


def send(client, game, **changes):
    asked = {"runner": game["steal"]["runner"], "base": game["steal"]["base"], **changes}
    return client.post(f"/api/games/{game['id']}/steal", json=asked)


@pytest.mark.parametrize("roll, landed", [(0.0, "Safe"), (0.999, "Caught")])
def test_the_user_sends_a_runner(client, monkeypatch, roll, landed):
    game = until_a_steal_is_possible(client, "home")
    assert game["batting"] == "home"
    option, before = game["steal"], game["outs"]
    safe, caught = option["chart"]
    assert (safe["low"], safe["high"], caught["low"], caught["high"]) == (0, caught["low"], safe["high"], 1000)
    monkeypatch.setattr("src.web.game.resolve_steal", lambda chance, rng: StealResult(chance, int(roll * 1000)))
    after = ok(send(client, game))
    line = after["log"][0]
    assert line["type"] == "steal" and line["facts"]["landed"] == landed
    assert line["facts"]["chart"] == option["chart"]
    assert after["steal"] is None  # one try to a batter
    assert send(client, game).status_code == 409
    row = next(b for b in after["teams"]["home"]["batters"] if b["name"] == option["name"])
    assert (row["SB"], row["CS"]) == ((1, 0) if landed == "Safe" else (0, 1))
    if landed == "Safe":
        assert after["outs"] == before
    elif before == 2:
        assert after["half"] == "top"
    else:
        assert after["outs"] == before + 1


def test_a_runner_the_user_did_not_see_is_not_sent(client):
    game = until_a_steal_is_possible(client, "home")
    assert send(client, game, runner="nobody01").status_code == 409
    assert send(client, game, base="third" if game["steal"]["base"] == "second" else "second").status_code == 409
    assert send(client, game, base="home").status_code == 422
    same = ok(client.get(f"/api/games/{game['id']}"))
    assert same["steal"] == game["steal"] and same["log_size"] == game["log_size"]


def always_go(real):
    def eager(*args):
        chance = real(*args)
        return chance and dataclasses.replace(chance, go=1.0)
    return eager


def test_nobody_sends_the_users_runners_but_the_user(client, monkeypatch):
    monkeypatch.setattr("src.game.engine.steal_available", always_go(steal_available))
    game = new_game(client, manage="home")
    advance(client, game, "end")
    game = ok(client.get(f"/api/games/{game['id']}"))
    tried = {side: sum(b["SB"] + b["CS"] for b in game["teams"][side]["batters"]) for side in ("away", "home")}
    assert tried["away"] > 0 and tried["home"] == 0


def test_listeners_send_nobody(client):
    game = new_game(client)
    while not game["finished"]:
        assert game["steal"] is None
        game = advance(client, game)
    assert client.post(f"/api/games/{game['id']}/steal",
                       json={"runner": "x", "base": "second"}).status_code == 409


def test_a_steal_is_a_step_of_its_own_and_the_batter_stays_up(client, monkeypatch):
    monkeypatch.setattr("src.game.engine.steal_available", always_go(steal_available))
    game, seen = new_game(client), 0
    while not game["finished"]:
        before, game = game, advance(client, game)
        kinds = [line["type"] for line in game["log"]]
        if "steal" not in kinds:
            continue
        seen += 1
        assert "play" not in kinds
        line = game["log"][kinds.index("steal")]
        assert 0 < line["told"] <= len(line["text"].split())
        batting = before["batting"]
        assert game["teams"][batting]["up"] == before["teams"][batting]["up"] or kinds[0] == "change"
    assert seen > 3


def test_caught_for_the_last_out_ends_the_game(client, monkeypatch):
    game = until_a_steal_is_possible(client, "home")
    monkeypatch.setattr("src.web.game.resolve_steal", lambda chance, rng: StealResult(chance, 999))
    run = WebGame._run

    def late(self, steal):
        self.state = dataclasses.replace(self.state, inning=9, outs=2, away_score=5, home_score=1)
        return run(self, steal)

    monkeypatch.setattr(WebGame, "_run", late)
    after = ok(send(client, game))
    assert after["finished"] and after["log"][-1]["type"] == "final"
