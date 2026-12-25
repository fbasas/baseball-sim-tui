"""Stolen bases: the odds, the rules, the credit, the calls and the screen."""

import csv
import dataclasses
import io
import json
import random
import sqlite3
import zipfile
from types import SimpleNamespace

import pytest

from src.announcer import checker, fallback
from src.announcer.facts import GameReporter
from src.announcer.reveal import told_after
from src.game.autoplay import play_ai_game
from src.game.engine import GameEngine, check_game_complete, steal_available, transition_half_inning
from src.game.manager_adapter import TeamManagerContext
from src.game.narrative import STEAL_TEMPLATES, generate_steal_text
from src.game.persistence import BoxScore
from src.game.positions import Position
from src.game.state import GameState, InningHalf
from src.manager.manager import ManagerAI
from src.season.stats import SeasonStats
from src.simulation import steals
from src.simulation.game_state import BaseState
from src.simulation.outcomes import AtBatOutcome
from src.simulation.rng import SimulationRNG
from src.simulation.steals import StealChance, StealResult, candidate, steal_chance
from src.tui.screens.box_score_screen import BoxScoreScreen
from src.tui.screens.game_screen import GameScreen
from tests.test_manager_tui_integration import make_batting_stats, make_ctx, make_role_card, make_team

ON_FIRST = BaseState("b0", None, None)


def man(stole=5, caught=2, year=1985, player_id="nobody01"):
    return dataclasses.replace(
        make_batting_stats(player_id), year=year, stolen_bases=stole, caught_stealing=caught)


def odds(runner, bases=ON_FIRST, outs=1, lead=0, pitcher="", year=1985, catcher=None):
    return steal_chance(bases, outs, lead, runner, pitcher, year, catcher)


def result(safe, base=2, runner="b0"):
    return StealResult(StealChance(runner, base, 0.1, safe=700, normal=680), 100 if safe else 900)


# --- The odds ------------------------------------------------------------------


@pytest.mark.parametrize("bases, expected", [
    (BaseState(None, None, None), None),
    (BaseState("a", None, None), ("a", 2)),
    (BaseState("a", None, "c"), ("a", 2)),
    (BaseState(None, "b", None), ("b", 3)),
    (BaseState("a", "b", None), ("b", 3)),  # the lead man only
    (BaseState(None, "b", "c"), None),
    (BaseState("a", "b", "c"), None),
    (BaseState(None, None, "c"), None),  # nobody steals home
])
def test_only_the_lead_man_with_an_open_base_can_go(bases, expected):
    assert candidate(bases) == expected


@pytest.mark.parametrize("year", [1886, 1915, 1955, 1985, 2024])
def test_a_base_stealer_goes_more_often_and_makes_it_more_often(year):
    slow, fast = odds(man(0, 0, year), year=year), odds(man(70, 12, year), year=year)
    assert fast.go > 5 * slow.go
    assert fast.safe > slow.safe
    assert 0 < slow.go < fast.go <= 0.75
    assert 0 < slow.safe < fast.safe < 1000


def test_a_failed_try_or_two_does_not_make_a_man_hopeless():
    typical, unlucky = odds(man(1, 1)), odds(man(0, 2))
    assert 0 < typical.safe - unlucky.safe < 30


def test_men_run_when_it_is_close_and_not_when_it_is_lopsided():
    close, behind = odds(man(20, 8)), odds(man(20, 8), lead=-9)
    assert behind.go < close.go
    assert behind == odds(man(20, 8), lead=-5)  # as far as it goes


def test_normal_is_the_league_against_nobody_in_particular():
    runner = man(30, 10)
    plain = odds(runner)
    with_arms = odds(runner, pitcher="goodedw01", catcher="benchjo01")
    assert with_arms.normal == plain.normal
    assert odds(man(0, 0)).normal == plain.normal


def test_catchers_and_pitchers_matter():
    runner = man(30, 10)
    plain = odds(runner)
    bench, piazza = (odds(runner, catcher=c) for c in ("benchjo01", "piazzmi01"))
    assert bench.go < plain.go and bench.safe < plain.safe < piazza.safe
    assert odds(runner, pitcher="goodedw01").go > plain.go > odds(runner, pitcher="pettian01").go


def test_seasons_without_a_record_of_who_was_caught_still_work():
    # Lahman's zero before 1907 is a blank, not a perfect record.
    before = [odds(man(40, caught, 1900), year=1900).safe for caught in (0, 30)]
    assert before[0] == before[1]
    # From 1907 to 1950 the count from play-by-play replaces Lahman's.
    cobb = [odds(man(96, caught, 1915, "cobbty01"), year=1915).safe for caught in (0, 38)]
    assert cobb[0] == cobb[1]
    assert steals._caught()["cobbty01", 1915] == 38


def test_nobody_recorded_steals_from_1876_to_1885():
    plain = odds(man(0, 0, 1880), year=1880)  # Lahman's blank reads as 0
    assert plain.go > 0.08
    assert abs(plain.safe - plain.normal) <= 1
    assert plain.go > 3 * odds(man(0, 0, 1890), year=1890).go  # there, a man who never ran


def test_teams_of_two_seasons_meet_halfway():
    runner = man(20, 8)
    [low, middle, high] = sorted(odds(runner, year=y).normal for y in (1915, 1985, 2024))
    assert low < middle < high
    assert odds(runner, year=2024).go == odds(runner, year=1915).go  # his own day decides


def test_the_tables_are_complete_and_sane():
    seasons, situations = steals._seasons(), steals._situations()
    assert set(range(1871, 2026)) <= set(seasons)
    for row in seasons.values():
        assert 0.01 < row.habit < 0.6 and 0.35 < row.safe < 0.85
        assert all(0 < go < 3 for go in row.go)
    starts = {start for start, *_ in situations}
    assert set(situations) == {(s, base, outs) for s in starts for base in (2, 3) for outs in (0, 1, 2)}
    for arm in steals._arms().values():
        assert 0.3 < arm.go < 3 and abs(arm.safe) < 1.5
    assert steals.season(2090) == seasons[max(seasons)]  # a season not yet added


# --- The rules -----------------------------------------------------------------


def test_what_a_steal_does_to_the_bases_and_outs():
    state = GameState(outs=1, base_state=BaseState("b0", None, "b8"), home_pitcher_id="p1")
    safe = GameEngine.apply_steal(state, result(True))
    assert (safe.outs, safe.base_state) == (1, BaseState(None, "b0", "b8"))
    out = GameEngine.apply_steal(state, result(False))
    assert (out.outs, out.base_state) == (2, BaseState(None, None, "b8"))
    third = GameState(base_state=BaseState("b1", "b0", None))
    assert GameEngine.apply_steal(third, result(True, 3)).base_state == BaseState("b1", None, "b0")
    assert GameEngine.apply_steal(third, result(False, 3)).base_state == BaseState("b1", None, None)
    assert (safe.away_score, safe.away_batting_index) == (0, 0)


def test_the_lead_and_the_catcher_are_the_right_teams(monkeypatch):
    seen = []
    monkeypatch.setattr("src.game.engine.steal_chance", lambda *args: seen.append(args))
    away, home = make_team("b"), make_team("h", ("q1",))
    state = GameState(away_score=1, home_score=4, home_pitcher_id="q1", away_pitcher_id="p1")
    steal_available(dataclasses.replace(state, base_state=ON_FIRST), away, home)
    steal_available(dataclasses.replace(state, base_state=BaseState("h0", None, None),
                                        half=InningHalf.BOTTOM), home, away)
    catchers = [next(s.player_id for s in t.lineup.slots if s.position is Position.CATCHER) for t in (home, away)]
    assert [args[2] for args in seen] == [-3, 3]
    assert [args[4] for args in seen] == ["q1", "p1"]
    assert [args[6] for args in seen] == catchers


def test_one_try_in_each_plate_appearance():
    away, home = make_team("b"), make_team("h")
    engine = GameEngine()
    state = GameState(base_state=ON_FIRST, home_pitcher_id="p1", away_pitcher_id="p1")
    assert steal_available(state, away, home).base == 2
    state = engine.apply_steal(state, result(True))
    assert steal_available(state, away, home) is None  # not third as well
    assert GameState.from_dict(json.loads(json.dumps(state.to_dict()))) == state
    batter = away.lineup.get_batter(0)
    at_bat = engine.sim.simulate_at_bat(
        batter.batting_stats, home.pitching_stats["p1"], state.base_state, year=2020)
    assert engine._apply_result(state, at_bat).steal_tried is False


def test_caught_for_the_third_out_the_same_man_leads_off_next_time():
    state = GameState(outs=2, base_state=ON_FIRST, away_batting_index=4)
    over = transition_half_inning(GameEngine.apply_steal(state, result(False)))
    assert (over.half, over.outs, over.away_batting_index) == (InningHalf.BOTTOM, 0, 4)
    assert over.steal_tried is False


def test_a_game_saved_before_there_were_steals_loads():
    doc = GameState(base_state=ON_FIRST).to_dict()
    del doc["steal_tried"]
    assert GameState.from_dict(doc).steal_tried is False


# --- The credit ----------------------------------------------------------------


def test_the_runner_and_the_pitcher_get_the_credit():
    box = BoxScore()
    box.record_steal(result(True), "p1", InningHalf.TOP)
    box.record_steal(result(False), "p1", InningHalf.TOP)
    line = box.batting_line("b0", "away")
    assert (line["SB"], line["CS"], line["AB"]) == (1, 1, 0)
    assert box.pitching_line("p1", "home")["outs"] == 1


def test_caught_for_the_last_out_ends_the_game_and_goes_to_the_man_pitching():
    """Down one in the ninth, two out, and the only man to reach is thrown out."""
    away, home = make_team("b"), make_team("h", ("q1", "q2", "q3"))
    engine = GameEngine()
    state = GameState(inning=9, half=InningHalf.BOTTOM, outs=2, away_score=1, base_state=BaseState("h0", None, None),
                      away_pitcher_id="p3", home_pitcher_id="q1")  # p1 started
    assert steal_available(state, home, away) is not None
    over = engine.apply_steal(state, result(False, runner="h0"))
    assert check_game_complete(over)
    box = BoxScore()
    box.init_stat_lines(away, home)
    box.record_steal(result(False, runner="h0"), "p3", InningHalf.BOTTOM)
    assert (box.pitching_line("p3", "away")["outs"], box.pitching_line("p1", "away")["outs"]) == (1, 0)


def test_season_totals_and_leaders_take_old_lines_too():
    old = {"AB": 4, "R": 0, "H": 1, "RBI": 0, "BB": 0, "K": 0, "2B": 0, "3B": 0, "HR": 0}
    stats = SeasonStats(batting={"NYA": {"b0": dict(old)}}, pitching={})
    assert stats.stolen_base_leaders() == [("NYA", "b0", 0)]
    box = BoxScore()
    box.record_steal(result(True), "p1", InningHalf.TOP)
    stats.ingest(box, home_key="BOS", away_key="NYA")
    assert stats.stolen_base_leaders() == [("NYA", "b0", 1)]


def test_a_whole_game_adds_up():
    tried = {True: 0, False: 0}
    for seed in range(12):
        away, home = make_team("b"), make_team("h", ("q1", "q2", "q3"))
        for team in (away, home):
            for pid, line in team.batting_stats.items():
                team.batting_stats[pid] = dataclasses.replace(line, stolen_bases=70, caught_stealing=30)
        rival = TeamManagerContext(manager=ManagerAI(make_role_card("h", ("q1", "q2", "q3"))))
        seen = []
        game = play_ai_game(away, home, make_ctx("b"), rival, rng_seed=seed, on_steal=seen.append)
        lines = game.box_score.batting_lines.values()
        assert sum(line["SB"] for line in lines) == sum(s.steal.is_safe for s in seen)
        assert sum(line["CS"] for line in lines) == sum(not s.steal.is_safe for s in seen)
        outs = game.away_pitcher_outs, game.home_pitcher_outs
        assert sum(sum(side.values()) for side in outs) == \
            sum(line["outs"] for line in game.box_score.pitching_lines.values())
        for s in seen:
            tried[s.steal.is_safe] += 1
            assert not s.before.steal_tried and s.after.steal_tried
    assert min(tried.values()) > 5


# --- The calls -----------------------------------------------------------------


def moment(safe=True, base="second", ends_half=False, **changes):
    before = GameState(inning=4, outs=2 if ends_half else 1, away_score=1, home_score=2,
                       base_state=BaseState("b0", None, None) if base == "second" else BaseState(None, "b0", None))
    away, home = make_team("b"), make_team("h", ("q1",))
    for team in (away, home):
        team.roster = [SimpleNamespace(player_id=pid, name_first=first, name_last=last, bats="R", throws="R")
                       for pid, first, last in (("b0", "Lou", "Brock"), ("b1", "Curt", "Flood"), ("q1", "Don", "Drysdale"))]
    reporter = GameReporter(away, home)
    steal = result(safe, 2 if base == "second" else 3)
    return {**reporter.steal(before, steal, GameEngine.apply_steal(before, steal), "b1", "q1"), **changes}


@pytest.mark.parametrize("setup", ["That brings up {}.", "Here comes {}.", "{} is up next.", "Two away, and {} comes to the plate."])
def test_a_steal_may_first_bring_the_batter_up(setup):
    ends = moment(False, "third", ends_half=True)
    steal = " Brock goes for third, and he's caught stealing. That's the inning."
    assert problems(setup.format("Flood") + steal, ends) == []
    assert problems(setup.format("Brock") + steal, ends)


def test_a_canned_steal_brings_up_a_new_batter():
    for safe, ends in ((True, False), (False, False), (False, True)):
        m = moment(safe, ends_half=ends)
        for seed in range(12):
            line = fallback.call({**m, "new_batter": True}, str(seed))
            assert "Flood" in line.split(" Brock")[0] and problems(line, m) == [], line


def test_a_batter_is_brought_up_once():
    """Not again after a steal in his turn, even if the game was saved between."""
    away, home = make_team("b"), make_team("h", ("q1",))
    for team in (away, home):
        team.roster = [SimpleNamespace(player_id=pid, name_first="A", name_last=pid.upper(), bats="R", throws="R")
                       for pid in ("b0", "b1", "b2", "q1")]
    reporter = GameReporter(away, home)
    before = GameState(inning=4, outs=1, base_state=BaseState("b0", None, None))
    stole = reporter.steal(before, result(True), GameEngine.apply_steal(before, result(True)), "b1", "q1")
    again = GameReporter(away, home)
    again.restore(json.loads(json.dumps(reporter.to_doc())))
    out = SimpleNamespace(outcome=AtBatOutcome.GROUNDOUT, runs_scored=0, advancement=SimpleNamespace(runners_scored=[]))
    first = again.play(before, out, dataclasses.replace(before, outs=2), "b1", "q1")
    second = again.play(before, out, dataclasses.replace(before, outs=2), "b2", "q1")
    assert [m["new_batter"] for m in (stole, first, second)] == [True, False, True]
    before = dataclasses.replace(before, inning=5)
    again.substitution(before, "pinch_hit", "b1", "b0")
    assert not again.play(before, out, dataclasses.replace(before, outs=2), "b0", "q1")["new_batter"]


def problems(text, m):
    return checker.check(text, m, checker.Known(m))


@pytest.mark.parametrize("safe", [True, False])
@pytest.mark.parametrize("base", ["second", "third"])
@pytest.mark.parametrize("ends", [True, False])
def test_every_canned_line_is_true_and_gives_the_result_away_inside_it(safe, base, ends):
    if ends and safe:
        return
    m = moment(safe, base, ends)
    runner = m["runner_last"]
    for template in STEAL_TEMPLATES[safe]:
        text = template.format(runner=runner, base=base)
        assert problems(text, m) == [], text
        told = told_after(text, m)
        so_far = " ".join(text.split()[:told]).lower()
        assert any(word in so_far for word in ("steal", "stolen", "safe", "in there", "makes it", "caught", "out")), text
        assert told > 2
    for seed in range(8):
        text = fallback.call(m, str(seed))
        assert problems(text, m) == [], text
    random.seed(1)
    assert generate_steal_text(runner, base, safe, ends).endswith("inning.") is ends


@pytest.mark.parametrize("safe, text", [
    (True, "Drysdale looks over. Here goes {r}, the throw comes down, and he's safe at second! That's a stolen base."),
    (True, "{r} is gone! The throw is late, and he has stolen second."),
    (True, "{r} steals second. Now a single from {b} would score him."),
    (True, "Will he go? He will. {r} slides in, and he's in there with a steal."),
    (False, "There he goes, {r}, the throw, and he's out at second! Two away."),
    (False, "{r} breaks. They've got him! Caught stealing."),
    (False, "{r} tries to steal second, and he's thrown out."),
])
def test_calls_in_the_announcers_own_words_pass(safe, text):
    m = moment(safe)
    text = text.format(r=m["runner_last"], b=m["batter_last"])
    assert problems(text, m) == []


@pytest.mark.parametrize("safe, marked", [
    (True, "{r} takes off, and he steals second!| One out."),
    (True, "Drysdale throws over, and {r} is safe. Now he goes, and he steals second!| Look at that."),
    (True, "{r} is back in there. He breaks for second, the throw, and he's safe!| Quite a jump."),
    (True, "{r}, a stolen base threat, is running, and he's in there!| Still one out."),
    (True, "{r} is safe at first on an error. Flood steps in. {r} steals second!| Look at that."),
    (False, "{r} is caught leaning, but he goes anyway, and he's thrown out!| Two down."),
    (False, "{r} leads. He goes, the throw comes down, and he's out!| Two away."),
])
def test_the_board_waits_until_he_has_gone_and_the_result_is_told(safe, marked):
    before, after = marked.format(r="Brock").split("|")
    assert told_after(before + after, moment(safe)) == len(before.split())


@pytest.mark.parametrize("safe, text", [
    (True, "{r} takes off for second, and he's thrown out!"),  # wrong result
    (False, "{r} steals second!"),
    (True, "{r} is safe at second, no, he overslides the bag, and they tag him."),
    (False, "{r} is not out! He's at second with one down."),
    (True, "{r} takes off for second, and here comes the throw."),  # no result
    (True, "He steals second!"),  # nobody named
    (True, "{b} steals second while {r} watches."),  # the wrong man
    (True, "{b} goes, and he's safe at second! {r} was never thrown at."),
    (False, "{b} is cut down at second. {r} stays put, two away."),
    (True, "{r} steals third!"),  # the wrong base
    (True, "{r} steals second and goes on to third."),
    (True, "{r} takes off for third, and he's safe."),
    (False, "{r} is thrown out at third. Two down."),
    (False, "{r} is thrown out at the plate. Two gone."),
    (True, "{r} steals second as {b} walks."),  # the batter is still up
    (True, "{r} steals second, and {b} hits one over the fence!"),
    (True, "{r} steals second. Two balls and a strike on {b}."),
    (True, "{r} steals second, and it's 3 to 2 now."),  # no run has scored
    (True, "{r} steals second, and a run scores."),
    (True, "{r} steals second, and that's the tying run at third."),
    (False, "{r} is picked off first, and he's out. Two down."),  # not a steal
    (True, "{r} steals second on a throwing error."),
    (False, "{r} is caught stealing, and that's three away."),  # wrong counts
    (False, "{r} is caught stealing for the first out of the inning."),
    (False, "{r} is caught stealing. We go to the fifth."),
    (True, "{r} steals second, his third steal of the day."),
    (False, "{r} is caught stealing for the third time today."),
])
def test_calls_that_are_wrong_or_unclear_are_refused(safe, text):
    m = moment(safe)
    assert problems(text.format(r=m["runner_last"], b=m["batter_last"]), m)


def test_an_ordinary_play_has_no_steal_but_may_recall_one():
    from tests.test_announcer import TO_REESE, play

    m = play(**TO_REESE)
    stolen = dict(moment(), runner="Ruth", runner_last="Ruth")
    out = "Gehrig grounds out to Reese. Two down. "
    for claim in ("Ruth steals second.", "Ruth swipes second base.", "Ruth stole second on the pitch.",
                  "Ruth is caught stealing."):
        assert checker.check(out + claim, m, checker.Known(stolen, m)), claim
    memory = out + "Ruth has a stolen base."
    assert checker.check(memory, m, checker.Known(m))
    assert checker.check(memory, m, checker.Known(stolen, m)) == []


# --- The terminal screen -------------------------------------------------------


def screen(state, away_ctx=None):
    log = []
    fake = SimpleNamespace(
        engine=GameEngine(), away_team=make_team("b"), home_team=make_team("h", ("q1",)),
        game_state=state, _away_ctx=away_ctx, _home_ctx=make_ctx("h"), _fast_forward_timer=None,
        _box=BoxScore(), query_one=lambda *_: SimpleNamespace(add_play=log.append),
        notify=log.append, _show_game_over=lambda: log.append("over"))
    fake._go_to = lambda s: GameScreen._go_to(fake, s)
    fake._apply_steal = lambda s, team: GameScreen._apply_steal(fake, s, team)
    return fake, log


def test_the_user_sends_a_runner_on_the_terminal_screen():
    state = GameState(outs=2, base_state=ON_FIRST, home_pitcher_id="q1", away_pitcher_id="p1")
    fake, log = screen(state)
    fake.engine.sim.rng = SimpleNamespace(random=lambda: 0.999)
    GameScreen.send_runner(fake)
    assert fake.game_state.half is InningHalf.BOTTOM
    assert fake._box.batting_line("b0", "away")["CS"] == 1
    assert "ends the inning" in log[0]


def test_only_a_computer_team_runs_when_the_terminal_game_advances():
    for ctx, tried in ((None, False), (make_ctx("b"), True)):
        state = GameState(base_state=ON_FIRST, home_pitcher_id="q1", away_pitcher_id="p1")
        fake, _ = screen(state, ctx)
        fake.engine.computer_steal = lambda *_: result(True)
        fake._run_ai_managers = lambda: None
        fake._log_play = lambda *_: None
        GameScreen._advance_one(fake)
        assert bool(fake._box.batting_line("b0", "away").get("SB")) is tried


def test_nobody_is_sent_when_he_cannot_go_or_is_not_the_users():
    for state, ctx in ((GameState(), None), (GameState(base_state=ON_FIRST, steal_tried=True), None),
                       (GameState(base_state=ON_FIRST), make_ctx("b"))):
        fake, log = screen(state, ctx)
        GameScreen.send_runner(fake)
        assert fake.game_state is state and len(log) == 1


def test_the_terminal_box_score_lists_the_steals():
    line = {"AB": 4, "R": 1, "H": 2, "RBI": 0, "BB": 0, "K": 0}
    table = BoxScoreScreen._build_batting_table(
        None, [("Brock lf", {**line, "SB": 2, "CS": 1}), ("Flood cf", line)])
    assert "Stolen bases:[/] Brock lf 2" in table and "Caught stealing:[/] Brock lf 1" in table
    assert "Stolen" not in BoxScoreScreen._build_batting_table(None, [("Flood cf", line)])


# --- Building the tables -------------------------------------------------------


def test_counting_a_season(tmp_path):
    from scripts import build_steal_tables as build

    lahman = tmp_path / "lahman.sqlite"
    with sqlite3.connect(lahman) as conn:
        conn.executescript("""
            CREATE TABLE People (retroID, playerID, bats, throws);
            CREATE TABLE Batting (playerID, yearID);
            CREATE TABLE Pitching (playerID, yearID);
        """)
        for retro, pid in (("r1", "one01"), ("r2", "two01"), ("rp", "pit01"), ("rc", "cat01")):
            conn.execute("INSERT INTO People VALUES (?, ?, 'R', 'R')", (retro, pid))
            conn.execute("INSERT INTO Batting VALUES (?, 2001)", (pid,))
            conn.execute("INSERT INTO Pitching VALUES (?, 2001)", (pid,))

    def row(**given):
        blank = dict.fromkeys(build._COLUMNS, "")
        flags = dict.fromkeys(("sb2", "sb3", "sbh", "cs2", "cs3", "csh"), "0")
        return {**blank, **flags, "gid": "G1", "inning": "1", "top_bot": "0", "pitcher": "rp", "f2": "rc",
                "outs_pre": "0", "score_v": "0", "score_h": "0", "gametype": "regular", "pa": "1", **given}

    rows = [
        row(br1_pre="r1", pa="0", sb2="1", sb2_id="r1"),  # he steals second,
        row(br2_pre="r1", pa="0", cs3="1", cs3_id="r1"),  # and a second try is no new chance
        row(outs_pre="1"),
        row(br1_pre="r2", outs_pre="1", score_h="7"),  # he stays, seven behind
        row(br1_pre="r2", outs_pre="1", cs2="1", cs2_id="r2"),  # caught on the last pitch
        row(br1_pre="r2", gametype="worldseries", sb2="1", sb2_id="r2"),
    ]
    out = io.StringIO()
    writer = csv.DictWriter(out, build._COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    with zipfile.ZipFile(tmp_path / "2001csvs.zip", "w") as archive:
        archive.writestr("2001plays.csv", out.getvalue())
    counted = build.count_season(2001, tmp_path, lahman)
    assert counted.chances == {
        (2, "one01", "pit01", "cat01", 0, 0, False): [0, 1, 0],
        (2, "two01", "pit01", "cat01", 1, -5, False): [1, 0, 0],
        (2, "two01", "pit01", "cat01", 1, 0, False): [0, 0, 1],
    }
    assert (dict(counted.caught), counted.attempts) == ({"one01": 1, "two01": 1}, 3)


# --- Simulation dice -----------------------------------------------------------


def test_computer_teams_go_as_often_as_the_odds_say():
    away, home = make_team("b"), make_team("h", ("q1",))
    away.batting_stats["b0"] = dataclasses.replace(
        away.batting_stats["b0"], stolen_bases=60, caught_stealing=20)
    state = GameState(base_state=ON_FIRST, home_pitcher_id="q1")
    chance = steal_available(state, away, home)
    engine = GameEngine()
    engine.sim.rng = SimulationRNG(3)
    tries = [r for r in (engine.computer_steal(state, away, home) for _ in range(20000)) if r]
    assert len(tries) / 20000 == pytest.approx(chance.go, abs=0.01)
    assert sum(r.is_safe for r in tries) / len(tries) == pytest.approx(chance.safe / 1000, abs=0.03)
