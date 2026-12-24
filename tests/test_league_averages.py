"""League averages follow each real season, with safe fallbacks."""

from dataclasses import replace

import pytest

from src.game.fatigue import season_fatigue, typical_fatigue
from src.simulation.engine import SimulationEngine
from src.simulation.league_averages import (
    LEAGUE_AVERAGES,
    get_error_rate,
    get_league_averages,
    get_matchup_baseline,
    get_matchup_error_rate,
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


def test_both_teams_in_a_cross_era_game_get_the_same_error_rate():
    rate = get_matchup_error_rate(1876, 2019)
    assert rate == get_matchup_error_rate(2019, 1876)
    assert get_error_rate(2019) < rate < get_error_rate(1876)
    assert get_matchup_error_rate(1985, 1985) == get_error_rate(1985)


def test_engine_uses_the_matchup_error_rate(monkeypatch):
    seen = []

    def certain_error(batter_year, pitcher_year):
        seen.append((batter_year, pitcher_year))
        return 1.0

    monkeypatch.setattr(
        "src.simulation.engine.get_matchup_error_rate", certain_error)
    engine = SimulationEngine(rng=SimulationRNG(seed=3))
    batter = replace(make_batting_stats("b"), year=1876)
    pitcher = replace(make_pitching_stats("p"), year=2019)
    outcomes = {
        engine.simulate_at_bat(batter, pitcher).outcome for _ in range(300)}

    assert set(seen) == {(1876, 2019)}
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


def _average_batter(year):
    """A batter who hits exactly his season's league averages."""
    rates, trips = get_league_averages(year), 100_000
    hits = sum(rates[k] for k in ("single", "double", "triple", "home_run"))
    return replace(
        make_batting_stats("avg"), year=year,
        at_bats=(1 - rates["walk"] - rates["hbp"]) * trips, hits=hits * trips,
        doubles=rates["double"] * trips, triples=rates["triple"] * trips,
        home_runs=rates["home_run"] * trips, walks=rates["walk"] * trips,
        strikeouts=rates["strikeout"] * trips, hit_by_pitch=rates["hbp"] * trips,
        sacrifice_hits=0, sacrifice_flies=0)


def test_average_pitcher_leaves_a_batter_of_his_season_unchanged():
    batter = replace(make_batting_stats("b"), year=1927)
    probs = SimulationEngine().get_expected_probabilities(
        batter, _average_pitcher(1927))
    assert probs == pytest.approx(calculate_batter_probabilities(batter, 1927))


@pytest.mark.parametrize("early, late", [(1894, 1908), (1968, 2000), (1908, 2019)])
def test_average_teams_from_two_eras_bat_evenly(early, late):
    """Neither era's scoring level may hand its team the game."""
    engine = SimulationEngine()
    early_bats = engine.get_expected_probabilities(
        _average_batter(early), _average_pitcher(late))
    late_bats = engine.get_expected_probabilities(
        _average_batter(late), _average_pitcher(early))

    assert early_bats == pytest.approx(late_bats)
    assert early_bats == pytest.approx(get_matchup_baseline(early, late))
    for event, rate in early_bats.items():
        low, high = sorted(
            get_league_averages(year)[event] for year in (early, late))
        assert low <= rate <= high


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
