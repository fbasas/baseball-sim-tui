"""The web server: JSON endpoints under /api and the static screen at /.

Run it locally with ``uvicorn --factory src.web.app:create_app``.

Settings come from the environment:

* ``LAHMAN_DB``     player database (default ``data/lahman.sqlite``)
* ``RETRO_DB``      real games (default ``data/retrosheet.sqlite``); optional
* ``APP_DATA_DIR``  where games and seasons are kept (default ``data/web``)
* ``APP_PASSWORD``  if set, the browser asks for it before showing anything
* ``ANNOUNCER_API_KEY``    a Claude API key; lets listeners turn on an AI announcer
* ``ANNOUNCER_DAILY_CAP``  the most it may spend in a day, in dollars (default 5)
* ``ELEVENLABS_API_KEY``   an ElevenLabs key; lets listeners hear the announcer's voice
* ``ELEVENLABS_VOICE_ID``  another voice; the default exists only in Fred's account
* ``SPEECH_DAILY_CAP``     the most the voice may spend in a day, in dollars (default 6)
* ``ALLOW_NO_PASSWORD``  set to ``1`` to run on Railway without a password;
  otherwise the app refuses to start there without one
"""

import base64
import binascii
import datetime
import json
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, List, Literal, Optional

from fastapi import FastAPI, Path as UrlPath, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AfterValidator, BaseModel, Field

from src.announcer import STYLES
from src.data.schedule_ingest import schedule_available_for
from src.season.schedule import VALID_GAMES_PER_OPPONENT, VALID_LEAGUE_SIZES
from src.series.state import VALID_SERIES_LENGTHS
from src.web.booth import Booth
from src.web.errors import WebError
from src.web.service import Service
from src.web.speech import Speech

_ROOT = Path(__file__).resolve().parents[2]
_STATIC = Path(__file__).parent / "static"

# The largest real request, a new eight-team league, is well under 1 KB.
MAX_BODY_BYTES = 16 * 1024

_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


def _storable(text: str) -> str:
    """Refuse lone surrogates, which JSON can carry but SQLite can't store."""
    try:
        text.encode()
    except UnicodeEncodeError:
        raise ValueError("not valid text") from None
    return text


Text = Annotated[str, AfterValidator(_storable)]
Voice = Literal[tuple(STYLES)]
Year = Annotated[int, UrlPath(ge=1800, le=2200)]


class TeamPick(BaseModel):
    team_id: Text = Field(min_length=1, max_length=8)
    year: int = Field(ge=1800, le=2200)

    @property
    def pair(self):
        return self.team_id, self.year


class NewGame(BaseModel):
    away: TeamPick
    home: TeamPick
    manage: Optional[Literal["away", "home"]] = None
    voice: Optional[Voice] = None


class NewSeries(BaseModel):
    away: TeamPick
    home: TeamPick
    best_of: Literal[VALID_SERIES_LENGTHS]
    manage: Optional[Literal["away", "home"]] = None


class Batter(BaseModel):
    id: Text = Field(max_length=20)
    position: Literal["C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"]


class StartingLineup(BaseModel):
    """What the user changed before the first pitch; nothing keeps it all."""

    starter: Optional[Text] = Field(default=None, max_length=20)
    order: Optional[List[Batter]] = Field(default=None, min_length=9, max_length=9)


class Advance(BaseModel):
    until: Literal["play", "half", "end"] = "play"


class Line(BaseModel):
    entry: int = Field(ge=0, le=100_000)
    text: Text = Field(min_length=1, max_length=4000)


class VoiceChoice(BaseModel):
    voice: Optional[Voice]


class Substitution(BaseModel):
    player_in: Text = Field(max_length=20)
    replaces: Optional[Text] = Field(default=None, max_length=20)
    kind: Optional[Literal["pitcher", "hitter"]] = None


class Steal(BaseModel):
    runner: Text = Field(max_length=20)
    base: Literal["second", "third"]


class NewSeason(BaseModel):
    name: Text = Field(default="", max_length=60)
    teams: List[TeamPick] = Field(min_length=2, max_length=max(VALID_LEAGUE_SIZES))
    games_per_opponent: int
    manage: Optional[int] = None


class RealSeason(BaseModel):
    year: int = Field(ge=1800, le=2200)
    manage: Optional[Text] = Field(default=None, min_length=1, max_length=8)
    shuffled: bool = False


class RealGame(BaseModel):
    mode: Literal["replay", "resim"]
    manage: Optional[Literal["away", "home"]] = None
    voice: Optional[Voice] = None


class SimSeason(BaseModel):
    through: Literal["day", "my_game", "end"] = "day"


class LimitBody:
    """Refuse a large request body before any of the app reads it."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        body = b""
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if len(body) > MAX_BODY_BYTES:
                refusal = JSONResponse(
                    {"detail": "That request is too large."}, status_code=413,
                    headers={"Connection": "close"},
                )
                return await refusal(scope, receive, send)
            if not message.get("more_body"):
                break

        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)


def _check_password_set(password: Optional[str]) -> None:
    """On Railway a forgotten password would open the app to everyone."""
    on_railway = any(name.startswith("RAILWAY_") for name in os.environ)
    if on_railway and not password and os.environ.get("ALLOW_NO_PASSWORD") != "1":
        raise RuntimeError(
            "APP_PASSWORD is not set, so anyone could use and delete everything "
            "here. Set it in the service's variables, or set ALLOW_NO_PASSWORD=1 "
            "if that is what you want."
        )


def _password_ok(header: str, password: str) -> bool:
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        given = base64.b64decode(encoded, validate=True).partition(b":")[2]
    except (binascii.Error, ValueError):
        return False
    return secrets.compare_digest(given, password.encode())


def create_app(
    lahman_path: Optional[Path] = None,
    data_dir: Optional[Path] = None,
    password: Optional[str] = None,
    make_booth=Booth.from_environment,
    retro_path: Optional[Path] = None,
    make_speech=Speech.from_environment,
) -> FastAPI:
    password = (password or os.environ.get("APP_PASSWORD") or "").strip() or None
    _check_password_set(password)
    service = Service(
        lahman_path or Path(os.environ.get("LAHMAN_DB", _ROOT / "data/lahman.sqlite")),
        retro_path or Path(os.environ.get("RETRO_DB", _ROOT / "data/retrosheet.sqlite")),
        data_dir or Path(os.environ.get("APP_DATA_DIR", _ROOT / "data/web")),
        make_booth,
        make_speech,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        service.booth.close()
        service.speech.close()

    app = FastAPI(title="Baseball radio", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.service = service

    # The last one added runs first: headers, then the password, then the body.
    app.add_middleware(LimitBody)

    @app.middleware("http")
    async def require_password(request: Request, call_next):
        if password and request.url.path != "/api/health":
            if not _password_ok(request.headers.get("authorization", ""), password):
                return Response(
                    "Password required.", status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="Baseball radio"'},
                )
        return await call_next(request)

    @app.middleware("http")
    async def add_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(_HEADERS)
        return response

    @app.exception_handler(RequestValidationError)
    async def show_invalid(_: Request, exc: RequestValidationError):
        # Say what is wrong without echoing what was sent.
        problems = [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse({"detail": problems}, status_code=422)

    @app.exception_handler(WebError)
    async def show_error(_: Request, exc: WebError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.get("/api/health")
    def health():
        ok = service.ready()
        return JSONResponse({"ok": ok}, status_code=200 if ok else 503)

    @app.get("/api/options")
    def options():
        return {
            "years": service.years(),
            "voices": service.booth.voices(),
            "speech": service.speech.open,
            "league_sizes": VALID_LEAGUE_SIZES,
            "games_per_opponent": VALID_GAMES_PER_OPPONENT,
            "series_lengths": VALID_SERIES_LENGTHS,
            "real_seasons": [y for y in service.years() if schedule_available_for(y)],
        }

    @app.get("/api/teams/{year}")
    def teams(year: Year):
        return service.teams(year)

    @app.get("/api/games")
    def games():
        return service.list_games()

    @app.post("/api/games", status_code=201)
    def new_game(body: NewGame):
        return service.create_game(
            body.away.pair, body.home.pair, body.manage, body.voice)

    @app.get("/api/games/{game_id}")
    def game(game_id: str):
        return service.get_game(game_id)

    @app.post("/api/games/{game_id}/play-ball")
    def play_ball(game_id: str, body: StartingLineup):
        order = body.order and [(batter.id, batter.position) for batter in body.order]
        return service.play_ball(game_id, body.starter, order)

    @app.post("/api/games/{game_id}/advance")
    def advance(game_id: str, body: Advance):
        return service.advance(game_id, body.until)

    @app.post("/api/games/{game_id}/substitute")
    def substitute(game_id: str, body: Substitution):
        return service.substitute(game_id, body.player_in, body.replaces, body.kind)

    @app.post("/api/games/{game_id}/steal")
    def steal(game_id: str, body: Steal):
        return service.steal(game_id, body.runner, body.base)

    @app.post("/api/games/{game_id}/voice")
    def set_voice(game_id: str, body: VoiceChoice):
        return service.set_voice(game_id, body.voice)

    @app.get("/api/games/{game_id}/calls")
    def calls(game_id: str, since: Annotated[int, Query(ge=0, le=100_000)] = 0):
        return service.calls(game_id, since)

    @app.post("/api/games/{game_id}/speech")
    def speech(game_id: str, body: Line):
        """One JSON object a line: sound as it is made, and when each word begins."""
        chunks = service.speak(game_id, body.entry, body.text)
        return StreamingResponse(
            (json.dumps(chunk) + "\n" for chunk in chunks),
            media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    @app.delete("/api/games/{game_id}", status_code=204)
    def delete_game(game_id: str):
        service.delete_game(game_id)

    @app.get("/api/real-games/seasons")
    def real_seasons():
        return service.real_seasons()

    @app.get("/api/real-games/seasons/{year}/teams")
    def real_teams(year: Year):
        return service.real_teams(year)

    @app.get("/api/real-games")
    def real_games(
        season: Annotated[int, Query(ge=1800, le=2200)],
        date: Annotated[Optional[datetime.date], Query()] = None,
        team: Annotated[Optional[str], Query(max_length=8)] = None,
        offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    ):
        day = int(date.strftime("%Y%m%d")) if date else None
        return service.find_real_games(season, day, team, offset)

    @app.get("/api/real-games/{gid}")
    def real_game(gid: str):
        return service.real_game(gid)

    @app.post("/api/real-games/{gid}/play", status_code=201)
    def play_real_game(gid: str, body: RealGame):
        return service.play_real_game(gid, body.mode, body.manage, body.voice)

    @app.get("/api/seasons")
    def seasons():
        return service.list_seasons()

    @app.post("/api/seasons", status_code=201)
    def new_season(body: NewSeason):
        return service.create_season(
            body.name, [t.pair for t in body.teams],
            body.games_per_opponent, body.manage,
        )

    @app.post("/api/series", status_code=201)
    def new_series(body: NewSeries):
        return service.create_series(
            body.away.pair, body.home.pair, body.best_of, body.manage)

    @app.post("/api/real-seasons", status_code=201)
    def new_real_season(body: RealSeason):
        return service.create_real_season(body.year, body.manage, body.shuffled)

    @app.get("/api/seasons/{season_id}")
    def season(season_id: str):
        return service.get_season(season_id)

    @app.post("/api/seasons/{season_id}/sim")
    def sim_season(season_id: str, body: SimSeason):
        return service.sim_season(season_id, body.through)

    @app.post("/api/seasons/{season_id}/play")
    def play_season_game(season_id: str):
        return service.play_season_game(season_id)

    @app.get("/api/seasons/{season_id}/teams/{key}")
    def season_team(season_id: str, key: str):
        return service.season_team(season_id, key)

    @app.delete("/api/seasons/{season_id}", status_code=204)
    def delete_season(season_id: str):
        service.delete_season(season_id)

    app.mount("/", StaticFiles(directory=_STATIC, html=True), name="static")
    return app
