"""Left/right matchups: season rates split by hand, without changing the season."""

import sqlite3
import sys
import zipfile
from dataclasses import replace
from math import exp, log
from pathlib import Path

import numpy as np
import pytest

from src.simulation import platoon
from src.simulation.engine import SimulationEngine
from src.simulation.league_averages import get_league_averages, get_matchup_baseline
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


@pytest.mark.parametrize("batter_year, pitcher_year", [(1985, 1985), (1927, 2019)])
@pytest.mark.parametrize("side", "LR")
@pytest.mark.parametrize("throws", "LR")
def test_the_engine_measures_against_the_same_pairing(
        side, throws, batter_year, pitcher_year):
    """Average against average, so any second helping of the effect would show."""
    none = dict(at_bats=0, hits=0, doubles=0, triples=0, home_runs=0, walks=0,
                strikeouts=0, hit_by_pitch=0, sacrifice_flies=0, sacrifice_hits=0)
    # Without a record, both men get their season's league rates.
    found = ENGINE.get_expected_probabilities(
        replace(batter(side, year=batter_year), **none),
        replace(pitcher(throws, year=pitcher_year), batters_faced=0))

    bats = rates_against(BATTING, "nobody", side, batter_year,
                         get_league_averages(batter_year), throws)
    arm = rates_against(PITCHING, "nobody", throws, pitcher_year,
                        get_league_averages(pitcher_year), side)
    pairing = pairing_baseline(get_matchup_baseline(batter_year, pitcher_year),
                               side, throws, batter_year, pitcher_year)
    for event in EVENTS:
        odds = (probability_to_odds(bats[event]) * probability_to_odds(arm[event])
                / probability_to_odds(pairing[event]))
        assert probability_to_odds(found[event]) == pytest.approx(odds)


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
    # Bob Johnson's Retrosheet id was once given to someone else as well.
    assert (BATTING, "johnsbo03") in platoon._player_lines()
    deviations, shares = platoon._player(BATTING, "ruthba01")
    assert len(deviations) == len(EVENTS)
    assert min(shares) == 1914 and all(0 <= s <= 1 for s in shares.values())


# --- Working the tables out -------------------------------------------------


def season_files(folder, people, plays):
    """A tiny Lahman file and season archive for 2001; everyone but "gone01"
    has statistics that year."""
    lahman = folder / "lahman.sqlite"
    with sqlite3.connect(lahman) as conn:
        conn.executescript("""
            CREATE TABLE People (retroID, playerID, bats, throws);
            CREATE TABLE Batting (playerID, yearID);
            CREATE TABLE Pitching (playerID, yearID);
        """)
        conn.executemany("INSERT INTO People VALUES (?, ?, ?, ?)", people)
        for _, pid, *_ in people:
            for table in ("Batting", "Pitching"):
                conn.execute(f"INSERT INTO {table} VALUES (?, ?)",
                             (pid, 1950 if pid == "gone01" else 2001))
    header = ["pa", "gametype", "batter", "pitcher", *build.COLUMNS]
    lines = [",".join(header)]
    for batter_id, pitcher_id, event, pa, kind in plays:
        lines.append(",".join([
            pa, kind, batter_id, pitcher_id, *("01"[c == event] for c in build.COLUMNS)]))
    with zipfile.ZipFile(folder / "2001csvs.zip", "w") as zf:
        zf.writestr("2001plays.csv", "\n".join(lines))
    return lahman


PEOPLE = [
    ("r-switch", "switch01", "B", "R"), ("r-right", "right01", "R", "R"),
    ("r-lefty", "lefty01", "L", "L"), ("r-gone", "gone01", "R", "R"),
    ("r-odd", "odd01", None, "R"), ("", "early01", "R", "R"), ("", "early02", "R", "R"),
]


def test_counting_a_season(tmp_path):
    lahman = season_files(tmp_path, PEOPLE, [
        ("r-switch", "r-lefty", "k", "1", "regular"),  # bats right
        ("r-switch", "r-right", "hr", "1", "regular"),  # bats left
        ("r-switch", "r-right", "walk", "1", "regular"),
        ("r-right", "r-right", "", "1", "regular"),
        ("r-right", "r-right", "", "0", "regular"),  # a stolen base, say
        ("r-right", "r-right", "k", "1", "worldseries"),
        ("r-gone", "r-right", "k", "1", "regular"),  # not in Lahman that year
        ("r-odd", "r-right", "k", "1", "regular"),  # hand unknown
        ("r-nobody", "r-right", "k", "1", "regular"),
    ])
    counts = build.count_season(2001, tmp_path, lahman)
    # Plate appearances, then strikeouts, walks, hit by pitch, 1B, 2B, 3B, HR.
    assert {k: v.tolist() for k, v in counts.players.items()} == {
        (BATTING, "switch01", "B", "L"): [1, 1, 0, 0, 0, 0, 0, 0],
        (BATTING, "switch01", "B", "R"): [2, 0, 1, 0, 0, 0, 0, 1],
        (BATTING, "right01", "R", "R"): [1, 0, 0, 0, 0, 0, 0, 0],
        (PITCHING, "lefty01", "L", "R"): [1, 1, 0, 0, 0, 0, 0, 0],
        (PITCHING, "right01", "R", "L"): [2, 0, 1, 0, 0, 0, 0, 1],
        (PITCHING, "right01", "R", "R"): [1, 0, 0, 0, 0, 0, 0, 0],
    }
    assert {p: v[0] for p, v in counts.pairings.items()} == {
        "LL": 0, "LR": 2, "RL": 1, "RR": 1}


def test_an_id_shared_by_two_players_stops_the_build(tmp_path):
    lahman = season_files(tmp_path, PEOPLE + [("r-right", "right02", "L", "L")], [])
    with pytest.raises(SystemExit, match="r-right"):
        build.count_season(2001, tmp_path, lahman)


def test_an_interrupted_download_is_fetched_again(tmp_path, monkeypatch):
    lahman = season_files(tmp_path, PEOPLE, [("r-right", "r-right", "", "1", "regular")])
    archive = tmp_path / "2001csvs.zip"
    data = archive.read_bytes()
    archive.unlink()

    write = Path.write_bytes

    def cut_off(path, content):
        write(path, content[:20])
        raise KeyboardInterrupt

    monkeypatch.setattr(build, "download_season", lambda year: data)
    monkeypatch.setattr(Path, "write_bytes", cut_off)
    with pytest.raises(KeyboardInterrupt):
        build.count_season(2001, tmp_path, lahman)
    monkeypatch.setattr(Path, "write_bytes", write)
    assert build.count_season(2001, tmp_path, lahman).pairings["RR"][0] == 1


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
