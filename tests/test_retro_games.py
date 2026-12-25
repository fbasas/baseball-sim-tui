"""Import, replay and re-simulation of real games, on a small made-up season.

The fixture builds a season ZIP in Retrosheet's published CSV layout and a
matching Lahman database, so nothing here needs the network or real data files.
"""

import csv
import http.client
import io
import sqlite3
import sys
import zipfile
import zlib

import pytest

from scripts import build_retro_db
from src.data.lahman import LahmanRepository
from src.data.retro_games import (
    _FLAGS,
    _GAME_COLUMNS,
    _PLAY_COLUMNS,
    OUTCOMES,
    RetrosheetImportError,
    classify_outcome,
    import_season,
)
from src.game.historical import (
    HistoricalGameError,
    RetroGameRepository,
    replay,
    resimulate,
)
from src.game.retro_event import describe_play

YEAR = 1975
GID = "HHH197504010"
VIS = [f"visi{i}001" for i in range(1, 10)]
HOM = [f"home{i}001" for i in range(1, 10)]
VIS_P, HOM_P = VIS[8], "hpit1001"  # visitors' pitcher bats ninth; home has a DH
RELIEVER, PINCH = "vrel1001", "vpin1001"
VIS_POS = [8, 6, 3, 7, 9, 5, 4, 2, 1]
HOM_POS = [8, 6, 3, 7, 9, 5, 4, 2, 10]


def fielders(ids, positions, pitcher):
    by_pos = dict(zip(positions, ids))
    by_pos[1] = pitcher
    return [by_pos[i] for i in range(1, 10)]


def make_play(half, batter, event, outs, outs_after, flags=(), **extra):
    order, pos = (VIS, VIS_POS) if half == 0 else (HOM, HOM_POS)
    field = (
        fielders(HOM[:8], HOM_POS[:8], HOM_P) if half == 0
        else fielders(VIS, VIS_POS, VIS_P)
    )
    row = dict.fromkeys(_PLAY_COLUMNS, "")
    row.update(dict.fromkeys(_FLAGS, "0"))
    row.update({f: "1" for f in flags})
    row.update({f"l{i}": p for i, p in enumerate(order, 1)})
    row.update({f"lf{i}": p for i, p in enumerate(pos, 1)})
    row.update({f"f{i}": field[i - 1] for i in range(2, 10)})
    row.update(
        gid=GID, event=event, inning=1, top_bot=half, vis_home=half,
        batter=batter, pitcher=field[0], balls="?", strikes="?",
        outs_pre=outs, outs_post=outs_after, rbi="0", pbp="full",
    )
    row.update(extra)
    return row


def default_plays():
    return [
        make_play(0, VIS[0], "S8/L8", 0, 0, ("pa", "single"), br1_post=VIS[0]),
        make_play(0, VIS[1], "HR/F78", 0, 0, ("pa", "hr"), br1_pre=VIS[0],
                  run_b=VIS[1], run1=VIS[0], prun_b=HOM_P, prun1=HOM_P,
                  ur_b="0", ur1="1", rbi="2"),
        make_play(0, VIS[2], "K", 0, 1, ("pa", "k")),
        # A pinch hitter bats for the pitcher and hits into a double play.
        make_play(0, PINCH, "64(1)3/GDP/G6", 1, 3, ("pa", "gdp", "ground"),
                  l9=PINCH, lf9="11", br1_pre=VIS[0]),
        make_play(1, HOM[0], "W", 0, 0, ("pa", "walk"), pitcher=RELIEVER,
                  br1_post=HOM[0]),
        # He scores, but the run belongs to the pitcher who was replaced.
        make_play(1, HOM[1], "D7/L7.1-H", 0, 0, ("pa", "double"),
                  pitcher=RELIEVER, br1_pre=HOM[0], br2_post=HOM[1],
                  run1=HOM[0], prun1=VIS_P, rbi="1"),
    ]


def to_csv(rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def season_zip(
    plays=None, drop_column=None, vis_center_fielder=VIS[0],
    vis_right_fielder=VIS[4], header=None,
):
    plays = default_plays() if plays is None else plays
    if drop_column:
        plays = [{k: v for k, v in p.items() if k != drop_column} for p in plays]

    def game(gid, **extra):
        row = dict.fromkeys(_GAME_COLUMNS, "")
        row.update(gid=gid, visteam="VVV", hometeam="HHH", site="HHH01",
                   date=gid[3:11], number="0", usedh="true", timeofgame="154",
                   attendance="24105", temp="0", sky="unknown", windspeed="-1",
                   gametype="regular", vruns="2", hruns="1", **(header or {}))
        return {**row, **extra}

    def side(gid, vishome, order, field, stattype="value"):
        row = {"gid": gid, "stattype": stattype, "vishome": vishome}
        row.update({f"start_l{i}": p for i, p in enumerate(order, 1)})
        row.update({f"start_f{i}": p for i, p in enumerate(field, 1)})
        return row

    vis_field = [*fielders(VIS, VIS_POS, VIS_P), ""]
    vis_field[7], vis_field[8] = vis_center_fielder, vis_right_fielder
    home_field = [*fielders(HOM[:8], HOM_POS[:8], HOM_P), HOM[8]]
    everyone = [*VIS, *HOM, HOM_P, RELIEVER, PINCH]
    members = {
        "gameinfo": [game(GID), game("HHH197504020", vruns="5", hruns="3")],
        "teamstats": [
            side(GID, "v", VIS, vis_field), side(GID, "h", HOM, home_field),
            side(GID, "h", [""] * 9, [""] * 10, stattype="lower"),
        ],
        "allplayers": [
            {"id": p, "first": p[:4].title(), "last": p[4], "bat": "R", "throw": "L"}
            for p in everyone
        ],
        "plays": plays,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, rows in members.items():
            zf.writestr(f"{YEAR}{name}.csv", to_csv(rows))
    return buffer.getvalue()


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "retrosheet.sqlite"
    conn = sqlite3.connect(path)
    import_season(conn, YEAR, season_zip())
    conn.close()
    return path


@pytest.fixture
def repo(db):
    with RetroGameRepository(str(db)) as repo:
        yield repo


@pytest.fixture
def lahman(tmp_path):
    path = tmp_path / "lahman.sqlite"
    conn = sqlite3.connect(path)
    batting = ("AB R H 2B 3B HR RBI SB CS BB SO HBP SF SH GIDP").split()
    pitching = ("GS W L IPouts H R ER HR BB SO HBP BFP WP SV CG SHO GF").split()
    spots = ("G_c G_1b G_2b G_3b G_ss G_lf G_cf G_rf G_dh").split()

    def table(name, columns):
        conn.execute(f"CREATE TABLE {name} ({','.join(chr(34) + c + chr(34) for c in columns)})")

    def insert(name, values):
        conn.execute(f"INSERT INTO {name} VALUES ({','.join('?' * len(values))})", values)

    table("People", "playerID nameFirst nameLast bats throws retroID".split())
    table("Teams", "yearID lgID teamID name BPF PPF G divID teamIDretro".split())
    table("Batting", ["playerID", "yearID", "teamID", "G", *batting])
    table("Pitching", ["playerID", "yearID", "teamID", "G", *pitching])
    table("Appearances", ["playerID", "yearID", "teamID", *spots])
    codes = {2: 0, 3: 1, 4: 2, 5: 3, 6: 4, 7: 5, 8: 6, 9: 7, 10: 8}
    for team, order, positions, arms in (
        ("VVV", [*VIS[:8], PINCH], [*VIS_POS[:8], 10], [VIS_P, RELIEVER]),
        ("HHH", HOM, HOM_POS, [HOM_P]),
    ):
        insert("Teams", (YEAR, "AL", team, team, 100, 100, 162, "E", team))
        for pid in [*order, *arms]:
            insert("People", (f"L{pid}", pid[:4], pid[4], "R", "R", pid))
        for pid, pos in zip(order, positions):
            insert("Batting", (f"L{pid}", YEAR, team, 150, 500, 70, 140, 25, 4,
                               15, 70, 5, 3, 50, 80, 3, 4, 3, 10))
            games = [0] * 9
            games[codes[pos]] = 150
            insert("Appearances", (f"L{pid}", YEAR, team, *games))
        for i, pid in enumerate(arms):
            insert("Batting", (f"L{pid}", YEAR, team, 35, 60, 2, 5, 0, 0, 0, 1,
                               0, 0, 2, 30, 0, 0, 5, 1))
            insert("Pitching", (f"L{pid}", YEAR, team, 40, 35 if i == 0 else 0,
                                15, 10, 700, 210, 90, 80, 18, 70, 150, 4, 950,
                                5, 0 if i == 0 else 20, 8, 2, 5))
    conn.commit()
    conn.close()
    with LahmanRepository(str(path)) as repo:
        yield repo


class TestImport:
    def test_reimport_replaces_the_season(self, db):
        conn = sqlite3.connect(db)
        counts = [
            conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("retro_games", "retro_plays", "retro_lineups")
        ]
        assert import_season(conn, YEAR, season_zip()) == {
            "games": 2, "games_with_plays": 1, "plays": 6,
        }
        assert counts == [
            conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("retro_games", "retro_plays", "retro_lineups")
        ]

    def test_bad_file_leaves_the_season_untouched(self, db):
        conn = sqlite3.connect(db)
        with pytest.raises(RetrosheetImportError, match="br1_post"):
            import_season(conn, YEAR, season_zip(drop_column="br1_post"))
        assert conn.execute("SELECT COUNT(*) FROM retro_plays").fetchone()[0] == 6

    def test_only_lineup_changes_are_stored(self, db):
        rows = sqlite3.connect(db).execute(
            "SELECT seq, side, kind, idx FROM retro_lineups WHERE seq > 0 ORDER BY seq"
        ).fetchall()
        # The pinch hitter in slot 9, then the reliever on the mound.
        assert rows == [(4, 0, 0, 9), (5, 0, 1, 1)]

    def test_unknown_values_become_null(self, repo):
        details = repo.load(GID).details
        assert details["temp"] is None and details["sky"] is None
        assert details["windspeed"] is None and details["minutes"] == 154

    def test_specific_indicator_wins(self):
        flags = dict.fromkeys(_FLAGS, "0")
        flags.update(pa="1", ground="1", gdp="1")
        assert OUTCOMES[classify_outcome(flags)] == "GIDP"
        flags.update(pa="0", gdp="0", ground="0", sb2="1")
        assert OUTCOMES[classify_outcome(flags)] == "STOLEN_BASE"


class TestReplay:
    def test_score_bases_and_substitutions(self, repo):
        plays = list(replay(repo.load(GID)))
        assert [(p.vis_score, p.home_score) for p in plays] == [
            (0, 0), (2, 0), (2, 0), (2, 0), (2, 0), (2, 1),
        ]
        assert plays[0].bases_after == ("Visi 1", None, None)
        assert plays[1].scorers == ("Visi 1", "Visi 2")
        assert plays[3].substitutions == ("Vpin 1 pinch-hits for Visi 9.",)
        assert plays[4].substitutions == ("Vrel 1 replaces Visi 9 on the mound.",)
        assert plays[5].half == "bottom" and plays[5].batting_side == 1

    def test_game_without_play_by_play(self, repo):
        game = repo.load("HHH197504020")
        assert not game.summary.can_replay
        with pytest.raises(HistoricalGameError, match="no play-by-play"):
            list(replay(game))

    def test_find(self, repo):
        assert [g.gid for g in repo.find(date=19750401)] == [GID]
        assert len(repo.find(season=YEAR, team="VVV")) == 2
        assert repo.find(season=YEAR, team="XXX") == []
        assert repo.seasons() == [
            {"season": YEAR, "games": 2, "full": 1, "deduced": 0, "none": 1}
        ]


class TestResimulate:
    def test_uses_the_real_lineups_and_is_repeatable(self, repo, lahman):
        game = repo.load(GID)
        first = resimulate(game, lahman, seed=3)
        assert first.result.away_batter_starts == [f"L{p}" for p in VIS]
        assert first.result.home_starter == f"L{HOM_P}"
        last = first.plays[-1]
        assert (last.vis_score, last.home_score) == (
            first.result.away_score, first.result.home_score
        )
        assert last.vis_score != last.home_score
        assert resimulate(game, lahman, seed=3).plays == first.plays

    def test_steals_are_plays_of_their_own(self, repo, lahman):
        game, kinds = repo.load(GID), set()
        for seed in range(40):
            sim = resimulate(game, lahman, seed=seed)
            tried = [p for p in sim.plays if p.outcome in ("STOLEN_BASE", "CAUGHT_STEALING")]
            lines = sim.result.box_score.batting_lines.values()
            assert len(tried) == sum(line["SB"] + line["CS"] for line in lines)
            for play in tried:
                assert (play.runs, play.outs_after - play.outs_before) == \
                    (0, int(play.outcome == "CAUGHT_STEALING"))
                assert play.bases_before != play.bases_after
            kinds |= {p.outcome for p in tried}
        assert kinds == {"STOLEN_BASE", "CAUGHT_STEALING"}

    def test_replaced_pitcher_never_bats_or_pitches_again(self, repo, lahman):
        game, changed = repo.load(GID), 0
        for seed in range(25):
            sim = resimulate(game, lahman, seed=seed)
            old, new = "visi 9", "vrel 1"
            # Once the reliever is on the mound the starter is out of the game.
            for i, play in enumerate(sim.plays):
                if play.pitcher == new:
                    changed += 1
                    later = sim.plays[i:]
                    assert all(old not in (p.batter, p.pitcher) for p in later)
                    break
        assert changed

    def test_team_missing_from_lahman(self, repo, lahman):
        lahman.conn.execute("DELETE FROM Teams WHERE teamID = 'VVV'")
        with pytest.raises(HistoricalGameError, match="not in the Lahman database"):
            resimulate(repo.load(GID), lahman)

    def test_unknown_lineups(self, repo, lahman):
        with pytest.raises(HistoricalGameError, match="incomplete"):
            resimulate(repo.load("HHH197504020"), lahman)


    def _games(self, repo, lahman, seeds=25):
        game = repo.load(GID)
        return [resimulate(game, lahman, seed=seed) for seed in range(seeds)]

    def test_pitcher_who_never_bats_hits_like_a_pitcher(self, repo, lahman):
        lahman.conn.execute(
            'UPDATE Batting SET AB=0, H=0, "2B"=0, RBI=0, R=0, BB=0, SO=0, SH=0, '
            "GIDP=0 WHERE playerID = ?", (f"L{VIS_P}",),
        )
        team = resimulate(repo.load(GID), lahman, seed=1).vis_team
        line = team.batting_stats[f"L{VIS_P}"]
        assert line.plate_appearances > 0
        assert line.hits / line.at_bats < 0.12  # the other pitchers hit .083
        assert line.home_runs == 0

    def test_two_way_player_keeps_his_own_batting(self, repo, lahman):
        lahman.conn.execute(
            "UPDATE Batting SET G=150, AB=500, H=150 WHERE playerID = ?",
            (f"L{VIS_P}",),
        )
        team = resimulate(repo.load(GID), lahman, seed=1).vis_team
        assert team.batting_stats[f"L{VIS_P}"].hits == 150

    def test_fielder_who_can_pitch_never_holds_two_slots(self, repo, lahman):
        # The only other arm on the staff is already playing center field.
        fielder = f"L{VIS[0]}"
        lahman.conn.execute(
            "UPDATE Pitching SET playerID = ? WHERE playerID = ?",
            (fielder, f"L{RELIEVER}"),
        )
        for sim in self._games(repo, lahman):
            order = [slot.player_id for slot in sim.vis_team.lineup.slots]
            assert len(set(order)) == 9
            assert all(p.batter not in p.bases_before for p in sim.plays)

    @pytest.mark.parametrize("player, vis_keeps", [
        (HOM[0], False),  # started for the home side
        (RELIEVER, True),  # came in for the visitors
        ("hben1001", False),  # did not play: on neither roster
    ])
    def test_traded_player_is_on_one_team_at_most(self, repo, lahman, player, vis_keeps):
        if player == "hben1001":
            lahman.conn.execute(
                "INSERT INTO People VALUES (?, 'Bench', '1', 'R', 'R', ?)",
                (f"L{player}", player),
            )
        for table in ("Batting", "Pitching"):
            lahman.conn.execute(f"DELETE FROM {table} WHERE playerID=?", (f"L{player}",))
        for team in ("VVV", "HHH"):
            lahman.conn.execute(
                "INSERT INTO Batting SELECT ?, yearID, ?, G, " + ", ".join(
                    f'"{c}"' for c in "AB R H 2B 3B HR RBI SB CS BB SO HBP SF SH GIDP".split()
                ) + " FROM Batting WHERE playerID=?", (f"L{player}", team, f"L{VIS[1]}"),
            )
        sim = resimulate(repo.load(GID), lahman, seed=0)
        on_vis = sim.vis_team.get_player(f"L{player}") is not None
        on_home = sim.home_team.get_player(f"L{player}") is not None
        assert on_vis == vis_keeps
        assert on_home == (player == HOM[0])

    def test_play_rbi_match_the_box_score(self, repo, lahman):
        for sim in self._games(repo, lahman):
            box = sim.result.box_score.batting_lines.values()
            assert sum(p.rbi for p in sim.plays) == sum(line["RBI"] for line in box)


class TestStarterWhoNeverFielded:
    """He bats in the first, then a teammate takes his place in the field."""

    def _load(self, tmp_path, plays):
        path = tmp_path / "left.sqlite"
        conn = sqlite3.connect(path)
        data = season_zip(plays, vis_center_fielder="vsub1001")
        import_season(conn, YEAR, data)
        conn.close()
        with RetroGameRepository(str(path)) as repo:
            return repo.load(GID)

    def test_position_comes_from_his_first_play(self, tmp_path, lahman):
        game = self._load(tmp_path, default_plays())
        assert game.lineups[0][0].position == VIS_POS[0]
        assert resimulate(game, lahman, seed=1).plays

    def test_teammates_who_shifted_get_their_own_positions(self, tmp_path, lahman):
        # The right fielder moves to center once the starter there is gone, so
        # he is listed as the starting center fielder.
        conn = sqlite3.connect(tmp_path / "left.sqlite")
        import_season(conn, YEAR, season_zip(
            vis_center_fielder=VIS[4], vis_right_fielder="vsub1001",
        ))
        conn.close()
        with RetroGameRepository(str(tmp_path / "left.sqlite")) as repo:
            game = repo.load(GID)
        assert [e.position for e in game.lineups[0]] == VIS_POS
        assert resimulate(game, lahman, seed=1).plays

    def test_unknown_position_is_a_clear_error(self, tmp_path, lahman):
        plays = [{**p, "lf1": ""} for p in default_plays()]
        with pytest.raises(HistoricalGameError, match="position in .* is unknown"):
            resimulate(self._load(tmp_path, plays), lahman, seed=1)


@pytest.mark.parametrize("error", [
    zipfile.BadZipFile("truncated"), http.client.IncompleteRead(b""),
    csv.Error("bad row"), TimeoutError("slow"), zlib.error("damaged"),
])
def test_one_bad_season_does_not_stop_the_run(tmp_path, monkeypatch, capsys, error):
    def download(year):
        if year == YEAR:
            raise error
        return season_zip()

    db = tmp_path / "run.sqlite"
    monkeypatch.setattr(build_retro_db, "download_season", download)
    monkeypatch.setattr(sys, "argv", [
        "build_retro_db.py", "--start", str(YEAR), "--end", str(YEAR + 1),
        "--db", str(db),
    ])
    assert build_retro_db.main() == 1
    assert f"Not imported: {YEAR}" in capsys.readouterr().err
    assert sqlite3.connect(db).execute(
        "SELECT DISTINCT season FROM retro_games"
    ).fetchall() == [(YEAR + 1,)]


@pytest.mark.parametrize("event, outcome, runners, scorers, expected", [
    ("S7/L7", "SINGLE", {}, [], "Al singles to left on a line drive."),
    ("S8/G4", "SINGLE", {}, [], "Al singles to center on a ground ball."),
    ("D9/L3", "DOUBLE", {}, [], "Al doubles to right on a line drive."),
    ("HR/7LD", "HOME_RUN", {}, ["Al"], "Al homers to left."),
    ("HR/F8", "HOME_RUN", {"1": "Bo"}, ["Bo", "Al"],
     "Al homers to center on a fly ball, a 2-run homer. Bo scores."),
    ("HR/F8", "HOME_RUN", {"1": "Bo", "2": "Cy", "3": "Di"},
     ["Di", "Cy", "Bo", "Al"], "Al homers to center on a fly ball, a grand slam."),
    ("643/G6", "GROUNDOUT", {}, [], "Al grounds out (6-4-3)."),
    ("64(1)3/GDP/G6", "GIDP", {"1": "Bo"}, [], "Al grounds into a double play (6-4-3)."),
    ("54(1)/FO/G5", "GROUNDOUT", {"1": "Bo"}, [], "Al grounds into a force out (5-4)."),
    ("8/SF/F8.3-H", "SACRIFICE_FLY", {"3": "Di"}, ["Di"],
     "Al hits a sacrifice fly to center. Di scores."),
    ("3/P3F", "FLYOUT", {}, [], "Al pops out to the first baseman in foul territory."),
    ("K+SB2", "STRIKEOUT", {"1": "Bo"}, [], "Al strikes out; Bo steals second."),
    ("SB3;SB2", "STOLEN_BASE", {"1": "Bo", "2": "Cy"}, [], "Cy steals third, Bo steals second."),
    ("CS2(26)", "CAUGHT_STEALING", {"1": "Bo"}, [], "Bo is caught stealing second."),
    ("S9/L9.1X3(95)", "SINGLE", {"1": "Bo"}, [],
     "Al singles to right on a line drive. Bo is out at third (9-5)."),
    ("99", "OUT", {}, [], "Al is out."),
    ("99/SH.1-2", "SACRIFICE_HIT", {"1": "Bo"}, [], "Al lays down a sacrifice bunt."),
    ("S7.1X3(99)", "SINGLE", {"1": "Bo"}, [], "Al singles to left. Bo is out at third."),
    ("E6/G6", "REACHED_ON_ERROR", {}, [], "Al reaches on an error by the shortstop."),
])
def test_describe_play(event, outcome, runners, scorers, expected):
    assert describe_play(event, outcome, "Al", runners, scorers) == expected
