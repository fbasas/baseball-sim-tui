"""Where a batted ball went and who fielded it.

The at-bat resolver decides *what* happened; this module adds the detail a
broadcaster needs to describe it. The location never influences the outcome,
runner advancement or statistics.

Weights are rough league-wide shares, not derived from play-by-play data, and
do not yet consider whether the batter is left- or right-handed.
"""

from typing import Dict, List, NamedTuple, Optional, Tuple

from .outcomes import AtBatOutcome
from .rng import SimulationRNG


class BattedBall(NamedTuple):
    """Location and fielder of a ball in play.

    Attributes:
        hit_location: Short plain phrase such as "left-center gap", or None
            when no ball was put in play.
        fielder: Position abbreviation ("SS", "CF", ...) of whoever fielded
            the ball, or committed the error. None when nobody did, as on a
            home run.
    """

    hit_location: Optional[str] = None
    fielder: Optional[str] = None


# (hit_location, fielder, relative weight)
_Spray = List[Tuple[str, Optional[str], float]]

_GROUND_BALL: _Spray = [
    ("shortstop", "SS", 20),
    ("the hole between third and short", "SS", 5),
    ("up the middle", "SS", 4),
    ("second base", "2B", 17),
    ("the hole between first and second", "2B", 6),
    ("up the middle", "2B", 4),
    ("third base", "3B", 15),
    ("the third-base line", "3B", 4),
    ("first base", "1B", 9),
    ("the first-base line", "1B", 3),
    ("the mound", "P", 10),
    ("in front of the plate", "C", 3),
]

_FLY_BALL: _Spray = [
    ("left field", "LF", 26),
    ("left-center", "LF", 5),
    ("left-center", "CF", 9),
    ("center field", "CF", 24),
    ("right-center", "CF", 9),
    ("right-center", "RF", 5),
    ("right field", "RF", 26),
]

_SPRAY: Dict[AtBatOutcome, _Spray] = {
    AtBatOutcome.GROUNDOUT: _GROUND_BALL,
    # Double plays start at the middle infielders and third far more often.
    AtBatOutcome.GIDP: [
        ("shortstop", "SS", 36),
        ("second base", "2B", 30),
        ("third base", "3B", 20),
        ("the mound", "P", 8),
        ("first base", "1B", 6),
    ],
    AtBatOutcome.FLYOUT: _FLY_BALL,
    AtBatOutcome.SACRIFICE_FLY: _FLY_BALL,
    AtBatOutcome.LINEOUT: [
        ("left field", "LF", 17),
        ("center field", "CF", 20),
        ("right field", "RF", 17),
        ("shortstop", "SS", 14),
        ("second base", "2B", 13),
        ("third base", "3B", 10),
        ("first base", "1B", 6),
        ("the mound", "P", 3),
    ],
    AtBatOutcome.POPUP: [
        ("shortstop", "SS", 25),
        ("second base", "2B", 25),
        ("third base", "3B", 17),
        ("first base", "1B", 17),
        ("behind the plate", "C", 13),
        ("the mound", "P", 3),
    ],
    AtBatOutcome.SINGLE: [
        ("left field", "LF", 33),
        ("center field", "CF", 34),
        ("right field", "RF", 33),
    ],
    AtBatOutcome.INFIELD_SINGLE: [
        ("the hole between third and short", "SS", 30),
        ("the third-base line", "3B", 27),
        ("up the middle", "2B", 18),
        ("the mound", "P", 12),
        ("in front of the plate", "C", 8),
        ("first base", "1B", 5),
    ],
    AtBatOutcome.DOUBLE: [
        ("left-field line", "LF", 24),
        ("left-center gap", "LF", 13),
        ("left-center gap", "CF", 13),
        ("center-field wall", "CF", 6),
        ("right-center gap", "CF", 11),
        ("right-center gap", "RF", 11),
        ("right-field line", "RF", 22),
    ],
    AtBatOutcome.TRIPLE: [
        ("right-field corner", "RF", 32),
        ("right-center gap", "RF", 14),
        ("right-center gap", "CF", 16),
        ("center-field wall", "CF", 16),
        ("left-center gap", "CF", 14),
        ("left-field corner", "LF", 8),
    ],
    AtBatOutcome.HOME_RUN: [
        ("left field", None, 32),
        ("left-center", None, 17),
        ("center field", None, 10),
        ("right-center", None, 14),
        ("right field", None, 27),
    ],
    AtBatOutcome.REACHED_ON_ERROR: [
        ("shortstop", "SS", 28),
        ("third base", "3B", 23),
        ("second base", "2B", 17),
        ("first base", "1B", 10),
        ("the mound", "P", 9),
        ("in front of the plate", "C", 3),
        ("left field", "LF", 4),
        ("center field", "CF", 3),
        ("right field", "RF", 3),
    ],
}


def locate_batted_ball(outcome: AtBatOutcome, rng: SimulationRNG) -> BattedBall:
    """Pick a location and fielder consistent with ``outcome``.

    Args:
        outcome: The resolved at-bat outcome.
        rng: Game RNG, so a seeded game replays the same details. Drawn from
            once for a ball in play and not at all otherwise.

    Returns:
        A BattedBall; both fields are None for strikeouts, walks, hit batters
        and any outcome without a spray table.
    """
    spray = _SPRAY.get(outcome)
    if spray is None:
        return BattedBall()

    roll = rng.random() * sum(weight for _, _, weight in spray)
    for location, fielder, weight in spray:
        roll -= weight
        if roll < 0:
            break
    return BattedBall(location, fielder)
