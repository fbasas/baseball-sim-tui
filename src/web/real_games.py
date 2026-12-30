"""Real games in the browser: how they are named, and playing one back.

``ReplayGame`` stands in for ``WebGame`` when a real game is replayed as it
happened: the same screen, log and saves, with every play read from Retrosheet
instead of simulated. A re-simulated real game is an ordinary ``WebGame``.
"""

import datetime
import re
from collections import Counter
from typing import Callable, Dict, List, Optional, Tuple

from src.data.retro_games import BATTING_SLOT, FIELD_POSITION
from src.game.historical import GameSummary, HistoricalGame, replay
from src.game.positions import Position
from src.web.announcer import TemplateAnnouncer, ordinal
from src.web.errors import Conflict
from src.web.game import DOC_VERSION, SIDES, format_average, format_innings, other

_OCCASIONS = {
    "worldseries": "World Series", "lcs": "League Championship Series",
    "divisionseries": "Division Series", "wildcard": "Wild card game",
    "allstar": "All-Star Game", "championship": "Championship series",
    "playoff": "Playoff", "exhibition": "Exhibition",
}
_POSITIONS = {
    **{int(p): p.abbreviation for p in Position}, 10: "DH", 11: "PH", 12: "PR",
}
_HITS = {"SINGLE", "DOUBLE", "TRIPLE", "HOME_RUN"}
_WALKS = {"WALK", "INTENTIONAL_WALK"}
_NOT_AT_BATS = _WALKS | {
    "HIT_BY_PITCH", "SACRIFICE_HIT", "SACRIFICE_FLY", "INTERFERENCE", "OTHER_PA",
}
_NOT_PLATE_APPEARANCES = {
    "NO_PLAY", "STOLEN_BASE", "CAUGHT_STEALING", "PICKOFF", "WILD_PITCH",
    "PASSED_BALL", "BALK", "DEFENSIVE_INDIFFERENCE", "FOUL_ERROR", "OTHER_ADVANCE",
}

DEDUCED = (
    "Retrosheet pieced this play-by-play together from box scores and newspaper "
    "stories, so some details may be wrong."
)

# (Retrosheet player id, "batting" or "pitching") -> his season line; {} if unknown
SeasonLine = Callable[[str, str], dict]


def long_date(yyyymmdd: int) -> str:
    year, month, day = yyyymmdd // 10000, yyyymmdd // 100 % 100, yyyymmdd % 100
    try:
        month_name = datetime.date(year, month, 1).strftime("%B")
    except ValueError:
        return str(year)  # Retrosheet doesn't know the day
    return f"{month_name} {day}, {year}" if day else f"{month_name} {year}"


def occasion(summary: GameSummary) -> str:
    """What sets this game apart, such as "World Series"; often nothing."""
    parts = [_OCCASIONS.get(summary.gametype, "")]
    if summary.number:
        parts.append(f"Game {summary.number} of a doubleheader")
    return ", ".join(part for part in parts if part)


def game_title(summary: GameSummary, names: Dict[str, str]) -> str:
    title = f"{names['away']} at {names['home']}, {long_date(summary.date)}"
    return f"{title}, game {summary.number}" if summary.number else title


def real_result(game: HistoricalGame, names: Dict[str, str]) -> str:
    """How it really ended, to set beside a re-simulation."""
    summary = game.summary
    score = {"away": summary.vis_runs, "home": summary.home_runs}
    if None in score.values():
        return ""
    first = "away" if score["away"] > score["home"] else "home"
    innings = game.plays[-1]["inning"] if game.plays else 9
    extra = f" in {innings} innings" if innings > 9 else ""
    if summary.forfeit_to is not None:
        return (
            f"The real game was forfeited to the {names[SIDES[summary.forfeit_to]]}, with "
            f"the score {names[first]} {score[first]}, {names[other(first)]} {score[other(first)]}."
        )
    return (
        f"In the real game it was {names[first]} {score[first]}, "
        f"{names[other(first)]} {score[other(first)]}{extra}."
    )


def about_real_game(game: HistoricalGame, names: Dict[str, str]) -> dict:
    """What a re-simulation (``WebGame.real``) remembers of the real game."""
    return {
        "gid": game.summary.gid,
        "title": game_title(game.summary, names),
        "date": long_date(game.summary.date),
        "result": real_result(game, names),
    }


class ReplayGame:
    """A real game, stopped after its first ``played`` plays."""

    user_side = None
    voice = None
    can_announce = False

    def __init__(
        self, game: HistoricalGame, names: Dict[str, str],
        season_line: SeasonLine, played: int = 0,
    ) -> None:
        self._game = game
        self._names = names
        self._season_line = season_line
        self._announcer = TemplateAnnouncer()
        self._who = {key: player.name for key, player in game.players.items()}
        # The stored row knows players by key; the GamePlay knows the words.
        # list() first, so that a game without plays is refused.
        self._plays = list(zip(game.plays, list(replay(game))))
        self._played = 0
        self.log: List[dict] = []
        self.new_calls: list = []  # the AI announcer doesn't call real games
        # Log entry -> the screen after it, as in ``WebGame``. The last line's is
        # the view, so new players and the next inning wait until they are told.
        self.boards: Dict[int, dict] = {}
        self._board_told: Optional[dict] = None
        self._following = False

        # Counts as of now. A "side" is "away" or "home" throughout.
        self._batting: Dict[Tuple[str, int], Counter] = {}
        self._pitching: Dict[Tuple[str, int], Counter] = {}
        self._innings: Dict[str, List[int]] = {side: [] for side in SIDES}
        self._hits, self._errors = Counter(), Counter()
        self._half = Counter()
        self._order: Dict[str, Dict[int, List[Tuple[int, str]]]] = {s: {} for s in SIDES}
        self._arms: Dict[str, List[int]] = {side: [] for side in SIDES}
        self._mound: Dict[str, Optional[int]] = {side: None for side in SIDES}
        self._changes = iter(game.changes)
        self._next_change = next(self._changes, None)

        self._take_the_field(0)
        starters = [p.name if p else "an unknown pitcher" for p in game.starting_pitchers]
        when = ", ".join(filter(None, [occasion(self.summary), long_date(self.summary.date)]))
        self._say(
            "opening",
            f"Hello again, everybody. {when}: it's the {names['away']} visiting the "
            f"{names['home']}. {starters[0]} goes for the visitors, {starters[1]} "
            "for the home side.",
        )
        self._start_play()
        while self._played < min(played, len(self._plays)):
            self._play_one()

    # --- Reading the state ---------------------------------------------------

    @property
    def summary(self) -> GameSummary:
        return self._game.summary

    @property
    def label(self) -> str:
        return game_title(self.summary, self._names)

    @property
    def finished(self) -> bool:
        return self._played >= len(self._plays)

    def _now(self):
        """The play about to happen or, once it is over, the last one."""
        return self._plays[min(self._played, len(self._plays) - 1)]

    @property
    def _score(self) -> Dict[str, int]:
        return {side: sum(self._innings[side]) for side in SIDES}

    def _say(self, kind: str, text: str, tone: str = "", **facts) -> None:
        play = self._now()[1]
        self.log.append({
            "type": kind, "text": text, "tone": tone,
            "inning": play.inning, "half": play.half, "outs": play.outs_before,
            "score": list(self._score.values()), "facts": facts,
            # These lines are short, so the news waits for the last word.
            "told": len(text.split()),
        })
        if self._following:
            self.boards[len(self.log) - 1] = self._board_told

    # --- Playing -------------------------------------------------------------

    def advance(self, until: str = "play") -> None:
        if self.finished:
            raise Conflict("This game is over.")
        start = self._half_now()
        self._following = until == "play"
        while True:
            self._play_one()
            if self.finished or until == "play":
                return
            if until == "half" and self._half_now() != start:
                return

    def _half_now(self) -> Tuple[int, str]:
        play = self._now()[1]
        return play.inning, play.half

    def _play_one(self) -> None:
        """One play, and any plays before it that are only bookkeeping."""
        while True:
            row, play = self._now()
            self._count(row, play)
            if self._following:
                self._board_told = self._board(play.outs_after, play.bases_after)
            quiet = play.outcome == "NO_PLAY" and not play.runs
            if not quiet:
                tone = (
                    "homer" if play.outcome == "HOME_RUN" else "run" if play.runs
                    else "hit" if play.outcome in _HITS else ""
                )
                self._say(
                    "play", play.description, tone, outcome=play.outcome,
                    batter=play.batter, pitcher=play.pitcher, runs=play.runs,
                    scored=list(play.scorers),
                )
            self._played += 1
            if self.finished:
                return self._finish()
            self._start_play()
            if not quiet:
                return

    def _start_play(self) -> None:
        """Turn the inning over and announce new players, ahead of a play."""
        row, play = self._now()
        if self._played:
            last = self._plays[self._played - 1][1]
            if (last.inning, last.half) != (play.inning, play.half):
                self._end_half(last)
        side = SIDES[play.batting_side]
        while len(self._innings[side]) < play.inning:
            self._innings[side].append(0)
        if not self._half:
            # An extra inning may start with a runner on base.
            self._half["on"] = sum(name is not None for name in play.bases_before)
        self._take_the_field(row["seq"])
        for text in play.substitutions:
            self._say("change", text)

    def _take_the_field(self, seq: int) -> None:
        """Apply the lineup changes in force from play ``seq`` on."""
        while self._next_change is not None and self._next_change["seq"] <= seq:
            row, self._next_change = self._next_change, next(self._changes, None)
            side, player = SIDES[row["side"]], row["player"]
            if row["kind"] == BATTING_SLOT:
                slot = self._order[side].setdefault(row["idx"], [])
                if player not in [pid for pid, _ in slot]:
                    slot.append((player, self._position(side, row)))
            elif row["kind"] == FIELD_POSITION and row["idx"] == Position.PITCHER:
                self._mound[side] = player
                if player not in self._arms[side]:  # he may be coming back
                    self._arms[side].append(player)

    def _position(self, side: str, row) -> str:
        """His position; a starter's comes corrected from the lineup."""
        code = row["pos"]
        if row["seq"] == 0:
            entries = self._game.lineups[SIDES.index(side)]
            code = next((e.position for e in entries if e.slot == row["idx"]), code)
        return _POSITIONS.get(code, "")

    def _count(self, row, play) -> None:
        """Add one play to the box score."""
        side = SIDES[play.batting_side]
        field, outcome = other(side), play.outcome
        batter = self._batting.setdefault((side, row["batter"]), Counter())
        pitcher = self._pitching.setdefault((field, row["pitcher"]), Counter())
        if outcome not in _NOT_PLATE_APPEARANCES:
            pitcher["faced"] += 1
            self._half["on"] += 1
            batter["AB"] += outcome not in _NOT_AT_BATS
            for line in (batter, pitcher):
                line["H"] += outcome in _HITS
                line["BB"] += outcome in _WALKS
                line["K"] += outcome == "STRIKEOUT"
        batter["RBI"] += play.rbi
        for key, clause in (("SB", r"\bSB([23H])"), ("CS", r"\b(?:PO)?CS([23H])")):
            for base in re.findall(clause, play.event or ""):
                runner = row[{"2": "r1", "3": "r2", "H": "r3"}[base]]
                if runner:
                    self._batting.setdefault((side, runner), Counter())[key] += 1
        pitcher["outs"] += play.outs_after - play.outs_before
        charged = dict(
            map(int, item.split(":")) for item in (row["charged"] or "").split()
        )
        for bit, runner in (
            (1, row["batter"]), (2, row["r1"]), (4, row["r2"]), (8, row["r3"]),
        ):
            if row["scored"] & bit:
                self._batting.setdefault((side, runner), Counter())["R"] += 1
                arm = charged.get(bit, row["pitcher"])
                self._pitching.setdefault((field, arm), Counter())["R"] += 1
        errors = len(re.findall(r"E\d", play.event or ""))
        self._innings[side][play.inning - 1] += play.runs
        self._hits[side] += outcome in _HITS
        self._errors[field] += errors
        self._half["on"] -= play.runs + play.outs_after - play.outs_before
        self._half["runs"] += play.runs
        self._half["hits"] += outcome in _HITS
        self._half["errors"] += errors

    def _end_half(self, last) -> None:
        score = self._score
        facts = {
            "inning": last.inning, "half": last.half,
            "team": self._names[SIDES[last.batting_side]],
            "runs": self._half["runs"], "hits": self._half["hits"],
            "errors": self._half["errors"], "left_on": max(0, self._half["on"]),
            "away": self._names["away"], "home": self._names["home"],
            "away_score": score["away"], "home_score": score["home"],
        }
        self._say("half", self._announcer.half_over(facts), **facts)
        self._half = Counter()

    def _finish(self) -> None:
        score, innings = self._score, self._now()[1].inning
        if self.summary.forfeit_to is not None:
            text = (
                "And that's where it ends. The game is forfeited to the "
                f"{self._names[SIDES[self.summary.forfeit_to]]}, with the score "
                f"{self._names['away']} {score['away']}, "
                f"{self._names['home']} {score['home']}."
            )
        elif score["away"] == score["home"]:
            text = (
                f"And that's where it ends, all even in the {ordinal(innings)}: "
                f"{self._names['away']} {score['away']}, "
                f"{self._names['home']} {score['home']}."
            )
        else:
            winner = max(SIDES, key=score.get)
            text = self._announcer.final({
                "winner": self._names[winner], "winner_score": score[winner],
                "loser": self._names[other(winner)],
                "loser_score": score[other(winner)], "innings": innings,
            })
        self._say("final", text)

    # --- What a listener can't do here ----------------------------------------

    def set_voice(self, voice: Optional[str], background: Optional[dict] = None) -> None:
        if voice:
            raise Conflict("The AI announcer can't call a replay of a real game yet.")

    def substitute(
        self, player_in: str, replaces: Optional[str] = None, kind: Optional[str] = None
    ) -> None:
        raise Conflict("This game is being replayed as it happened.")

    def play_ball(self, starter=None, order=None) -> None:
        raise Conflict("This game is being replayed as it happened.")

    def steal(self, runner: str, base: str) -> None:
        raise Conflict("This game is being replayed as it happened.")

    # --- What the browser sees -------------------------------------------------

    def view(self, since: int = 0) -> dict:
        """The same shape as ``WebGame.view``."""
        play = self._now()[1]
        return {
            **self._board(play.outs_before, play.bases_before),
            "label": self.label,
            "real": {
                "gid": self.summary.gid, "replay": True, "result": "",
                "caution": DEDUCED if self.summary.pbp == "deduced" else "",
            },
            "user_side": None,
            "voice": None,
            "can_announce": False,
            "needs_pitcher": False,
            "options": {"kind": None, "players": [], "replaces": None},
            "log": self.log[since:],
            "log_size": len(self.log),
        }

    def _board(self, outs: int, bases: Tuple[Optional[str], ...]) -> dict:
        row, play = self._now()
        side = SIDES[play.batting_side]
        return {
            "finished": self.finished,
            "inning": play.inning,
            "half": play.half,
            "batting": side,
            "outs": outs,
            "bases": list(bases),
            "at_bat": None if self.finished else {
                "batter": self._batter_up(side, row["batter"]),
                "pitcher": self._pitcher_now(other(side), row["pitcher"]),
            },
            "teams": {s: self._team_view(s) for s in SIDES},
        }

    def _batter_up(self, side: str, key: int) -> dict:
        line = self._batting.get((side, key), Counter())
        return {
            "id": key, "name": self._who[key], "today": f"{line['H']}-{line['AB']}",
            **self._season_line(self._game.players[key].retro_id, "batting"),
        }

    def _pitcher_now(self, side: str, key: int) -> dict:
        return {
            "id": key, "name": self._who[key],
            "faced": self._pitching.get((side, key), Counter())["faced"],
            "condition": None, "near_limit": False,
            **self._season_line(self._game.players[key].retro_id, "pitching"),
        }

    def _linescore(self, side: str) -> List[Optional[int]]:
        innings: List[Optional[int]] = list(self._innings[side])
        if self.finished and len(innings) < len(self._innings[other(side)]):
            innings.append(None)  # didn't need its last turn
        return innings

    def _team_view(self, side: str) -> dict:
        summary, row = self.summary, self._now()[0]
        order = self._order[side]
        return {
            "name": self._names[side],
            "year": summary.season,
            "team_id": summary.vis_team if side == "away" else summary.home_team,
            "runs": self._score[side],
            "hits": self._hits[side],
            "errors": self._errors[side],
            "innings": self._linescore(side),
            "up": next(
                (slot for slot, men in order.items() if men[-1][0] == row["batter"]), None
            ),
            "batters": [
                self._batter_row(side, slot, turn, men)
                for slot, men in sorted(order.items()) for turn in range(len(men))
            ],
            "pitchers": [self._pitcher_row(side, key) for key in self._arms[side]],
        }

    def _batter_row(self, side: str, slot: int, turn: int, men: list) -> dict:
        key, position = men[turn]
        line = self._batting.get((side, key), Counter())
        return {
            "slot": slot, "id": key, "name": self._who[key], "position": position,
            "active": turn == len(men) - 1, "sub": turn > 0,
            "avg": format_average(line["H"], line["AB"]),
            **{name: line[name] for name in ("AB", "R", "H", "RBI", "BB", "K", "SB", "CS")},
        }

    def _pitcher_row(self, side: str, key: int) -> dict:
        line = self._pitching.get((side, key), Counter())
        return {
            "id": key, "name": self._who[key], "active": key == self._mound[side],
            "IP": format_innings(line["outs"]),
            **{name: line[name] for name in ("H", "R", "BB", "K")},
        }

    # --- Saving --------------------------------------------------------------

    def to_doc(self) -> dict:
        """Only the place in the game: the plays are in the Retrosheet file."""
        return {
            "version": DOC_VERSION, "kind": "replay",
            "gid": self.summary.gid, "played": self._played,
        }
