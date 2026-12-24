"""Plays respect the out count, move runners correctly, use the home park, and
carry the location and fielder an announcer needs."""

from collections import Counter
from types import SimpleNamespace

import pytest

from src.game.autoplay import play_ai_game
from src.game.engine import GameEngine
from src.game.manager_adapter import TeamManagerContext
from src.game.persistence import BoxScore
from src.game.positions import Position
from src.game.state import GameState, InningHalf
from src.manager.manager import ManagerAI
from src.simulation.advancement import advance_runners
from src.simulation.batted_ball import _SPRAY, locate_batted_ball
from src.simulation.engine import AtBatResult, SimulationEngine
from src.simulation.game_state import AdvancementResult, BaseState
from src.simulation.outcomes import AtBatOutcome
from src.simulation.rng import SimulationRNG
from src.simulation.stats_calculator import apply_park_factor
from src.tui.screens.game_screen import GameScreen

from tests.test_game_engine import (
    make_batting_stats,
    make_lineup,
    make_pitching_stats,
)
from tests.test_game_screen_restore import _fresh_tracking, _wire_advance
from tests.test_platoon_lineup_integration import (
    _away_team_and_card,
    _home_team_and_cards,
)

LOADED = BaseState(first="r1", second="r2", third="r3")
NO_BALL_IN_PLAY = {
    AtBatOutcome.STRIKEOUT_SWINGING, AtBatOutcome.STRIKEOUT_LOOKING,
    AtBatOutcome.WALK, AtBatOutcome.HIT_BY_PITCH,
}


def advance(bases, outcome, outs=0):
    return advance_runners(bases, outcome, SimulationRNG(seed=1), "batter", outs)


def outcomes_with_bases_loaded(outs, n=4000):
    engine = SimulationEngine(rng=SimulationRNG(seed=11))
    batter, pitcher = make_batting_stats("b"), make_pitching_stats("p")
    return Counter(
        engine.simulate_at_bat(batter, pitcher, LOADED, outs=outs).outcome
        for _ in range(n)
    )


class TestOutCount:
    @pytest.mark.parametrize("outs", [0, 1])
    def test_possible_with_fewer_than_two_out(self, outs):
        seen = outcomes_with_bases_loaded(outs)
        assert seen[AtBatOutcome.GIDP] > 0
        assert seen[AtBatOutcome.SACRIFICE_FLY] > 0

    def test_impossible_with_two_out(self):
        seen = outcomes_with_bases_loaded(2)
        assert seen[AtBatOutcome.GIDP] == 0
        assert seen[AtBatOutcome.SACRIFICE_FLY] == 0

    def test_half_inning_passes_the_live_out_count(self, monkeypatch):
        engine = GameEngine()
        engine.reset_rng(5)
        calls = spy_on_at_bats(monkeypatch)
        engine.simulate_half_inning(
            GameState(), make_lineup(), make_pitching_stats("p1"))
        assert {call["outs"] for call in calls} == {0, 1, 2}


class TestRunnersOnOutsAndErrors:
    def test_sacrifice_fly_scores_only_the_runner_from_third(self):
        result = advance(LOADED, AtBatOutcome.SACRIFICE_FLY)
        assert result.runners_scored == ["r3"]
        assert result.runs_scored == 1
        assert result.new_base_state == BaseState(first="r1", second="r2")

    def test_double_play_with_nobody_out(self):
        """Runner from first is erased; the others move up a base."""
        result = advance(LOADED, AtBatOutcome.GIDP, outs=0)
        assert result.runners_scored == ["r3"]
        assert result.new_base_state == BaseState(third="r2")

    def test_double_play_clears_a_lone_runner(self):
        result = advance(BaseState(first="r1"), AtBatOutcome.GIDP, outs=0)
        assert result.runs_scored == 0
        assert result.new_base_state.is_empty

    def test_inning_ending_double_play_scores_nobody(self):
        result = advance(LOADED, AtBatOutcome.GIDP, outs=1)
        assert result.runs_scored == 0
        assert result.runners_scored == []

    @pytest.mark.parametrize("bases, expected, scored", [
        (BaseState(), BaseState(first="batter"), []),
        (BaseState(first="r1"), BaseState(first="batter", second="r1"), []),
        (BaseState(second="r2"), BaseState(first="batter", third="r2"), []),
        (BaseState(third="r3"), BaseState(first="batter"), ["r3"]),
        (BaseState(first="r1", second="r2"),
         BaseState(first="batter", second="r1", third="r2"), []),
        (BaseState(first="r1", third="r3"),
         BaseState(first="batter", second="r1"), ["r3"]),
        (BaseState(second="r2", third="r3"),
         BaseState(first="batter", third="r2"), ["r3"]),
        (LOADED, BaseState(first="batter", second="r1", third="r2"), ["r3"]),
    ])
    def test_error_moves_everyone_up_one_base(self, bases, expected, scored):
        result = advance(bases, AtBatOutcome.REACHED_ON_ERROR)
        assert result.new_base_state == expected
        assert result.runners_scored == scored
        assert result.runs_scored == len(scored)

    @pytest.mark.parametrize("outcome, rbi", [
        (AtBatOutcome.SACRIFICE_FLY, 1),
        (AtBatOutcome.GIDP, 0),
        (AtBatOutcome.REACHED_ON_ERROR, 0),
    ])
    def test_rbi_credit(self, outcome, rbi):
        box = BoxScore()
        play = AtBatResult(
            outcome, AdvancementResult(BaseState(), 1, ["r3"]), {}, [])
        box.record_play(play, "batter", "pitcher", InningHalf.TOP)
        assert box.batting_lines["batter"]["RBI"] == rbi
        assert box.batting_lines["r3"]["R"] == 1
        assert box.pitching_lines["pitcher"]["R"] == 1


def spy_on_at_bats(monkeypatch):
    """Record the keyword arguments of every simulated at-bat."""
    calls = []
    real = SimulationEngine.simulate_at_bat

    def spy(self, *args, **kwargs):
        calls.append(kwargs)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(SimulationEngine, "simulate_at_bat", spy)
    return calls


class TestLiveGamesUseTheHomePark:
    def test_headless_game(self, monkeypatch):
        away, away_card = _away_team_and_card()
        home, home_card, _ = _home_team_and_cards()
        away.info.park_factor_batting = 80
        home.info.park_factor_batting = 118
        calls = spy_on_at_bats(monkeypatch)

        play_ai_game(
            away, home,
            TeamManagerContext(manager=ManagerAI(away_card)),
            TeamManagerContext(manager=ManagerAI(home_card)), rng_seed=3)

        # Both halves are played in the home team's park.
        assert {call["park_factor"] for call in calls} == {118}
        assert {call["outs"] for call in calls} == {0, 1, 2}

    def test_interactive_game(self, monkeypatch):
        def team(name, park_factor):
            return SimpleNamespace(
                info=SimpleNamespace(
                    team_name=name, park_factor_batting=park_factor),
                lineup=make_lineup(),
                pitching_stats={"p1": make_pitching_stats("p1")},
                get_player=lambda player_id: None,
            )

        engine = GameEngine()
        engine.reset_rng(9)
        screen = _wire_advance(SimpleNamespace(
            away_team=team("Away", 80), home_team=team("Home", 118),
            engine=engine,
            game_state=GameState(away_pitcher_id="p1", home_pitcher_id="p1"),
            **_fresh_tracking(),
        ))
        calls = spy_on_at_bats(monkeypatch)
        for _ in range(30):
            GameScreen._advance_one(screen)

        assert screen.game_state.inning > 1  # both sides have batted
        assert {call["park_factor"] for call in calls} == {118}
        assert {call["outs"] for call in calls} == {0, 1, 2}

    def test_hitters_park_cannot_push_a_rate_past_certainty(self):
        """A 1-for-1 batter has a hit rate of 1.0, which must stay valid."""
        probs = dict.fromkeys(["single", "double", "triple", "home_run"], 0.0)
        probs["single"] = 1.0
        assert apply_park_factor(probs, 118)["single"] == 1.0


class TestBattedBallDetail:
    @pytest.mark.parametrize("outcome", sorted(NO_BALL_IN_PLAY, key=lambda o: o.value))
    def test_nothing_recorded_without_a_ball_in_play(self, outcome):
        rng = SimulationRNG(seed=1)
        assert locate_batted_ball(outcome, rng) == (None, None)
        assert rng.history == []

    @pytest.mark.parametrize("outcome", sorted(_SPRAY, key=lambda o: o.value))
    def test_every_ball_in_play_has_a_plausible_fielder(self, outcome):
        rng = SimulationRNG(seed=2)
        infield = {"P", "C", "1B", "2B", "3B", "SS"}
        outfield = {"LF", "CF", "RF"}
        allowed = {
            AtBatOutcome.GROUNDOUT: infield, AtBatOutcome.GIDP: infield,
            AtBatOutcome.POPUP: infield, AtBatOutcome.INFIELD_SINGLE: infield,
            AtBatOutcome.FLYOUT: outfield, AtBatOutcome.SACRIFICE_FLY: outfield,
            AtBatOutcome.SINGLE: outfield, AtBatOutcome.DOUBLE: outfield,
            AtBatOutcome.TRIPLE: outfield, AtBatOutcome.HOME_RUN: {None},
        }.get(outcome, {p.abbreviation for p in Position})
        for _ in range(300):
            location, fielder = locate_batted_ball(outcome, rng)
            assert location
            assert fielder in allowed

    def test_every_simulated_ball_in_play_is_described(self):
        engine = SimulationEngine(rng=SimulationRNG(seed=4))
        batter, pitcher = make_batting_stats("b"), make_pitching_stats("p")
        for _ in range(3000):
            play = engine.simulate_at_bat(batter, pitcher, LOADED)
            assert (play.hit_location is None) == (play.outcome in NO_BALL_IN_PLAY)

    def test_same_seed_gives_the_same_detail(self):
        def plays():
            engine = SimulationEngine(rng=SimulationRNG(seed=8))
            batter, pitcher = make_batting_stats("b"), make_pitching_stats("p")
            return [
                (play.outcome, play.hit_location, play.fielder)
                for play in (engine.simulate_at_bat(batter, pitcher)
                             for _ in range(200))
            ]

        assert plays() == plays()
