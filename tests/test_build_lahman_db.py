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
    "People.csv": "\ufeffplayerID,nameFirst,nameLast,bats,throws,retroID\n"
                  "judgeaa01,Aaron,Judge,R,R,judga001\ngibsojo99,Josh,Gibson,R,R,\n",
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


def test_a_retrosheet_id_belongs_to_one_player(tmp_path):
    """Negro League players share some ids with men in the leagues kept."""
    files = dict(_FILES)
    files["People.csv"] = (
        "\ufeffplayerID,nameFirst,nameLast,bats,throws,retroID\n"
        "gibsojo99,Josh,Gibson,R,R,judga001\njudgeaa01,Aaron,Judge,R,R,judga001\n"
        "robercu01,Curt,Roberts,R,R,robec103\n")
    files["Batting.csv"] += "robercu01,1954,1,PIT,NL,134" + "," * 16 + "\n"
    path = tmp_path / "lahman.sqlite"
    build_lahman_db.build_database_from_csv(_release(files), path)
    with LahmanRepository(str(path)) as repo:
        assert repo.retro_to_lahman_player("judga001") == "judgeaa01"
        assert repo.retro_to_lahman_player("robec102") == "robercu01"


def test_real_database_has_no_shared_retrosheet_ids():
    path = Path(__file__).parent.parent / "data" / "lahman.sqlite"
    if not path.exists():
        pytest.skip("lahman.sqlite not found - run build_lahman_db.py first")
    with sqlite3.connect(path) as conn:
        assert conn.execute(
            "SELECT retroID FROM People WHERE retroID <> '' "
            "GROUP BY retroID HAVING COUNT(*) > 1").fetchall() == []


def _install(files, path, **options) -> bool:
    return build_lahman_db.install_database(
        lambda target: build_lahman_db.build_database_from_csv(_release(files), target),
        path, **options)


def test_a_good_build_replaces_the_old_database(tmp_path):
    path = tmp_path / "lahman.sqlite"
    path.write_bytes(b"old")
    assert _install(_FILES, path)
    assert path.read_bytes().startswith(b"SQLite format 3")
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("case", ["unreadable", "missing table", "too few rows"])
def test_a_bad_build_leaves_the_old_database_alone(tmp_path, case):
    path = tmp_path / "lahman.sqlite"
    path.write_bytes(b"old")
    files = dict(_FILES)
    if case == "unreadable":
        files["Teams.csv"] = "lgID,teamID\nAL,NYA\n"
    elif case == "missing table":
        del files["Appearances.csv"]
    assert not _install(files, path, full=case == "too few rows")
    assert path.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [path]


def test_a_cut_off_download_falls_through_to_the_next_source(monkeypatch):
    good = _release(_FILES)
    downloads = {"first": good[: len(good) // 2], "second": good}
    monkeypatch.setattr(build_lahman_db, "download_with_progress", downloads.get)
    assert build_lahman_db.try_download_csv(["first", "second"]) == good
