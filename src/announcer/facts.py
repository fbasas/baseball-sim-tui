"""Turns simulated plays into *moments*: the facts an announcer may use.

A moment is a JSON-friendly dict, so a whole game can be saved and announced
later (or by several models) without the simulator or the database. ``kind`` is
one of ``intro``, ``play``, ``steal``, ``substitution`` or ``signoff``.

The current engine sometimes records an outcome its own runners contradict: a
sacrifice fly that scores nobody, a double play that leaves the runner on
first, an error whose batter is not on base. ``describe_play`` words those from
what the game state shows and adds a ``careful`` instruction. Once the engine
moves runners properly, those branches stop triggering.
"""

import re
import sqlite3
from collections import Counter
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from src.game.engine import check_game_complete
from src.game.state import GameState, InningHalf
from src.game.team import Team
from src.simulation.engine import AtBatResult
from src.simulation.outcomes import AtBatOutcome as O
from src.simulation.steals import StealResult

if TYPE_CHECKING:
    from src.game.autoplay import SimulatedPlay, SimulatedSteal

Moment = Dict[str, Any]
_Key = Tuple[str, str]  # (side, player id)

_BASES = ("first", "second", "third")

_PLAIN = {
    O.STRIKEOUT_SWINGING: "{b} struck out swinging.",
    O.STRIKEOUT_LOOKING: "{b} struck out looking, on a called third strike.",
    O.WALK: "{b} walked.",
    O.HIT_BY_PITCH: "{b} was hit by the pitch.",
    O.SINGLE: "{b} singled to the outfield.",
    O.INFIELD_SINGLE: "{b} beat out an infield single.",
    O.DOUBLE: "{b} doubled.",
    O.TRIPLE: "{b} tripled.",
    O.HOME_RUN: "{b} hit a home run.",
    O.GROUNDOUT: "{b} grounded out.",
    O.FLYOUT: "{b} flied out.",
    O.LINEOUT: "{b} lined out.",
    O.POPUP: "{b} popped out.",
    O.FOUL_OUT: "{b} fouled out: a foul ball, caught.",
}

# Past-tense words for "earlier today" lines.
_SHORT = {
    O.STRIKEOUT_SWINGING: "struck out swinging",
    O.STRIKEOUT_LOOKING: "struck out looking",
    O.WALK: "walked", O.HIT_BY_PITCH: "was hit by a pitch",
    O.SINGLE: "singled", O.INFIELD_SINGLE: "beat out an infield single",
    O.DOUBLE: "doubled", O.TRIPLE: "tripled", O.HOME_RUN: "homered",
    O.GROUNDOUT: "grounded out", O.FLYOUT: "flied out", O.LINEOUT: "lined out",
    O.POPUP: "popped out", O.FOUL_OUT: "fouled out",
    O.REACHED_ON_ERROR: "put a ball in play that was misplayed for an error",
    O.GIDP: "grounded into a double play", O.SACRIFICE_FLY: "hit a sacrifice fly",
    O.SACRIFICE_HIT: "laid down a sacrifice bunt", O.FIELD_CHOICE: "hit into a fielder's choice",
}


def ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def innings(outs: int) -> str:
    whole, part = divmod(outs, 3)
    if not part:
        return f"{whole} inning{'' if whole == 1 else 's'}"
    return f"{whole} and {part}/3 innings" if whole else f"{part}/3 of an inning"


def count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def describe_play(
    outcome: O,
    batter: str,
    batter_on_base: bool,
    outs_before: int,
    outs_after: int,
    runs: int,
    runners_moved: bool,
) -> Tuple[str, str, Optional[str]]:
    """Return (call_as, sentence, careful) for one play.

    ``call_as`` is the outcome name the announcer should use. It differs from
    the engine's when the engine's own state rules that outcome out.
    """
    b = batter
    outs = outs_after - outs_before
    over = outs_after >= 3
    if outcome in _PLAIN:
        return outcome.name, _PLAIN[outcome].format(b=b), None

    if outcome is O.SACRIFICE_FLY:
        if runs:
            return outcome.name, f"{b} hit a sacrifice fly, caught for the out.", None
        return "FLYOUT", f"{b} flied out.", "No runner tagged up, moved or scored."

    if outcome is O.SACRIFICE_HIT:
        if runners_moved:
            return outcome.name, f"{b} was out on a sacrifice bunt that moved the runners up.", None
        return "GROUNDOUT", f"{b} bunted into an out.", "No runner moved."

    if outcome is O.GIDP:
        if outs < 2:
            return "GROUNDOUT", f"{b} grounded out to end the inning.", None
        careful = None
        if not over and not runners_moved:
            careful = (
                "Do not say which runner was put out. The runners listed as on "
                "base afterwards are correct."
            )
        return outcome.name, f"{b} grounded into a double play. Two outs on the play.", careful

    if outcome is O.FIELD_CHOICE:
        if batter_on_base:
            return outcome.name, f"{b} reached on a fielder's choice; a runner was put out.", None
        return (
            "GROUNDOUT", f"{b} grounded out.",
            None if over else "One out was made and the runners did not move.",
        )

    if outcome is O.REACHED_ON_ERROR:
        if batter_on_base:
            return outcome.name, f"{b} reached on an error.", None
        return (
            outcome.name, f"{b} put the ball in play and the defense made an error. No out was recorded.",
            f"Say it was an error, but do not say {b} is on base or where {b} ended up.",
        )
    return outcome.name, f"{b}: {outcome.name.replace('_', ' ').lower()}.", None


class _Names:
    """What to call each player: the last name, or the full name when anyone
    else on either roster shares the last name."""

    def __init__(self, *teams: Team):
        self._full: Dict[str, str] = {}
        self._last: Dict[str, str] = {}
        for team in teams:
            for p in team.roster:
                self._full[p.player_id] = f"{p.name_first or ''} {p.name_last}".strip()
                self._last[p.player_id] = p.name_last
        self._shared = {n for n, k in Counter(self._last.values()).items() if k > 1}

    def __call__(self, pid: str) -> str:
        last = self.last(pid)
        return self.full(pid) if last in self._shared else last

    def last(self, pid: str) -> str:
        return self._last.get(pid, pid)

    def full(self, pid: str) -> str:
        return self._full.get(pid, pid)


def _labels(away: Team, home: Team) -> Dict[str, str]:
    """Team names, told apart when one club meets itself."""
    a, h = away.info, home.info
    if a.team_name != h.team_name:
        return {"away": a.team_name, "home": h.team_name}
    if a.year != h.year:
        return {"away": f"{a.year} {a.team_name}", "home": f"{h.year} {h.team_name}"}
    return {"away": f"visiting {a.team_name}", "home": f"home {h.team_name}"}


def load_background(conn: sqlite3.Connection, away: Team, home: Team) -> Dict[str, Dict[str, str]]:
    """Read birthplaces, debuts, records and parks from the Lahman database."""
    players: Dict[str, str] = {}
    teams: Dict[str, str] = {}
    for side, team in (("away", away), ("home", home)):
        row = conn.execute(
            "SELECT W, L, park FROM Teams WHERE teamID = ? AND yearID = ?",
            (team.info.team_id, team.info.year),
        ).fetchone()
        if row:
            teams[side] = f"{row[0]} wins and {row[1]} losses that season"
            if side == "home" and row[2]:
                # Lahman numbers rebuilt parks: "Yankee Stadium I".
                teams["park"] = re.sub(r" I+$", "", row[2])
        for p in team.roster:
            row = conn.execute(
                "SELECT birthCity, birthState, birthCountry, birthYear, debut "
                "FROM People WHERE playerID = ?", (p.player_id,),
            ).fetchone()
            if not row:
                continue
            city, state, country, born, debut = row
            where = state if country in ("USA", "US") else country
            bits = []
            if city and where:
                bits.append(f"from {city}, {where}")
            if born:
                bits.append(f"age {team.info.year - int(born)}")
            if debut:
                bits.append(f"first big-league game in {str(debut)[:4]}")
            players[p.player_id] = ", ".join(bits)
    return {"players": players, "teams": teams}


class GameReporter:
    """Watches one game and records its moments, in order, in ``moments``.

    Drive it with ``start``, ``play``, ``steal``, ``substitution`` and ``finish``.
    Each returns the new moment so a live game can announce it straight away. For a
    headless game, pass ``on_play`` and ``on_steal`` to ``play_ai_game`` and call
    ``finish`` after.
    """

    def __init__(self, away: Team, home: Team, background: Optional[dict] = None):
        self.away, self.home = away, home
        self.background = background or {"players": {}, "teams": {}}
        self._names = _Names(away, home)
        self.moments: List[Moment] = []
        self._labels = _labels(away, home)
        # Keyed by (side, player): one man can be on both teams, in two seasons.
        self._log: Dict[_Key, List[str]] = {}       # batter -> results so far
        self._bat: Dict[_Key, Dict[str, int]] = {}
        self._pit: Dict[_Key, Dict[str, int]] = {}
        self._hits = {"away": 0, "home": 0}
        self._errors = {"away": 0, "home": 0}
        self._half = (0, "")
        self._half_runs = self._half_hits = 0
        self._last: Optional[GameState] = None
        self._up: Optional[_Key] = None  # the man at bat, once a moment has brought him up

    # -- helpers ----------------------------------------------------------

    def _teams(self) -> List[str]:
        return [self._labels["away"], self._labels["home"]]

    def _who(self, who: _Key) -> str:
        return f"{self._names(who[1])} ({self._labels[who[0]]})"

    def _bats(self, team: Team, pid: str) -> str:
        p = team.get_player(pid)
        s = (team.recorded_batting or team.batting_stats).get(pid)
        bits = []
        if p and p.bats:
            bits.append({"L": "bats left", "R": "bats right", "B": "switch-hitter"}.get(p.bats, ""))
        if s and s.at_bats:
            bits.append(
                f"{s.year}: {s.hits / s.at_bats:.3f}".replace(": 0.", ": .")
                + f", {s.home_runs} HR, {s.rbi} RBI, {s.stolen_bases} SB in {s.games} games"
            )
        bits.append(self.background["players"].get(pid, ""))
        return "; ".join(b for b in bits if b)

    def _pitches(self, team: Team, pid: str) -> str:
        p, s = team.get_player(pid), team.pitching_stats.get(pid)
        bits = []
        if p and p.throws:
            bits.append({"L": "left-hander", "R": "right-hander"}.get(p.throws, ""))
        if s and s.ip_outs:
            line = (
                f"{s.year}: {s.wins} wins, {s.losses} losses, "
                f"{s.earned_runs * 27 / s.ip_outs:.2f} ERA, {s.strikeouts} strikeouts, "
                f"{s.walks_allowed} walks in {s.ip_outs // 3} innings"
            )
            bits.append(line + (f", {count(s.saves, 'save')}" if s.saves else ""))
        bits.append(self.background["players"].get(pid, ""))
        return "; ".join(b for b in bits if b)

    def _bases(self, state: GameState) -> List[Optional[str]]:
        b = state.base_state
        return [self._names(r) if r else None for r in (b.first, b.second, b.third)]

    def _batter(self, who: _Key) -> Dict[str, int]:
        return self._bat.setdefault(who, dict.fromkeys(("AB", "H", "HR", "RBI", "BB", "SB"), 0))

    def _fielder_id(self, team: Team, position: Optional[str], pitcher_id: str) -> Optional[str]:
        """Who is playing ``position`` (an abbreviation such as "SS")."""
        if position == "P":
            return pitcher_id
        for slot in team.lineup.slots:
            if position and getattr(slot.position, "abbreviation", None) == position:
                return slot.player_id
        return None

    @staticmethod
    def _next_batter(team: Team, batter_id: str) -> Optional[str]:
        order = [slot.player_id for slot in team.lineup.slots] if team.lineup else []
        return order[(order.index(batter_id) + 1) % len(order)] if batter_id in order else None

    def _today(self, who: _Key) -> str:
        b = self._bat[who]
        text = f"{b['H']} for {b['AB']}"
        for key, word in (("HR", "home run"), ("RBI", "run batted in"), ("BB", "walk"),
                          ("SB", "stolen base")):
            if b.get(key):  # a game saved before there were steals has no SB
                plural = "runs batted in" if key == "RBI" else word + "s"
                text += f", {b[key]} {word if b[key] == 1 else plural}"
        return text

    def _pitcher_line(self, who: _Key) -> str:
        p = self._pit[who]
        return (
            f"{innings(p['outs'])}, {count(p['H'], 'hit')}, {count(p['R'], 'run')}, "
            f"{count(p['BB'], 'walk')}, {count(p['K'], 'strikeout')}"
        )

    def _pitcher(self, who: _Key) -> Dict[str, int]:
        return self._pit.setdefault(who, dict.fromkeys(("outs", "H", "R", "BB", "K", "row"), 0))

    # -- saving -----------------------------------------------------------

    def to_doc(self) -> dict:
        """What the reporter has counted so far, for a game saved mid-way.
        ``moments``, the teams and the background are not included."""
        def flat(counts: Dict[_Key, Any]) -> List[list]:
            return [[*key, value] for key, value in counts.items()]
        return {
            "log": flat(self._log), "bat": flat(self._bat), "pit": flat(self._pit),
            "hits": self._hits, "errors": self._errors,
            "half": [*self._half, self._half_runs, self._half_hits],
            "up": self._up,
        }

    def restore(self, doc: dict) -> None:
        for name in ("log", "bat", "pit"):
            setattr(self, f"_{name}", {(side, pid): value for side, pid, value in doc[name]})
        self._hits, self._errors = doc["hits"], doc["errors"]
        inning, side, self._half_runs, self._half_hits = doc["half"]
        self._half = (inning, side)
        up = doc.get("up")
        self._up = tuple(up) if up else None

    def _add(self, moment: Moment) -> Moment:
        self.moments.append(moment)
        return moment

    # -- events -----------------------------------------------------------

    def start(self, state: GameState) -> Moment:
        """The opening. If plays were already made, it hands the announcer the
        game as it stands."""
        cast = {}
        for side, team, starter in (
            ("away", self.away, state.away_pitcher_id or self.away.lineup.starting_pitcher_id),
            ("home", self.home, state.home_pitcher_id or self.home.lineup.starting_pitcher_id),
        ):
            order, people = [], []  # people: (last name, line), for the checker
            for i, slot in enumerate(team.lineup.slots, 1):
                pid = slot.player_id
                # The engine has no batting pitcher: it lists him as the DH.
                pos = "P" if pid == starter else getattr(slot.position, "abbreviation", "DH")
                order.append(f"{i}. {self._names.full(pid)}, {pos}; {self._bats(team, pid)}")
                people.append([self._names.last(pid), order[-1]])
            starting = f"{self._names.full(starter)}; {self._pitches(team, starter)}"
            people.append([self._names.last(starter), starting])
            cast[side] = {
                "team": team.info.team_name, "year": team.info.year,
                "record": self.background["teams"].get(side, ""),
                "lineup": order, "starter": starting, "people": people,
            }
        self._up = None  # a voice that joins mid-turn has to bring the batter up itself
        moment = {
            "kind": "intro", "weight": "notable", "cast": cast,
            "park": self.background["teams"].get("park", ""),
        }
        if self._bat:
            top = state.half == InningHalf.TOP
            batter = (self.away if top else self.home).lineup.get_batter(
                state.current_batting_index).player_id
            moment["joining"] = {
                "batter": self._names(batter), "batter_last": self._names.last(batter),
                "inning": state.inning, "half": state.half.name.lower(),
                "outs": state.outs, "bases": self._bases(state),
                "teams": self._teams(), "score": [state.away_score, state.home_score],
                "batters": [f"{self._who(w)}: {self._today(w)}" for w in self._bat],
                "pitchers": [f"{self._who(w)}: {self._pitcher_line(w)}" for w in self._pit],
            }
        return self._add(moment)

    def on_play(self, play: "SimulatedPlay") -> None:
        """Listener for ``play_ai_game``: records any manager moves, then the play."""
        self._catch_up(play)
        self.play(play.before, play.at_bat, play.after, play.batter_id, play.pitcher_id, play.rbi)

    def on_steal(self, event: "SimulatedSteal") -> None:
        """Listener for ``play_ai_game``, as :meth:`on_play`."""
        self._catch_up(event)
        self.steal(event.before, event.steal, event.after, event.batter_id, event.pitcher_id)

    def _catch_up(self, event) -> None:
        if not self.moments:
            self.start(event.before)
        for d in event.decisions:
            self.substitution(event.before, d.kind, d.player_out, d.player_in)

    def substitution(self, state: GameState, kind: str, player_out: str, player_in: str) -> Moment:
        """``kind`` is ``pitching_change`` or ``pinch_hit``."""
        top = state.half is InningHalf.TOP
        pitching = kind == "pitching_change"
        side = "home" if top == pitching else "away"
        team = self.home if side == "home" else self.away
        leaving = (side, player_out)
        moment = {
            "kind": "substitution", "sub": kind, "weight": "notable",
            "team": self._labels[side],
            "inning": state.inning, "half": state.half.name.lower(),
            "out": self._names(player_out),
            "in": self._names(player_in),
            "in_last": self._names.last(player_in),
            "in_full": self._names.full(player_in),
            "about": (self._pitches if pitching else self._bats)(team, player_in),
            "outs": state.outs, "bases": self._bases(state),
            "score": [state.away_score, state.home_score],
            "teams": self._teams(),
        }
        if pitching:
            self._pitcher(leaving)
            moment["out_line"] = self._pitcher_line(leaving)
        elif leaving in self._bat:
            moment["out_line"] = self._today(leaving)
        if not pitching:
            self._up = (side, player_in)
        return self._add(moment)

    def play(
        self, before: GameState, result: AtBatResult, after: GameState,
        batter_id: str, pitcher_id: str, rbi: Optional[int] = None,
    ) -> Moment:
        """Record one plate appearance. ``rbi`` defaults to the runs scored.

        ``after`` must be the state right after the play, before the half
        inning turns over.
        """
        self._last = after
        top = before.half is InningHalf.TOP
        side, other = ("away", "home") if top else ("home", "away")
        half = (before.inning, side)
        first_of_half = half != self._half
        if first_of_half:
            self._half, self._half_runs, self._half_hits = half, 0, 0

        batter, pitcher = self._names(batter_id), self._names(pitcher_id)
        bat_key, pit_key = (side, batter_id), (other, pitcher_id)
        new_batter, self._up = self._up != bat_key, None
        bases_before, bases_after = self._bases(before), self._bases(after)
        over = after.outs >= 3
        game_over = check_game_complete(after)
        runs = result.runs_scored
        call_as, sentence, careful = describe_play(
            result.outcome, batter, batter in bases_after, before.outs, after.outs,
            runs, bases_before != bases_after,
        )

        earlier = list(self._log.get(bat_key, []))
        bat = self._batter(bat_key)
        batter_before = [bat["H"], bat["AB"]]
        pit = self._pitcher(pit_key)
        streak = pit["row"]
        outcome = result.outcome
        if outcome not in (O.WALK, O.HIT_BY_PITCH, O.SACRIFICE_FLY, O.SACRIFICE_HIT):
            bat["AB"] += 1
        bat["RBI"] += runs if rbi is None else rbi
        bat["BB"] += outcome is O.WALK
        bat["HR"] += outcome is O.HOME_RUN
        outs_made = after.outs - before.outs
        pit["outs"] += outs_made
        pit["R"] += runs
        pit["BB"] += outcome is O.WALK
        pit["K"] += outcome.is_strikeout
        # "Retired in a row" counts batters, and only while nobody reaches.
        pit["row"] = streak + 1 if outs_made and batter not in bases_after else 0
        if outcome.is_hit:
            bat["H"] += 1
            pit["H"] += 1
            self._hits[side] += 1
            self._half_hits += 1
        self._errors[other] += outcome is O.REACHED_ON_ERROR
        self._half_runs += runs
        short = _SHORT.get(O[call_as], call_as.replace("_", " ").lower())
        self._log.setdefault(bat_key, []).append(f"{short} in the {ordinal(before.inning)}")

        team, opponent = self._labels[side], self._labels[other]
        scorers = result.advancement.runners_scored
        due = None if over or game_over else self._next_batter(self.away if top else self.home, batter_id)
        coming_up = [batter_id]
        while first_of_half and len(coming_up) < 3:
            then = self._next_batter(self.away if top else self.home, coming_up[-1])
            if not then or then in coming_up:
                break
            coming_up.append(then)
        involved = [*([due] if due else []), *coming_up, pitcher_id, *scorers, *(
            r for s in (before, after) for r in (s.base_state.first, s.base_state.second, s.base_state.third) if r)]
        bat_before, field_before = before.batting_team_score, before.fielding_team_score
        bat_after = bat_before + runs
        fielder = getattr(result, "fielder", None)
        fielder_id = self._fielder_id(self.home if top else self.away, fielder, pitcher_id)
        notes = []
        if earlier:
            notes.append(f"Earlier today {batter} " + ", ".join(earlier) + ".")
        if runs:
            if bat_before < field_before and bat_after == field_before:
                notes.append("That ties the game.")
            elif bat_before <= field_before < bat_after:
                notes.append(f"That puts {team} ahead.")
        if outcome.is_hit and self._hits[side] == 1:
            notes.append(f"First hit of the game for {team}.")
        elif not self._hits[side] and before.inning >= 5:
            notes.append(f"{team} still do not have a hit.")
        if pit["row"] >= 6:
            notes.append(f"{pitcher} has retired {pit['row']} in a row.")
        elif streak >= 6:
            notes.append(f"{pitcher} had retired {streak} in a row before this.")
        if bat["H"] >= 3 and outcome.is_hit:
            notes.append(f"Hit number {bat['H']} today for {batter}.")
        if outcome.is_strikeout and pit["K"] >= 5:
            notes.append(f"Strikeout number {pit['K']} for {pitcher}.")
        if over or game_over:
            left = sum(1 for b in bases_after if b)
            notes.append(
                f"{team} in the {ordinal(before.inning)}: {count(self._half_runs, 'run')}, "
                f"{count(self._half_hits, 'hit')}, {left} left on base."
            )

        margin = field_before - bat_before
        late_close = before.inning >= 7 and 0 <= margin <= 1 + before.base_state.count
        weight = "routine"
        if runs or outcome in (O.DOUBLE, O.TRIPLE, O.GIDP, O.REACHED_ON_ERROR) or pit["row"] >= 12 \
                or (before.base_state.count >= 2 and over):
            weight = "notable"
        if game_over or outcome is O.HOME_RUN or runs >= 2 or (runs and before.inning >= 7) \
                or (late_close and before.base_state.count and over):
            weight = "big"

        return self._add({
            "kind": "play", "weight": weight,
            "inning": before.inning, "half": before.half.name.lower(),
            "first_of_half": first_of_half, "new_batter": new_batter,
            "batting_team": team, "fielding_team": opponent,
            "teams": self._teams(),
            "batter": batter, "pitcher": pitcher,
            "batter_last": self._names.last(batter_id), "pitcher_last": self._names.last(pitcher_id),
            "last_names": {self._names(p): self._names.last(p) for p in involved},
            "outcome": call_as, "engine_outcome": outcome.name,
            "what": sentence, "careful": careful,
            "runs": runs,
            "scored": [self._names(r) for r in scorers],
            "due": self._names(due) if due else None,
            "coming_up": [self._names(p) for p in coming_up] if first_of_half else [],
            "outs_before": before.outs, "outs_after": after.outs,
            "bases_before": bases_before, "bases_after": bases_after,
            "score_before": [before.away_score, before.home_score],
            "score_after": [after.away_score, after.home_score],
            "hit_location": getattr(result, "hit_location", None),
            "fielder": fielder,
            "earlier": earlier,
            "fielder_name": self._names(fielder_id) if fielder_id else None,
            "fielder_last": self._names.last(fielder_id) if fielder_id else None,
            "batter_before": batter_before,
            "batter_today": self._today(bat_key),
            "pitcher_today": self._pitcher_line(pit_key),
            "notes": notes, "half_over": over, "game_over": game_over,
        })

    def steal(
        self, before: GameState, result: StealResult, after: GameState,
        batter_id: str, pitcher_id: str,
    ) -> Moment:
        """Record an attempted steal, made while ``batter_id`` was at the plate."""
        self._last = after
        top = before.half is InningHalf.TOP
        side, other = ("away", "home") if top else ("home", "away")
        runner_id, base, safe = result.runner_id, result.chance.base_name, result.is_safe
        runner, batter, pitcher = map(self._names, (runner_id, batter_id, pitcher_id))
        catcher_id = self._fielder_id(self.home if top else self.away, "C", pitcher_id)
        over, game_over = after.outs >= 3, check_game_complete(after)
        at_bat = (side, batter_id)
        new_batter, self._up = self._up != at_bat, None if over else at_bat

        line, pit = self._batter((side, runner_id)), self._pitcher((other, pitcher_id))
        line["SB"] = line.get("SB", 0) + safe
        pit["outs"] += after.outs - before.outs
        notes = []
        if safe and line["SB"] > 1:
            notes.append(f"Stolen base number {line['SB']} today for {runner}.")
        if over:
            left = after.base_state.count
            notes.append(
                f"{self._labels[side]} in the {ordinal(before.inning)}: {count(self._half_runs, 'run')}, "
                f"{count(self._half_hits, 'hit')}, {left} left on base."
            )
        margin = before.fielding_team_score - before.batting_team_score
        late_close = before.inning >= 7 and abs(margin) <= 1
        involved = [runner_id, batter_id, pitcher_id, *([catcher_id] if catcher_id else []),
                    *before.base_state.get_runner_ids()]
        return self._add({
            "kind": "steal", "weight": "big" if game_over or late_close else "notable",
            "inning": before.inning, "half": before.half.name.lower(),
            "new_batter": new_batter,
            "batting_team": self._labels[side], "fielding_team": self._labels[other],
            "teams": self._teams(),
            "runner": runner, "runner_last": self._names.last(runner_id),
            "base": base, "safe": safe, "steals_today": line["SB"],
            "batter": batter, "pitcher": pitcher,
            "batter_last": self._names.last(batter_id), "pitcher_last": self._names.last(pitcher_id),
            "last_names": {self._names(p): self._names.last(p) for p in involved},
            "catcher_name": self._names(catcher_id) if catcher_id else None,
            "catcher_last": self._names.last(catcher_id) if catcher_id else None,
            "what": f"{runner} stole {base}." if safe else
                    f"{runner} was caught stealing at {base}. One out on the play.",
            "outs_before": before.outs, "outs_after": after.outs,
            "bases_before": self._bases(before), "bases_after": self._bases(after),
            "score": [before.away_score, before.home_score],
            "pitcher_today": self._pitcher_line((other, pitcher_id)),
            "notes": notes, "half_over": over, "game_over": game_over,
        })

    def finish(self, state: Optional[GameState] = None) -> Moment:
        """Record the sign-off. ``state`` defaults to the state after the last play."""
        state = state or self._last
        stars = sorted(
            (who for who in self._bat if self._bat[who]["H"]),
            key=lambda who: -(self._bat[who]["H"] + 2 * self._bat[who]["HR"] + self._bat[who]["RBI"]),
        )[:3]
        return self._add({
            "kind": "signoff", "weight": "notable",
            "teams": self._teams(),
            "score": [state.away_score, state.home_score],
            "hits": [self._hits["away"], self._hits["home"]],
            "errors": [self._errors["away"], self._errors["home"]],
            "innings": state.inning,
            "stars": [f"{self._who(p)}: {self._today(p)}" for p in stars],
            "pitchers": [f"{self._who(p)}: {self._pitcher_line(p)}" for p in self._pit],
        })


# -- Rendering ------------------------------------------------------------

def _where(bases: List[Optional[str]]) -> str:
    on = [f"{name} on {base}" for name, base in zip(bases, _BASES) if name]
    return ", ".join(on) if on else "bases empty"


def _score(teams: List[str], score: List[int]) -> str:
    return f"{teams[0]} {score[0]}, {teams[1]} {score[1]}"


def _setup(m: Moment) -> str:
    """What the listener needs to be told before this play."""
    if m.get("first_of_half"):
        text = (f"SET UP FIRST: a new half-inning. {m['batting_team']} come to bat in the {m['half']} of the "
                f"{ordinal(m['inning'])}, against {m['pitcher']}. {m['batter']} leads off.")
        if len(m.get("coming_up", [])) > 1:
            text += f" The first {len(m['coming_up'])} hitters, in order: {', '.join(m['coming_up'])}."
        return text
    if m.get("new_batter", True):
        return f"SET UP FIRST: a new batter, {m['batter']}."
    return f"{m['batter']} has been brought up already, so go straight on to {'the pitch' if m['kind'] == 'play' else 'the runner'}."


def render(m: Moment) -> str:
    """The text the model sees for a moment. Must be deterministic: it is
    hashed into the key that saved commentary is found by."""
    if m["kind"] == "intro":
        now = m.get("joining")
        if now:
            lines = [
                "MOMENT: taking over the broadcast with the game under way. Say hello, "
                "then give the score and the situation. Do not describe earlier plays.",
                f"weight: {m['weight']}",
                f"{now['half']} of the {ordinal(now['inning'])}, {now['outs']} out, "
                f"{_where(now['bases'])}. Score: {_score(now['teams'], now['score'])}",
                f"At bat next: {now['batter']}",
                "Batters so far today: " + "; ".join(now["batters"]),
                "Pitchers so far today: " + "; ".join(now["pitchers"]),
            ]
        else:
            lines = ["MOMENT: opening the broadcast. Welcome the listener and set up the game.",
                     f"weight: {m['weight']}"]
        if m["park"]:
            lines.append(f"Ballpark: {m['park']}")
        lines.append("\nCAST LIST (for use all game; do not read it out)")
        for side in ("away", "home"):
            c = m["cast"][side]
            lines.append(f"\n{side.upper()}: {c['year']} {c['team']}"
                         + (f", {c['record']}" if c["record"] else ""))
            lines += c["lineup"]
            lines.append(f"{'Pitcher now' if now else 'Starting pitcher'}: {c['starter']}")
        return "\n".join(lines)

    if m["kind"] == "substitution":
        what = "pitching change" if m["sub"] == "pitching_change" else "pinch-hitter"
        lines = [
            f"MOMENT: {what} for {m['team']}. {m['in_full']} in for {m['out']}.",
            f"weight: {m['weight']}",
            f"About {m['in']}: {m['about']}",
        ]
        if m.get("out_line"):
            lines.append(f"{m['out']} today: {m['out_line']}")
        lines.append(
            f"{m['half']} of the {ordinal(m['inning'])}, {m['outs']} out, {_where(m['bases'])}. "
            f"Score: {_score(m['teams'], m['score'])}"
        )
        return "\n".join(lines)

    if m["kind"] == "signoff":
        return "\n".join([
            "MOMENT: signing off. Sum up the game and the thread you followed, then say good night.",
            f"weight: {m['weight']}",
            f"Final: {_score(m['teams'], m['score'])} in {m['innings']} innings",
            f"Hits: {_score(m['teams'], m['hits'])}. Errors: {_score(m['teams'], m['errors'])}",
            "Best at the plate: " + "; ".join(m["stars"]),
            "Pitchers: " + "; ".join(m["pitchers"]),
        ])

    if m["kind"] == "steal":
        end = "GAME OVER" if m["game_over"] else "HALF-INNING OVER" if m["half_over"] else (
            f"{m['outs_after']} out, {_where(m['bases_after'])}, {m['batter']} still at bat")
        lines = [
            f"MOMENT: an attempted steal. {m['half']} of the {ordinal(m['inning'])}, {m['batting_team']} batting",
            f"weight: {m['weight']}",
            f"Before: {m['pitcher']} pitching to {m['batter']}, {m['outs_before']} out, "
            f"{_where(m['bases_before'])}. {_score(m['teams'], m['score'])}",
            _setup(m),
            f"WHAT HAPPENED: {m['what']}",
        ]
        if m["catcher_name"]:
            lines.append(f"Catcher: {m['catcher_name']}")
        lines += [f"After: {end}. {_score(m['teams'], m['score'])}", *m["notes"]]
        lines.append(
            f"CAREFUL: Name the runner, {m['runner_last']}, and make it unmistakable whether he was safe or out. "
            "Nothing else is known: not the pitch, nor who took the throw or made a tag, nor how close it was."
        )
        return "\n".join(lines)

    lines = [
        f"MOMENT: {m['half']} of the {ordinal(m['inning'])}, {m['batting_team']} batting"
        + (" (first batter of the half-inning)" if m["first_of_half"] else ""),
        f"weight: {m['weight']}",
        f"Before: {m['pitcher']} pitching to {m['batter']}, {m['outs_before']} out, "
        f"{_where(m['bases_before'])}. {_score(m['teams'], m['score_before'])}",
        _setup(m),
        f"WHAT HAPPENED: {m['what']}",
    ]
    if m["hit_location"]:
        lines.append(f"Hit location: {m['hit_location']}")
    if m["fielder"]:
        name = m.get("fielder_name")
        lines.append(f"Fielder: {m['fielder']}" + (f" {name}" if name else ""))
    lines.append(f"Runs on the play: {m['runs']}" + (f" ({', '.join(m['scored'])} scored)" if m["scored"] else ""))
    end = "GAME OVER" if m["game_over"] else "HALF-INNING OVER" if m["half_over"] else (
        f"{m['outs_after']} out, {_where(m['bases_after'])}")
    lines.append(f"After: {end}. {_score(m['teams'], m['score_after'])}")
    if m.get("due"):
        lines.append(f"Due up: {m['due']}")
    lines.append(f"{m['batter']} today: {m['batter_today']}. {m['pitcher']} today: {m['pitcher_today']}.")
    lines += m["notes"]
    if m["careful"]:
        lines.append(f"CAREFUL: {m['careful']}")
    return "\n".join(lines)
