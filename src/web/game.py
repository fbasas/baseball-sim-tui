"""One game played through the browser.

``WebGame`` drives the same engine seams as the terminal ``GameScreen`` and the
headless ``play_ai_game``, with no UI in it. The manager AI runs every dugout
the user does not. A game is loaded from the store, advanced, and written back
within a single request.
"""

import dataclasses
from typing import Any, Dict, List, Optional, Tuple

from src.announcer import GameReporter, fallback
from src.announcer.reveal import told_after
from src.data.models import BattingStats, PitchingStats
from src.game.autoplay import (
    _starter_throws,
    give_slot_to_pitcher,
    replace_lifted_pitcher,
)
from src.game.config import GameConfig
from src.game.engine import (
    GameEngine,
    check_game_complete,
    resolve_pitcher_stats,
    steal_available,
    transition_half_inning,
)
from src.game.lineup_edit import LineupPlan, apply_plan
from src.game.manager_adapter import (
    TeamManagerContext,
    ai_pregame,
    available_starters,
    build_view,
    resolve_ai_starter,
)
from src.game.narrative import NarrativeContext
from src.game.persistence import (
    BoxScore,
    GameSnapshot,
    TeamRef,
    capture_rng,
    restore_rng,
)
from src.game.positions import Position, abbrev_to_position, position_to_abbrev
from src.game.state import GameState, InningHalf
from src.game.substitutions import SubstitutionManager, SubstitutionType
from src.game.team import Lineup, Team
from src.simulation.outcomes import AtBatOutcome
from src.simulation.at_bat import DICE_SIDES
from src.simulation.steals import StealChance, StealResult, resolve_steal
from src.web.announcer import Announcer, TemplateAnnouncer
from src.web.era_norms import EraNorms
from src.web.errors import Conflict, WebError

DOC_VERSION = 1
SIDES = ("away", "home")

# Runaway-extra-innings backstop, far above any real game (as in autoplay).
_MAX_PLATE_APPEARANCES = 1500
# Each change of announcer saves another opening, so without a limit one game
# could fill the disk.
MAX_OPENINGS = 20

# Engine fatigue (0 to 1) from which a pitcher is called tiring, then tired. At
# 0.3 batters get about 15% more hits off him than when fresh, at 0.55 about 27%.
_TIRING, _TIRED = 0.3, 0.55

# Days off before a man starts again, if nothing says how often he really did.
_USUAL_REST_DAYS = 4


def other(side: str) -> str:
    return "home" if side == "away" else "away"


def full_name(team: Team, player_id: str) -> str:
    player = team.get_player(player_id)
    return f"{player.name_first} {player.name_last}".strip() if player else player_id


def last_name(team: Team, player_id: str) -> str:
    player = team.get_player(player_id)
    return player.name_last if player else player_id


def team_label(team: Team) -> str:
    return f"{team.info.year} {team.info.team_name}"


def format_average(hits: int, at_bats: int) -> str:
    return f"{hits / at_bats:.3f}".lstrip("0") if at_bats else "---"


def format_innings(outs: int) -> str:
    return f"{outs // 3}.{outs % 3}"


def format_era(earned: int, outs: int) -> str:
    return f"{earned * 27 / outs:.2f}" if outs else "---"


def _recorded(team: Team, player_id: str) -> Optional[BattingStats]:
    """His real season, even where the engine is given an adjusted one."""
    return (team.recorded_batting or team.batting_stats).get(player_id)


def season_batting(stats: Optional[BattingStats]) -> dict:
    if stats is None:
        return {"avg": "---", "hr": 0, "rbi": 0}
    return {
        "avg": format_average(stats.hits, stats.at_bats),
        "hr": stats.home_runs,
        "rbi": stats.rbi,
    }


def season_pitching(stats: Optional[PitchingStats]) -> dict:
    if stats is None:
        return {"record": "0-0", "era": "---", "starts": 0, "saves": 0}
    return {
        "record": f"{stats.wins}-{stats.losses}",
        "era": format_era(stats.earned_runs, stats.ip_outs),
        "starts": stats.games_started,
        "saves": stats.saves,
    }


# The rows of an outcome chart, as the screen names them.
_CHART_NAMES = {
    AtBatOutcome.HOME_RUN: "Home run",
    AtBatOutcome.TRIPLE: "Triple",
    AtBatOutcome.DOUBLE: "Double",
    AtBatOutcome.SINGLE: "Single",
    AtBatOutcome.WALK: "Walk",
    AtBatOutcome.HIT_BY_PITCH: "Hit by pitch",
    AtBatOutcome.REACHED_ON_ERROR: "Error",
    AtBatOutcome.STRIKEOUT_SWINGING: "Strikeout",
    AtBatOutcome.GROUNDOUT: "Ground out",
    AtBatOutcome.FLYOUT: "Fly out",
    AtBatOutcome.LINEOUT: "Line out",
    AtBatOutcome.POPUP: "Pop out",
    AtBatOutcome.GIDP: "Double play",
    AtBatOutcome.SACRIFICE_FLY: "Sac fly",
}


# A range this many times its normal size, or the inverse, is marked on the screen.
# A few rolls either way are never worth a mark, however rare the result.
_UNUSUAL, _FEW_ROLLS = 1.15, 3


def compare_size(size: int, normal: int) -> str:
    """Whether a range is "bigger" or "smaller" than normal, or about the "same"."""
    if abs(size - normal) >= _FEW_ROLLS:
        if size >= normal * _UNUSUAL:
            return "bigger"
        if size * _UNUSUAL <= normal:
            return "smaller"
    return "same"


def steal_chart(chance: StealChance) -> List[dict]:
    """The odds of a steal, in the shape of an outcome table."""
    rows = [("Safe", 0, chance.safe, chance.normal),
            ("Caught", chance.safe, DICE_SIDES, DICE_SIDES - chance.normal)]
    return [
        {"name": name, "low": low, "high": high, "normal": normal,
         "size": compare_size(high - low, normal), "extreme": False}
        for name, low, high, normal in rows
    ]


UNKNOWN_REASON = "due to come out"


def plain_reason(reason: str) -> str:
    """The manager AI's reason for lifting a pitcher, without its numbers."""
    if reason.startswith("fatigue"):
        return "tired"
    if "past historical leash" in reason:
        return "at his usual limit"
    if "nobody goes further" in reason:
        return "as far as anyone goes"
    if reason.startswith("3rd time"):
        return "tiring in a close game"
    if reason.startswith("pinch-hit for"):
        return "lifted for a pinch hitter"
    if reason.startswith("knocked out"):
        return "hit hard early"
    return UNKNOWN_REASON


class WebGame:
    def __init__(
        self,
        away: Team,
        home: Team,
        away_ctx: TeamManagerContext,
        home_ctx: TeamManagerContext,
        *,
        user_side: Optional[str] = None,
        announcer: Optional[Announcer] = None,
        voice: Optional[str] = None,
        background: Optional[dict] = None,
    ) -> None:
        self.teams: Dict[str, Team] = {"away": away, "home": home}
        self.ctxs = {"away": away_ctx, "home": home_ctx}
        self.user_side = user_side
        self.announcer = announcer or TemplateAnnouncer()
        self.engine = GameEngine(substitution_manager=SubstitutionManager())
        self.state = GameState()
        self.box = BoxScore()
        self.log: List[dict] = []
        self.starts: Dict[str, List[str]] = {"away": [], "home": []}
        self.starters: Dict[str, str] = {}
        self.workloads: Dict[str, Dict[str, int]] = {"away": {}, "home": {}}
        # For a real game played again: what the screen says about it, and the
        # batting slots its pitchers hold (None with a designated hitter).
        self.real: Optional[dict] = None
        self.pitcher_slots: Dict[str, Optional[int]] = {"away": None, "home": None}
        # The AI announcer: ``voice`` is the style that is on, if any. The
        # reporter counts from the first pitch, so one can be turned on later.
        # It is None in a game saved before there was an AI announcer.
        self.voice = voice
        self.reporter: Optional[GameReporter] = GameReporter(away, home, background)
        self.new_calls: List[Tuple[int, dict]] = []  # (log entry, facts), to be saved
        # Log entry -> the board as it stood after it, for a listener who follows
        # play by play: the screen must not get ahead of the announcer.
        self.boards: Dict[int, dict] = {}
        self._following = False
        self.era_norms: Optional[EraNorms] = None  # set to mark unusual ranges
        # The user's game waits here, with nothing said, until play_ball().
        self.pregame = False
        # Running counts for the announcer; reset as the comments below say.
        self.retired_in_a_row = 0  # by the current pitchers' side
        self.half_hits = 0  # this half-inning
        self.half_runs = 0
        self.half_errors = 0

    # --- Setup ---------------------------------------------------------------

    @classmethod
    def start(
        cls,
        away: Team,
        home: Team,
        away_ctx: TeamManagerContext,
        home_ctx: TeamManagerContext,
        *,
        user_side: Optional[str] = None,
        pregame: bool = False,
        seed: Optional[int] = None,
        announcer: Optional[Announcer] = None,
        voice: Optional[str] = None,
        background: Optional[dict] = None,
        real: Optional[dict] = None,
        pitcher_slots: Tuple[Optional[int], Optional[int]] = (None, None),
    ) -> "WebGame":
        """``real`` starts a real game: the teams have their lineups already.

        With ``pregame`` the first pitch waits for ``play_ball``, so that the
        user can change the lineup.
        """
        game = cls(
            away, home, away_ctx, home_ctx, user_side=user_side, announcer=announcer,
            voice=voice, background=background,
        )
        if seed is not None:
            game.engine.reset_rng(seed)
        if real:
            game.real, game.pitcher_slots = real, dict(zip(SIDES, pitcher_slots))
        else:
            game._set_lineups()
        game._take_the_field()
        game.pregame = pregame
        if not pregame:
            game._open()
        return game

    def _take_the_field(self) -> None:
        """A fresh scoreboard and box score for the lineups now on the teams."""
        away, home = self.teams["away"], self.teams["home"]
        self.state = GameState(
            away_pitcher_id=away.lineup.starting_pitcher_id,
            home_pitcher_id=home.lineup.starting_pitcher_id,
        )
        self.box = BoxScore()
        self.box.init_stat_lines(away, home)
        for side in SIDES:
            lineup = self.teams[side].lineup
            self.starts[side] = [slot.player_id for slot in lineup.slots]
            self.starters[side] = lineup.starting_pitcher_id

    def _open(self) -> None:
        away, home = self.teams["away"], self.teams["home"]
        opening = self.announcer.opening(
            team_label(away),
            team_label(home),
            full_name(away, self.starters["away"]),
            full_name(home, self.starters["home"]),
        )
        if self.real:
            opening += (
                f" It's {self.real['date']} again, with the real starting lineups, "
                "but anything can happen from here."
            )
        self._say(
            "opening",
            opening,
            moment=self.reporter.start(self.state) if self.voice else None,
        )

    def _set_lineups(self, user_starter: Optional[str] = None) -> None:
        """Lineups from the manager AI, with the user's starter if they chose one."""
        starters = {}
        for side in SIDES:
            team, ctx = self.teams[side], self.ctxs[side]
            if side == self.user_side and user_starter:
                starters[side] = user_starter
            else:
                starters[side] = resolve_ai_starter(team, ctx)
        for side in SIDES:
            team, ctx = self.teams[side], self.ctxs[side]
            throws = _starter_throws(self.ctxs[other(side)], starters[other(side)])
            try:
                ai_pregame(team, ctx, opposing_throws=throws)
            except ValueError as exc:
                raise WebError(
                    f"The {team_label(team)} can't field a lineup: {exc}"
                ) from exc
            # In the 1800s this may also be a man in the batting order, who then
            # does both jobs, as he does when the season code sims the game.
            team.lineup.starting_pitcher_id = starters[side]

    def _rested_pitchers(self) -> set:
        """Who may start for the user today.

        The computer picks from the men on its role card. The user may also start
        one who isn't on it, usually because he hardly pitched that season.
        """
        team, ctx = self.teams[self.user_side], self.ctxs[self.user_side]
        rested = set(available_starters(team, ctx))
        for pid in team.pitching_stats:
            if pid not in ctx.card.pitchers:
                days = ctx.ledger.days_rest(pid, ctx.day)
                if days is None or days >= _USUAL_REST_DAYS:
                    rested.add(pid)
        return rested

    def lineup_choices(self) -> dict:
        """What the user can choose from before the first pitch."""
        side = self.user_side
        team, ctx = self.teams[side], self.ctxs[side]
        rested = self._rested_pitchers()
        pitchers = [
            {"id": pid, "name": full_name(team, pid), "rested": pid in rested,
             **season_pitching(stats)}
            for pid, stats in sorted(
                team.pitching_stats.items(),
                key=lambda item: (-item[1].games_started, -item[1].ip_outs, item[0]),
            )
        ]
        playing = {slot.player_id for slot in team.lineup.slots}
        cards = ctx.card.batters
        batters = [
            {"id": pid, "name": full_name(team, pid), **season_batting(stats),
             "played": cards[pid].eligible_positions if pid in cards else []}
            for pid, stats in sorted(
                team.batting_stats.items(), key=lambda item: (-item[1].at_bats, item[0]))
            if stats.at_bats or pid in playing
        ]
        facing = self.starters[other(side)]
        return {
            "team": team_label(team),
            "starter": team.lineup.starting_pitcher_id,
            "pitchers": pitchers,
            "order": [
                {"id": slot.player_id, "position": position_to_abbrev(slot.position)}
                for slot in team.lineup.slots
            ],
            "batters": batters,
            "facing": {
                "team": team_label(self.teams[other(side)]),
                "name": full_name(self.teams[other(side)], facing),
                "throws": _starter_throws(self.ctxs[other(side)], facing),
            },
        }

    def play_ball(
        self,
        starter: Optional[str] = None,
        order: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        """Start the game, with the user's changes if they made any.

        ``order`` is nine (player, position) pairs from the leadoff man down.
        The computer sees the user's starter before it settles its own lineup,
        just as the user sees the computer's.
        """
        if not self.pregame:
            raise Conflict("This game has already started.")
        team = self.teams[self.user_side]
        if starter:
            if starter not in self._rested_pitchers():
                raise WebError("That pitcher can't start this game.")
            self._set_lineups(starter)
        if order:
            try:
                apply_plan(team, LineupPlan(
                    batting_order=tuple(pid for pid, _ in order),
                    positions={pid: abbrev_to_position(spot) for pid, spot in order},
                    starting_pitcher_id=team.lineup.starting_pitcher_id,
                ))
            except ValueError as exc:
                raise WebError(
                    "That lineup can't be used. It needs nine different players from "
                    "this team, one at each position and a designated hitter."
                ) from exc
        self._take_the_field()
        self.pregame = False
        self._open()

    # --- Reading the state ---------------------------------------------------

    @property
    def finished(self) -> bool:
        return self.state.is_complete

    @property
    def batting_side(self) -> str:
        return "away" if self.state.half == InningHalf.TOP else "home"

    @property
    def fielding_side(self) -> str:
        return other(self.batting_side)

    @property
    def label(self) -> str:
        if self.real:
            return f"{self.real['title']} (re-simulated)"
        return f"{team_label(self.teams['away'])} at {team_label(self.teams['home'])}"

    def set_voice(self, voice: Optional[str], background: Optional[dict] = None) -> None:
        """Turn an AI voice on, change it, or turn it off with None."""
        if self.finished:
            raise Conflict("This game is over.")
        if voice == self.voice:
            return
        if voice and self.reporter is None:
            raise Conflict("This game was started before there was an AI announcer.")
        openings = sum(line["type"] == "opening" for line in self.log)
        if voice and openings >= MAX_OPENINGS:
            raise Conflict("The announcer has been changed too many times in this game.")
        self.voice = voice
        if voice:
            self.reporter.background = background or self.reporter.background
        if voice and not self.pregame:
            self._say("opening", "", moment=self.reporter.start(self.state))

    def _say(
        self, kind: str, text: str, tone: str = "", moment: Optional[dict] = None, **facts
    ) -> None:
        """Add a line. With an AI voice on, ``moment`` is what it will call.

        Until it does, the line comes from the announcer's own templates, which
        never guess at a fielder or a pitch, so the two can't disagree.
        """
        if self.voice and moment:
            self.new_calls.append((len(self.log), moment))
            text = fallback.call(moment, f"{self.label} {len(self.log)}")
        self.log.append({
            "type": kind,
            "text": text,
            "tone": tone,
            "inning": self.state.inning,
            "half": self.state.half.name.lower(),
            "outs": self.state.outs,
            "score": [self.state.away_score, self.state.home_score],
            "facts": facts,
            "told": told_after(text, moment),
        })
        if self._following:
            self.boards[len(self.log) - 1] = self.board()

    # --- Playing -------------------------------------------------------------

    def advance(self, until: str = "play") -> None:
        """Play one plate appearance or steal, to the end of the half, or to the end."""
        if self.finished:
            raise Conflict("This game is over.")
        if self.pregame:
            self.play_ball()
        start = (self.state.inning, self.state.half)
        self._following = until == "play"
        for turn in range(_MAX_PLATE_APPEARANCES):
            if self.needs_pitcher:
                if turn:
                    return  # stop here for the user to choose
                raise Conflict(
                    "Your pitcher left the game for a pinch hitter. Choose a new one."
                )
            self._play_one()
            if self.finished or until == "play":
                return
            if until == "half" and (self.state.inning, self.state.half) != start:
                return
        raise WebError("This game ran far too long and was stopped.")

    def _play_one(self) -> None:
        self._run_managers()
        state = self.state
        side = self.batting_side
        batting, pitching = self.teams[side], self.teams[self.fielding_side]
        # The user sends his own runners: see steal().
        if side != self.user_side:
            steal = self.engine.computer_steal(state, batting, pitching)
            if steal is not None:
                self._run(steal)
                return
        slot = batting.lineup.get_batter(state.current_batting_index)
        pitcher_id = self._pitcher(self.fielding_side)

        players, situation = self._matchup()
        result = self.engine.sim.simulate_at_bat(*players, **situation)
        after = self.engine._apply_result(state, result)
        over = check_game_complete(after)
        walkoff = over and side == "home" and after.outs < 3

        text = self.announcer.play(result, NarrativeContext(
            inning=state.inning,
            half=state.half,
            outs=state.outs,
            base_state=state.base_state,
            away_score=state.away_score,
            home_score=state.home_score,
            batter_name=last_name(batting, slot.player_id),
            pitcher_name=last_name(pitching, pitcher_id),
            batter_hits_today=self.box.batting_line(slot.player_id, side).get("H", 0),
            pitcher_consecutive_retired=self.retired_in_a_row,
            is_walkoff=walkoff,
            runs_on_play=result.runs_scored,
        ))

        batted_in = self.box.batting_line(slot.player_id, side).get("RBI", 0)
        self.box.record_play(result, slot.player_id, pitcher_id, state.half)
        batted_in = self.box.batting_line(slot.player_id, side).get("RBI", 0) - batted_in
        moment = self.reporter and self.reporter.play(
            state, result, after, slot.player_id, pitcher_id, batted_in)
        faced = self.workloads[self.fielding_side]
        faced[pitcher_id] = faced.get(pitcher_id, 0) + 1
        self.retired_in_a_row = self.retired_in_a_row + 1 if result.is_out else 0
        self.half_hits += int(result.is_hit)
        self.half_runs += result.runs_scored
        self.half_errors += int(result.outcome.name == "REACHED_ON_ERROR")

        self.state = after
        tone = (
            "homer" if result.outcome.name == "HOME_RUN"
            else "run" if result.runs_scored
            else "hit" if result.is_hit
            else ""
        )
        self._say(
            "play", text, tone, moment,
            outcome=result.outcome.name,
            roll=result.roll,
            landed=next(_CHART_NAMES[row.outcome] for row in result.chart
                        if row.low <= result.roll < row.high),
            batter_id=slot.player_id,
            batter=full_name(batting, slot.player_id),
            pitcher_id=pitcher_id,
            pitcher=full_name(pitching, pitcher_id),
            runs=result.runs_scored,
            scored=[full_name(batting, p) for p in result.advancement.runners_scored],
            walkoff=walkoff,
        )

        if over:
            self._finish()
        elif after.outs >= 3:
            self._end_half()

    def _run(self, steal: StealResult) -> None:
        """Play an attempted steal. The same man is still at bat after it."""
        state, side = self.state, self.batting_side
        batting = self.teams[side]
        batter_id = batting.lineup.get_batter(state.current_batting_index).player_id
        pitcher_id = self._pitcher(self.fielding_side)
        after = self.engine.apply_steal(state, steal)
        base, runner_id = steal.chance.base_name, steal.runner_id

        self.box.record_steal(steal, pitcher_id, state.half)
        moment = self.reporter and self.reporter.steal(
            state, steal, after, batter_id, pitcher_id)
        self.state = after
        self._say(
            "steal",
            self.announcer.steal(
                last_name(batting, runner_id), base, steal.is_safe, after.outs >= 3),
            moment=moment,
            runner_id=runner_id,
            runner=full_name(batting, runner_id),
            base=base,
            safe=steal.is_safe,
            roll=steal.roll,
            landed="Safe" if steal.is_safe else "Caught",
            chart=steal_chart(steal.chance),
        )
        if check_game_complete(after):
            self._finish()
        elif after.outs >= 3:
            self._end_half()

    def _user_steal(self) -> Optional[StealChance]:
        """The steal the user could call for now."""
        if self.finished or self.user_side is None or self.user_side != self.batting_side:
            return None
        return steal_available(
            self.state, self.teams[self.batting_side], self.teams[self.fielding_side])

    def steal_option(self) -> Optional[dict]:
        chance = self._user_steal()
        return chance and {
            "runner": chance.runner_id,
            "name": full_name(self.teams[self.user_side], chance.runner_id),
            "base": chance.base_name,
            "chart": steal_chart(chance),
        }

    def steal(self, runner: str, base: str) -> None:
        """Send the user's runner. ``runner`` and ``base`` are what the user saw: the
        play may have moved on since."""
        if self.finished:
            raise Conflict("This game is over.")
        if self.user_side is None:
            raise Conflict("You're listening to this game, not managing it.")
        chance = self._user_steal()
        if chance is None or (chance.runner_id, chance.base_name) != (runner, base):
            raise Conflict("That runner can't steal now. Nobody was sent.")
        self._following = True
        self._run(resolve_steal(chance, self.engine.sim.rng))

    def _matchup(self) -> Tuple[tuple, Dict[str, Any]]:
        """The engine's arguments for the next plate appearance."""
        state = self.state
        slot = self.teams[self.batting_side].lineup.get_batter(state.current_batting_index)
        _, pitcher_stats = resolve_pitcher_stats(state, self.teams[self.fielding_side])
        return (slot.batting_stats, pitcher_stats, state.base_state), {
            "year": slot.batting_stats.year,
            "park_factor": self.teams["home"].info.park_factor_batting,
            "outs": state.outs,
        }

    def _chart(self) -> List[dict]:
        """The chart the next plate appearance will be rolled on.

        ``normal`` is how many rolls the result gets in an average at-bat of the
        era, ``size`` how this one compares, and ``extreme`` whether hardly any
        at-bat of the era has it so wide or so narrow.
        """
        players, situation = self._matchup()
        _, pitcher_stats, base_state = players
        norms = self.era_norms.norms(
            situation["year"], pitcher_stats.year, base_state, situation["outs"]
        ) if self.era_norms else {}
        rows = []
        for row in self.engine.sim.outcome_chart(*players, **situation):
            width = row.high - row.low
            normal, least, most = norms.get(row.outcome, (width, width, width))
            size = compare_size(width, normal)
            rows.append({
                "name": _CHART_NAMES[row.outcome], "low": row.low, "high": row.high,
                "normal": normal, "size": size,
                "extreme": size != "same" and not least <= width <= most,
            })
        return rows

    def _end_half(self) -> None:
        state = self.state
        facts = {
            "inning": state.inning,
            "half": state.half.name.lower(),
            "team": self.teams[self.batting_side].info.team_name,
            "runs": self.half_runs,
            "hits": self.half_hits,
            "errors": self.half_errors,
            "left_on": state.base_state.count,
            "away": self.teams["away"].info.team_name,
            "home": self.teams["home"].info.team_name,
            "away_score": state.away_score,
            "home_score": state.home_score,
        }
        self._say("half", self.announcer.half_over(facts), **facts)
        self.state = transition_half_inning(state)
        self.box.note_half_inning(self.state.inning, self.state.half)
        self.half_hits = self.half_runs = self.half_errors = 0
        # The other side's pitcher takes over, so the streak starts again.
        self.retired_in_a_row = 0

    def _finish(self) -> None:
        self.box.finalize_inning()
        self.state = dataclasses.replace(self.state, is_complete=True)
        scores = {"away": self.state.away_score, "home": self.state.home_score}
        winner = max(SIDES, key=lambda side: scores[side])
        facts = {
            "winner": self.teams[winner].info.team_name,
            "loser": self.teams[other(winner)].info.team_name,
            "winner_score": scores[winner],
            "loser_score": scores[other(winner)],
            "innings": self.state.inning,
        }
        moment = self.reporter and self.reporter.finish(self.state)
        self._say("final", self.announcer.final(facts), moment=moment, **facts)

    # --- Managers and substitutions -------------------------------------------

    def _view(self, side: str):
        runs = self.box.pitching_line(self._pitcher(side), side).get("R", 0)
        view = build_view(
            self.state, self.teams[side], side == "away",
            self.engine.sub_manager, self.ctxs[side], pitcher_runs_allowed=runs,
        )
        if self.real:
            # Someone already batting cannot also take the pitcher's slot.
            view = dataclasses.replace(view, available_pitchers=tuple(
                pid for pid in view.available_pitchers if pid not in view.lineup
            ))
        return view

    def _pitcher_lifted(self, side: str) -> bool:
        """Whether this side's pitcher has left the game for a pinch hitter."""
        return self.pitcher_slots[side] is not None and \
            not self.engine.sub_manager.is_player_available(self._pitcher(side))

    @property
    def needs_pitcher(self) -> bool:
        """Whether the user must bring in a pitcher before the next play."""
        side = self.user_side
        return (
            not self.finished and side is not None and side == self.fielding_side
            and self._pitcher_lifted(side) and bool(self.options()["players"])
        )

    def _run_managers(self) -> None:
        """Let the manager AI act for each dugout the user isn't running."""
        side = self.fielding_side
        if side != self.user_side:
            view = self._view(side)
            move = self.ctxs[side].manager.decide_defense(view)
            if move is None and self._pitcher_lifted(side):
                move = replace_lifted_pitcher(view, self.ctxs[side], self._pitcher(side))
            if move is not None:
                self._change_pitcher(side, move.pitcher_in, move.reason)
        side = self.batting_side
        if side != self.user_side:
            move = self.ctxs[side].manager.decide_offense(self._view(side))
            if move is not None:
                self._pinch_hit(side, move.batter_in, move.reason)

    def options(self) -> dict:
        """The substitutions the user could make right now."""
        side = self.user_side
        if side is None or self.finished or self.pregame:
            return {"kind": None, "players": [], "replaces": None}
        team, view = self.teams[side], self._view(side)
        if side == self.fielding_side:
            in_lineup = set(view.lineup)
            players = [
                {"id": pid, "name": full_name(team, pid),
                 **season_pitching(team.pitching_stats[pid])}
                for pid in view.available_pitchers if pid not in in_lineup
            ]
            players.sort(key=lambda p: (-p["saves"], p["starts"], p["name"]))
            return {"kind": "pitcher", "players": players, "replaces": self._pitcher(side)}
        players = [
            {"id": pid, "name": full_name(team, pid),
             **season_batting(_recorded(team, pid))}
            for pid in view.available_bench
            if pid != self._pitcher(side)
        ]
        players.sort(
            key=lambda p: (-_recorded(team, p["id"]).at_bats, p["name"])
        )
        batter = team.lineup.get_batter(self.state.current_batting_index).player_id
        return {"kind": "hitter", "players": players, "replaces": batter}

    def substitute(
        self, player_in: str, replaces: Optional[str] = None, kind: Optional[str] = None
    ) -> None:
        """Bring in a reliever or a pinch hitter for the user's team.

        ``replaces`` is the man the user meant to take out, and ``kind`` the job
        ("pitcher" or "hitter"). They may have chosen while a play was still being
        told, and by now it can be someone else's turn, or the pitcher's own turn
        to bat.
        """
        if self.finished:
            raise Conflict("This game is over.")
        if self.user_side is None:
            raise Conflict("You're listening to this game, not managing it.")
        options = self.options()
        if (replaces is not None and replaces != options["replaces"]) or \
                (kind is not None and kind != options["kind"]):
            raise Conflict("That play was already under way, so it was too late for the change. "
                           "Nobody was replaced.")
        if player_in not in {p["id"] for p in options["players"]}:
            raise Conflict("That player isn't available right now.")
        if options["kind"] == "pitcher":
            self._change_pitcher(self.user_side, player_in)
        else:
            self._pinch_hit(self.user_side, player_in)

    def _pitcher(self, side: str) -> str:
        return (
            self.state.away_pitcher_id if side == "away" else self.state.home_pitcher_id
        )

    def _condition(self, side: str) -> dict:
        """How tired the pitcher is, and whether he usually goes much further.

        Two separate things: a reliever used for four batters a game is near his
        limit long before he is tired.
        """
        fatigue = (
            self.state.away_pitcher_fatigue if side == "away"
            else self.state.home_pitcher_fatigue
        )
        tired = fatigue.current_fatigue
        pitcher = self._pitcher(side)
        role = self.ctxs[side].card.pitchers.get(pitcher)
        started = pitcher == self.teams[side].lineup.starting_pitcher_id
        return {
            "condition": (
                "fresh" if tired < _TIRING else "tiring" if tired < _TIRED else "tired"
            ),
            "near_limit": (
                role is not None
                and fatigue.batters_faced >= 0.85 * role.leash(started).bf
            ),
        }

    def _change_pitcher(self, side: str, player_in: str, reason: str = "") -> None:
        team, player_out = self.teams[side], self._pitcher(side)
        self.state, _ = self.engine.make_substitution(
            state=self.state, team=team, is_away_team=side == "away",
            player_out_id=player_out, player_in_id=player_in,
            new_position=Position.PITCHER, is_pitching_change=True,
        )
        if self.pitcher_slots[side] is not None:
            give_slot_to_pitcher(
                team, self.pitcher_slots[side], player_in, self.engine.sub_manager)
        self.retired_in_a_row = 0
        names = full_name(team, player_out), full_name(team, player_in)
        self._say(
            "change",
            self.announcer.pitching_change(*names, team.info.team_name),
            moment=self._report_change("pitching_change", player_out, player_in),
            move="pitcher", player_out=names[0], player_in=names[1], reason=reason,
            by_computer=bool(reason), why=plain_reason(reason) if reason else "",
            batters_faced=self.workloads[side].get(player_out, 0),
            runs_allowed=self.box.pitching_line(player_out, side).get("R", 0),
        )

    def _report_change(self, kind: str, player_out: str, player_in: str) -> Optional[dict]:
        return self.reporter and self.reporter.substitution(
            self.state, kind, player_out, player_in)

    def _pinch_hit(self, side: str, player_in: str, reason: str = "") -> None:
        team = self.teams[side]
        player_out = team.lineup.get_batter(self.state.current_batting_index).player_id
        self.state, _ = self.engine.make_substitution(
            state=self.state, team=team, is_away_team=side == "away",
            player_out_id=player_out, player_in_id=player_in,
            new_position=None, is_pitching_change=False,
        )
        names = full_name(team, player_in), full_name(team, player_out)
        self._say(
            "change",
            self.announcer.pinch_hitter(*names, team.info.team_name),
            moment=self._report_change("pinch_hit", player_out, player_in),
            move="hitter", player_out=names[1], player_in=names[0], reason=reason,
        )

    # --- What the browser sees -------------------------------------------------

    def board(self) -> dict:
        """The scoreboard, the situation and the box score as they stand."""
        state = self.state
        at_bat = None
        if not self.finished:
            batting = self.teams[self.batting_side]
            pitching = self.teams[self.fielding_side]
            batter = batting.lineup.get_batter(state.current_batting_index).player_id
            pitcher = self._pitcher(self.fielding_side)
            line = self.box.batting_line(batter, self.batting_side)
            at_bat = {
                "batter": {
                    "id": batter,
                    "name": full_name(batting, batter),
                    "today": f"{line.get('H', 0)}-{line.get('AB', 0)}",
                    **season_batting(_recorded(batting, batter)),
                },
                "pitcher": {
                    "id": pitcher,
                    "name": full_name(pitching, pitcher),
                    "faced": self.workloads[self.fielding_side].get(pitcher, 0),
                    **self._condition(self.fielding_side),
                    **season_pitching(pitching.pitching_stats.get(pitcher)),
                },
                "chart": self._chart(),
                "chart_era": " and ".join(  # whose average is "normal"
                    str(year) for year in sorted({t.info.year for t in self.teams.values()})),
            }
        runners = state.base_state
        return {
            "finished": self.finished,
            "inning": state.inning,
            "half": state.half.name.lower(),
            "batting": self.batting_side,
            "outs": state.outs,
            "bases": [
                full_name(self.teams[self.batting_side], pid) if pid else None
                for pid in (runners.first, runners.second, runners.third)
            ],
            "at_bat": at_bat,
            "teams": {side: self._team_view(side) for side in SIDES},
        }

    def view(self, since: int = 0) -> dict:
        """The whole screen as JSON; ``since`` trims the log to newer entries."""
        return {
            **self.board(),
            "label": self.label,
            "real": self.real and {
                "gid": self.real["gid"], "replay": False, "caution": "",
                "result": self.real["result"] if self.finished else "",
            },
            "pregame": self.lineup_choices() if self.pregame else None,
            "needs_pitcher": self.needs_pitcher,
            "user_side": self.user_side,
            "voice": self.voice,
            "can_announce": self.reporter is not None and not self.finished,
            "options": self.options(),
            "steal": self.steal_option(),
            "log": self.log[since:],
            "log_size": len(self.log),
        }

    def _linescore(self, side: str) -> List[Optional[int]]:
        index = SIDES.index(side)
        innings: List[Optional[int]] = [pair[index] for pair in self.box.inning_scores]
        if self.finished:
            # The home side didn't need its last turn: show an X, not a zero.
            if side == "home" and self.state.half == InningHalf.TOP:
                innings[-1] = None
            return innings
        if side == "away":
            innings.append(self.box.current_inning_away_runs)
        elif self.state.half == InningHalf.BOTTOM:
            innings.append(self.box.current_inning_home_runs)
        return innings

    def _team_view(self, side: str) -> dict:
        team, box, state = self.teams[side], self.box, self.state
        away = side == "away"
        index = state.away_batting_index if away else state.home_batting_index
        return {
            "name": team.info.team_name,
            "year": team.info.year,
            "team_id": team.info.team_id,
            "runs": state.away_score if away else state.home_score,
            "hits": box.away_hits if away else box.home_hits,
            "errors": box.away_errors if away else box.home_errors,
            "innings": self._linescore(side),
            "up": index,
            "batters": self._batters(side),
            "pitchers": self._pitchers(side),
        }

    def _batters(self, side: str) -> List[dict]:
        """Batting lines in order, each substitute under the man he replaced."""
        team, pitcher_slot = self.teams[side], self.pitcher_slots[side]
        half = InningHalf.TOP if side == "away" else InningHalf.BOTTOM
        slots = [[pid] for pid in self.starts[side]]
        came_as = {}
        for record in self.engine.sub_manager.substitution_history:
            pid = record.player_in_id
            if record.sub_type == SubstitutionType.PINCH_HITTER and record.half == half:
                slots[record.batting_order_slot].append(pid)
                came_as[pid] = "PH"
            elif (
                record.sub_type == SubstitutionType.PITCHING_CHANGE
                and record.half != half and pitcher_slot is not None
                and pid in team.batting_stats  # as give_slot_to_pitcher requires
            ):
                slots[pitcher_slot].append(pid)
                came_as[pid] = "P"
        rows = []
        for index, players in enumerate(slots):
            position = "P" if index == pitcher_slot else position_to_abbrev(
                team.lineup.slots[index].position)
            for turn, pid in enumerate(players):
                line = self.box.batting_line(pid, side)
                rows.append({
                    "slot": index,
                    "id": pid,
                    "name": full_name(team, pid),
                    "position": came_as[pid] if turn else position,
                    "active": pid == players[-1],
                    "sub": turn > 0,
                    "avg": season_batting(_recorded(team, pid))["avg"],
                    **{key: line.get(key, 0)
                       for key in ("AB", "R", "H", "RBI", "BB", "K", "HR", "SB", "CS")},
                })
        return rows

    def _pitchers(self, side: str) -> List[dict]:
        team = self.teams[side]
        fielding = InningHalf.BOTTOM if side == "away" else InningHalf.TOP
        used = [self.starters[side]] + [
            r.player_in_id for r in self.engine.sub_manager.substitution_history
            if r.sub_type == SubstitutionType.PITCHING_CHANGE and r.half == fielding
        ]
        rows = []
        for pid in used:
            line = self.box.pitching_line(pid, side)
            rows.append({
                "id": pid,
                "name": full_name(team, pid),
                "active": pid == used[-1],
                "IP": format_innings(line.get("outs", 0)),
                **{key: line.get(key, 0) for key in ("H", "R", "ER", "BB", "K")},
            })
        return rows

    def season_payload(self) -> dict:
        """The finished game in the shape ``record_user_game`` expects."""
        return {
            "away_score": self.state.away_score,
            "home_score": self.state.home_score,
            "away_workloads": self.workloads["away"],
            "home_workloads": self.workloads["home"],
            "away_batter_starts": self.starts["away"],
            "home_batter_starts": self.starts["home"],
            "box_score": self.box,
        }

    # --- Saving --------------------------------------------------------------

    def to_doc(self) -> dict:
        away, home = self.teams["away"], self.teams["home"]
        snapshot = GameSnapshot(
            config=GameConfig(
                away_ai=self.user_side != "away", home_ai=self.user_side != "home"
            ),
            away_ref=TeamRef(away.info.team_id, away.info.year),
            home_ref=TeamRef(home.info.team_id, home.info.year),
            away_lineup=away.lineup.to_dict(),
            home_lineup=home.lineup.to_dict(),
            game_state=self.state,
            substitutions=self.engine.sub_manager,
            box_score=self.box,
            rng=capture_rng(self.engine.sim.rng),
        )
        return {
            "version": DOC_VERSION,
            "snapshot": snapshot.to_dict(),
            "user_side": self.user_side,
            "log": self.log,
            "starts": self.starts,
            "starters": self.starters,
            "workloads": self.workloads,
            "counts": {
                "retired_in_a_row": self.retired_in_a_row,
                "half_hits": self.half_hits,
                "half_runs": self.half_runs,
                "half_errors": self.half_errors,
            },
            "real": self.real,
            "pitcher_slots": self.pitcher_slots,
            "pregame": self.pregame,
            "voice": self.voice,
            "reporter": self.reporter and self.reporter.to_doc(),
        }

    @classmethod
    def from_doc(
        cls,
        doc: dict,
        away: Team,
        home: Team,
        away_ctx: TeamManagerContext,
        home_ctx: TeamManagerContext,
        announcer: Optional[Announcer] = None,
        background: Optional[dict] = None,
    ) -> "WebGame":
        """Rebuild a saved game around freshly loaded teams."""
        if doc.get("version") != DOC_VERSION:
            raise Conflict("This game was saved by a different version of the app.")
        game = cls(
            away, home, away_ctx, home_ctx,
            user_side=doc["user_side"], announcer=announcer,
            voice=doc.get("voice"), background=background,
        )
        snapshot = GameSnapshot.from_dict(doc["snapshot"])
        away.lineup = Lineup.from_dict(snapshot.away_lineup, away.batting_stats)
        home.lineup = Lineup.from_dict(snapshot.home_lineup, home.batting_stats)
        game.engine = GameEngine(substitution_manager=snapshot.substitutions)
        restore_rng(game.engine.sim.rng, snapshot.rng)
        game.state = snapshot.game_state
        game.box = snapshot.box_score
        game.log = doc["log"]
        game.starts = doc["starts"]
        game.starters = doc["starters"]
        game.workloads = doc["workloads"]
        game.real = doc.get("real")
        game.pitcher_slots = doc.get("pitcher_slots") or game.pitcher_slots
        game.pregame = doc.get("pregame", False)
        for name, value in doc["counts"].items():
            setattr(game, name, value)
        if doc.get("reporter"):
            game.reporter.restore(doc["reporter"])
        elif len(game.log) > 1:
            game.reporter = None
        return game


def refs(doc: dict) -> Dict[str, TeamRef]:
    """Which two team-seasons a saved game needs."""
    snapshot = doc["snapshot"]
    return {side: TeamRef.from_dict(snapshot[f"{side}_ref"]) for side in SIDES}
