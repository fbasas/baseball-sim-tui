"""Era-specific league average statistics.

This module provides baseline probabilities for different baseball eras,
which are essential for the odds-ratio calculation method.

The odds-ratio formula requires a league average as the baseline:
    Matchup_Odds = (Batter_Odds * Pitcher_Odds) / League_Odds

Without proper era-specific league averages, cross-era comparisons
would be meaningless (1908 deadball vs 2020 would be unfair).

Each season's real averages come from ``season_averages``. The broad era values
below fill in statistics a season did not record.

Eras defined:
    - Deadball (1901-1919): Low power, few strikeouts, many triples
    - Liveball (1920-1960): More offense after ban on spitball
    - Modern (1961-present): High strikeouts, more home runs, few triples
"""

from math import sqrt
from typing import Dict

from .odds_ratio import odds_to_probability, probability_to_odds
from .season_averages import EVENTS, SEASON_AVERAGES, SEASON_ERROR_RATES


# Era-specific league average probabilities per plate appearance
# Values are approximate based on historical MLB data from RESEARCH.md
LEAGUE_AVERAGES: Dict[str, Dict[str, float]] = {
    'deadball': {  # 1901-1919
        'strikeout': 0.10,   # Low strikeout rate
        'walk': 0.08,
        'hbp': 0.008,
        'single': 0.18,      # More contact hitting
        'double': 0.04,
        'triple': 0.02,      # More triples (large parks, dead ball)
        'home_run': 0.005,   # Very few home runs
    },
    'liveball': {  # 1920-1960
        'strikeout': 0.12,   # Moderate strikeout rate
        'walk': 0.09,
        'hbp': 0.008,
        'single': 0.17,
        'double': 0.04,
        'triple': 0.015,     # Fewer triples as parks shrink
        'home_run': 0.02,    # Babe Ruth era power
    },
    'modern': {  # 1961-present
        'strikeout': 0.21,   # High strikeout rate (2020s: ~0.23)
        'walk': 0.08,
        'hbp': 0.01,
        'single': 0.15,      # Fewer singles (more power focus)
        'double': 0.045,
        'triple': 0.005,     # Rare (smaller parks, slower runners)
        'home_run': 0.03,    # Modern power era
    },
}


def get_era(year: int) -> str:
    """Return era name for a given year.

    Args:
        year: The season year (e.g., 1927, 2023)

    Returns:
        Era name: 'deadball', 'liveball', or 'modern'

    Examples:
        >>> get_era(1915)
        'deadball'
        >>> get_era(1927)
        'liveball'
        >>> get_era(2023)
        'modern'
    """
    if year < 1920:
        return 'deadball'
    elif year < 1961:
        return 'liveball'
    else:
        return 'modern'


def _nearest_season(year: int) -> int:
    """Clamp ``year`` to the seasons in the generated tables."""
    return min(max(year, min(SEASON_AVERAGES)), max(SEASON_AVERAGES))


def get_error_rate(year: int) -> float:
    """Chance that a would-be batted-ball out becomes an error that season.

    Errors were far more common early on: about 11% in 1876 against 2% today.
    """
    return SEASON_ERROR_RATES[_nearest_season(year)]


def get_league_averages(year: int) -> Dict[str, float]:
    """Return the league averages for a given season.

    A year outside the recorded range uses the nearest recorded season.

    Args:
        year: The season year (e.g., 1927, 2023)

    Returns:
        Dictionary of event probabilities per plate appearance

    Examples:
        >>> avgs = get_league_averages(2023)
        >>> avgs['strikeout']
        0.22405
        >>> get_league_averages(1927)['strikeout']
        0.07205
    """
    averages = LEAGUE_AVERAGES[get_era(year)].copy()
    for event, rate in zip(EVENTS, SEASON_AVERAGES[_nearest_season(year)]):
        if rate is not None:
            averages[event] = rate
    return averages


def get_matchup_baseline(batter_year: int, pitcher_year: int) -> Dict[str, float]:
    """League rates to measure a batter and a pitcher against.

    Within one season this is that season's averages. Across seasons it is the
    midpoint (geometric mean) of the two seasons' odds, so an average batter
    against an average pitcher lands between the two eras whichever side bats.
    """
    batting = get_league_averages(batter_year)
    if batter_year == pitcher_year:
        return batting
    pitching = get_league_averages(pitcher_year)
    return {
        event: odds_to_probability(sqrt(
            probability_to_odds(batting[event])
            * probability_to_odds(pitching[event])))
        for event in batting
    }


def get_matchup_error_rate(batter_year: int, pitcher_year: int) -> float:
    """Error chance for a matchup: the midpoint of the two seasons' rates.

    Both teams in a cross-era game get the same rate. Early fielders, playing
    with small gloves on rough fields, would otherwise lose the game on errors.
    """
    if batter_year == pitcher_year:
        return get_error_rate(batter_year)
    return sqrt(get_error_rate(batter_year) * get_error_rate(pitcher_year))


def calculate_out_rate(averages: Dict[str, float]) -> float:
    """Calculate implied out rate from event probabilities.

    The out rate is the complement of all positive outcomes.
    This represents batted-ball outs (groundout, flyout, lineout).

    Args:
        averages: Dictionary of event probabilities

    Returns:
        Out rate = 1 - sum(positive outcomes)

    Examples:
        >>> avgs = get_league_averages(2023)
        >>> out_rate = calculate_out_rate(avgs)
        >>> 0.4 < out_rate < 0.6  # Reasonable range
        True
    """
    positive_outcomes = ['strikeout', 'walk', 'hbp', 'single', 'double', 'triple', 'home_run']
    total_positive = sum(averages.get(outcome, 0.0) for outcome in positive_outcomes)
    return 1.0 - total_positive
