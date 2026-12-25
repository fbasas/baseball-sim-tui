"""Left/right matchups: season rates split by hand, without changing the season."""

import sys
from dataclasses import replace
from math import exp, log
from pathlib import Path

import numpy as np
import pytest

from src.simulation import platoon
from src.simulation.engine import SimulationEngine
from src.simulation.league_averages import get_league_averages
from src.simulation.odds_ratio import (
    calculate_matchup_probabilities, probability_to_odds,
)
from src.simulation.platoon import (
    BATTING, GROUPS, PAIRINGS, PITCHING, batting_side, pairing_baseline,
    rates_against, split_rate,
)
from src.simulation.season_averages import EVENTS
from tests.support.web_lahman import build_web_lahman
from tests.test_game_engine import make_batting_stats, make_pitching_stats

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import build_platoon_splits as build  # noqa: E402

ENGINE = SimulationEngine()


def on_base(probs):
    return sum(rate for event, rate in probs.items() if event != "strikeout")


def batter(bats, player_id="nobody01", year=1985):
    return replace(make_batting_stats(player_id), year=year, bats=bats)


def pitcher(throws, player_id="nobody02", year=1985):
    return replace(make_pitching_stats(player_id), year=year, throws=throws)


# --- Splitting one rate -----------------------------------------------------


@pytest.mark.parametrize("rate", [0.0, 0.002, 0.08, 0.3, 0.9, 1.0])
@pytest.mark.parametrize("share", [0.0, 0.05, 0.3, 1.0])
@pytest.mark.parametrize("log_ratio", [-1.5, -0.2, 0.0, 0.4, 1.5])
def test_the_two_halves_add_back_up_to_the_season(rate, share, log_ratio):
    left, right = split_rate(rate, share, log_ratio)
    assert 0 <= left <= 1 and 0 <= right <= 1
    assert share * left + (1 - share) * right == pytest.approx(rate)
    if 0 < rate < 1:
        ratio = probability_to_odds(left) / probability_to_odds(right)
        assert log(ratio) == pytest.approx(log_ratio)


def test_batting_side():
    assert batting_side("L", "L") == "L"
    assert batting_side("R", "L") == "R"
    assert batting_side("B", "L") == "R"
    assert batting_side("B", "R") == "L"
    # Unknown, or a pitcher listed as throwing with both arms.
    for bats, throws in (("", "R"), ("L", ""), ("L", "S"), ("", "")):
        assert batting_side(bats, throws) is None


# --- The engine -------------------------------------------------------------


@pytest.mark.parametrize("year", [1927, 1985, 2019])
def test_hitters_do_better_against_the_other_hand(year):
    def chances(bats, throws):
        return ENGINE.get_expected_probabilities(
            batter(bats, year=year), pitcher(throws, year=year))

    assert on_base(chances("L", "R")) > on_base(chances("L", "L"))
    assert on_base(chances("R", "L")) > on_base(chances("R", "R"))
    assert chances("L", "L")["strikeout"] > chances("L", "R")["strikeout"]
    # Lefties lose more against their own hand than righties do.
    assert (on_base(chances("L", "R")) / on_base(chances("L", "L"))
            > on_base(chances("R", "L")) / on_base(chances("R", "R")))


def test_unknown_hands_leave_the_season_rates_alone():
    plain = ENGINE.get_expected_probabilities(batter(""), pitcher(""))
    assert ENGINE.get_expected_probabilities(batter("L"), pitcher("")) == plain
    assert ENGINE.get_expected_probabilities(batter(""), pitcher("L")) == plain
    assert ENGINE.get_expected_probabilities(batter("L"), pitcher("S")) == plain


def test_pairings_sit_either_side_of_the_league():
    for year in (1907, 1927, 1985, 2025):
        league = get_league_averages(year)
        pairs = {p: pairing_baseline(league, *p, year, year) for p in PAIRINGS}
        for side, other in (("L", "R"), ("R", "L")):
            same, opposite = pairs[side + side], pairs[side + other]
            assert opposite["strikeout"] < same["strikeout"]
            assert opposite["walk"] > same["walk"]
        for event in EVENTS:
            rates = [pair[event] for pair in pairs.values()]
            assert min(rates) < league[event] < max(rates)


def test_an_average_pitcher_leaves_the_batters_own_split():
    """Nothing is counted twice."""
    season = get_league_averages(1985)
    baseline = pairing_baseline(season, "L", "L", 1985, 1985)
    own = rates_against(BATTING, "nobody", "L", 1985, season, "L")
    assert calculate_matchup_probabilities(own, baseline, baseline) == pytest.approx(own)


def test_a_players_own_record_counts():
    # Randy Johnson's homers came from right-handers, far more than is usual even
    # for a left-hander.
    league = get_league_averages(1999)

    def ratio(player_id):
        left = rates_against(PITCHING, player_id, "L", 1999, league, "L")
        right = rates_against(PITCHING, player_id, "L", 1999, league, "R")
        return right["home_run"] / left["home_run"]

    assert ratio("johnsra05") > 1.2 * ratio("nobody01") > 1.2


def test_seasons_before_play_by_play_use_the_typical_split():
    league = get_league_averages(1895)
    early = rates_against(BATTING, "nobody", "L", 1895, league, "L")
    first = rates_against(BATTING, "nobody", "L", 1907, league, "L")
    assert early == first
    assert early["strikeout"] > league["strikeout"]


def test_a_batter_without_a_plate_appearance_still_works():
    empty = replace(batter("L"), at_bats=0, hits=0, doubles=0, triples=0, home_runs=0,
                    walks=0, strikeouts=0, hit_by_pitch=0, sacrifice_flies=0,
                    sacrifice_hits=0)
    probs = ENGINE.get_expected_probabilities(empty, pitcher("L"), park_factor=120)
    assert all(0 <= p <= 1 for p in probs.values()) and sum(probs.values()) < 1


def test_cross_era_baseline_is_the_midpoint():
    league = get_league_averages(1985)
    ends = [pairing_baseline(league, "L", "L", y, y)["strikeout"] for y in (1927, 1985)]
    middle = pairing_baseline(league, "L", "L", 1927, 1985)["strikeout"]
    assert middle == pairing_baseline(league, "L", "L", 1985, 1927)["strikeout"]
    assert min(ends) < middle < max(ends)


def test_the_repository_supplies_hands(tmp_path):
    from src.data.lahman import LahmanRepository

    path = tmp_path / "lahman.sqlite"
    build_web_lahman(path)
    with LahmanRepository(str(path)) as repo:
        year = repo.get_available_years()[0]
        team_id = repo.get_teams_for_year(year)[0][0]
        roster = repo.get_team_roster(team_id, year)
        seen = set()
        for player in roster:
            if stats := repo.get_batting_stats(player.player_id, year):
                assert stats.bats == player.bats
                seen.add(stats.bats)
            if stats := repo.get_pitching_stats(player.player_id, year):
                assert stats.throws == player.throws
        assert seen == {"L", "R"}


# --- The committed tables ---------------------------------------------------


def test_tables_are_complete_and_sane():
    seasons = platoon._seasons()
    assert list(seasons) == list(range(min(seasons), max(seasons) + 1))
    assert min(seasons) == 1907 and max(seasons) >= 2025
    for season in seasons.values():
        assert set(season.splits) == set(GROUPS)
        assert all(0.1 < share < 0.6 for share in season.shares.values())
    assert len(platoon._player_lines()) > 20_000
    deviations, shares = platoon._player(BATTING, "ruthba01")
    assert len(deviations) == len(EVENTS)
    assert min(shares) == 1914 and all(0 <= s <= 1 for s in shares.values())


# --- Working the tables out -------------------------------------------------


def test_the_build_recovers_known_splits():
    """Made-up seasons with a known typical split and known odd players."""
    rng = np.random.default_rng(5)
    typical, true_spread = 0.5, 0.3
    own = rng.normal(0, true_spread, 300)
    seasons = {}
    for year in range(2001, 2007):
        players = {}
        for i, extra in enumerate(own):
            left, right = split_rate(0.2, 0.3, typical + extra)
            for hand, pa, rate in (("L", 180, left), ("R", 420, right)):
                counts = np.zeros(1 + len(EVENTS))
                counts[0], counts[1] = pa, rng.binomial(pa, rate)
                players[BATTING, f"p{i:03}", "L", hand] = counts
        seasons[year] = build.SeasonCounts(players, {})
    rows = build.PlayerSeasons((BATTING, "L"), seasons)
    every = np.array(sorted(seasons))

    split = build.typical_split(rows, 1, every)
    assert split == pytest.approx(typical, abs=0.06)
    spread = build.spread(rows, 1, split[0])
    assert spread ** 0.5 == pytest.approx(true_spread, abs=0.06)
    found = build.deviations(rows, 1, split[0], spread)
    assert np.corrcoef(found, own)[0, 1] > 0.85
    # Pulled toward typical, so less spread out than the truth.
    assert found.std() < own.std()


def test_a_thin_record_barely_moves_a_player():
    counts = {
        (BATTING, "thin", "L", "L"): np.array([5, 5, 0, 0, 0, 0, 0, 0.]),
        (BATTING, "thin", "L", "R"): np.array([20, 2, 0, 0, 0, 0, 0, 0.]),
    }
    rows = build.PlayerSeasons(
        (BATTING, "L"), {2001: build.SeasonCounts(counts, {})})
    (deviation,) = build.deviations(rows, 1, 0.4, 0.15 ** 2)
    assert 0 < deviation < 0.1


def test_vector_and_scalar_splits_agree():
    rate, share = np.array([0.0, 0.1, 0.5, 1.0]), np.array([0.2, 0.0, 1.0, 0.4])
    left, right = build.split_rates(rate, share, 0.7)
    for i in range(4):
        assert split_rate(rate[i], share[i], 0.7) == pytest.approx((left[i], right[i]))
