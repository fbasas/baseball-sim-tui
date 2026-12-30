"""Real season schedules, fetched from Retrosheet when somebody asks for one.

A year's file is about 15 KB. It is kept in the app's own folder, because the
player database is only ever read.
"""

import http.client
import os
import tempfile
from pathlib import Path
from typing import List, Tuple

from src.data import schedule_ingest
from src.data.lahman import LahmanRepository
from src.web.errors import NotFound, WebError

_TIMEOUT_SECONDS = 20


class NoSchedule(WebError):
    status = 503


class Schedules:
    def __init__(self, folder: Path) -> None:
        self._folder = Path(folder)

    def lend(self, repo: LahmanRepository, year: int) -> None:
        """Let ``repo.get_schedule(year)`` find the year's games.

        They go in a temporary table, which only this connection sees.
        """
        rows = self._rows(year)
        columns = ", ".join(name for name, _ in schedule_ingest.SCHEDULE_COLUMNS)
        repo.conn.execute(f"CREATE TEMP TABLE Schedules ({columns})")
        schedule_ingest.replace_year(repo.conn, year, rows)

    def _rows(self, year: int) -> List[Tuple]:
        if not schedule_ingest.schedule_available_for(year):
            raise NotFound(f"There is no schedule for {year}.")
        path = self._folder / f"{year}.zip"
        if path.is_file():
            try:
                return self._parse(path.read_bytes(), year)
            except NoSchedule:
                pass  # damaged: fetch it again
        url = schedule_ingest.SCHEDULE_URL.format(year=year)
        try:
            data = schedule_ingest.download_zip(url, timeout=_TIMEOUT_SECONDS)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise NoSchedule(
                f"The {year} schedule couldn't be fetched from Retrosheet. "
                "Try again in a few minutes."
            ) from exc
        rows = self._parse(data, year)
        self._keep(path, data)
        return rows

    @staticmethod
    def _parse(data: bytes, year: int) -> List[Tuple]:
        try:
            rows = schedule_ingest.parse_zip_bytes(data, year)
        except Exception as exc:  # zipfile and zlib raise many kinds for a bad file
            raise NoSchedule(f"The {year} schedule from Retrosheet can't be read.") from exc
        if not rows:
            raise NoSchedule(f"The {year} schedule from Retrosheet is empty.")
        return rows

    def _keep(self, path: Path, data: bytes) -> None:
        """Save it whole or not at all. Without it, the next league fetches again."""
        part = None
        try:
            self._folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self._folder, delete=False) as part:
                part.write(data)
            os.replace(part.name, path)
        except OSError:
            if part:
                Path(part.name).unlink(missing_ok=True)
