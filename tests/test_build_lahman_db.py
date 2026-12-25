"""Building the player database from a Lahman CSV release."""

import importlib.util
import io
import sqlite3
import zipfile
from pathlib import Path

import pytest

from src.data.lahman import LahmanRepository

_SCRIPT = Path(__file__).parent.parent / "scripts" / "build_lahman_db.py"
_spec = importlib.util.spec_from_file_location("build_lahman_db", _SCRIPT)
build_lahman_db = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_lahman_db)

# Teams and People start with a byte-order mark, as in the real 2025 release.
_FILES = {
    "People.csv": "\ufeffplayerID,nameFirst,nameLast,bats,throws\n"
                  "judgeaa01,Aaron,Judge,R,R\ngibsojo99,Josh,Gibson,R,R\n",
    "Teams.csv": "\ufeffyearID,lgID,teamID,G,name,BPF,PPF,teamIDretro\n"
                 "2025,AL,NYA,162,New York Yankees,100,99,NYA\n"
                 "1943,NN2,HOM,78,Homestead Grays,,,HOM\n",
    "Batting.csv": "playerID,yearID,stint,teamID,lgID,G,AB,R,H,2B,3B,HR,RBI,SB,CS,"
                   "BB,SO,IBB,HBP,SH,SF,GIDP\n"
                   "judgeaa01,2025,1,NYA,AL,152,541,137,179,30,2,53,114,12,3,"
                   "124,160,36,7,0,7,16\n"
                   "gibsojo99,1943,1,HOM,NN2,69,249,,116,,,20,,,,,,,,,,\n",
    "Pitching.csv": "playerID,yearID,stint,teamID,lgID,G,ERA\n"
                    "skubata99,2025,1,DET,AL,31,2.21\n",
    "Appearances.csv": "yearID,teamID,lgID,playerID,G_rf\n2025,NYA,AL,judgeaa01,95\n",
}


def _release(files) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(f"release/{name}", text.encode("utf-8"))
    return buffer.getvalue()


def test_builds_a_database_the_app_can_read(tmp_path):
    path = tmp_path / "lahman.sqlite"
    build_lahman_db.build_database_from_csv(_release(_FILES), path)
    with LahmanRepository(str(path)) as repo:
        assert repo.get_available_years() == [2025]  # the 1943 club is left out
        assert repo.get_teams_for_year(2025) == [("NYA", "New York Yankees")]
        assert [p.name_last for p in repo.get_team_roster("NYA", 2025)] == ["Judge"]
        assert repo.get_batting_stats("judgeaa01", 2025).home_runs == 53
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT typeof(yearID), typeof(HR), typeof(teamID) "
                            "FROM Batting").fetchall() == [("integer", "integer", "text")]


def test_a_failed_build_leaves_the_old_database_alone(tmp_path):
    path = tmp_path / "lahman.sqlite"
    path.write_bytes(b"old")
    broken = dict(_FILES, **{"Teams.csv": "lgID,teamID\nAL,NYA\n"})
    with pytest.raises(sqlite3.OperationalError):
        build_lahman_db.build_database_from_csv(_release(broken), path)
    assert path.read_bytes() == b"old"
