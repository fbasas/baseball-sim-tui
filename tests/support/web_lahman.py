"""A small, complete Lahman database for the web tests, built offline.

Four invented teams, each with enough batters at every position and enough
pitchers for the manager AI to run a whole game and a short season.
"""

import sqlite3
from pathlib import Path
from typing import Tuple

YEAR = 1950
TEAMS: Tuple[Tuple[str, str], ...] = (
    ("AAA", "Akron Aces"),
    ("BBB", "Boise Bears"),
    ("CCC", "Camden Comets"),
    ("DDD", "Dayton Dukes"),
)

_POSITIONS = ["c", "1b", "2b", "3b", "ss", "lf", "cf", "rf"]
_BATTING = [
    "G", "AB", "R", "H", '"2B"', '"3B"', "HR", "RBI", "SB", "CS", "BB", "SO",
    "HBP", "SF", "SH", "GIDP",
]
_PITCHING = [
    "G", "GS", "W", "L", "IPouts", "H", "R", "ER", "HR", "BB", "SO", "HBP",
    "BFP", "WP", "SV", "CG", "SHO", "GF",
]
_GAMES = [f"G_{pos}" for pos in _POSITIONS]


def build_web_lahman(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript(f"""
        CREATE TABLE People (playerID, nameFirst, nameLast, bats, throws);
        CREATE TABLE Teams (yearID, lgID, teamID, name, BPF, PPF, G, divID, teamIDretro);
        CREATE TABLE Batting (playerID, yearID, teamID, {", ".join(_BATTING)});
        CREATE TABLE Pitching (playerID, yearID, teamID, {", ".join(_PITCHING)});
        CREATE TABLE Appearances (yearID, teamID, playerID, {", ".join(_GAMES)}, G_dh);
    """)

    def insert(table: str, *values) -> None:
        marks = ", ".join("?" * len(values))
        conn.execute(f"INSERT INTO {table} VALUES ({marks})", values)

    def batting(pid: str, team: str, at_bats: int) -> None:
        hits = at_bats * 27 // 100
        insert("Batting", pid, YEAR, team, 150, at_bats, hits // 2, hits,
               hits // 6, hits // 40, hits // 10, hits // 2, 3, 2,
               at_bats // 10, at_bats // 9, 2, 3, 4, 8)

    for team, name in TEAMS:
        insert("Teams", YEAR, "AL", team, name, 100, 100, 154, None, team)
        # Two men at each position (a regular and a backup) and one extra bat.
        for index in range(17):
            pid = f"{team.lower()}b{index:02d}"
            regular = index < 8
            insert("People", pid, "Bat", f"{team.title()}{index}", "LR"[index % 2], "R")
            batting(pid, team, 550 - index * 5 if regular else 200 - index * 5)
            games = [0] * 8
            games[index % 8] = 140 if regular else 30
            insert("Appearances", YEAR, team, pid, *games, 0)
        for index in range(9):
            pid = f"{team.lower()}p{index:02d}"
            starter = index < 5
            outs = 600 if starter else 210
            insert("People", pid, "Arm", f"{team.title()}{index}", "R", "LR"[index % 2])
            batting(pid, team, 60 if starter else 10)
            insert("Pitching", pid, YEAR, team, 32 if starter else 45,
                   30 if starter else 0, 14, 11, outs, outs // 3, outs // 6,
                   outs // 7, outs // 40, outs // 9, outs // 6, 4, outs * 14 // 10,
                   5, 0 if starter else 8, 10 if starter else 0, 2,
                   2 if starter else 30)
            insert("Appearances", YEAR, team, pid, *([0] * 8), 0)
    conn.commit()
    conn.close()
    return path
