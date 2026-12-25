"""What the API endpoints do: load from the store, act, save, describe.

Every method opens its own database connections and loads its teams afresh
(about 10 ms a team), so requests share no state and may run on any thread. A
lock keeps two requests from changing the same game at once. AI commentary is
written by the booth's workers, never while that lock is held.

Simulating a season takes seconds, so it happens outside that lock, one season
at a time; the result is saved only if the season hasn't changed meanwhile.
"""

import sqlite3
import threading
import time
from contextlib import contextmanager
from itertools import chain
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple, Union

from src.announcer.delivery import guess
from src.announcer.facts import load_background
from src.data.lahman import LahmanRepository
from src.data.retro_games import RETROSHEET_NOTICE
from src.game.historical import (
    GameSummary,
    HistoricalGame,
    HistoricalGameError,
    RealSides,
    RetroGameRepository,
    real_sides,
)
from src.game.manager_adapter import TeamManagerContext, ai_pregame
from src.game.persistence import MissingTeamError, SeasonSnapshot
from src.game.team import Team
from src.season.controller import SeasonController
from src.season.rehydrate import ensure_manager, rehydrate_season_teams
from src.season.state import LeagueTeam, SeasonState
from src.web.booth import Booth
from src.web.era_norms import EraNorms
from src.web.errors import Busy, Conflict, NotFound, WebError
from src.web.game import (
    WebGame,
    format_average,
    format_era,
    format_innings,
    full_name,
    refs,
    season_batting,
    season_pitching,
    team_label,
)
from src.web.real_games import (
    DEDUCED,
    ReplayGame,
    about_real_game,
    game_title,
    long_date,
    occasion,
)
from src.web.speech import Speech
from src.web.store import Store, StoreSession, new_id

TeamPick = Tuple[str, int]  # (team_id, year)
AnyGame = Union[WebGame, ReplayGame]
_LEADERS = 10

# With every slot used and every play called by the AI, saves come to roughly
# 600 MB: a game is about 45 KB plus 250 KB of calls, and the largest season about
# 150 KB plus up to 70 games of the user's own.
MAX_GAMES = 200
MAX_SEASONS = 50

REAL_GAMES_PAGE = 50


class Service:
    def __init__(
        self, lahman_path: Path, retro_path: Path, data_dir: Path,
        make_booth=Booth.from_environment,
        make_speech=Speech.from_environment,
    ) -> None:
        self._lahman_path = Path(lahman_path)
        self._retro_path = Path(retro_path)
        self._roles_dir = Path(data_dir) / "roles"
        self._era_norms = EraNorms(self._lahman_path)
        self.store = Store(Path(data_dir) / "app.sqlite")
        self.booth = make_booth(self.store, Path(data_dir) / "commentary.sqlite")
        self.speech = make_speech(Path(data_dir) / "speech.sqlite")
        self.booth.spoken = self.speech.open
        self._lock = threading.RLock()
        self._sim_slot = threading.Lock()

    def _repo(self) -> LahmanRepository:
        return LahmanRepository(str(self._lahman_path))

    def ready(self) -> bool:
        """Whether the player database is there and readable."""
        if not self._lahman_path.exists():
            return False
        with self._repo() as repo:
            return bool(repo.get_available_years())

    # --- Picking teams -------------------------------------------------------

    def years(self) -> List[int]:
        with self._repo() as repo:
            return repo.get_available_years()

    def teams(self, year: int) -> List[dict]:
        with self._repo() as repo:
            return [
                {"team_id": team_id, "name": name}
                for team_id, name in repo.get_teams_for_year(year)
            ]

    def starters(self, team_id: str, year: int) -> List[dict]:
        """A team's pitchers, most starts first."""
        with self._repo() as repo:
            team, _ = self._load(repo, team_id, year)
        pitchers = sorted(
            team.pitching_stats.items(),
            key=lambda item: (-item[1].games_started, -item[1].ip_outs, item[0]),
        )
        return [
            {"id": pid, "name": full_name(team, pid), **season_pitching(stats)}
            for pid, stats in pitchers
        ]

    def _load(
        self, repo: LahmanRepository, team_id: str, year: int
    ) -> Tuple[Team, TeamManagerContext]:
        try:
            team = Team.load_from_repository(repo, team_id, year)
        except ValueError as exc:
            raise NotFound(f"There's no {year} team with the id {team_id}.") from exc
        try:
            manager = ensure_manager(repo, team, self._roles_dir)
        except ValueError as exc:
            raise WebError(f"The {team_label(team)} can't be used: {exc}") from exc
        return team, TeamManagerContext(manager=manager)

    # --- Games ---------------------------------------------------------------

    def list_games(self) -> List[dict]:
        with self.store.session() as db:
            return db.list_games()

    def create_game(
        self,
        away: TeamPick,
        home: TeamPick,
        manage: Optional[str],
        starter_id: Optional[str] = None,
        voice: Optional[str] = None,
    ) -> dict:
        if away == home:
            raise WebError("Pick two different teams.")
        self._require_booth(voice)
        with self._repo() as repo:
            away_team, away_ctx = self._load(repo, *away)
            home_team, home_ctx = self._load(repo, *home)
            game = WebGame.start(
                away_team, home_team, away_ctx, home_ctx,
                user_side=manage, user_starter=starter_id, voice=voice,
                background=self._background(repo, away_team, home_team) if voice else None,
            )
        return self._keep_new_game(game)

    def _keep_new_game(self, game: AnyGame) -> dict:
        game_id = new_id()
        with self._lock, self.store.session() as db:
            if db.count_single_games() >= MAX_GAMES:
                raise Conflict(
                    f"There are {MAX_GAMES} saved games already, which is the most "
                    "this app keeps. Delete some first."
                )
            self._save_game(db, game_id, game)
        self.booth.wake(game_id)
        return self._game_view(game_id, game)

    def get_game(self, game_id: str) -> dict:
        with self.store.session() as db, self._repo() as repo:
            doc = db.get_game(game_id)
            game = self._load_game(db, repo, doc, self._real_behind(doc))
        return self._game_view(game_id, game, doc.get("season"))

    def advance(self, game_id: str, until: str) -> dict:
        """After a jump the AI announcer calls only the last play, not the rest."""
        return self._change_game(
            game_id, lambda game: game.advance(until), jumped=until != "play")

    def set_voice(self, game_id: str, voice: Optional[str]) -> dict:
        self._require_booth(voice)

        def change(game: AnyGame) -> None:
            if isinstance(game, ReplayGame):
                return game.set_voice(voice)
            with self._repo() as repo:
                background = self._background(repo, *game.teams.values()) if voice else None
            game.set_voice(voice, background)

        return self._change_game(game_id, change, drop_waiting=True)

    def calls(self, game_id: str, since: int) -> dict:
        """The AI announcer's words so far for the log from ``since`` on."""
        with self.store.session() as db:
            db.require_game(game_id)
            if not self.booth.open:  # the key was taken away
                db.drop_waiting_calls(game_id, "off")
            calls = db.call_texts(game_id, since)
        if any(call["state"] == "waiting" for call in calls.values()):
            self.booth.wake(game_id)  # in case the server restarted
        return {"calls": [{"entry": entry, **call} for entry, call in calls.items()]}

    def speak(self, game_id: str, entry: int, text: str) -> Iterator[dict]:
        """Say one line of the log aloud: see ``Speech.speak``.

        ``text`` is the line on the listener's screen. If the AI's words have
        replaced it since, saying them would not match, so nothing is said.
        """
        log = self.get_game(game_id)["log"]
        if entry >= len(log) or log[entry]["text"] != text:
            raise Conflict("That line has changed.")
        line = log[entry]
        with self.store.session() as db:
            marks = db.call_marks(game_id, entry)
        lively = line["tone"] in ("homer", "run") or line["type"] == "steal"
        chunks = self.speech.speak(
            game_id, text, marks or guess(text, line["told"], lively))
        first = next(chunks)  # trouble at the start is an error, not an empty reply
        return chain([first], chunks)

    def _require_booth(self, voice: Optional[str]) -> None:
        if voice and not self.booth.open:
            raise Conflict("The AI announcer isn't set up on this server.")

    @staticmethod
    def _background(repo: LahmanRepository, away: Team, home: Team) -> Optional[dict]:
        """Birthplaces and records are a bonus; an older database may lack them."""
        try:
            return load_background(repo.conn, away, home)
        except sqlite3.Error:
            return None

    def substitute(
        self, game_id: str, player_in: str, replaces: Optional[str] = None,
        kind: Optional[str] = None,
    ) -> dict:
        return self._change_game(
            game_id, lambda game: game.substitute(player_in, replaces, kind))

    def steal(self, game_id: str, runner: str, base: str) -> dict:
        return self._change_game(game_id, lambda game: game.steal(runner, base))

    def delete_game(self, game_id: str) -> None:
        with self._lock, self.store.session() as db:
            db.delete_game(game_id)

    def _change_game(
        self, game_id: str, change, jumped: bool = False, drop_waiting: bool = False
    ) -> dict:
        """Apply ``change`` and save; the reply carries only the new log lines."""
        # The Retrosheet file can keep us waiting while a season is imported, so
        # read it before taking the lock that every game needs.
        with self.store.session() as db:
            doc = db.get_game(game_id)
        real = self._real_behind(doc)
        with self._lock, self.store.session() as db, self._repo() as repo:
            doc = db.get_game(game_id)
            link = doc.get("season")
            game = self._load_game(db, repo, doc, real)
            seen = len(game.log)
            change(game)
            if drop_waiting:
                db.drop_waiting_calls(game_id, "off")
            self._save_game(db, game_id, game, link, jumped)
            if link and game.finished:
                self._record_season_game(db, repo, link, game)
        self.booth.wake(game_id)
        return self._game_view(game_id, game, link, since=seen)

    def _load_game(
        self, db: StoreSession, repo: LahmanRepository, doc: dict,
        real: Optional[HistoricalGame],
    ) -> AnyGame:
        """``real`` is the game behind the saved one: see ``_real_behind``."""
        if doc.get("kind") == "replay":
            return self._replay(repo, real, doc["played"])
        if doc.get("real"):
            sides = self._real_sides(repo, real)
            return self._rebuild(repo, doc, *sides.teams, *sides.managers)
        loaded = {
            side: self._load(repo, ref.team_id, ref.year)
            for side, ref in refs(doc).items()
        }
        (away, away_ctx), (home, home_ctx) = loaded["away"], loaded["home"]
        link = doc.get("season")
        if link:
            # Who is rested comes from the season, which stands still while
            # this game is open (see _require_no_open_game).
            snapshot = SeasonSnapshot.from_dict(db.get_season(link["id"])["doc"])
            for ctx, key in ((away_ctx, link["away_key"]), (home_ctx, link["home_key"])):
                ctx.ledger = snapshot.ledgers[key]
                ctx.batter_ledger = snapshot.batter_ledgers[key]
                ctx.day = link["day"]
        return self._rebuild(repo, doc, away, home, away_ctx, home_ctx)

    def _rebuild(self, repo, doc: dict, away: Team, home: Team, *ctxs) -> WebGame:
        background = self._background(repo, away, home) if doc.get("voice") else None
        game = WebGame.from_doc(doc, away, home, *ctxs, background=background)
        game.era_norms = self._era_norms
        return game

    def _save_game(
        self, db: StoreSession, game_id: str, game: AnyGame, link: Optional[dict] = None,
        jumped: bool = False,
    ) -> None:
        doc = game.to_doc()
        if link:
            doc["season"] = link
        db.put_game(
            game_id, doc, label=game.label, finished=game.finished,
            season_id=link["id"] if link else None,
        )
        for i, (entry, moment) in enumerate(game.new_calls, 1):
            passed_over = jumped and i < len(game.new_calls)
            state = "off" if not self.booth.open else "canned" if passed_over else "waiting"
            db.add_call(game_id, entry, game.voice, moment, game.log[entry]["text"], state)
        game.new_calls = []

    def _game_view(
        self, game_id: str, game: AnyGame, link: Optional[dict] = None, since: int = 0
    ) -> dict:
        """A line has its own ``board`` when more lines followed it in the same
        play. The last line's board is the view itself."""
        if isinstance(game, WebGame):
            game.era_norms = self._era_norms  # a new game has none yet
        view = game.view(since)
        boards = {entry: {"board": board} for entry, board in game.boards.items()
                  if entry < view["log_size"] - 1}
        with self.store.session() as db:
            calls = db.call_texts(game_id, since)
        view["log"] = [
            {**line, **calls.get(entry, {"state": None}), **boards.get(entry, {})}
            for entry, line in enumerate(view["log"], since)
        ]
        view["id"] = game_id
        view["season_id"] = link["id"] if link else None
        return view

    # --- Real games ------------------------------------------------------------

    @contextmanager
    def _real_games(self) -> Iterator[RetroGameRepository]:
        """The Retrosheet file, which is optional and may be in the middle of an import."""
        if not self._retro_path.is_file():
            raise Conflict("No real games are installed on this server.")
        try:
            with RetroGameRepository(str(self._retro_path)) as games:
                yield games
        except sqlite3.Error as exc:
            if "locked" in str(exc):
                raise Busy("Real games are being added right now. Try again in a minute.") from exc
            raise Conflict(
                "The real-game data can't be read. Import a season again to repair it."
            ) from exc

    def real_seasons(self) -> dict:
        """What is installed. With nothing there, ``problem`` says so."""
        try:
            with self._real_games() as games:
                seasons = [
                    {"season": row["season"], "games": row["games"]}
                    for row in reversed(games.seasons())
                ]
            problem = "" if seasons else "No real games are installed on this server."
        except WebError as exc:
            seasons, problem = [], str(exc)
        return {"seasons": seasons, "problem": problem, "notice": RETROSHEET_NOTICE}

    def real_teams(self, season: int) -> List[dict]:
        with self._real_games() as games:
            ids = games.teams(season)
        with self._repo() as repo:
            teams = [{"team_id": t, "name": repo.retro_team_name(t, season)} for t in ids]
        return sorted(teams, key=lambda team: team["name"])

    def find_real_games(
        self, season: int, date: Optional[int], team: Optional[str], offset: int
    ) -> dict:
        with self._real_games() as games:
            found = games.find(season, date, team, limit=REAL_GAMES_PAGE + 1, offset=offset)
        names: Dict[str, str] = {}
        with self._repo() as repo:
            for team_id in {t for g in found for t in (g.vis_team, g.home_team)}:
                names[team_id] = repo.retro_team_name(team_id, season)
        return {
            "games": [{
                "gid": g.gid,
                "date": long_date(g.date),
                "away": names[g.vis_team],
                "home": names[g.home_team],
                "score": [g.vis_runs, g.home_runs],
                "occasion": occasion(g),
                "can_replay": g.can_replay,
            } for g in found[:REAL_GAMES_PAGE]],
            "more": len(found) > REAL_GAMES_PAGE,
        }

    def real_game(self, gid: str) -> dict:
        """One game's starting lineups, and what can be done with it."""
        game = self._load_real(gid)
        with self._repo() as repo:
            names = self._real_names(repo, game.summary)
            try:
                self._real_sides(repo, game)
                problem = ""
            except WebError as exc:
                problem = str(exc)
        return {
            "gid": gid,
            "title": game_title(game.summary, names),
            "occasion": occasion(game.summary),
            "can_replay": game.summary.can_replay,
            "caution": DEDUCED if game.summary.pbp == "deduced" else "",
            "resim_problem": problem,
            "teams": {
                side: {
                    "name": names[side],
                    "starter": pitcher.name if pitcher else "unknown",
                    "lineup": [entry.player.name for entry in lineup],
                }
                for side, lineup, pitcher in zip(names, game.lineups, game.starting_pitchers)
            },
        }

    def play_real_game(
        self, gid: str, mode: str, manage: Optional[str], voice: Optional[str]
    ) -> dict:
        """Start a real game: a ``replay`` of it, or a ``resim`` with its lineups."""
        real = self._load_real(gid)
        with self._repo() as repo:
            if mode == "replay":
                return self._keep_new_game(self._replay(repo, real, played=0))
            self._require_booth(voice)
            sides = self._real_sides(repo, real)
            game = WebGame.start(
                *sides.teams, *sides.managers, user_side=manage, voice=voice,
                background=self._background(repo, *sides.teams) if voice else None,
                real=about_real_game(real, self._real_names(repo, real.summary)),
                pitcher_slots=sides.pitcher_slots,
            )
        return self._keep_new_game(game)

    def _load_real(self, gid: str) -> HistoricalGame:
        with self._real_games() as games:
            try:
                return games.load(gid)
            except HistoricalGameError as exc:
                raise NotFound(
                    "That real game isn't installed on this server. "
                    "Its season may have been removed."
                ) from exc

    def _real_behind(self, doc: dict) -> Optional[HistoricalGame]:
        """The real game that a saved one replays or plays again, if any."""
        gid = doc["gid"] if doc.get("kind") == "replay" else (doc.get("real") or {}).get("gid")
        return self._load_real(gid) if gid else None

    @staticmethod
    def _real_names(repo: LahmanRepository, summary: GameSummary) -> Dict[str, str]:
        return {
            "away": repo.retro_team_name(summary.vis_team, summary.season),
            "home": repo.retro_team_name(summary.home_team, summary.season),
        }

    @staticmethod
    def _real_sides(repo: LahmanRepository, game: HistoricalGame) -> RealSides:
        try:
            return real_sides(game, repo)
        except HistoricalGameError as exc:
            raise WebError(str(exc)) from exc

    def _replay(
        self, repo: LahmanRepository, game: HistoricalGame, played: int
    ) -> ReplayGame:
        season = game.summary.season

        def season_line(retro_id: str, kind: str) -> dict:
            with self._repo() as repo:
                player = repo.retro_to_lahman_player(retro_id)
                if kind == "batting":
                    stats = player and repo.get_batting_stats(player, season)
                    return season_batting(stats) if stats else {}
                stats = player and repo.get_pitching_stats(player, season)
                return season_pitching(stats) if stats else {}

        try:
            return ReplayGame(
                game, self._real_names(repo, game.summary), season_line, played)
        except HistoricalGameError as exc:
            raise Conflict("There is no play-by-play for this game.") from exc

    # --- Seasons -------------------------------------------------------------

    def list_seasons(self) -> List[dict]:
        with self.store.session() as db:
            return db.list_seasons()

    def create_season(
        self,
        name: str,
        picks: List[TeamPick],
        games_per_opponent: int,
        manage: Optional[int],
    ) -> dict:
        """Start a round-robin league; ``manage`` indexes ``picks``."""
        with self._repo() as repo:
            teams: Dict[str, Team] = {}
            contexts: Dict[str, TeamManagerContext] = {}
            league: List[LeagueTeam] = []
            for team_id, year in picks:
                team, ctx = self._load(repo, team_id, year)
                entry = LeagueTeam(team_id, year, team_label(team))
                league.append(entry)
                teams[entry.key], contexts[entry.key] = team, ctx
            if manage is not None and not 0 <= manage < len(league):
                raise WebError("Pick a team in this league to manage.")
            try:
                state = SeasonState.create(
                    league, games_per_opponent,
                    None if manage is None else league[manage].key,
                )
            except ValueError as exc:
                raise WebError(str(exc)) from exc
            self._check_league(teams, contexts)
            controller = SeasonController(state, teams, contexts)
            season_id = new_id()
            label = name.strip() or f"{len(league)}-team league"
            with self._lock, self.store.session() as db:
                if db.count_seasons() >= MAX_SEASONS:
                    raise Conflict(
                        f"There are {MAX_SEASONS} saved leagues already, which is "
                        "the most this app keeps. Delete some first."
                    )
                self._save_season(db, season_id, label, controller)
                return self._season_view(db, season_id, label, controller)

    @staticmethod
    def _check_league(
        teams: Dict[str, Team], contexts: Dict[str, TeamManagerContext]
    ) -> None:
        for key, team in teams.items():
            try:
                ai_pregame(team, contexts[key])
            except ValueError as exc:
                raise WebError(
                    f"The {team_label(team)} can't field a lineup: {exc}"
                ) from exc

    def get_season(self, season_id: str) -> dict:
        with self.store.session() as db, self._repo() as repo:
            label, controller = self._load_season(db, repo, season_id)
            return self._season_view(db, season_id, label, controller)

    def sim_season(self, season_id: str, through: str) -> dict:
        """Sim one day, up to the user's next game, or the rest of the season."""
        with self._simulating(), self._repo() as repo:
            with self.store.session() as db:
                self._require_no_open_game(db, season_id)
                before = db.season_text(season_id)
                label, controller = self._load_season(db, repo, season_id)
            if controller.is_complete:
                raise Conflict("This season is over.")
            if through == "day":
                controller.sim_day()
            else:
                self._simulate_ahead(controller, to_user_game=through == "my_game")
            with self._lock, self.store.session() as db:
                self._require_unchanged(db, season_id, before)
                self._save_season(db, season_id, label, controller)
                return self._season_view(db, season_id, label, controller)

    def play_season_game(self, season_id: str) -> dict:
        """Open the user's next game, or return to the one already open."""
        with self.store.session() as db:
            open_id = db.open_season_game(season_id)
        if open_id is not None:
            return self.get_game(open_id)
        with self._simulating(), self._repo() as repo:
            with self.store.session() as db:
                before = db.season_text(season_id)
                label, controller = self._load_season(db, repo, season_id)
            game = controller.next_user_game()
            if game is None:
                raise Conflict("Your team has no games left to play.")
            # Everyone else catches up first, so both staffs' rest is right.
            self._simulate_ahead(controller, to_user_game=True)

            loaded = {}
            for side, key in (("away", game.away_key), ("home", game.home_key)):
                ctx = controller.contexts[key]
                ctx.ledger = controller.ledgers[key]
                ctx.batter_ledger = controller.batter_ledgers[key]
                ctx.day = game.day
                loaded[side] = (controller.teams[key], ctx)
            user_side = (
                "away" if controller.state.user_team_key == game.away_key else "home"
            )
            played = WebGame.start(
                loaded["away"][0], loaded["home"][0],
                loaded["away"][1], loaded["home"][1],
                user_side=user_side,
            )
            link = {
                "id": season_id,
                "game_id": game.game_id,
                "day": game.day,
                "away_key": game.away_key,
                "home_key": game.home_key,
            }
            game_id = new_id()
            with self._lock, self.store.session() as db:
                self._require_unchanged(db, season_id, before)
                self._save_season(db, season_id, label, controller)
                self._save_game(db, game_id, played, link)
        return self._game_view(game_id, played, link)

    def season_team(self, season_id: str, key: str) -> dict:
        """One team's season-to-date batting and pitching lines."""
        with self.store.session() as db, self._repo() as repo:
            _, controller = self._load_season(db, repo, season_id)
        team = controller.teams.get(key)
        if team is None:
            raise NotFound("That team isn't in this league.")
        batting = sorted(
            controller.stats.team_batting(key).items(),
            key=lambda item: (-item[1]["AB"], item[0]),
        )
        pitching = sorted(
            controller.stats.team_pitching(key).items(),
            key=lambda item: (-item[1]["outs"], item[0]),
        )
        return {
            "key": key,
            "name": team_label(team),
            "batting": [
                # A league begun before there were steals has lines without them.
                {"name": full_name(team, pid), "SB": 0, "CS": 0, **line,
                 "AVG": format_average(line["H"], line["AB"])}
                for pid, line in batting
            ],
            "pitching": [
                {"name": full_name(team, pid),
                 "IP": format_innings(line["outs"]),
                 "ERA": format_era(line["ER"], line["outs"]),
                 **{k: line[k] for k in ("H", "R", "ER", "BB", "K")}}
                for pid, line in pitching
            ],
        }

    def delete_season(self, season_id: str) -> None:
        with self._lock, self.store.session() as db:
            db.delete_season(season_id)

    @contextmanager
    def _simulating(self) -> Iterator[None]:
        """Hold the one simulation slot, or refuse at once rather than queue."""
        if not self._sim_slot.acquire(blocking=False):
            raise Busy("Another league is being simulated. Try again in a few seconds.")
        try:
            yield
        finally:
            self._sim_slot.release()

    @staticmethod
    def _simulate_ahead(controller: SeasonController, *, to_user_game: bool) -> None:
        """Sim games in turn, letting other requests in after each one.

        The pause is a real one because Python runs one thread at a time and
        ``sleep(0)`` hands over too rarely; it adds under a second to the
        longest season.
        """
        for _ in controller.simulate_ahead(stop_before_user_game=to_user_game):
            time.sleep(0.002)

    def _require_unchanged(self, db: StoreSession, season_id: str, before: str) -> None:
        """Refuse to save over a season that moved on (or a game now open)."""
        self._require_no_open_game(db, season_id)
        if db.season_text(season_id) != before:
            raise Conflict("This league changed in another window. Reload the page.")

    def _require_no_open_game(self, db: StoreSession, season_id: str) -> None:
        if db.open_season_game(season_id) is not None:
            raise Conflict("Finish the game you have in progress first.")

    def _load_season(
        self, db: StoreSession, repo: LahmanRepository, season_id: str
    ) -> Tuple[str, SeasonController]:
        row = db.get_season(season_id)
        snapshot = SeasonSnapshot.from_dict(row["doc"])
        try:
            teams, contexts = rehydrate_season_teams(
                snapshot.state, repo, self._roles_dir
            )
        except MissingTeamError as exc:
            raise WebError(str(exc)) from exc
        return row["label"], snapshot.to_controller(teams, contexts)

    @staticmethod
    def _save_season(
        db: StoreSession, season_id: str, label: str, controller: SeasonController
    ) -> None:
        state = controller.state
        status = (
            "Finished" if state.is_complete
            else f"Day {state.current_day + 1} of {len(state.schedule)}"
        )
        db.put_season(
            season_id, SeasonSnapshot.from_controller(controller).to_dict(),
            label=label, status=status,
        )

    def _record_season_game(
        self, db: StoreSession, repo: LahmanRepository, link: dict, game: WebGame
    ) -> None:
        label, controller = self._load_season(db, repo, link["id"])
        scheduled = next(
            g for g in controller.unplayed_games_for_day(link["day"])
            if g.game_id == link["game_id"]
        )
        controller.record_user_game(scheduled, game.season_payload())
        self._save_season(db, link["id"], label, controller)

    def _season_view(
        self, db: StoreSession, season_id: str, label: str, controller: SeasonController
    ) -> dict:
        state, stats = controller.state, controller.stats
        names = {team.key: team.display_name for team in state.teams}
        next_game = controller.next_user_game()

        def leaders(rows, show) -> List[dict]:
            return [
                {"name": full_name(controller.teams[key], pid),
                 "team": names[key], "value": show(value)}
                for key, pid, value in rows
            ]

        def average(value: float) -> str:
            return f"{value:.3f}".lstrip("0") if value < 1 else f"{value:.3f}"

        return {
            "id": season_id,
            "label": label,
            "day": state.current_day,
            "days": len(state.schedule),
            "finished": state.is_complete,
            "champion": names.get(state.champion),
            "user_team": names.get(state.user_team_key),
            "open_game": db.open_season_game(season_id),
            "my_games": [g for g in db.season_games(season_id) if g["finished"]],
            "next_game": next_game and {
                "day": next_game.day,
                "away": names[next_game.away_key],
                "home": names[next_game.home_key],
            },
            "standings": [
                {"key": row.key, "team": names[row.key], "W": row.wins,
                 "L": row.losses, "PCT": average(row.pct),
                 "GB": "-" if row.games_behind == 0 else f"{row.games_behind:g}",
                 "RS": row.runs_scored, "RA": row.runs_allowed,
                 "mine": row.key == state.user_team_key}
                for row in state.standings
            ],
            "leaders": {
                "AVG": leaders(stats.batting_average_leaders(_LEADERS), average),
                "HR": leaders(stats.home_run_leaders(_LEADERS), str),
                "RBI": leaders(stats.rbi_leaders(_LEADERS), str),
                "SB": leaders(stats.stolen_base_leaders(_LEADERS), str),
                "ERA": leaders(stats.era_leaders(_LEADERS), "{:.2f}".format),
                "SO": leaders(stats.strikeout_leaders(_LEADERS), str),
            },
            "results": [
                {"day": r.day, "away": names[r.away_key], "home": names[r.home_key],
                 "away_score": r.away_score, "home_score": r.home_score,
                 "innings": r.innings}
                for r in reversed(state.results[-20:])
            ],
        }
