"""Main simulation engine orchestrating all components.

This is the integration point that combines:
- Data loading (LahmanRepository)
- Probability calculation (odds-ratio)
- Outcome resolution (one roll on an outcome chart)
- Runner advancement

The engine provides a simple interface for simulating at-bats
while handling all the complexity internally.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional

from ..data.models import BattingStats, PitchingStats
from ..data.lahman import LahmanRepository
from .odds_ratio import calculate_matchup_probabilities, normalize_probabilities
from .league_averages import get_matchup_baseline, get_matchup_error_rate
from .platoon import BATTING, PITCHING, batting_side, pairing_baseline, rates_against
from .stats_calculator import (
    calculate_batter_probabilities,
    calculate_pitcher_probabilities,
    apply_park_factor,
)
from .at_bat import ChartRow, build_chart, resolve_at_bat
from .outcomes import AtBatOutcome
from .advancement import advance_runners
from .batted_ball import locate_batted_ball
from .game_state import BaseState, AdvancementResult
from .rng import SimulationRNG


@dataclass
class AtBatResult:
    """Complete result of an at-bat simulation.

    Contains the outcome, runner advancement, probabilities used,
    and a full audit trail of RNG decisions for debugging/replay.

    Attributes:
        outcome: The specific at-bat outcome (SINGLE, STRIKEOUT, etc.)
        advancement: Runner positions and runs scored
        probabilities: Matchup probabilities that were used
        audit_trail: List of RNG decisions for debugging
        hit_location: Where the ball went, as a short phrase ("left-center
            gap"); None when no ball was put in play
        fielder: Position abbreviation ("SS") of whoever fielded the ball or
            made the error; None when nobody did
        chart: The chart the at-bat was rolled on
        roll: The dice, 0 to 999, that decided the outcome on it

    Example:
        >>> result = engine.simulate_at_bat(batter, pitcher)
        >>> print(f"{result.outcome}: {result.runs_scored} runs")
        SINGLE: 1 runs
    """

    outcome: AtBatOutcome
    advancement: AdvancementResult
    probabilities: Dict[str, float]
    audit_trail: List[tuple]
    hit_location: Optional[str] = None
    fielder: Optional[str] = None
    chart: Optional[List[ChartRow]] = None
    roll: Optional[int] = None

    @property
    def runs_scored(self) -> int:
        """Number of runs scored on this play."""
        return self.advancement.runs_scored

    @property
    def is_hit(self) -> bool:
        """Whether the outcome was a hit."""
        return self.outcome.is_hit

    @property
    def is_out(self) -> bool:
        """Whether the outcome resulted in an out."""
        return self.outcome.is_out


class SimulationEngine:
    """Main simulation engine for at-bat resolution.

    Orchestrates:
    - Loading player statistics
    - Calculating matchup probabilities (odds-ratio)
    - Resolving at-bat outcomes (one roll on an outcome chart)
    - Advancing runners

    The engine maintains its own RNG for reproducibility. Seed the RNG
    to get deterministic results.

    Attributes:
        repository: Optional LahmanRepository for loading stats by ID
        rng: SimulationRNG for random decisions

    Example:
        >>> engine = SimulationEngine()
        >>> engine.reset_rng(42)  # Seed for reproducibility
        >>> result = engine.simulate_at_bat(batter_stats, pitcher_stats)
        >>> print(result.outcome)
        SINGLE
    """

    def __init__(
        self,
        repository: Optional[LahmanRepository] = None,
        rng: Optional[SimulationRNG] = None,
    ):
        """Initialize the simulation engine.

        Args:
            repository: Optional LahmanRepository for ID-based simulation.
                       If None, must pass stats objects directly.
            rng: Optional SimulationRNG. If None, creates unseeded RNG.
        """
        self.repository = repository
        self.rng = rng or SimulationRNG()

    def simulate_at_bat(
        self,
        batter_stats: BattingStats,
        pitcher_stats: PitchingStats,
        base_state: Optional[BaseState] = None,
        year: Optional[int] = None,
        park_factor: int = 100,
        outs: int = 0,
    ) -> AtBatResult:
        """Simulate a single at-bat.

        This is the main entry point for simulation. It:
        1. Calculates individual probabilities from stats
        2. Combines them using odds-ratio method
        3. Lays them out as a chart and rolls once on it
        4. Advances runners based on outcome
        5. Records where the ball went and who fielded it

        Args:
            batter_stats: Batter's season statistics
            pitcher_stats: Pitcher's season statistics
            base_state: Current runners on base (default: empty)
            year: Season of the batter, for the league baseline and as a fallback
                when he has no plate appearances (default: from batter_stats)
            park_factor: Park factor (100 = neutral)
            outs: Outs before the at-bat (0-2). Double plays and sacrifice
                flies need fewer than two.

        Returns:
            AtBatResult with outcome, advancement, probabilities, and audit trail

        Example:
            >>> result = engine.simulate_at_bat(batter, pitcher, BaseState(first='r1'))
            >>> print(f"{result.outcome}: {result.runs_scored} runs")
        """
        # Default values
        if base_state is None:
            base_state = BaseState()
        if year is None:
            year = batter_stats.year

        # Track audit trail start position
        initial_trail_length = len(self.rng.history)

        # Steps 1-2: Player rates, combined using odds-ratio
        # NOTE: Do NOT normalize - what they leave over is the out rate
        matchup_probs = self.get_expected_probabilities(
            batter_stats, pitcher_stats, year, park_factor)

        # Steps 3-4: One roll on the chart
        chart = self.chart_from(matchup_probs, year, pitcher_stats.year, base_state, outs)
        outcome, roll = resolve_at_bat(chart, self.rng)

        # Step 5: Advance runners
        advancement = advance_runners(
            base_state, outcome, self.rng, batter_stats.player_id, outs
        )

        # Step 6: Describe the ball in play
        batted_ball = locate_batted_ball(outcome, self.rng)

        # Extract audit trail for this at-bat only
        audit_trail = self.rng.history[initial_trail_length:]

        return AtBatResult(
            outcome=outcome,
            advancement=advancement,
            probabilities=matchup_probs,
            audit_trail=audit_trail,
            hit_location=batted_ball.hit_location,
            fielder=batted_ball.fielder,
            chart=chart,
            roll=roll,
        )

    def outcome_chart(
        self,
        batter_stats: BattingStats,
        pitcher_stats: PitchingStats,
        base_state: BaseState,
        year: Optional[int] = None,
        park_factor: int = 100,
        outs: int = 0,
    ) -> List[ChartRow]:
        """The chart simulate_at_bat would roll on, given the same arguments (no RNG)."""
        if year is None:
            year = batter_stats.year
        matchup_probs = self.get_expected_probabilities(
            batter_stats, pitcher_stats, year, park_factor)
        return self.chart_from(matchup_probs, year, pitcher_stats.year, base_state, outs)

    def normal_chart(
        self,
        batter_year: int,
        pitcher_year: int,
        base_state: BaseState,
        outs: int = 0,
    ) -> List[ChartRow]:
        """The chart for an average batter against an average pitcher of the era.

        In a neutral park, with the same runners and outs. Between two seasons the
        average is their midpoint. It covers every pairing of hands, so what a
        left/right matchup does shows up as a difference from normal.
        """
        return self.chart_from(get_matchup_baseline(batter_year, pitcher_year),
                               batter_year, pitcher_year, base_state, outs)

    @staticmethod
    def chart_from(
        matchup_probs: Dict[str, float],
        batter_year: int,
        pitcher_year: int,
        base_state: BaseState,
        outs: int,
    ) -> List[ChartRow]:
        """The chart for probabilities from get_expected_probabilities."""
        return build_chart(matchup_probs, {
            'outs': outs,
            'error_rate': get_matchup_error_rate(batter_year, pitcher_year),
            'runners': {
                'first': base_state.first is not None,
                'second': base_state.second is not None,
                'third': base_state.third is not None,
            },
        })

    def simulate_at_bat_from_ids(
        self,
        batter_id: str,
        batter_year: int,
        pitcher_id: str,
        pitcher_year: int,
        base_state: Optional[BaseState] = None,
        park_factor: int = 100,
        outs: int = 0,
    ) -> Optional[AtBatResult]:
        """Simulate at-bat by loading stats from repository.

        Convenience method that loads player statistics by ID and year,
        then simulates the at-bat.

        Args:
            batter_id: Lahman player ID for batter
            batter_year: Season year for batter stats
            pitcher_id: Lahman player ID for pitcher
            pitcher_year: Season year for pitcher stats
            base_state: Current runners on base (default: empty)
            park_factor: Park factor (100 = neutral)
            outs: Outs before the at-bat (0-2)

        Returns:
            AtBatResult if both players found, None if either not found.

        Raises:
            ValueError: If repository was not provided to constructor.

        Example:
            >>> result = engine.simulate_at_bat_from_ids('ruthba01', 1927, 'grover01', 1927)
        """
        if self.repository is None:
            raise ValueError("Repository required for ID-based simulation")

        batter_stats = self.repository.get_batting_stats(batter_id, batter_year)
        pitcher_stats = self.repository.get_pitching_stats(pitcher_id, pitcher_year)

        if batter_stats is None or pitcher_stats is None:
            return None

        return self.simulate_at_bat(
            batter_stats,
            pitcher_stats,
            base_state,
            year=batter_year,
            park_factor=park_factor,
            outs=outs,
        )

    def get_expected_probabilities(
        self,
        batter_stats: BattingStats,
        pitcher_stats: PitchingStats,
        year: Optional[int] = None,
        park_factor: int = 100,
    ) -> Dict[str, float]:
        """Get matchup probabilities without simulating (no RNG).

        Rates are those for this pairing of hands (see platoon.py) when both
        players' hands are known, and season rates otherwise.

        Useful for displaying expected outcomes before an at-bat
        or analyzing matchups without running simulations.

        Note: Probabilities are NOT normalized and will sum to less than 1.0.
        The remainder represents probability of batted-ball outs.
        Use normalize_probabilities() if you need normalized values.

        Args:
            batter_stats: Batter's season statistics
            pitcher_stats: Pitcher's season statistics
            year: Season of the batter, for the league baseline and as a fallback
                when he has no plate appearances (default: from batter_stats)
            park_factor: Park factor (100 = neutral)

        Returns:
            Dictionary of unnormalized matchup probabilities.
            Keys: strikeout, walk, hbp, single, double, triple, home_run
            The sum will be approximately 0.50-0.55 (remainder is out on contact).

        Example:
            >>> probs = engine.get_expected_probabilities(batter, pitcher)
            >>> print(f"K%: {probs['strikeout']:.1%}")
            K%: 16.5%
            >>> print(f"Out on contact: {1 - sum(probs.values()):.1%}")
            Out on contact: 46.8%
        """
        if year is None:
            year = batter_stats.year

        batter_probs = calculate_batter_probabilities(batter_stats, year)
        pitcher_probs = calculate_pitcher_probabilities(
            pitcher_stats, pitcher_stats.year)
        # Meeting halfway between the two seasons keeps a cross-era game fair:
        # neither side's era decides the result on its own.
        baseline = get_matchup_baseline(year, pitcher_stats.year)

        # Narrow all three to this pairing of hands.
        throws = pitcher_stats.throws
        side = batting_side(batter_stats.bats, throws)
        if side is not None:
            batter_probs = rates_against(
                BATTING, batter_stats.player_id, batter_stats.bats, year,
                batter_probs, throws)
            pitcher_probs = rates_against(
                PITCHING, pitcher_stats.player_id, throws, pitcher_stats.year,
                pitcher_probs, side)
            baseline = pairing_baseline(
                baseline, side, throws, year, pitcher_stats.year)

        batter_probs = apply_park_factor(batter_probs, park_factor)
        return calculate_matchup_probabilities(batter_probs, pitcher_probs, baseline)

    def reset_rng(self, seed: Optional[int] = None):
        """Reset RNG with new seed.

        Call this to make simulations reproducible or to start
        a fresh sequence.

        Args:
            seed: New seed value. If None, reuses original seed.
        """
        self.rng.reset(seed)
