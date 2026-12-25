"""At-bat outcome resolution: one roll of the dice, read off a chart.

As in a tabletop game, the matchup probabilities are laid out as a chart that
gives every possible result a range of numbers from 000 to 999. One roll lands in
one of them and decides the play. The chart can be shown before the at-bat and
the roll after it, because they are what the simulation really used.
"""

from typing import Dict, List, NamedTuple, Optional, Tuple

from src.simulation.rng import SimulationRNG
from src.simulation.outcomes import AtBatOutcome


# League average out type distribution (modern era)
# Source: General MLB data, can be refined with actual splits
OUT_TYPE_PROBS = {
    'groundout': 0.44,   # ~44% of batted ball outs
    'flyout': 0.28,      # ~28% of batted ball outs
    'lineout': 0.21,     # ~21% of batted ball outs
    'popup': 0.07,       # ~7% of batted ball outs (infield fly)
}

# Strikeout type split (swinging vs looking)
STRIKEOUT_SWINGING_RATE = 0.70  # ~70% swinging, 30% looking

# Infield single rate (as fraction of all singles)
INFIELD_SINGLE_RATE = 0.15  # ~15% of singles are infield singles

# GIDP rate when runner on first with less than 2 outs
# (as fraction of groundouts in that situation). Tuned with
# scripts/league_rates.py so 1968-2019 double plays per game sit near the real ones.
GIDP_RATE = 0.35

# Sacrifice fly rate when runner on third with less than 2 outs
# (as fraction of flyouts in that situation). Tuned the same way: close
# for 1968 and 1985, still low for 2019.
SAC_FLY_RATE = 0.80

# Error rate on batted ball outs (ball in play becomes error), used when the
# game situation does not carry the season's own rate
ERROR_RATE = 0.02


# The dice: three ten-sided ones, read as a number from 000 to 999.
DICE_SIDES = 1000


class ChartRow(NamedTuple):
    """One line of an outcome chart: the rolls from ``low`` up to, not including, ``high``.

    ``low == high`` means it can't happen in this at-bat, or is too unlikely for
    even one of the thousand rolls.
    """

    outcome: AtBatOutcome
    low: int
    high: int


def build_chart(
    matchup_probs: Dict[str, float],
    game_situation: Optional[Dict] = None,
) -> List[ChartRow]:
    """Lay out every result of an at-bat on the numbers 000 to 999.

    The rows are always the same and in the same order: the ways to reach base,
    then the outs. Each boundary is rounded to the nearest roll, so a row is
    within one roll (0.1%) of its exact chance.

    Args:
        matchup_probs: Probabilities from the odds-ratio calculation (strikeout,
            walk, hbp, single, double, triple, home_run). What they leave over
            is the chance of an out, or an error, on a ball in play.
        game_situation: Optional dict with game context:
            - outs: Number of outs (0, 1, or 2)
            - runners: Dict with 'first', 'second', 'third' booleans
            - error_rate: Chance that a batted-ball out becomes an error
              (default ERROR_RATE)

    Returns:
        The rows, which together cover all of 0 to DICE_SIDES once. STRIKEOUT_SWINGING
        stands for any strikeout and SINGLE for any single; see resolve_at_bat.
    """
    situation = game_situation or {}
    runners = situation.get('runners', {})
    can_advance_on_out = situation.get('outs', 0) < 2
    double_play = GIDP_RATE if can_advance_on_out and runners.get('first') else 0.0
    sac_fly = SAC_FLY_RATE if can_advance_on_out and runners.get('third') else 0.0

    in_play_outs = max(0.0, 1.0 - sum(matchup_probs.values()))
    error_rate = situation.get('error_rate', ERROR_RATE)
    fielded = in_play_outs * (1.0 - error_rate)
    grounders = fielded * OUT_TYPE_PROBS['groundout']
    flies = fielded * OUT_TYPE_PROBS['flyout']

    chances = [
        (AtBatOutcome.HOME_RUN, matchup_probs['home_run']),
        (AtBatOutcome.TRIPLE, matchup_probs['triple']),
        (AtBatOutcome.DOUBLE, matchup_probs['double']),
        (AtBatOutcome.SINGLE, matchup_probs['single']),
        (AtBatOutcome.WALK, matchup_probs['walk']),
        (AtBatOutcome.HIT_BY_PITCH, matchup_probs['hbp']),
        (AtBatOutcome.REACHED_ON_ERROR, in_play_outs * error_rate),
        (AtBatOutcome.STRIKEOUT_SWINGING, matchup_probs['strikeout']),
        (AtBatOutcome.GROUNDOUT, grounders * (1.0 - double_play)),
        (AtBatOutcome.FLYOUT, flies * (1.0 - sac_fly)),
        (AtBatOutcome.LINEOUT, fielded * OUT_TYPE_PROBS['lineout']),
        (AtBatOutcome.POPUP, fielded * OUT_TYPE_PROBS['popup']),
        (AtBatOutcome.GIDP, grounders * double_play),
        (AtBatOutcome.SACRIFICE_FLY, flies * sac_fly),
    ]
    # Above 1 only for a freak matchup of two tiny samples: shrink it to fit.
    total = sum(chance for _, chance in chances)

    rows, so_far, low = [], 0.0, 0
    for outcome, chance in chances:
        so_far += chance
        high = round(DICE_SIDES * so_far / total)
        rows.append(ChartRow(outcome, low, high))
        low = high
    return rows


def resolve_at_bat(
    chart: List[ChartRow], rng: SimulationRNG
) -> Tuple[AtBatOutcome, int]:
    """Roll the dice once and read the result off the chart.

    A strikeout or a single takes one more draw for its kind (swinging or
    looking, infield or outfield), which the chart does not list.

    Args:
        chart: Rows from build_chart()
        rng: SimulationRNG instance for random decisions

    Returns:
        The outcome, and the roll (0 to 999) that decided it
    """
    roll = int(rng.random() * DICE_SIDES)
    outcome = next(row.outcome for row in chart if row.low <= roll < row.high)
    if outcome is AtBatOutcome.STRIKEOUT_SWINGING:
        if rng.random() >= STRIKEOUT_SWINGING_RATE:
            outcome = AtBatOutcome.STRIKEOUT_LOOKING
    elif outcome is AtBatOutcome.SINGLE:
        if rng.random() < INFIELD_SINGLE_RATE:
            outcome = AtBatOutcome.INFIELD_SINGLE
    return outcome, roll


def simulate_at_bat(
    matchup_probs: Dict[str, float],
    rng: SimulationRNG,
    game_situation: Optional[Dict] = None
) -> AtBatOutcome:
    """Convenience function to simulate an at-bat from raw matchup probabilities.

    Args:
        matchup_probs: Raw probabilities from odds-ratio calculation
        rng: SimulationRNG instance
        game_situation: Optional game context

    Returns:
        AtBatOutcome for the plate appearance
    """
    return resolve_at_bat(build_chart(matchup_probs, game_situation), rng)[0]
