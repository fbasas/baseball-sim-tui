"""Which ranges on an outcome table are extreme for the era.

A range is extreme when a typical at-bat of the two seasons hardly ever gives
that result one so wide, or so narrow. "Typical" is a sample of batters against
pitchers, each picked as often as he really batted or pitched that season.
"""

import random
import threading
from bisect import bisect
from itertools import accumulate
from pathlib import Path
from typing import Dict, List, Tuple

from src.data.lahman import LahmanRepository
from src.simulation.engine import SimulationEngine
from src.simulation.game_state import BaseState
from src.simulation.outcomes import AtBatOutcome

# The widest and the narrowest 1% of a result's ranges, so about 2% in all.
_TAIL = 0.01
_SAMPLE = 4000

# Pitchers' own turns at bat are left out: they would fill the narrow end of
# every hit, and with a designated hitter they never come up.
_BATTERS = """
    SELECT playerID, SUM(AB) + SUM(COALESCE(BB, 0)) FROM Batting AS b WHERE yearID = ?
    GROUP BY playerID HAVING SUM(AB) > 0 AND SUM(G) > 2 * COALESCE(
        (SELECT SUM(G) FROM Pitching AS p
         WHERE p.playerID = b.playerID AND p.yearID = b.yearID), 0)
    ORDER BY playerID
"""
_PITCHERS = """
    SELECT playerID, SUM(IPouts) FROM Pitching WHERE yearID = ?
    GROUP BY playerID HAVING SUM(IPouts) > 0 ORDER BY playerID
"""

Limits = Dict[AtBatOutcome, Tuple[int, int]]


class Extremes:
    """Worked out from the player database when first needed, then remembered."""

    def __init__(self, lahman_path: Path) -> None:
        self._path = lahman_path
        self._engine = SimulationEngine()
        self._matchups: Dict[Tuple[int, int], List[dict]] = {}
        self._limits: Dict[tuple, Limits] = {}
        self._lock = threading.Lock()

    def limits(
        self, batter_year: int, pitcher_year: int, base_state: BaseState, outs: int
    ) -> Limits:
        """For each result, the least and the most rolls that are not extreme."""
        years = batter_year, pitcher_year
        # All of the situation that a chart depends on.
        double_play = outs < 2 and base_state.first is not None
        sac_fly = outs < 2 and base_state.third is not None
        key = (*years, double_play, sac_fly)
        with self._lock:
            if key not in self._limits:
                if years not in self._matchups:
                    self._matchups[years] = self._sample(*years)
                widths: Dict[AtBatOutcome, List[int]] = {}
                for probs in self._matchups[years]:
                    for row in self._engine.chart_from(probs, *years, base_state, outs):
                        widths.setdefault(row.outcome, []).append(row.high - row.low)
                cut = int(_TAIL * _SAMPLE)
                self._limits[key] = {
                    outcome: (sizes[cut], sizes[-1 - cut])
                    for outcome, sizes in ((o, sorted(w)) for o, w in widths.items())
                }
            return self._limits[key]

    def _sample(self, batter_year: int, pitcher_year: int) -> List[dict]:
        # Its own fixed seed: the marks stay the same after a restart, and the
        # game's dice are not touched.
        rng = random.Random(0)
        with LahmanRepository(str(self._path)) as repo:
            def pick(query: str, year: int, load) -> list:
                rows = repo.conn.execute(query, (year,)).fetchall()
                upto = list(accumulate(row[1] for row in rows))
                ids = [rows[bisect(upto, rng.random() * upto[-1])][0] for _ in range(_SAMPLE)]
                stats = {pid: load(pid, year) for pid in dict.fromkeys(ids)}
                return [stats[pid] for pid in ids]

            batters = pick(_BATTERS, batter_year, repo.get_batting_stats)
            pitchers = pick(_PITCHERS, pitcher_year, repo.get_pitching_stats)
        return [self._engine.get_expected_probabilities(b, p, batter_year)
                for b, p in zip(batters, pitchers)]
