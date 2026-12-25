"""Pick a real game, then replay it as it happened or re-simulate it.

Both paths yield the same :class:`GamePlay` records, so a caller (web page,
announcer, CLI) can present either without knowing which it has:

    with RetroGameRepository("data/retrosheet.sqlite") as games:
        game = games.load("BOS197510210")
        for play in replay(game):
            print(play.description)
        with LahmanRepository("data/lahman.sqlite") as lahman:
            result = resimulate(game, lahman, seed=1)

A replay needs play-by-play; a re-simulation needs only starting lineups, so
some games support one and not the other - see ``can_replay``/``can_resimulate``.
"""

import sqlite3
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from src.data.lahman import LahmanRepository
from src.data.retro_games import BATTING_SLOT, FIELD_POSITION, OUTCOMES
from src.game.autoplay import AutoGameResult, SimulatedPlay, SimulatedSteal, play_ai_game
from src.game.manager_adapter import TeamManagerContext
from src.game.positions import DesignatedHitter, Position
from src.game.retro_event import describe_play
from src.game.state import InningHalf
from src.game.team import Team, create_lineup
from src.manager.inference import build_role_card
from src.manager.manager import ManagerAI

VISITORS, HOME = 0, 1
_DH, _PINCH_HITTER, _PINCH_RUNNER = 10, 11, 12
_PLACES = {  # as in "moves to left field"
    2: "catcher", 3: "first base", 4: "second base", 5: "third base",
    6: "shortstop", 7: "left field", 8: "center field", 9: "right field",
}


class HistoricalGameError(ValueError):
    """This game cannot be replayed or re-simulated; the message says why."""


@dataclass(frozen=True)
class RetroPlayer:
    retro_id: str
    name: str
    bats: Optional[str] = None
    throws: Optional[str] = None


@dataclass(frozen=True)
class GameSummary:
    """One row of a game picker."""

    gid: str
    season: int
    date: int  # yyyymmdd
    number: int  # 0 single game, 1/2 doubleheader halves
    vis_team: str  # Retrosheet team ids
    home_team: str
    gametype: str
    pbp: str  # 'full', 'deduced' or 'none'
    vis_runs: Optional[int]
    home_runs: Optional[int]
    innings: Optional[int]
    forfeit_to: Optional[int] = None  # the side awarded a forfeit: 0 or 1

    @property
    def can_replay(self) -> bool:
        return self.pbp != "none"


@dataclass(frozen=True)
class LineupEntry:
    slot: int  # 1-9
    player: RetroPlayer
    position: Optional[int]  # Retrosheet code: 1-9, 10 = DH


@dataclass
class HistoricalGame:
    """A game's header, starters and (when it exists) play-by-play."""

    summary: GameSummary
    details: Dict[str, object]
    lineups: Tuple[List[LineupEntry], List[LineupEntry]]  # visitors, home
    starting_pitchers: Tuple[Optional[RetroPlayer], Optional[RetroPlayer]]
    players: Dict[int, RetroPlayer]
    plays: List[sqlite3.Row] = field(repr=False, default_factory=list)
    changes: List[sqlite3.Row] = field(repr=False, default_factory=list)

    @property
    def can_resimulate(self) -> bool:
        """Whether both starting nines and pitchers are known.

        The teams must also be in the Lahman database, which
        :func:`resimulate` checks.
        """
        return all(len(l) == 9 for l in self.lineups) and all(self.starting_pitchers)


@dataclass(frozen=True)
class GamePlay:
    """One play, real or simulated, with the situation before and after it."""

    seq: int
    inning: int
    half: str  # 'top' or 'bottom'
    batting_side: int  # 0 visitors, 1 home
    batter: str
    pitcher: str
    outcome: str
    description: str
    outs_before: int
    outs_after: int
    bases_before: Tuple[Optional[str], Optional[str], Optional[str]]
    bases_after: Tuple[Optional[str], Optional[str], Optional[str]]
    runs: int
    rbi: int
    vis_score: int  # after the play
    home_score: int
    scorers: Tuple[str, ...] = ()
    substitutions: Tuple[str, ...] = ()  # announced before the play
    pitches: Optional[str] = None  # Retrosheet pitch sequence
    event: Optional[str] = None  # Retrosheet event text

    def to_dict(self) -> dict:
        return asdict(self)


_SUMMARY_COLUMNS = (
    "gid, season, date, number, vis_team, home_team, gametype, pbp, "
    "vis_runs, home_runs, innings"
)


class RetroGameRepository:
    """Read access to the database written by ``scripts/build_retro_db.py``."""

    def __init__(self, db_path: str):
        # mode=ro: a mistyped path is an error, not a new empty database.
        uri = Path(db_path).resolve().as_uri()  # also right on Windows
        self.conn = sqlite3.connect(f"{uri}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row
        # Files imported before forfeits were kept lack this column.
        known = {row["name"] for row in self.conn.execute("PRAGMA table_info(retro_games)")}
        self._columns = _SUMMARY_COLUMNS + (", forfeit_to" if "forfeit_to" in known else "")

    def __enter__(self) -> "RetroGameRepository":
        return self

    def __exit__(self, *exc) -> None:
        self.conn.close()

    def seasons(self) -> List[dict]:
        """Imported seasons with their game and play-by-play counts."""
        return [dict(row) for row in self.conn.execute(
            "SELECT season, COUNT(*) AS games, SUM(pbp='full') AS full, "
            "SUM(pbp='deduced') AS deduced, SUM(pbp='none') AS none "
            "FROM retro_games GROUP BY season ORDER BY season"
        )]

    def teams(self, season: int) -> List[str]:
        """Retrosheet ids of the teams with a game in one season."""
        return [row[0] for row in self.conn.execute(
            "SELECT vis_team FROM retro_games WHERE season = :season UNION "
            "SELECT home_team FROM retro_games WHERE season = :season",
            {"season": season},
        )]

    def find(
        self,
        season: Optional[int] = None,
        date: Optional[int] = None,
        team: Optional[str] = None,
        limit: int = 200,
        offset: int = 0,
    ) -> List[GameSummary]:
        """Games matching every filter given, in date order."""
        where, params = ["1"], []
        if season is not None:
            where.append("season = ?")
            params.append(season)
        if date is not None:
            where += ["season = ?", "date = ?"]  # season makes the index usable
            params += [date // 10000, date]
        if team is not None:
            where.append("? IN (vis_team, home_team)")
            params.append(team)
        rows = self.conn.execute(
            f"SELECT {self._columns} FROM retro_games WHERE {' AND '.join(where)} "
            "ORDER BY season, date, number, gid LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return [GameSummary(**dict(row)) for row in rows]

    def load(self, gid: str) -> HistoricalGame:
        """Load one game by Retrosheet id (e.g. ``BOS197510210``)."""
        row = self.conn.execute(
            "SELECT * FROM retro_games WHERE gid = ?", (gid,)
        ).fetchone()
        if row is None:
            raise HistoricalGameError(f"Game {gid} is not in the database")
        game = row["id"]
        plays = self.conn.execute(
            "SELECT * FROM retro_plays WHERE game = ? ORDER BY seq", (game,)
        ).fetchall()
        lineup_rows = self.conn.execute(
            "SELECT l.*, p.retro_id AS player_id FROM retro_lineups l "
            "JOIN retro_players p ON p.id = l.player WHERE game = ? "
            "ORDER BY seq, side, kind, idx", (game,)
        ).fetchall()
        players = self._players(plays, lineup_rows)
        lineups: Tuple[List[LineupEntry], List[LineupEntry]] = ([], [])
        pitchers: List[Optional[RetroPlayer]] = [None, None]
        for r in lineup_rows:
            if r["seq"] > 0:
                break
            if r["kind"] == BATTING_SLOT:
                lineups[r["side"]].append(
                    LineupEntry(r["idx"], players[r["player"]], r["pos"])
                )
            elif r["idx"] == Position.PITCHER:
                pitchers[r["side"]] = players[r["player"]]
        hidden = {"id", "win_pitcher", "loss_pitcher", "save_pitcher"}
        for side, entries in enumerate(lineups):
            entries[:] = _real_positions(entries, side, lineup_rows)
        summary_keys = GameSummary.__dataclass_fields__
        return HistoricalGame(
            summary=GameSummary(**{k: row[k] for k in summary_keys if k in row.keys()}),
            details={
                k: row[k] for k in row.keys()
                if k not in hidden and k not in summary_keys
            },
            lineups=lineups,
            starting_pitchers=(pitchers[0], pitchers[1]),
            players=players,
            plays=plays,
            changes=lineup_rows,
        )

    def _players(self, plays, lineup_rows) -> Dict[int, RetroPlayer]:
        ids = {r["player"] for r in lineup_rows}
        for p in plays:
            ids.update((p["batter"], p["pitcher"], p["r1"], p["r2"], p["r3"],
                        p["r1_after"], p["r2_after"], p["r3_after"]))
            ids.update(player for _, player in _charges(p))
        ids.discard(None)
        found = {}
        for pid in ids:
            r = self.conn.execute(
                "SELECT * FROM retro_players WHERE id = ?", (pid,)
            ).fetchone()
            name = f"{r['first'] or ''} {r['last'] or ''}".strip() or r["retro_id"]
            found[pid] = RetroPlayer(r["retro_id"], name, r["bats"], r["throws"])
        return found


def _real_positions(entries: List[LineupEntry], side: int, rows) -> List[LineupEntry]:
    """Correct a lineup in which a starter batted but never took the field.

    Retrosheet's starting fielders are then those who first fielded, with his
    replacement among them and teammates perhaps shifted to make room. The
    lineup on the side's first play at bat still has everyone's own position;
    it was stored as a change because it differs.
    """
    if all(entry.position is not None for entry in entries):
        return entries
    changes = [
        r for r in rows
        if r["seq"] > 0 and r["side"] == side and r["kind"] == BATTING_SLOT
    ]
    first = {
        (r["idx"], r["player_id"]): r["pos"]
        for r in changes if r["seq"] == changes[0]["seq"]
    }
    return [
        replace(e, position=first.get((e.slot, e.player.retro_id), e.position))
        for e in entries
    ]


def _charges(play) -> List[Tuple[int, int]]:
    """(scorer bit, pitcher key) for runs charged to an earlier pitcher."""
    return [
        tuple(int(n) for n in item.split(":"))
        for item in (play["charged"] or "").split()
    ]


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


def replay(game: HistoricalGame) -> Iterator[GamePlay]:
    """Yield the game's real plays in order."""
    if not game.summary.can_replay:
        raise HistoricalGameError(
            f"Retrosheet has no play-by-play for {game.summary.gid}"
        )
    names = {key: player.name for key, player in game.players.items()}
    tracker = _LineupTracker(game, names)
    home_first = bool(game.details["home_bats_first"])
    score = [0, 0]
    for p in game.plays:
        half = p["half"]
        side = half ^ home_first
        runner_keys = (p["r1"], p["r2"], p["r3"])
        # Lead runner first, the order in which they cross the plate.
        scorers = [
            names[key] for bit, key in
            ((8, p["r3"]), (4, p["r2"]), (2, p["r1"]), (1, p["batter"]))
            if p["scored"] & bit
        ]
        score[side] += len(scorers)
        outcome = OUTCOMES[p["outcome"]]
        yield GamePlay(
            seq=p["seq"],
            inning=p["inning"],
            half="bottom" if half else "top",
            batting_side=side,
            batter=names[p["batter"]],
            pitcher=names[p["pitcher"]],
            outcome=outcome,
            description=describe_play(
                p["event"], outcome, names[p["batter"]],
                {str(b): names[k] for b, k in enumerate(runner_keys, 1) if k},
                scorers,
            ),
            outs_before=p["outs"],
            outs_after=p["outs_after"],
            bases_before=tuple(names.get(k) for k in runner_keys),
            bases_after=tuple(
                names.get(p[c]) for c in ("r1_after", "r2_after", "r3_after")
            ),
            runs=len(scorers),
            rbi=p["rbi"],
            vis_score=score[VISITORS],
            home_score=score[HOME],
            scorers=tuple(scorers),
            substitutions=tuple(tracker.advance(p["seq"])),
            pitches=p["pitches"],
            event=p["event"],
        )


class _LineupTracker:
    """Turns stored lineup changes into announcements.

    The batting order is only visible while a side bats and its fielders only
    while it fields, so one real-life switch can surface as two stored changes.
    A player is announced on entering the game; a slot catching up with someone
    already on the field is not announced again.
    """

    def __init__(self, game: HistoricalGame, names: Dict[int, str]):
        self._names = names
        self._changes = [r for r in game.changes if r["seq"] > 0]
        self._next = 0
        self._now = {
            (r["side"], r["kind"], r["idx"]): r["player"]
            for r in game.changes if r["seq"] == 0
        }
        self._seen = {(side, player) for (side, _, _), player in self._now.items()}

    def advance(self, seq: int) -> List[str]:
        lines = []
        while self._next < len(self._changes) and self._changes[self._next]["seq"] <= seq:
            r = self._changes[self._next]
            self._next += 1
            key = (r["side"], r["kind"], r["idx"])
            before, player = self._now.get(key), r["player"]
            self._now[key] = player
            if before == player or before is None:
                self._seen.add((r["side"], player))
                continue
            line = self._describe(r, before, (r["side"], player) not in self._seen)
            self._seen.add((r["side"], player))
            if line:
                lines.append(line)
        return lines

    def _describe(self, r, before: int, is_new: bool) -> Optional[str]:
        name, old = self._names[r["player"]], self._names[before]
        if r["kind"] == FIELD_POSITION:
            if r["idx"] == Position.PITCHER:
                return f"{name} replaces {old} on the mound."
            verb = "comes in" if is_new else "moves"
            preposition = "at" if is_new else "to"
            return f"{name} {verb} {preposition} {_PLACES[r['idx']]}."
        if not is_new:
            return None
        if r["pos"] == _PINCH_HITTER:
            return f"{name} pinch-hits for {old}."
        if r["pos"] == _PINCH_RUNNER:
            return f"{name} pinch-runs for {old}."
        return f"{name} takes {old}'s place in the batting order."


# ---------------------------------------------------------------------------
# Re-simulation
# ---------------------------------------------------------------------------


@dataclass
class RealSides:
    """Both teams of a real game, ready for the engine; visitors come first."""

    teams: Tuple[Team, Team]
    managers: Tuple[TeamManagerContext, TeamManagerContext]
    # The batting slot (0-8) of each side's pitcher; None if he doesn't bat.
    pitcher_slots: Tuple[Optional[int], Optional[int]]


def real_sides(game: HistoricalGame, lahman: LahmanRepository) -> RealSides:
    """Set up both teams with the game's real starting lineups and pitchers.

    Raises:
        HistoricalGameError: lineups are unknown, or a team or starter is not
            in the Lahman database (All-Star, Negro League and exhibition games).
    """
    if not game.can_resimulate:
        raise HistoricalGameError(
            f"Starting lineups for {game.summary.gid} are incomplete"
        )
    vis, home = _load_team(game, lahman, VISITORS), _load_team(game, lahman, HOME)
    _separate_rosters(game, lahman, vis, home)
    slots = _set_lineup(game, lahman, vis, VISITORS), _set_lineup(game, lahman, home, HOME)
    # Role cards come from the real statistics, so build them before the
    # pitchers' batting lines are adjusted.
    managers = _manager(vis, lahman), _manager(home, lahman)
    for team in (vis, home):
        _use_pitcher_batting(team, lahman)
    return RealSides((vis, home), managers, slots)


@dataclass
class Resimulation:
    result: AutoGameResult
    plays: List[GamePlay]
    vis_team: Team
    home_team: Team


def resimulate(
    game: HistoricalGame, lahman: LahmanRepository, seed: Optional[int] = None
) -> Resimulation:
    """Play the game again from its real starting lineups and pitchers.

    Players perform to their season statistics for that year. The manager AI
    makes the in-game moves, so substitutions are not the historical ones.

    Raises:
        HistoricalGameError: as for :func:`real_sides`.
    """
    sides = real_sides(game, lahman)
    vis, home = sides.teams
    names = {
        p.player_id: f"{p.name_first} {p.name_last}".strip()
        for team in (vis, home) for p in team.roster
    }
    plays: List[GamePlay] = []

    def add(event, outcome: str, text: str, scorers=(), rbi: int = 0) -> None:
        before, after = event.before, event.after
        top = before.half == InningHalf.TOP
        plays.append(GamePlay(
            seq=len(plays) + 1, inning=before.inning,
            half="top" if top else "bottom",
            batting_side=VISITORS if top else HOME,
            batter=names[event.batter_id], pitcher=names[event.pitcher_id],
            outcome=outcome, description=text,
            outs_before=before.outs, outs_after=after.outs,
            bases_before=_bases(before, names), bases_after=_bases(after, names),
            runs=len(scorers), rbi=rbi,
            vis_score=after.away_score, home_score=after.home_score,
            scorers=scorers,
            substitutions=tuple(
                f"{names[d.player_in]} replaces {names[d.player_out]} on the mound."
                if d.kind == "pitching_change"
                else f"{names[d.player_in]} pinch-hits for {names[d.player_out]}."
                for d in event.decisions
            ),
        ))

    def record(play: SimulatedPlay) -> None:
        at_bat = play.at_bat
        scorers = tuple(names[pid] for pid in at_bat.advancement.runners_scored)
        text = f"{names[play.batter_id]}: {at_bat.outcome.name.replace('_', ' ').lower()}."
        if scorers:
            text += f" {len(scorers)} run{'s' if len(scorers) > 1 else ''} in."
        add(play, at_bat.outcome.name, text, scorers, play.rbi)

    def record_steal(event: SimulatedSteal) -> None:
        steal = event.steal
        runner, base = names[steal.runner_id], steal.chance.base_name
        if steal.is_safe:
            add(event, "STOLEN_BASE", f"{runner} steals {base}.")
        else:
            add(event, "CAUGHT_STEALING", f"{runner} is caught stealing {base}.")

    result = play_ai_game(
        vis, home, *sides.managers, rng_seed=seed,
        use_set_lineups=True, away_pitcher_slot=sides.pitcher_slots[VISITORS],
        home_pitcher_slot=sides.pitcher_slots[HOME], on_play=record,
        on_steal=record_steal,
    )
    return Resimulation(result, plays, vis, home)


def _bases(state, names):
    b = state.base_state
    return tuple(names.get(pid) for pid in (b.first, b.second, b.third))


def _manager(team: Team, lahman: LahmanRepository) -> TeamManagerContext:
    try:
        card = build_role_card(
            team.info, team.roster, team.batting_stats, team.pitching_stats,
            lahman.get_appearances(team.info.team_id, team.info.year),
        )
    except ValueError as exc:
        raise HistoricalGameError(
            f"No manager for {team.info.team_name} {team.info.year}: {exc}"
        ) from exc
    return TeamManagerContext(manager=ManagerAI(card))


def _load_team(game: HistoricalGame, lahman: LahmanRepository, side: int) -> Team:
    s = game.summary
    retro_team = s.home_team if side == HOME else s.vis_team
    team_id = lahman.retro_to_lahman_team(retro_team, s.season)
    if team_id is None or lahman.get_team_season(team_id, s.season) is None:
        raise HistoricalGameError(
            f"{retro_team} {s.season} is not in the Lahman database, so "
            f"{s.gid} can be replayed but not re-simulated"
        )
    return Team.load_from_repository(lahman, team_id, s.season)


def _separate_rosters(
    game: HistoricalGame, lahman: LahmanRepository, vis: Team, home: Team
) -> None:
    """Give each player who was on both teams that season to at most one.

    Lahman rosters cover the whole season, so a traded player is on both. The
    game's own starters decide first, then who else played in it. Anyone still
    undecided is dropped from both, as his team on the day is unknown.
    """
    shared = {p.player_id for p in vis.roster} & {p.player_id for p in home.roster}
    if not shared:
        return
    starters: Tuple[set, set] = (set(), set())
    played: Tuple[set, set] = (set(), set())
    for r in game.changes:
        pid = lahman.retro_to_lahman_player(r["player_id"])
        played[r["side"]].add(pid)
        if r["seq"] == 0:
            starters[r["side"]].add(pid)
    for pid in shared:
        keep = next(
            (
                side for group in (starters, played) for side in (VISITORS, HOME)
                if pid in group[side] and pid not in group[1 - side]
            ),
            None,
        )
        for side, team in ((VISITORS, vis), (HOME, home)):
            if side != keep:
                team.roster = [p for p in team.roster if p.player_id != pid]
                team.batting_stats.pop(pid, None)
                team.pitching_stats.pop(pid, None)


def _set_lineup(
    game: HistoricalGame, lahman: LahmanRepository, team: Team, side: int
) -> Optional[int]:
    """Set the real lineup; returns the pitcher's batting slot (0-8), if any."""
    s = game.summary

    def lahman_id(player: RetroPlayer, stats: dict) -> str:
        pid = lahman.retro_to_lahman_player(player.retro_id)
        if pid not in stats:
            raise HistoricalGameError(
                f"No {s.season} {team.info.team_name} statistics for {player.name}"
            )
        return pid

    order, positions, pitcher_slot = [], {}, None
    for entry in game.lineups[side]:
        if entry.position not in range(1, _DH + 1):
            raise HistoricalGameError(
                f"{entry.player.name}'s position in {s.gid} is unknown"
            )
        pid = lahman_id(entry.player, team.batting_stats)
        order.append(pid)
        if entry.position == Position.PITCHER:
            pitcher_slot = entry.slot - 1
        # The engine has no batting-pitcher position: the ninth bat is always
        # held as DH, and pitcher_slot tells play_ai_game to keep it in step.
        positions[pid] = (
            DesignatedHitter if entry.position in (Position.PITCHER, _DH)
            else Position(entry.position)
        )
    starter = lahman_id(game.starting_pitchers[side], team.pitching_stats)
    try:
        team.lineup = create_lineup(team, order, positions, starter)
    except ValueError as exc:
        raise HistoricalGameError(f"Lineup for {s.gid}: {exc}") from exc
    return pitcher_slot


# Plate appearances of typical pitcher hitting mixed into each pitcher's own.
_PITCHER_PRIOR_PA = 100
# Rates are stored as counts, so scale up to keep rounding error negligible.
_BLENDED_PA = 10_000


def _use_pitcher_batting(team: Team, lahman: LahmanRepository) -> None:
    """Blend pitchers' batting lines toward how pitchers of the day hit.

    The engine bats anyone without plate appearances as a league-average
    hitter, which is far too good for a pitcher who never comes to bat, and a
    handful of appearances is hardly better. Two-way players, who pitched in no
    more than half their games, keep their own line.
    """
    rates = lahman.get_pitcher_batting_rates(team.info.year)
    if not rates:
        return
    team.recorded_batting = dict(team.batting_stats)
    for pid, pitching in team.pitching_stats.items():
        own = team.batting_stats.get(pid)
        if own is None or pitching.games * 2 <= own.games:
            continue
        total = own.plate_appearances + _PITCHER_PRIOR_PA
        line = replace(own, **{
            name: round(
                (getattr(own, name) + rate * _PITCHER_PRIOR_PA) / total * _BLENDED_PA
            )
            for name, rate in rates.items()
        })
        team.batting_stats[pid] = line
        for slot in team.lineup.slots:
            if slot.player_id == pid:
                slot.batting_stats = line
