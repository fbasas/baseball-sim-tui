"""League averages follow each real season, with safe fallbacks."""

from dataclasses import replace

import pytest

from src.game.fatigue import season_fatigue, typical_fatigue
from src.simulation.engine import SimulationEngine
from src.simulation.league_averages import (
    LEAGUE_AVERAGES,
    get_error_rate,
    get_league_averages,
)
from src.simulation.outcomes import AtBatOutcome
from src.simulation.rng import SimulationRNG
from src.simulation.season_averages import SEASON_AVERAGES
from src.simulation.stats_calculator import calculate_batter_probabilities

from tests.test_game_engine import make_batting_stats, make_pitching_stats


def test_seasons_in_one_era_differ():
    """1968 and 2019 share an era but not a strikeout rate."""
    assert get_league_averages(1968)["strikeout"] == pytest.approx(0.158, abs=0.002)
    assert get_league_averages(2019)["strikeout"] == pytest.approx(0.230, abs=0.002)


def test_unrecorded_statistic_falls_back_to_the_era():
    """Hit batters were not recorded in 1871."""
    assert get_league_averages(1871)["hbp"] == LEAGUE_AVERAGES["deadball"]["hbp"]


def test_years_outside_the_table_use_the_nearest_season():
    first, last = min(SEASON_AVERAGES), max(SEASON_AVERAGES)
    assert get_league_averages(last + 5) == get_league_averages(last)
    assert get_league_averages(first - 5) == get_league_averages(first)


@pytest.mark.parametrize("year", SEASON_AVERAGES)
def test_every_season_is_usable_as_an_odds_ratio_baseline(year):
    averages = get_league_averages(year)
    assert set(averages) == set(LEAGUE_AVERAGES["modern"])
    assert all(0 < rate < 1 for rate in averages.values())
    assert sum(averages.values()) < 1


def test_returned_averages_are_a_copy():
    get_league_averages(1985)["walk"] = 0.9
    assert get_league_averages(1985)["walk"] < 0.2


def test_typical_fatigue_grows_with_outing_length():
    assert typical_fatigue(0) == typical_fatigue(1) == 0.0
    assert 0 < typical_fatigue(5) < typical_fatigue(25) < typical_fatigue(32) < 1


def test_error_rate_follows_the_season():
    assert get_error_rate(1876) > 0.08
    assert get_error_rate(2019) == pytest.approx(0.018, abs=0.003)
    assert get_error_rate(2030) == get_error_rate(max(SEASON_AVERAGES))


def test_engine_uses_the_season_error_rate(monkeypatch):
    seen = []

    def certain_error(year):
        seen.append(year)
        return 1.0

    monkeypatch.setattr("src.simulation.engine.get_error_rate", certain_error)
    engine = SimulationEngine(rng=SimulationRNG(seed=3))
    batter, pitcher = make_batting_stats("b"), make_pitching_stats("p")
    outcomes = {
        engine.simulate_at_bat(batter, pitcher).outcome for _ in range(300)}

    assert set(seen) == {batter.year}
    assert AtBatOutcome.REACHED_ON_ERROR in outcomes
    assert not outcomes & {AtBatOutcome.GROUNDOUT, AtBatOutcome.FLYOUT}


def _average_pitcher(year):
    """A pitcher who allows exactly his season's league averages."""
    rates, faced = get_league_averages(year), 100_000
    hits = sum(rates[k] for k in ("single", "double", "triple", "home_run"))
    return replace(
        make_pitching_stats("avg"), year=year, batters_faced=faced,
        hits_allowed=hits * faced, home_runs_allowed=rates["home_run"] * faced,
        walks_allowed=rates["walk"] * faced, strikeouts=rates["strikeout"] * faced,
        hit_batters=rates["hbp"] * faced)


@pytest.mark.parametrize("pitcher_year", [1927, 2019])
def test_average_pitcher_from_any_era_leaves_a_batter_unchanged(pitcher_year):
    batter = replace(make_batting_stats("b"), year=1927)
    probs = SimulationEngine().get_expected_probabilities(
        batter, _average_pitcher(pitcher_year))
    own = calculate_batter_probabilities(batter, 1927)
    assert probs == pytest.approx(own)


def test_season_fatigue_separates_starts_from_relief():
    starter = season_fatigue(800, 30, 30)
    swingman = season_fatigue(800 + 15 * 6, 45, 30)
    reliever = season_fatigue(240, 60, 0)
    # The same starts plus short relief outings: only slightly less tired.
    assert 0.8 * starter < swingman < starter
    assert reliever < 0.1 < starter < 1


@pytest.mark.parametrize("line", [(0, 0, 0), (0, 1, 1), (1, 1, 1), (3, 2, 1), (5, 40, 1)])
def test_season_fatigue_handles_tiny_seasons(line):
    assert 0 <= season_fatigue(*line) < 0.2
