"""What is normal, and what is extreme, for a range on an outcome table.

Both come from a sample of the era's at-bats: batters against pitchers, each
picked as often as he really batted or pitched that season, put through the same
engine as the game. So a statistic nobody recorded that year is as absent from
the norm as from the players.
"""

import random
import threading
from bisect import bisect
from itertools import accumulate
from pathlib import Path
from typing import Dict, List, NamedTuple, Tuple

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

class Norm(NamedTuple):
    """How many of the thousand rolls a result usually gets."""

    normal: int  # in an average at-bat
    least: int  # fewer than this is extreme
    most: int  # and so is more than this


Norms = Dict[AtBatOutcome, Norm]


class EraNorms:
    """Worked out from the player database when first needed, then remembered."""

    def __init__(self, lahman_path: Path) -> None:
        self._path = lahman_path
        self._engine = SimulationEngine()
        # By batter's year, pitcher's year, and what else a chart depends on:
        # whether a double play and a sacrifice fly are possible.
        self._norms: Dict[Tuple[int, int, bool, bool], Norms] = {}
        self._lock = threading.Lock()

    def norms(
        self, batter_year: int, pitcher_year: int, base_state: BaseState, outs: int
    ) -> Norms:
        double_play = outs < 2 and base_state.first is not None
        sac_fly = outs < 2 and base_state.third is not None
        key = batter_year, pitcher_year, double_play, sac_fly
        with self._lock:
            if key not in self._norms:
                self._work_out(batter_year, pitcher_year)
            return self._norms[key]

    def _work_out(self, *years: int) -> None:
        """Every situation at once, so that the sample needn't be kept."""
        sample = self._sample(*years)
        average = {event: sum(probs[event] for probs in sample) / len(sample)
                   for event in sample[0]}
        cut = int(_TAIL * len(sample))
        for double_play in (False, True):
            for sac_fly in (False, True):
                bases = BaseState(first="x" if double_play else None,
                                  third="x" if sac_fly else None)
                charts = [self._engine.chart_from(probs, *years, bases, 0)
                          for probs in (average, *sample)]
                norms = {}
                for usual, *rows in zip(*charts):
                    widths = sorted(row.high - row.low for row in rows)
                    norms[usual.outcome] = Norm(
                        usual.high - usual.low, widths[cut], widths[-1 - cut])
                self._norms[(*years, double_play, sac_fly)] = norms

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
