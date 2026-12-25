"""Headless AI-vs-AI game runner.

Plays complete games with both dugouts run by the manager AI, using the same
seams as the TUI hot path (resolve_pitcher_stats, engine._apply_result, the
make_substitution seam, and the manager adapter's build_view). Used by the
end-to-end sanity tests and handy for tuning heuristics from the CLI.
"""

from dataclasses import dataclass, field, replace
from typing import Callable, Dict, List, Optional, Tuple

from src.game.engine import (
    GameEngine,
    check_game_complete,
    resolve_pitcher_stats,
    transition_half_inning,
)
from src.game.manager_adapter import (
    TeamManagerContext,
    ai_pregame,
    build_view,
    resolve_ai_starter,
)
from src.game.persistence import BoxScore
from src.game.positions import Position
from src.game.state import GameState, InningHalf
from src.game.substitutions import SubstitutionManager
from src.game.team import Team
from src.manager.heuristics import select_reliever
from src.manager.view import ManagerGameView, PitchingChange
from src.simulation.engine import AtBatResult
from src.simulation.steals import StealResult

# Hard cap on plate appearances per game — a runaway-extra-innings backstop
# far above anything a real game produces.
_MAX_PLATE_APPEARANCES = 1500


@dataclass
class DecisionEvent:
    """One manager decision made during an autoplayed game."""

    side: str            # "away" | "home"
    inning: int
    kind: str            # "pitching_change" | "pinch_hit"
    player_out: str
    player_in: str
    reason: str


@dataclass
class AutoGameResult:
    """Outcome and usage data from one AI-vs-AI game."""

    away_score: int
    home_score: int
    innings: int
    away_workloads: Dict[str, int] = field(default_factory=dict)  # pid -> BF
    home_workloads: Dict[str, int] = field(default_factory=dict)
    away_pitcher_outs: Dict[str, int] = field(default_factory=dict)
    home_pitcher_outs: Dict[str, int] = field(default_factory=dict)
    away_starter: str = ""
    home_starter: str = ""
    # The 9 starting batter ids per side (each pregame plan's batting_order),
    # recorded into the season's BatterUsageLedger so regulars rest and backups
    # start across the schedule (FRE-177). Parallels *_workloads for pitchers.
    away_batter_starts: List[str] = field(default_factory=list)
    home_batter_starts: List[str] = field(default_factory=list)
    decisions: List[DecisionEvent] = field(default_factory=list)
    # Per-game box score (batting/pitching lines, linescore) — FRE-90. Filled
    # via the same engine-level accumulator the interactive screen uses, so
    # headless games feed season stat aggregation identical lines.
    box_score: Optional[BoxScore] = None


def _starter_throws(ctx: TeamManagerContext, pitcher_id: str) -> Optional[str]:
    """The starting pitcher's throwing hand (``"L"``/``"R"``) from its card.

    Returns None when the hand isn't recorded, so the opposing lineup falls
    back to its historical order rather than guessing a platoon edge.
    """
    card = ctx.card.pitchers.get(pitcher_id)
    throws = card.metrics.get("throws") if card else None
    return throws if throws in ("L", "R") else None


def replace_lifted_pitcher(
    view: ManagerGameView, ctx: TeamManagerContext, pitcher_id: str
) -> Optional[PitchingChange]:
    """A new pitcher for one who left the game for a pinch hitter."""
    selection = select_reliever(view, ctx.card)
    if selection is not None:
        pitcher_in, reason = selection
    elif view.available_pitchers:
        pitcher_in, reason = view.available_pitchers[0], "last arm available"
    else:
        return None  # nobody left: the engine lets him carry on
    return PitchingChange(
        pitcher_out=pitcher_id, pitcher_in=pitcher_in,
        reason=f"pinch-hit for; {reason}",
    )


def give_slot_to_pitcher(
    team: Team, slot: int, pitcher_id: str, subs: SubstitutionManager
) -> None:
    """Put a new pitcher in the batting order; whoever held the slot is out."""
    if pitcher_id not in team.batting_stats:
        return  # no batting record to simulate from; the slot stays as it is
    subs.removed_players.add(team.lineup.slots[slot].player_id)
    team.update_lineup_slot(slot, pitcher_id)


@dataclass(frozen=True)
class SimulatedPlay:
    """One plate appearance, as passed to play_ai_game's ``on_play``."""

    before: GameState
    after: GameState
    at_bat: AtBatResult
    batter_id: str
    pitcher_id: str
    rbi: int  # as credited in the box score
    decisions: List[DecisionEvent]  # manager moves since the previous play


@dataclass(frozen=True)
class SimulatedSteal:
    """One attempted steal, as passed to play_ai_game's ``on_steal``."""

    before: GameState
    after: GameState
    steal: StealResult
    batter_id: str  # the man at the plate meanwhile
    pitcher_id: str
    decisions: List[DecisionEvent]  # manager moves since the previous event


PlayListener = Callable[[SimulatedPlay], None]
StealListener = Callable[[SimulatedSteal], None]


def play_ai_game(
    away_team: Team,
    home_team: Team,
    away_ctx: TeamManagerContext,
    home_ctx: TeamManagerContext,
    rng_seed: Optional[int] = None,
    *,
    use_set_lineups: bool = False,
    away_pitcher_slot: Optional[int] = None,
    home_pitcher_slot: Optional[int] = None,
    on_play: Optional[PlayListener] = None,
    on_steal: Optional[StealListener] = None,
) -> AutoGameResult:
    """Play one complete game with the manager AI running both dugouts.

    Mutates the Team lineups (as a real game does); callers replaying the
    same Team objects get fresh AI lineups each call via ai_pregame.

    Args:
        use_set_lineups: start the lineups already on the teams instead of
            asking the managers for them (real historical lineups).
        away_pitcher_slot: batting slot (0-8) held by the away pitcher when
            pitchers bat; None with a DH. Each new pitcher takes over the slot,
            and pinch-hitting for the pitcher forces a pitching change.
        home_pitcher_slot: as above, for the home team.
        on_play: called after every plate appearance.
        on_steal: called after every attempted steal.
    """
    engine = GameEngine(substitution_manager=SubstitutionManager())
    if rng_seed is not None:
        engine.reset_rng(rng_seed)

    if use_set_lineups:
        if away_team.lineup is None or home_team.lineup is None:
            raise ValueError("use_set_lineups requires both teams' lineups")
    else:
        # Resolve both starters before either lineup is built, so each side's
        # lineup can be made platoon-aware against the *opponent's* starting hand
        # (FRE-178). Starter selection is deterministic, so ai_pregame re-picks the
        # same arm when it builds the plan.
        away_starter = resolve_ai_starter(away_team, away_ctx)
        home_starter = resolve_ai_starter(home_team, home_ctx)
        away_throws = _starter_throws(away_ctx, away_starter)
        home_throws = _starter_throws(home_ctx, home_starter)

        ai_pregame(away_team, away_ctx, opposing_throws=home_throws)
        ai_pregame(home_team, home_ctx, opposing_throws=away_throws)

    state = GameState(
        away_pitcher_id=away_team.lineup.starting_pitcher_id,
        home_pitcher_id=home_team.lineup.starting_pitcher_id,
    )

    box = BoxScore()
    box.init_stat_lines(away_team, home_team)

    result = AutoGameResult(
        away_score=0, home_score=0, innings=0,
        away_starter=away_team.lineup.starting_pitcher_id,
        home_starter=home_team.lineup.starting_pitcher_id,
        away_batter_starts=[slot.player_id for slot in away_team.lineup.slots],
        home_batter_starts=[slot.player_id for slot in home_team.lineup.slots],
        box_score=box,
    )
    runs_allowed: Dict[str, int] = {}
    reported = 0  # decisions already passed to a listener

    def side_of(is_away: bool) -> Tuple[Team, TeamManagerContext, str]:
        if is_away:
            return away_team, away_ctx, "away"
        return home_team, home_ctx, "home"

    for _ in range(_MAX_PLATE_APPEARANCES):
        if check_game_complete(state):
            break

        # Linescore/half-inning bookkeeping (records a completed inning's runs
        # as the half turns over), same seam the interactive screen drives.
        box.note_half_inning(state.inning, state.half)

        # --- Manager checks (defense, then offense), same order as the TUI
        fielding_is_away = state.half == InningHalf.BOTTOM
        team, ctx, side = side_of(fielding_is_away)
        pitcher_id = state.current_pitcher_id
        if pitcher_id:
            view = build_view(
                state, team, fielding_is_away, engine.sub_manager, ctx,
                pitcher_runs_allowed=runs_allowed.get(pitcher_id, 0),
            )
            if use_set_lineups:
                # Someone already batting cannot also take the pitcher's slot.
                view = replace(view, available_pitchers=tuple(
                    pid for pid in view.available_pitchers if pid not in view.lineup
                ))
            decision = ctx.manager.decide_defense(view)
            pitcher_slot = away_pitcher_slot if fielding_is_away else home_pitcher_slot
            if (
                decision is None
                and pitcher_slot is not None
                and not engine.sub_manager.is_player_available(pitcher_id)
            ):
                decision = replace_lifted_pitcher(view, ctx, pitcher_id)
            if decision is not None:
                state, _ = engine.make_substitution(
                    state=state, team=team, is_away_team=fielding_is_away,
                    player_out_id=decision.pitcher_out,
                    player_in_id=decision.pitcher_in,
                    new_position=Position.PITCHER, is_pitching_change=True,
                )
                result.decisions.append(DecisionEvent(
                    side=side, inning=state.inning, kind="pitching_change",
                    player_out=decision.pitcher_out,
                    player_in=decision.pitcher_in, reason=decision.reason,
                ))
                if pitcher_slot is not None:
                    give_slot_to_pitcher(
                        team, pitcher_slot, decision.pitcher_in, engine.sub_manager
                    )

        batting_is_away = state.half == InningHalf.TOP
        team, ctx, side = side_of(batting_is_away)
        view = build_view(state, team, batting_is_away, engine.sub_manager, ctx)
        decision = ctx.manager.decide_offense(view)
        if decision is not None:
            state, _ = engine.make_substitution(
                state=state, team=team, is_away_team=batting_is_away,
                player_out_id=decision.batter_out,
                player_in_id=decision.batter_in,
                new_position=None, is_pitching_change=False,
            )
            result.decisions.append(DecisionEvent(
                side=side, inning=state.inning, kind="pinch_hit",
                player_out=decision.batter_out,
                player_in=decision.batter_in, reason=decision.reason,
            ))

        # --- Simulate the at-bat via the same seams as the TUI hot path
        batting_team = away_team if batting_is_away else home_team
        pitching_team = home_team if batting_is_away else away_team
        batter_slot = batting_team.lineup.get_batter(state.current_batting_index)
        pitcher_id, pitcher_stats = resolve_pitcher_stats(state, pitching_team)

        workloads = result.home_workloads if batting_is_away else result.away_workloads
        pitcher_outs = result.home_pitcher_outs if batting_is_away else result.away_pitcher_outs

        # --- A steal, if the manager sends someone, is an event of its own
        steal = engine.computer_steal(state, batting_team, pitching_team)
        if steal is not None:
            box.record_steal(steal, pitcher_id, state.half)
            new_state = engine.apply_steal(state, steal)
            pitcher_outs[pitcher_id] = (
                pitcher_outs.get(pitcher_id, 0) + (new_state.outs - state.outs)
            )
            if on_steal is not None:
                on_steal(SimulatedSteal(
                    state, new_state, steal, batter_slot.player_id, pitcher_id,
                    decisions=result.decisions[reported:],
                ))
                reported = len(result.decisions)
            if new_state.outs >= 3 and not check_game_complete(new_state):
                new_state = transition_half_inning(new_state)
            state = new_state
            continue

        workloads[pitcher_id] = workloads.get(pitcher_id, 0) + 1

        ab = engine.sim.simulate_at_bat(
            batter_slot.batting_stats,
            pitcher_stats,
            state.base_state,
            year=batter_slot.batting_stats.year,
            park_factor=home_team.info.park_factor_batting,
            outs=state.outs,
        )
        runs_allowed[pitcher_id] = runs_allowed.get(pitcher_id, 0) + ab.runs_scored

        # Accumulate the at-bat into the box score (batting/pitching lines, team
        # hits, R crediting, errors) — state.half is the batting half here,
        # before the result is applied.
        batting_side = "away" if batting_is_away else "home"
        rbi_before = box.batting_line(batter_slot.player_id, batting_side).get("RBI", 0)
        box.record_play(ab, batter_slot.player_id, pitcher_id, state.half)

        old_outs = state.outs
        new_state = engine._apply_result(state, ab)
        pitcher_outs[pitcher_id] = (
            pitcher_outs.get(pitcher_id, 0) + (new_state.outs - old_outs)
        )

        if on_play is not None:
            on_play(SimulatedPlay(
                state, new_state, ab, batter_slot.player_id, pitcher_id,
                rbi=(
                    box.batting_line(batter_slot.player_id, batting_side)["RBI"]
                    - rbi_before
                ),
                decisions=result.decisions[reported:],
            ))
            reported = len(result.decisions)

        if new_state.outs >= 3 and not check_game_complete(new_state):
            new_state = transition_half_inning(new_state)
        state = new_state
    else:
        raise RuntimeError("Game did not complete within the PA cap")

    # Finalize the in-progress (never-transitioned) inning's linescore.
    box.finalize_inning()

    result.away_score = state.away_score
    result.home_score = state.home_score
    result.innings = state.inning
    return result
