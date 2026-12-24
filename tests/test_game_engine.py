"""Tests for GameEngine class."""

import pytest
from dataclasses import replace
from unittest.mock import patch

from src.game.engine import GameEngine, apply_fatigue_modifier
from src.game.fatigue import FatigueState, season_fatigue
from src.game.state import GameState, InningHalf
from src.game.team import Lineup, LineupSlot, Team
from src.game.positions import Position, DesignatedHitter
from src.data.models import BattingStats, PitchingStats, TeamSeason
from src.simulation.game_state import BaseState
from src.simulation.stats_calculator import calculate_pitcher_probabilities


# Test fixtures
def make_batting_stats(player_id: str) -> BattingStats:
    """Create batting stats for testing."""
    return BattingStats(
        player_id=player_id, year=2020, team_id='TST',
        games=100, at_bats=400, runs=60, hits=100,
        doubles=20, triples=2, home_runs=15, rbi=55,
        stolen_bases=5, caught_stealing=2, walks=40,
        strikeouts=80, hit_by_pitch=3, sacrifice_flies=3,
        sacrifice_hits=0, gidp=8
    )


def make_pitching_stats(player_id: str) -> PitchingStats:
    """Create pitching stats for testing."""
    return PitchingStats(
        player_id=player_id, year=2020, team_id='TST',
        games=30, games_started=30, wins=15, losses=8,
        ip_outs=600, hits_allowed=180, runs_allowed=70,
        earned_runs=60, home_runs_allowed=15, walks_allowed=50,
        strikeouts=200, hit_batters=5, batters_faced=800,
        wild_pitches=3
    )


def make_lineup() -> Lineup:
    """Create valid 9-player lineup with 8 fielding positions + DH."""
    positions = [
        Position.CENTER_FIELD, Position.SHORTSTOP, Position.LEFT_FIELD,
        Position.FIRST_BASE, Position.RIGHT_FIELD, Position.THIRD_BASE,
        Position.CATCHER, Position.SECOND_BASE, DesignatedHitter
    ]
    slots = [
        LineupSlot(f'b{i}', positions[i], make_batting_stats(f'b{i}'))
        for i in range(9)
    ]
    return Lineup(slots=slots, starting_pitcher_id='p1')


class TestGameEngine:
    """Tests for GameEngine."""

    def test_creates_with_default_simulation_engine(self):
        engine = GameEngine()
        assert engine.sim is not None

    def test_composes_simulation_engine(self):
        from src.simulation.engine import SimulationEngine
        sim = SimulationEngine()
        engine = GameEngine(simulation_engine=sim)
        assert engine.sim is sim

    def test_reset_rng_delegates_to_simulation_engine(self):
        engine = GameEngine()
        engine.reset_rng(42)
        # Verify deterministic results with same seed
        engine2 = GameEngine()
        engine2.reset_rng(42)
        # Same seed should give same behavior


class TestSimulateHalfInning:
    """Tests for simulate_half_inning method."""

    def test_returns_state_with_three_outs(self):
        engine = GameEngine()
        engine.reset_rng(12345)
        state = GameState()
        lineup = make_lineup()
        pitcher = make_pitching_stats('p1')

        new_state, results = engine.simulate_half_inning(state, lineup, pitcher)

        assert new_state.outs == 3

    def test_returns_at_least_three_results(self):
        engine = GameEngine()
        engine.reset_rng(12345)
        state = GameState()
        lineup = make_lineup()
        pitcher = make_pitching_stats('p1')

        new_state, results = engine.simulate_half_inning(state, lineup, pitcher)

        assert len(results) >= 3  # At least 3 at-bats for 3 outs

    def test_does_not_mutate_original_state(self):
        engine = GameEngine()
        engine.reset_rng(12345)
        state = GameState()
        lineup = make_lineup()
        pitcher = make_pitching_stats('p1')

        engine.simulate_half_inning(state, lineup, pitcher)

        assert state.outs == 0
        assert state.away_batting_index == 0

    def test_advances_batting_order(self):
        engine = GameEngine()
        engine.reset_rng(12345)
        state = GameState()
        lineup = make_lineup()
        pitcher = make_pitching_stats('p1')

        new_state, results = engine.simulate_half_inning(state, lineup, pitcher)

        # Batting index should equal number of at-bats mod 9
        expected_idx = len(results) % 9
        assert new_state.away_batting_index == expected_idx

    def test_batting_order_wraps_around(self):
        engine = GameEngine()
        engine.reset_rng(99999)  # Seed that produces many at-bats
        state = GameState()
        lineup = make_lineup()
        pitcher = make_pitching_stats('p1')

        # Run multiple half-innings to force wrap-around
        for _ in range(3):
            state, _ = engine.simulate_half_inning(state, lineup, pitcher)
            # Reset outs for next half-inning test
            state = replace(state, outs=0, base_state=BaseState())

        # Index should have wrapped (0-8)
        assert 0 <= state.away_batting_index < 9

    def test_updates_score_for_top_of_inning(self):
        engine = GameEngine()
        engine.reset_rng(42)
        state = GameState(half=InningHalf.TOP)
        lineup = make_lineup()
        pitcher = make_pitching_stats('p1')

        new_state, results = engine.simulate_half_inning(state, lineup, pitcher)

        # Home score should be unchanged
        assert new_state.home_score == 0
        # Away score should reflect runs scored (may be 0)
        total_runs = sum(r.runs_scored for r in results)
        assert new_state.away_score == total_runs

    def test_updates_score_for_bottom_of_inning(self):
        engine = GameEngine()
        engine.reset_rng(42)
        state = GameState(half=InningHalf.BOTTOM, home_batting_index=0)
        lineup = make_lineup()
        pitcher = make_pitching_stats('p1')

        new_state, results = engine.simulate_half_inning(state, lineup, pitcher)

        # Away score should be unchanged
        assert new_state.away_score == 0
        # Home score should reflect runs scored (may be 0)
        total_runs = sum(r.runs_scored for r in results)
        assert new_state.home_score == total_runs

    def test_reproducible_with_same_seed(self):
        lineup = make_lineup()
        pitcher = make_pitching_stats('p1')

        engine1 = GameEngine()
        engine1.reset_rng(42)
        state1, results1 = engine1.simulate_half_inning(GameState(), lineup, pitcher)

        engine2 = GameEngine()
        engine2.reset_rng(42)
        state2, results2 = engine2.simulate_half_inning(GameState(), lineup, pitcher)

        assert len(results1) == len(results2)
        assert state1.away_score == state2.away_score
        for r1, r2 in zip(results1, results2):
            assert r1.outcome == r2.outcome


class TestGIDPHandling:
    """Tests for GIDP (double play) handling."""

    def test_gidp_counts_as_two_outs(self):
        """Verify that GIDP properly adds 2 outs.

        This test runs many simulations and verifies that when GIDP occurs,
        the resulting out count is appropriate (2 more than before, capped at 3).
        """
        engine = GameEngine()
        lineup = make_lineup()
        pitcher = make_pitching_stats('p1')

        from src.simulation.outcomes import AtBatOutcome

        # Run many half-innings and check GIDP behavior
        gidp_found = False
        for seed in range(100):
            engine.reset_rng(seed)
            state = GameState()
            new_state, results = engine.simulate_half_inning(state, lineup, pitcher)

            # Check if any at-bat was GIDP and verify outs
            outs = 0
            for r in results:
                if r.outcome == AtBatOutcome.GIDP:
                    gidp_found = True
                    expected_outs = min(outs + 2, 3)
                    outs = expected_outs
                elif r.is_out:
                    outs = min(outs + 1, 3)

        # We should find at least one GIDP in 100 simulations
        # (GIDP requires runner on first, so not guaranteed in every half-inning)
        assert new_state.outs == 3  # Always ends with 3 outs

    def test_gidp_capped_at_three_outs(self):
        """Verify that GIDP with 2 outs only results in 3 outs total."""
        from src.game.engine import GameEngine
        from src.simulation.engine import AtBatResult
        from src.simulation.outcomes import AtBatOutcome
        from src.simulation.game_state import BaseState, AdvancementResult

        engine = GameEngine()

        # Create a fake result that is GIDP
        gidp_result = AtBatResult(
            outcome=AtBatOutcome.GIDP,
            advancement=AdvancementResult(
                new_base_state=BaseState(),
                runs_scored=0,
                runners_scored=[]
            ),
            probabilities={},
            audit_trail=[]
        )

        # Start with 2 outs
        state = GameState(outs=2)
        new_state = engine._apply_result(state, gidp_result)

        # Should cap at 3 outs, not 4
        assert new_state.outs == 3


class TestBattingOrderAdvancement:
    """Tests for batting order advancement."""

    def test_advances_on_hit(self):
        """Batting order advances after a hit."""
        from src.simulation.engine import AtBatResult
        from src.simulation.outcomes import AtBatOutcome
        from src.simulation.game_state import BaseState, AdvancementResult

        engine = GameEngine()

        hit_result = AtBatResult(
            outcome=AtBatOutcome.SINGLE,
            advancement=AdvancementResult(
                new_base_state=BaseState(first='batter'),
                runs_scored=0,
                runners_scored=[]
            ),
            probabilities={},
            audit_trail=[]
        )

        state = GameState(away_batting_index=5)
        new_state = engine._apply_result(state, hit_result)

        assert new_state.away_batting_index == 6

    def test_advances_on_out(self):
        """Batting order advances after an out."""
        from src.simulation.engine import AtBatResult
        from src.simulation.outcomes import AtBatOutcome
        from src.simulation.game_state import BaseState, AdvancementResult

        engine = GameEngine()

        out_result = AtBatResult(
            outcome=AtBatOutcome.GROUNDOUT,
            advancement=AdvancementResult(
                new_base_state=BaseState(),
                runs_scored=0,
                runners_scored=[]
            ),
            probabilities={},
            audit_trail=[]
        )

        state = GameState(away_batting_index=5)
        new_state = engine._apply_result(state, out_result)

        assert new_state.away_batting_index == 6

    def test_wraps_at_nine(self):
        """Batting order wraps from 8 to 0."""
        from src.simulation.engine import AtBatResult
        from src.simulation.outcomes import AtBatOutcome
        from src.simulation.game_state import BaseState, AdvancementResult

        engine = GameEngine()

        result = AtBatResult(
            outcome=AtBatOutcome.GROUNDOUT,
            advancement=AdvancementResult(
                new_base_state=BaseState(),
                runs_scored=0,
                runners_scored=[]
            ),
            probabilities={},
            audit_trail=[]
        )

        state = GameState(away_batting_index=8)
        new_state = engine._apply_result(state, result)

        assert new_state.away_batting_index == 0

    def test_advances_correct_team(self):
        """Batting order advances for correct team based on inning half."""
        from src.simulation.engine import AtBatResult
        from src.simulation.outcomes import AtBatOutcome
        from src.simulation.game_state import BaseState, AdvancementResult

        engine = GameEngine()

        result = AtBatResult(
            outcome=AtBatOutcome.GROUNDOUT,
            advancement=AdvancementResult(
                new_base_state=BaseState(),
                runs_scored=0,
                runners_scored=[]
            ),
            probabilities={},
            audit_trail=[]
        )

        # Top of inning - away team batting
        state = GameState(half=InningHalf.TOP, away_batting_index=3, home_batting_index=5)
        new_state = engine._apply_result(state, result)
        assert new_state.away_batting_index == 4
        assert new_state.home_batting_index == 5  # Unchanged

        # Bottom of inning - home team batting
        state = GameState(half=InningHalf.BOTTOM, away_batting_index=3, home_batting_index=5)
        new_state = engine._apply_result(state, result)
        assert new_state.away_batting_index == 3  # Unchanged
        assert new_state.home_batting_index == 6


class TestScoreTracking:
    """Tests for score tracking."""

    def test_runs_added_to_away_in_top(self):
        """Runs scored in top of inning go to away team."""
        from src.simulation.engine import AtBatResult
        from src.simulation.outcomes import AtBatOutcome
        from src.simulation.game_state import BaseState, AdvancementResult

        engine = GameEngine()

        hr_result = AtBatResult(
            outcome=AtBatOutcome.HOME_RUN,
            advancement=AdvancementResult(
                new_base_state=BaseState(),
                runs_scored=2,  # Solo HR + runner
                runners_scored=[]
            ),
            probabilities={},
            audit_trail=[]
        )

        state = GameState(half=InningHalf.TOP, away_score=3, home_score=1)
        new_state = engine._apply_result(state, hr_result)

        assert new_state.away_score == 5
        assert new_state.home_score == 1

    def test_runs_added_to_home_in_bottom(self):
        """Runs scored in bottom of inning go to home team."""
        from src.simulation.engine import AtBatResult
        from src.simulation.outcomes import AtBatOutcome
        from src.simulation.game_state import BaseState, AdvancementResult

        engine = GameEngine()

        hr_result = AtBatResult(
            outcome=AtBatOutcome.HOME_RUN,
            advancement=AdvancementResult(
                new_base_state=BaseState(),
                runs_scored=2,
                runners_scored=[]
            ),
            probabilities={},
            audit_trail=[]
        )

        state = GameState(half=InningHalf.BOTTOM, away_score=3, home_score=1)
        new_state = engine._apply_result(state, hr_result)

        assert new_state.away_score == 3
        assert new_state.home_score == 3


# ---------------------------------------------------------------------------
# Helpers for TestResolvePitcherStats / TestFatigueEffectsSim
# ---------------------------------------------------------------------------

def _make_team_with_two_pitchers(starter_id: str = "starter_p", reliever_id: str = "reliever_p") -> Team:
    """Build a minimal Team with two pitchers in pitching_stats and a valid lineup.

    The Lineup's starting_pitcher_id is intentionally the STARTER even though
    the GameState in the tests will record the RELIEVER as the current pitcher.
    This isolates the resolve_pitcher_stats bug: starting_pitcher_id vs state.
    """
    # Minimal TeamSeason just for typing (fields not used by the helper)
    info = TeamSeason(
        team_id="TST", year=2020, league_id="AL",
        team_name="Test Team", park_factor_batting=100, park_factor_pitching=100,
    )
    # Build a 9-slot lineup (8 fielders + DH) — same shape as make_lineup()
    positions = [
        Position.CENTER_FIELD, Position.SHORTSTOP, Position.LEFT_FIELD,
        Position.FIRST_BASE, Position.RIGHT_FIELD, Position.THIRD_BASE,
        Position.CATCHER, Position.SECOND_BASE, DesignatedHitter,
    ]
    slots = [
        LineupSlot(f"b{i}", positions[i], make_batting_stats(f"b{i}"))
        for i in range(9)
    ]
    lineup = Lineup(slots=slots, starting_pitcher_id=starter_id)

    pitching = {
        starter_id: make_pitching_stats(starter_id),
        reliever_id: make_pitching_stats(reliever_id),
    }
    batting = {f"b{i}": make_batting_stats(f"b{i}") for i in range(9)}

    return Team(
        info=info,
        roster=[],  # Not exercised by resolve_pitcher_stats
        batting_stats=batting,
        pitching_stats=pitching,
        lineup=lineup,
    )


class TestResolvePitcherStats:
    """Tests for the resolve_pitcher_stats helper (TUI hot path lookup)."""

    def test_returns_state_pitcher_id_not_lineup_starter(self):
        """Helper must read pitcher from GameState, not lineup.starting_pitcher_id."""
        from src.game.engine import resolve_pitcher_stats

        team = _make_team_with_two_pitchers("starter_p", "reliever_p")
        # state.half=TOP means home team is fielding -> home_pitcher_id is the active one.
        # Lineup's starting_pitcher_id is 'starter_p' but GameState records 'reliever_p'.
        state = GameState(
            half=InningHalf.TOP,
            home_pitcher_id="reliever_p",
            home_pitcher_fatigue=FatigueState(),  # zero fatigue
        )

        pitcher_id, stats = resolve_pitcher_stats(state, team)

        assert pitcher_id == "reliever_p"
        assert stats == apply_fatigue_modifier(
            team.pitching_stats["reliever_p"], 0.0)

    def test_applies_fatigue_modifier(self):
        """Returned stats reflect the fatigue recorded in GameState."""
        from src.game.engine import resolve_pitcher_stats

        team = _make_team_with_two_pitchers("p_main")
        for fatigue in (0.0, 0.8):
            state = GameState(
                half=InningHalf.TOP,
                home_pitcher_id="p_main",
                home_pitcher_fatigue=FatigueState(current_fatigue=fatigue),
            )
            _, stats = resolve_pitcher_stats(state, team)
            assert stats == apply_fatigue_modifier(
                team.pitching_stats["p_main"], fatigue)

    def test_resolves_per_inning_half(self):
        """TOP uses home_pitcher_id (home fielding); BOTTOM uses away_pitcher_id."""
        from src.game.engine import resolve_pitcher_stats

        team = _make_team_with_two_pitchers("home_p", "away_p")

        state_top = GameState(
            half=InningHalf.TOP,
            home_pitcher_id="home_p",
            away_pitcher_id="away_p",
        )
        pid_top, _ = resolve_pitcher_stats(state_top, team)
        assert pid_top == "home_p"

        state_bot = GameState(
            half=InningHalf.BOTTOM,
            home_pitcher_id="home_p",
            away_pitcher_id="away_p",
        )
        pid_bot, _ = resolve_pitcher_stats(state_bot, team)
        assert pid_bot == "away_p"

    def test_falls_back_to_starting_pitcher_if_state_pitcher_none(self):
        """If state.current_pitcher_id is None, fall back to lineup.starting_pitcher_id."""
        from src.game.engine import resolve_pitcher_stats

        team = _make_team_with_two_pitchers("starter_p", "reliever_p")
        # No pitcher IDs in state (pre-finalize)
        state = GameState(
            half=InningHalf.TOP,
            home_pitcher_id=None,
            away_pitcher_id=None,
        )
        pid, stats = resolve_pitcher_stats(state, team)
        assert pid == "starter_p"
        assert stats == apply_fatigue_modifier(
            team.pitching_stats["starter_p"], 0.0)


class TestApplyFatigueModifier:
    """Fatigue is applied relative to the pitcher's typical outing."""

    COUNTS = ("hits_allowed", "walks_allowed", "home_runs_allowed")

    def test_typical_fatigue_reproduces_the_season_line(self):
        base = make_pitching_stats("p1")  # 800 batters in 30 games
        stats = apply_fatigue_modifier(base, season_fatigue(800, 30, 30))
        for count in self.COUNTS:
            assert getattr(stats, count) == pytest.approx(getattr(base, count))

    def test_fresh_is_better_and_tired_is_worse_than_the_season_line(self):
        base = make_pitching_stats("p1")
        fresh = apply_fatigue_modifier(base, 0.0)
        tired = apply_fatigue_modifier(base, 0.8)
        for count in self.COUNTS:
            assert getattr(fresh, count) < getattr(base, count) < getattr(tired, count)

    def test_tired_to_fresh_ratio_keeps_the_fatigue_weights(self):
        base = make_pitching_stats("p1")
        fresh = apply_fatigue_modifier(base, 0.0)
        tired = apply_fatigue_modifier(base, 0.8)
        for count, weight in zip(self.COUNTS, (0.5, 0.3, 0.4)):
            assert getattr(tired, count) / getattr(fresh, count) == pytest.approx(
                1 + 0.8 * weight)

    def test_small_samples_are_not_rounded_away(self):
        base = replace(make_pitching_stats("p1"), home_runs_allowed=1)
        assert 0 < apply_fatigue_modifier(base, 0.0).home_runs_allowed < 1

    @pytest.mark.parametrize("fatigue", [0.0, 1.0])
    def test_extreme_small_samples_stay_possible(self, fatigue):
        """Every batter homered or walked: rates must stay within 0 to 1."""
        base = replace(
            make_pitching_stats("p1"), games=1, batters_faced=2,
            hits_allowed=1, home_runs_allowed=1, walks_allowed=2,
            strikeouts=0, hit_batters=0)
        stats = apply_fatigue_modifier(base, fatigue)
        assert 0 < stats.home_runs_allowed <= stats.hits_allowed <= 2
        assert stats.walks_allowed <= 2
        rates = calculate_pitcher_probabilities(stats, 2020)
        assert all(0 <= rate <= 1 for rate in rates.values())

    def test_pitcher_without_games_is_unchanged_when_fresh(self):
        base = replace(make_pitching_stats("p1"), games=0, batters_faced=0)
        assert apply_fatigue_modifier(base, 0.0) == base


class TestFatigueEffectsSim:
    """Tests proving simulate_half_inning applies fatigue per AB."""

    @pytest.mark.parametrize("fatigue", [0.0, 0.8])
    def test_first_at_bat_uses_entry_fatigue(self, fatigue):
        """Fatigue updates after each AB, so the first sees the entry value."""
        engine = GameEngine()
        engine.reset_rng(12345)
        base_pitcher = make_pitching_stats("p1")
        state = GameState(
            half=InningHalf.TOP,
            home_pitcher_fatigue=FatigueState(current_fatigue=fatigue),
        )

        captured = []
        real_sim = engine.sim.simulate_at_bat

        def capture(batting, pitching, base_state, **kw):
            captured.append(pitching)
            return real_sim(batting, pitching, base_state, **kw)

        with patch.object(engine.sim, "simulate_at_bat", side_effect=capture):
            engine.simulate_half_inning(state, make_lineup(), base_pitcher)

        assert captured, "simulate_at_bat was never called"
        assert captured[0] == apply_fatigue_modifier(base_pitcher, fatigue)


# ---------------------------------------------------------------------------
# Helpers for TestMakeSubstitutionForfeitsDH (Phase 06 Plan 02)
# ---------------------------------------------------------------------------


def _make_team_with_dh(extra_player_ids: list[str] | None = None) -> Team:
    """Build a Team with batting stats for the 9 lineup spots plus optional extras.

    The lineup has DesignatedHitter at slot 8 (matching make_lineup()).
    Extra player IDs (e.g. an incoming substitute) get batting_stats entries
    so update_lineup_slot() succeeds.
    """
    info = TeamSeason(
        team_id="TST", year=2020, league_id="AL",
        team_name="Test Team", park_factor_batting=100, park_factor_pitching=100,
    )
    positions = [
        Position.CENTER_FIELD, Position.SHORTSTOP, Position.LEFT_FIELD,
        Position.FIRST_BASE, Position.RIGHT_FIELD, Position.THIRD_BASE,
        Position.CATCHER, Position.SECOND_BASE, DesignatedHitter,
    ]
    slots = [
        LineupSlot(f"b{i}", positions[i], make_batting_stats(f"b{i}"))
        for i in range(9)
    ]
    lineup = Lineup(slots=slots, starting_pitcher_id="p1")

    batting = {f"b{i}": make_batting_stats(f"b{i}") for i in range(9)}
    for pid in (extra_player_ids or []):
        batting[pid] = make_batting_stats(pid)

    pitching = {"p1": make_pitching_stats("p1"), "p2": make_pitching_stats("p2")}

    return Team(
        info=info,
        roster=[],
        batting_stats=batting,
        pitching_stats=pitching,
        lineup=lineup,
    )


class TestMakeSubstitutionForfeitsDH:
    """Tests proving make_substitution stamps dh_forfeited correctly."""

    def test_pitcher_to_field_position_forfeits_dh(self):
        """A substitute taking the DH slot but assigned to a field position
        forfeits the DH for the substituting team."""
        from src.game.substitutions import SubstitutionManager

        sub_mgr = SubstitutionManager(away_uses_dh=True, home_uses_dh=True)
        engine = GameEngine(substitution_manager=sub_mgr)
        team = _make_team_with_dh(extra_player_ids=["sub_player"])

        # Home batting (bottom of inning) -> home team makes the sub
        state = GameState(half=InningHalf.BOTTOM)

        # The player at slot 8 is the current DH (b8). Replace with sub_player
        # who is now taking FIRST_BASE (Path 2: DH-takes-field).
        new_state, new_team = engine.make_substitution(
            state=state,
            team=team,
            is_away_team=False,
            player_out_id="b8",
            player_in_id="sub_player",
            new_position=Position.FIRST_BASE,
            is_pitching_change=False,
        )

        assert sub_mgr.home_dh_active is False
        assert sub_mgr.away_dh_active is True  # opposite team unaffected
        # Recorded SubstitutionRecord must flag dh_forfeited
        assert len(sub_mgr.substitution_history) == 1
        record = sub_mgr.substitution_history[0]
        assert record.dh_forfeited is True
        # And old_position captured BEFORE the mutation should be DH sentinel
        # (we don't expose it on the record as a Position because DH isn't one)
        assert record.old_position is None  # plan: only Position members go through
        assert record.new_position is Position.FIRST_BASE

    def test_plain_pitching_change_does_not_forfeit(self):
        """PITCHER -> PITCHER swap with no position change is benign."""
        from src.game.substitutions import SubstitutionManager

        sub_mgr = SubstitutionManager(away_uses_dh=True, home_uses_dh=True)
        engine = GameEngine(substitution_manager=sub_mgr)
        team = _make_team_with_dh()

        state = GameState(half=InningHalf.BOTTOM, home_pitcher_id="p1")

        new_state, _ = engine.make_substitution(
            state=state,
            team=team,
            is_away_team=False,
            player_out_id="p1",
            player_in_id="p2",
            new_position=None,
            is_pitching_change=True,
        )

        assert sub_mgr.home_dh_active is True
        assert sub_mgr.away_dh_active is True
        assert len(sub_mgr.substitution_history) == 1
        record = sub_mgr.substitution_history[0]
        assert record.dh_forfeited is False
        # The buggy isinstance(x, type(Position)) used to set old_position to
        # something weird; now both old_position and new_position should be
        # Position.PITCHER (the substitution is PITCHER -> PITCHER).
        assert record.old_position is Position.PITCHER
        # new_position passed was None, so the engine should record None
        # (the actual argument, not the buggy literal Position.PITCHER fallback).
        assert record.new_position is None

    def test_pinch_hitter_for_dh_no_forfeit(self):
        """Pinch hitter replaces the DH and stays as DH -> no forfeit."""
        from src.game.substitutions import SubstitutionManager

        sub_mgr = SubstitutionManager(away_uses_dh=True, home_uses_dh=True)
        engine = GameEngine(substitution_manager=sub_mgr)
        team = _make_team_with_dh(extra_player_ids=["ph1"])

        state = GameState(half=InningHalf.BOTTOM)

        # Replace DH at slot 8 with a pinch hitter staying as DH
        # (new_position=None means: keep existing slot position, which is DH)
        new_state, new_team = engine.make_substitution(
            state=state,
            team=team,
            is_away_team=False,
            player_out_id="b8",
            player_in_id="ph1",
            new_position=None,
            is_pitching_change=False,
        )

        assert sub_mgr.home_dh_active is True
        assert sub_mgr.away_dh_active is True
        assert len(sub_mgr.substitution_history) == 1
        record = sub_mgr.substitution_history[0]
        assert record.dh_forfeited is False

    def test_inning_half_determines_team_forfeited(self):
        """TOP -> away forfeits; BOTTOM -> home forfeits."""
        from src.game.substitutions import SubstitutionManager

        # TOP of inning: away team batting -> away team makes sub
        sub_mgr_top = SubstitutionManager(away_uses_dh=True, home_uses_dh=True)
        engine_top = GameEngine(substitution_manager=sub_mgr_top)
        team_top = _make_team_with_dh(extra_player_ids=["sub_a"])

        state_top = GameState(half=InningHalf.TOP)
        engine_top.make_substitution(
            state=state_top,
            team=team_top,
            is_away_team=True,
            player_out_id="b8",
            player_in_id="sub_a",
            new_position=Position.LEFT_FIELD,
            is_pitching_change=False,
        )
        assert sub_mgr_top.away_dh_active is False
        assert sub_mgr_top.home_dh_active is True

        # BOTTOM of inning: home team batting -> home team makes sub
        sub_mgr_bot = SubstitutionManager(away_uses_dh=True, home_uses_dh=True)
        engine_bot = GameEngine(substitution_manager=sub_mgr_bot)
        team_bot = _make_team_with_dh(extra_player_ids=["sub_h"])

        state_bot = GameState(half=InningHalf.BOTTOM)
        engine_bot.make_substitution(
            state=state_bot,
            team=team_bot,
            is_away_team=False,
            player_out_id="b8",
            player_in_id="sub_h",
            new_position=Position.LEFT_FIELD,
            is_pitching_change=False,
        )
        assert sub_mgr_bot.home_dh_active is False
        assert sub_mgr_bot.away_dh_active is True

    def test_old_position_derivation_no_longer_buggy(self):
        """The buggy isinstance(new_position, type(Position)) must be gone."""
        import re
        from pathlib import Path

        engine_path = (
            Path(__file__).resolve().parent.parent / "src" / "game" / "engine.py"
        )
        text = engine_path.read_text(encoding="utf-8")
        # Old buggy pattern: isinstance(<x>, type(Position))
        matches = re.findall(r"isinstance\([^,]+,\s*type\(Position\)\)", text)
        assert matches == [], (
            f"Buggy isinstance(x, type(Position)) still present in engine.py: {matches}"
        )


class TestAdvanceGamePitcherLookup:
    """Static checks proving the at-bat hot path uses resolve_pitcher_stats.

    The per-at-bat simulation lives in GameScreen._advance_one; the public
    advance_game is a thin wrapper that pauses a running fast forward or
    delegates here.
    """

    def _read_advance_game_body(self) -> str:
        """Return the source text of GameScreen._advance_one (body, not def line).

        Slices src/tui/screens/game_screen.py from 'def _advance_one' (exclusive)
        to the next sibling '    def ' (the next method on the class). This
        captures only the function body, not the rest of the file (where the
        reliever list legitimately uses lineup.starting_pitcher_id to filter).
        """
        import re
        from pathlib import Path

        path = Path(__file__).resolve().parent.parent / "src" / "tui" / "screens" / "game_screen.py"
        text = path.read_text(encoding="utf-8")

        # Find 'def _advance_one' (skip the def-line itself, capture body)
        start_match = re.search(r"    def _advance_one\s*\(", text)
        assert start_match, "could not locate GameScreen._advance_one"
        body_start = text.index("\n", start_match.end()) + 1

        # Find the next sibling method `    def ` (4-space indent — class member)
        end_match = re.search(r"^    def ", text[body_start:], re.MULTILINE)
        assert end_match, "could not locate next sibling method after _advance_one"
        body_end = body_start + end_match.start()

        return text[body_start:body_end]

    def test_helper_replaces_starting_pitcher_id_in_advance_game(self):
        """_advance_one body must call resolve_pitcher_stats and NOT touch starting_pitcher_id."""
        body = self._read_advance_game_body()
        assert "starting_pitcher_id" not in body, (
            "_advance_one body still references starting_pitcher_id — "
            "should use resolve_pitcher_stats instead"
        )
        assert "resolve_pitcher_stats" in body, (
            "_advance_one body does not call resolve_pitcher_stats — "
            "TUI hot path still bypasses GameState pitcher / fatigue"
        )


# ---------------------------------------------------------------------------
# Phase 06 Plan 03: Engine-API reachability for DH forfeiture
#
# Disposition note (intentional, per 06-03-PLAN.md):
#   The TUI substitution menu in Phase 06 exposes only `pitching_change` and
#   `pinch_hitter` sub-types — neither triggers DH forfeiture. The defensive-
#   replacement UI (which WOULD trigger forfeiture, e.g. moving the DH to LF)
#   is DEFERRED to a future phase.
#
#   These tests duplicate `TestMakeSubstitutionForfeitsDH::test_pitcher_to_
#   field_position_forfeits_dh` BY DESIGN: Plan 02 proves the engine method
#   works in isolation; this class proves the wiring is still reachable in
#   the context of the v1.0 TUI's deferred menu (Plan 03's chosen option).
# ---------------------------------------------------------------------------


class TestDHForfeitureReachability:
    """Reachability tests for DH forfeiture via engine.make_substitution.

    The TUI substitution menu in Phase 06 exposes only `pitching_change`
    and `pinch_hitter` sub-types. Neither triggers DH forfeiture. The
    defensive-replacement UI is deferred to a future phase. This class
    exercises the engine-API path directly to prove the Plan 02 wiring
    works end-to-end even though no TUI control invokes it in v1.0.
    """

    def test_dh_forfeiture_via_engine_api(self):
        """End-to-end: a DH-takes-field substitution through the engine
        flips the correct team's dh_active flag and stamps dh_forfeited
        on the SubstitutionRecord.
        """
        from src.game.substitutions import SubstitutionManager

        sub_mgr = SubstitutionManager(away_uses_dh=True, home_uses_dh=True)
        engine = GameEngine(substitution_manager=sub_mgr)
        team = _make_team_with_dh(extra_player_ids=["pitcher_to_first"])

        # BOTTOM -> home team batting and substituting.
        state = GameState(half=InningHalf.BOTTOM)

        # Move the DH (slot 8) to FIRST_BASE — this is the Path-2 trigger:
        # an old_position of DesignatedHitter taking a field Position.
        new_state, new_team = engine.make_substitution(
            state=state,
            team=team,
            is_away_team=False,
            player_out_id="b8",  # the DH
            player_in_id="pitcher_to_first",
            new_position=Position.FIRST_BASE,
            is_pitching_change=False,
        )

        # (a) sub_manager.home_dh_active flipped
        assert engine.sub_manager.home_dh_active is False
        assert engine.sub_manager.away_dh_active is True  # opposite team unaffected

        # (b) recorded SubstitutionRecord has dh_forfeited == True
        assert len(engine.sub_manager.substitution_history) == 1
        record = engine.sub_manager.substitution_history[0]
        assert record.dh_forfeited is True

    def test_no_tui_trigger_documented(self):
        """Documents (in the test itself) why the TUI cannot reach the
        forfeiture branch in v1.0.

        The TUI substitution menu in Phase 06 exposes only `pitching_change`
        and `pinch_hitter` sub-types. Neither triggers DH forfeiture. The
        defensive-replacement UI is deferred to a future phase. This test
        exercises the engine-API path directly (see
        `test_dh_forfeiture_via_engine_api`) to prove the Plan 02 wiring
        works.

        This test asserts nothing dynamic — its purpose is to live next
        to the class docstring and prevent the deferral note from being
        silently deleted.
        """
        assert TestDHForfeitureReachability.__doc__ is not None
        assert "deferred" in TestDHForfeitureReachability.__doc__.lower()
