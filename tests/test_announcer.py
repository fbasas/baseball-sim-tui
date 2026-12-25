"""The AI radio announcer: facts, checking, saving and falling back."""

import dataclasses
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.announcer import Announcer, CommentaryStore, Outages, checker, fallback
from src.announcer.facts import describe_play, render
from src.announcer.model import ClaudeModel, ModelError, Reply, cost_of
from src.simulation.outcomes import AtBatOutcome as O

LAHMAN = Path(__file__).parent.parent / "data" / "lahman.sqlite"
TEAMS = ["Brooklyn Dodgers", "New York Yankees"]


def play(**changes):
    m = {
        "kind": "play", "weight": "routine", "inning": 4, "half": "bottom",
        "first_of_half": False, "batting_team": TEAMS[1], "fielding_team": TEAMS[0],
        "teams": TEAMS, "batter": "Gehrig", "pitcher": "Newcombe",
        "batter_last": "Gehrig", "pitcher_last": "Newcombe",
        "last_names": {"Gehrig": "Gehrig", "Newcombe": "Newcombe", "Ruth": "Ruth"},
        "outcome": "GROUNDOUT", "engine_outcome": "GROUNDOUT",
        "what": "Gehrig grounded out.", "careful": None, "runs": 0, "scored": [],
        "outs_before": 1, "outs_after": 2,
        "bases_before": ["Ruth", None, None], "bases_after": ["Ruth", None, None],
        "score_before": [1, 2], "score_after": [1, 2],
        "hit_location": None, "fielder": None,
        "batter_before": [0, 1], "batter_today": "0 for 2", "pitcher_today": "3 and 2/3 innings",
        "notes": [], "half_over": False, "game_over": False,
    }
    m.update(changes)
    return m


HOMER = dict(
    outcome="HOME_RUN", what="Gehrig hit a home run.", runs=2, scored=["Ruth", "Gehrig"],
    outs_after=1, bases_after=[None] * 3, score_after=[1, 4],
)


def problems(text, **changes):
    m = play(**changes)
    return checker.check(text, m, checker.Known(INTRO, m))


def cast(*people):
    return {"team": "", "year": 0, "record": "", "starter": "",
            "lineup": [line for _, line in people], "people": people}


INTRO = {
    "kind": "intro", "weight": "notable", "park": "",
    "cast": {
        "away": cast(("Snider", "Duke Snider, 42 HR, .309"), ("Reese", "Pee Wee Reese"), ("Hodges", "Gil Hodges"),
                     ("Furillo", "Carl Furillo"), ("Newcombe", "Don Newcombe, 20 wins, 5 losses")),
        "home": cast(("Ruth", "Babe Ruth, 60 HR, .356"), ("Gehrig", "Lou Gehrig, 47 HR, .373"),
                     ("Lazzeri", "Tony Lazzeri"), ("Meusel", "Bob Meusel")),
    },
}
SINGLE = dict(outcome="SINGLE", what="Gehrig singled to the outfield.", outs_after=1,
              bases_after=["Gehrig", "Ruth", None], batter_today="1 for 2")
SWINGING = dict(outcome="STRIKEOUT_SWINGING", what="Gehrig struck out swinging.")
SAC_FLY = dict(outcome="SACRIFICE_FLY", what="Gehrig hit a sacrifice fly, caught for the out.", runs=1,
               scored=["Ruth"], bases_before=[None, None, "Ruth"], bases_after=[None] * 3, score_after=[1, 3])
FLY = dict(outcome="FLYOUT", what="Gehrig flied out.", fielder="RF", fielder_name="Furillo", fielder_last="Furillo")
TO_REESE = dict(fielder="SS", fielder_name="Reese", fielder_last="Reese")
SEVEN_K = dict(pitcher_today="3 innings, 2 hits, 2 runs, 1 walk, 7 strikeouts")
LEVEL = dict(score_before=[1, 1], score_after=[1, 1])
INNING_OVER = dict(outs_before=2, outs_after=3, half_over=True)
MEUSEL_DUE = dict(due="Meusel", last_names={"Gehrig": "Gehrig", "Ruth": "Ruth", "Meusel": "Meusel"})
WALK_OFF = {**HOMER, "game_over": True, "inning": 9, "score_before": [1, 1], "score_after": [1, 3]}


class TestChecker:
    @pytest.mark.parametrize("text,changes", [
        ("Ground ball, and Gehrig is out. Two down, Ruth still at first.", {}),
        ("Gehrig bounces out. Yankees still lead it 2 to 1.", {}),
        ("Gehrig bounces out, and the tying run is ninety feet away.", {}),
        ("Swung on, a high drive by Gehrig, and that one is gone! 4 to 1, Yankees!", HOMER),
        ("Gehrig hits a two-run homer, Ruth trotting in ahead of him. Yankees 4, Dodgers 1.", HOMER),
        ("Gehrig homers to deep left-center! 4 to 1!", {**HOMER, "hit_location": "left-center"}),
        ("Gehrig grounds it to the shortstop, over to the first baseman, out.", {"hit_location": "shortstop", "fielder": "SS"}),
        ("Gehrig grounds it to the shortstop, and he's out at first.", {"fielder": "SS"}),
        ("Gehrig bounces out. Two gone!", {}),
        ("Gehrig bounces out, and nobody scores.", {}),
        ("Gehrig, caught looking his first time up, bounces out.", {}),
        ("Gehrig bounces out, and the Dodgers are two outs away.", {"inning": 9}),
        ("Newcombe, 20-5 on the year, gets Gehrig on the ground for the out.", {}),
        ("Gehrig lifts it, sacrifice fly, and Ruth tags and comes home! 3 to 1.", SAC_FLY),
        ("One out, Ruth on first. Gehrig grounds out, two down.", {}),
        ("Gehrig, who singled in the 2nd, grounds out.", {}),
        ("Gehrig bounces out. The Dodgers still trail, 2 to 1.", {}),
        ("A chance to take the lead for Brooklyn soon. For now Gehrig grounds out.", {}),
        ("Gehrig swings and misses! Down on strikes.", SWINGING),
        ("Gehrig singles! Ruth stops at second.", SINGLE),
        ("Gehrig homers, and the Yankees win it, 3 to 1!", WALK_OFF),
        ("Lou Gehrig grounds out.", {"batter": "Lou Gehrig"}),
        ("Gehrig grounds out.", {"batter": "Lou Gehrig"}),
        ("Gehrig grounds out here in the bottom of the fourth.", {}),
        ("Gehrig grounds out, and that brings up Meusel.", MEUSEL_DUE),
        ("Gehrig grounds out, with Meusel coming up.", MEUSEL_DUE),
        ("Gehrig grounds out. The Dodgers will be up next.", INNING_OVER),
        ("Gehrig grounds out. Four innings gone, and nobody has scored.",
         {**INNING_OVER, "score_before": [0, 0], "score_after": [0, 0]}),
        ("Gehrig grounds it, Snider comes in to back up the play, and he's out.", {}),
        ("Gehrig grounds out. One more run ties it for Brooklyn.", {}),
        ("Gehrig singles, and New York has the go-ahead run aboard.", {**SINGLE, **LEVEL}),
        ("Gehrig grounds out. Tied at 1, and a run wins it for New York.", LEVEL),
        ("Gehrig grounds out, and that miss costs New York two.", {}),
        ("Gehrig grounds out. New York leads Brooklyn 2 to 1.", {}),
        ("Gehrig bounces out. That's 47 home runs of hitter, and Newcombe has beaten him twice.", {}),
        ("Gehrig grounds out. That's 20 wins all year for Newcombe, and he looks it.", {}),
        ("Gehrig goes down swinging.", SWINGING),
        ("Gehrig cuts and misses, and he's gone.", SWINGING),
        ("Gehrig drives it into right field for a single.", {**SINGLE, "hit_location": "right field"}),
        ("Gehrig sends it up, and Furillo hauls it in.", FLY),
        ("Gehrig flies out to Furillo.", FLY),
        ("Reese scoops it, throws to Hodges, and Gehrig is out.", TO_REESE),
        ("Gehrig grounds out to Reese.", TO_REESE),
        ("Gehrig singles, and that moves Ruth into scoring position.", SINGLE),
        ("Gehrig grounds out, and it's still a one-run lead for the Yanks.", {}),
        ("Gehrig grounds out. New York up by one.", {}),
        ("Gehrig homers, and here comes Ruth ahead of him! 4 to 1.", HOMER),
        ("Gehrig grounds out, and here comes Meusel.", MEUSEL_DUE),
        ("Gehrig goes down swinging, the 7th strikeout for Newcombe.", {**SWINGING, **SEVEN_K}),
        ("Gehrig, who doubled in the 2nd, grounds out.", {"earlier": ["doubled in the 2nd"]}),
        ("Gehrig homers, and the Yankees take it, 3 to 1!", WALK_OFF),
        ("Gehrig singles, and here comes trouble.", {**SINGLE, "due": "Meusel"}),
        ("Gehrig lifts it, sacrifice fly, Ruth all the way around to the plate. New York 3, Brooklyn 1.", SAC_FLY),
        ("They scored twice in the top of the 2nd, and now Gehrig grounds out.", {}),
    ])
    def test_accepts_true_calls(self, text, changes):
        assert problems(text, **changes) == []

    @pytest.mark.parametrize("text,changes,expected", [
        ("Gehrig hits it high, and it is gone!", {}, "wrong"),
        ("Gehrig singles.", {}, "result clear"),
        ("He grounds out. Two away.", {}, "Name the batter"),
        ("Gehrig grounds out, and that's three away.", {}, "outs"),
        ("Gehrig grounds out. Ruth scores from first!", {}, "No run"),
        ("Gehrig grounds out, bases loaded now.", {}, "not loaded"),
        ("Gehrig grounds out with a runner on third.", {}, "no runner on third"),
        ("Gehrig grounds out. It's 3 to 1.", {}, "score"),
        ("Gehrig grounds out to short.", {}, "fielder"),
        ("Gehrig grounds out to the shortstop.", {"fielder": "2B"}, "fielder was 2B"),
        ("Gehrig bounces it to the right side, out.", {}, "location"),
        ("Gehrig bounces it to the right side, out.", {"hit_location": "third base", "fielder": "3B"}, "went to third base"),
        ("Gehrig homers into right field! 4 to 1!", {**HOMER, "hit_location": "left field"}, "went to left field"),
        ("Gehrig pulls it on the ground, and he's out.", {}, "pulled"),
        ("Gehrig, a .412 hitter, grounds out.", {}, "not in the facts"),
        ("Gehrig, after fifty-seven homers, grounds out.", {}, "not in the facts"),
        ("Gehrig grounds out on a curveball.", {}, "pitch type"),
        ("Two-and-one the count, and Gehrig grounds out.", {}, "count"),
        ("Gehrig grounds out and the ball game is over!", {}, "game is not over"),
        ("A three-run homer for Gehrig! 4 to 1!", HOMER, "2 scored"),
        ("A solo homer for Gehrig! 4 to 1!", HOMER, "solo"),
        ("Gehrig homers! Brooklyn beats New York, 3 to 1!", WALK_OFF, "wrong team"),
        ("Gehrig grounds out, and the Dodgers still lead it 2 to 1.", {}, "wrong team"),
        ("Gehrig grounds out. The Yankees trail, 2 to 1.", {}, "wrong team"),
        ("Gehrig grounds out. Dodgers 2, Yankees 1.", {}, "not the score"),
        ("Gehrig grounds out. It's 2 to 1, Brooklyn.", {}, "wrong team"),
        ("Gehrig grounds out, and we're still tied.", {}, "not tied"),
        ("Gehrig grounds out here in the bottom of the ninth.", {}, "inning 4"),
        ("Gehrig grounds out in the top of the 4th.", {}, "bottom of inning 4"),
        ("Gehrig grounds out. One out.", {}, "outs"),
        ("Gehrig grounds out, and Ruth scored on the throw.", {}, "No run"),
        ("Gehrig lifts it, sacrifice fly, and Combs scores! 3 to 1.",
         {**SAC_FLY, "last_names": {"Combs": "Combs"}}, "Combs did not score"),
        ("Gehrig hits a triple!", SINGLE, "triple"),
        ("Gehrig strikes out looking.", SWINGING, "looking"),
        ("Gehrig grounds out, Ruth on to second.", {}, "Ruth is not on second"),
        ("Gehrig grounds out, and that brings up Meusel.", {}, "bats next"),
        ("Gehrig grounds out, and that brings up Lazzeri.", MEUSEL_DUE, "Meusel bats next"),
        ("Gehrig grounds into it, and the Yankees turn a double play.", {}, "Brooklyn Dodgers turned it"),
        ("Gehrig, hitting .356, grounds out.", {}, "belong to Gehrig"),
        ("Ruth grounds out, and that brings up Gehrig.", {}, "The batter was Gehrig"),
        ("Gehrig, with 60 homers this year, grounds out.", {}, "60 does not belong"),
        ("Gehrig grounds out, 1 for 2 today.", {}, "0 for 2"),
        ("The Yankees win it on Gehrig's homer!", HOMER, "not over"),
        ("Gehrig grounds out. The Dodgers win.", {}, "wrong team"),
        ("Gehrig grounds out, and the Dodgers lead.", {}, "wrong team"),
        ("Gehrig grounds out, and that moves Ruth into scoring position.", {}, "scoring position"),
        ("Gehrig grounds out, and Ruth moves up.", {}, "did not move up"),
        ("Gehrig grounds out. New York is up by two.", {}, "margin"),
        ("Gehrig grounds out, and it's a three-run lead.", {}, "margin"),
        ("Gehrig homers, and Brooklyn takes it, 3 to 1!", WALK_OFF, "wrong"),
        ("Gehrig homers, and the Dodgers prevail!", WALK_OFF, "wrong winner"),
        ("Gehrig grounds out to Reese.", {**TO_REESE, "fielder": "2B", "fielder_last": "Gilliam"}, "Gilliam did"),
        ("Gehrig flies out to Snider.", FLY, "Furillo did"),
        ("Gehrig grounds out, and here comes Lazzeri.", MEUSEL_DUE, "Meusel bats next"),
        ("Gehrig goes down swinging, the 4th strikeout for Newcombe.", {**SWINGING, **SEVEN_K}, "7 strikeouts"),
        ("Gehrig, who homered in the 2nd, grounds out.", {"earlier": ["doubled in the 2nd"]}, "was not"),
        ("Gehrig grounds out, and the Yanks trail 2 to 1.", {}, "wrong team"),
        ("Gehrig grounds out, and the Bums lead 2 to 1.", {}, "wrong team"),
        ("Gehrig bounces out, and Snider is on third.", {}, "not on base"),
        ("Gehrig singles, runners at the corners.", SINGLE, "first and third"),
        ("Gehrig singles, his 3rd hit today.", SINGLE, "1 hits"),
        ("Holy cow! Gehrig grounds out.", {}, "signature"),
        ("<b>Gehrig</b> grounds out.", {}, "plain spoken"),
        ("The bottom falls out of it, and it's grounded away.", {"batter_last": "Ott"}, "Name the batter"),
        ("", {}, "empty"),
        ("**Gehrig** grounds out.", {}, "plain spoken"),
    ])
    def test_rejects_contradictions(self, text, changes, expected):
        assert expected in " ".join(problems(text, **changes))

    @pytest.mark.parametrize("text,ok", [
        ("Yankees 3, Dodgers 2. Hodges put Brooklyn ahead late, Ruth won it. Good night.", True),
        ("The 1927 Yankees beat the 1955 Dodgers 3 to 2. Good night.", True),
        ("The Dodgers beat the Yankees 3 to 2. Good night.", False),
        ("Dodgers 3, Yankees 2. Good night.", False),
        ("The Yankees win it, 13 to 8. Good night.", False),
        ("Yankees 13, Dodgers 8. Good night.", False),
        ("Yankees 3, Dodgers 2. New York had 13 hits to 8 for Brooklyn. Good night.", True),
        ("Yankees 3, Dodgers 2. In hits it was 13 to 8. Good night.", True),
        ("The Yankees win it, 4 to 2. Good night.", False),
        ("Good night.", False),
    ])
    def test_sign_off(self, text, ok):
        m = {"kind": "signoff", "weight": "notable", "teams": TEAMS, "score": [2, 3], "hits": [8, 13],
             "errors": [1, 1], "innings": 11, "stars": [], "pitchers": []}
        known = checker.Known(INTRO, m)
        known.numbers |= {"1927", "1955"}
        assert (checker.check(text, m, known) == []) is ok

    @pytest.mark.parametrize("teams,wrong,right", [
        (["St. Louis Cardinals", "Chicago Cubs"], "St. Louis trails", "St. Louis leads"),
        (["Los Angeles Angels of Anaheim", "Seattle Mariners"], "The Angels trail", "The Angels lead"),
        (["Boston Red Sox", "Chicago White Sox"], "The Red Sox trail", "The Red Sox lead"),
    ])
    def test_every_club_is_recognized(self, teams, wrong, right):
        changes = dict(teams=teams, batting_team=teams[1], fielding_team=teams[0], score_before=[2, 1], score_after=[2, 1])
        assert "wrong team" in " ".join(problems(f"Gehrig grounds out. {wrong} 2 to 1.", **changes))
        assert problems(f"Gehrig grounds out. {right} 2 to 1.", **changes) == []

    def test_earlier_numbers_may_be_recalled(self):
        m = play()
        assert checker.check("Gehrig, with his 47 homers, grounds out.", m, checker.Known(INTRO, m)) == []

    def test_reads_numbers_in_words_and_figures(self):
        assert checker.numbers_in("Forty-seven homers, .373, 175 RBI, two on") == {"47", ".373", "175"}


class TestPlaysTheEngineContradicts:
    """Until the engine moves runners on these outcomes, say only what is true."""

    def test_sacrifice_fly_without_a_run_is_a_fly_out(self):
        assert describe_play(O.SACRIFICE_FLY, "Ruth", False, 1, 2, 0, False)[0] == "FLYOUT"
        assert describe_play(O.SACRIFICE_FLY, "Ruth", False, 1, 2, 1, True)[0] == "SACRIFICE_FLY"

    def test_double_play_with_two_out_is_a_ground_out(self):
        assert describe_play(O.GIDP, "Ruth", False, 2, 3, 0, False)[0] == "GROUNDOUT"

    def test_double_play_with_unmoved_runner_is_flagged(self):
        name, _, careful = describe_play(O.GIDP, "Ruth", False, 0, 2, 0, False)
        assert name == "GIDP" and "which runner" in careful
        assert describe_play(O.GIDP, "Ruth", False, 0, 2, 0, True)[2] is None

    def test_error_without_batter_on_base_is_flagged(self):
        assert describe_play(O.REACHED_ON_ERROR, "Ruth", False, 0, 0, 0, False)[2]
        assert describe_play(O.REACHED_ON_ERROR, "Ruth", True, 0, 0, 0, True)[2] is None


class FakeModel:
    name, effort = "fake", "low"

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    def ceiling(self, system, messages):
        return 0.01

    def reply(self, system, messages):
        self.requests.append(list(messages))
        answer = self.replies.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer, 0.01, {})


GOOD = "Gehrig bounces out. Two away."
BAD = "Gehrig hits it, and it is gone!"


class TestAnnouncer:
    def test_remembers_its_own_calls(self):
        model = FakeModel(GOOD, "Gehrig grounds out again, two gone.")
        a = Announcer(model=model)
        a.call(play())
        a.call(play(inning=6))
        assert model.requests[1][1] == {"role": "assistant", "content": GOOD}

    def test_wrong_call_is_corrected_then_forgotten(self):
        model = FakeModel(BAD, GOOD, GOOD)
        a = Announcer(model=model)
        call = a.call(play())
        assert (call.text, call.source, len(call.problems)) == (GOOD, "model", 1)
        assert "not accepted" in model.requests[1][-1]["content"]
        a.call(play(inning=6))
        assert all(m["content"] != BAD for m in model.requests[2])

    def test_two_wrong_calls_use_a_true_template(self):
        call = Announcer(model=FakeModel(BAD, BAD)).call(play())
        assert call.source == "template"
        assert problems(call.text) == []

    def test_replay_is_free_and_identical(self):
        store = CommentaryStore(":memory:")
        moments = [play(), play(inning=6)]
        first = Announcer(model=FakeModel(GOOD, BAD, BAD), store=store, game="g")
        texts = [first.call(m).text for m in moments]
        silent = FakeModel()  # would raise if asked for anything
        again = Announcer(model=silent, store=store, game="g")
        calls = [again.call(m) for m in moments]
        assert [c.text for c in calls] == texts
        assert all(c.saved for c in calls) and again.spent == 0

    def test_a_different_past_is_not_reused(self):
        store = CommentaryStore(":memory:")
        Announcer(model=FakeModel(GOOD), store=store, game="g").call(play())
        a = Announcer(model=FakeModel(GOOD, GOOD), store=store, game="g")
        a.call(play(inning=2))
        assert not a.call(play()).saved

    def test_outage_falls_back_without_saving(self):
        store = CommentaryStore(":memory:")
        call = Announcer(model=FakeModel(ModelError("down")), store=store, game="g").call(play())
        assert call.source == "template" and call.error == "down"
        assert Announcer(model=FakeModel(GOOD), store=store, game="g").call(play()).source == "model"

    def test_fatal_error_stops_asking(self):
        model = FakeModel(ModelError("no key", fatal=True))
        a = Announcer(model=model)
        assert [a.call(play(inning=i)).source for i in (1, 2, 3)] == ["template"] * 3
        assert len(model.requests) == 1

    def test_budget_stops_spending(self):
        model = FakeModel(GOOD)
        a = Announcer(model=model, budget=0.01)
        assert a.call(play()).source == "model"
        assert a.call(play(inning=6)).error == "budget reached"

    def test_budget_covers_every_listener_and_reopening(self):
        store = CommentaryStore(":memory:")
        moments = [play(inning=i) for i in range(1, 6)]
        sent = 0
        for style in ("storyteller", "bleachers", "big_moment"):  # nothing saved to reuse
            model = FakeModel(*[GOOD] * 5)
            a = Announcer(style, model, store, budget=0.065, game="g1")
            for m in moments:
                a.call(m)
            sent += len(model.requests)
        assert sent == 6 and store.spent("g1") == pytest.approx(0.06)
        assert Announcer(model=FakeModel(GOOD), store=store, game="g2").call(moments[0]).source == "model"

    def test_daily_cap_covers_all_games(self):
        store = CommentaryStore(":memory:", daily_cap=0.015)
        assert Announcer(model=FakeModel(GOOD), store=store, game="g1").call(play()).source == "model"
        assert Announcer("bleachers", FakeModel(GOOD), store, game="g2").call(play()).error == "budget reached"

    def test_listeners_at_the_same_moment_pay_once(self):
        store = CommentaryStore(":memory:")

        class Slow(FakeModel):
            def reply(self, system, messages):
                time.sleep(0.05)
                return super().reply(system, messages)

        model = Slow(*[GOOD] * 5)
        with ThreadPoolExecutor(5) as pool:
            calls = list(pool.map(
                lambda _: Announcer(model=model, store=store, game="g").call(play()), range(5)))
        assert len(model.requests) == 1 and {c.text for c in calls} == {GOOD}

    def test_a_timeout_counts_its_worst_case(self):
        store = CommentaryStore(":memory:")
        Announcer(model=FakeModel(ModelError("timeout", cost=0.4)), store=store, game="g").call(play())
        assert store.spent("g") == pytest.approx(0.4)

    def test_a_broken_store_does_not_raise_or_spend(self):
        class Locked(CommentaryStore):
            def get(self, *args):
                raise sqlite3.OperationalError("database is locked")
            put = reserve = get

        model = FakeModel(GOOD)
        call = Announcer(model=model, store=Locked(":memory:"), game="g").call(play())
        assert call.source == "template" and model.requests == []

    def test_a_store_needs_a_game_name(self):
        with pytest.raises(ValueError):
            Announcer(model=FakeModel(), store=CommentaryStore(":memory:"))


class TestClaudeModel:
    MESSAGES = [{"role": "user", "content": "facts"}]

    def ask(self, answer):
        pytest.importorskip("anthropic")

        class Client:
            messages = None

            def create(self, **_):
                if isinstance(answer, Exception):
                    raise answer
                return answer

        client = Client()
        client.messages = client
        with pytest.raises(ModelError) as caught:
            ClaudeModel(client=client).reply("system", self.MESSAGES)
        return caught.value

    def test_a_reply_that_is_not_a_message_is_charged_and_reported(self):
        assert self.ask("<html>").cost > 0
        assert self.ask(ValueError("bad JSON")).cost > 0

    def test_a_timeout_is_charged_and_a_refused_key_is_not(self):
        anthropic = pytest.importorskip("anthropic")
        request = SimpleNamespace()
        offline = anthropic.APIConnectionError(request=request)
        offline.__cause__ = type("ConnectError", (Exception,), {})()
        assert self.ask(offline).cost == 0
        assert self.ask(anthropic.APITimeoutError(request)).cost > 0
        refused = anthropic.AuthenticationError("no", response=SimpleNamespace(request=request, status_code=401, headers={}), body=None)
        error = self.ask(refused)
        assert error.fatal and error.cost == 0

    def test_a_broken_sign_in_is_reported(self, monkeypatch):
        model = ClaudeModel()
        monkeypatch.setattr(model, "_connect", lambda: 1 / 0)
        with pytest.raises(ModelError) as caught:
            model.reply("system", self.MESSAGES)
        assert caught.value.fatal


def test_cost_uses_cache_prices_and_the_long_prompt_tier():
    usage = {"input": 0, "cache_write": 1000, "cache_read": 10_000, "output": 100}
    assert cost_of("claude-haiku-5-5", usage) == pytest.approx(0.000275)
    usage["cache_read"] = 200_000
    assert cost_of("claude-haiku-5-5", usage) == pytest.approx(5 * 0.002175)


@pytest.mark.skipif(not LAHMAN.exists(), reason="Lahman database not found")
def test_whole_games_report_facts_and_fall_back_truthfully():
    from scripts.record_game import record
    from src.data.lahman import LahmanRepository

    with LahmanRepository(str(LAHMAN)) as repo:
        for seed in range(1, 9):
            result, moments = record(repo, "BRO", 1955, "NYA", 1927, seed)
            plays = [m for m in moments if m["kind"] == "play"]
            assert moments[0]["kind"] == "intro" and moments[-1]["kind"] == "signoff"
            assert plays[-1]["score_after"] == [result.away_score, result.home_score]
            assert [p["game_over"] for p in plays].count(True) == 1
            for a, b in zip(plays, plays[1:]):
                assert a["score_after"] == b["score_before"]
            known = checker.Known()
            for m in moments:
                known.add(m)
                text = fallback.call(m, f"{seed}")
                assert checker.check(text, m, known) == [], (text, m)
                if m["kind"] == "play":
                    assert_true_without_the_checker(text, m)


SPOTS = {"P": "pitcher", "C": "catcher", "1B": "first baseman", "2B": "second baseman", "3B": "third baseman",
         "SS": "shortstop", "LF": "left fielder", "CF": "center fielder", "RF": "right fielder"}


def assert_true_without_the_checker(text, m):
    """The checker picks the fallback line, so judge it by separate rules."""
    said = text.lower()
    for spot in SPOTS.values():
        assert spot not in said or spot == SPOTS.get(m["fielder"]), (text, m["fielder"])
    without_spots = re.sub("|".join(SPOTS.values()), "", said)
    assert not re.search(r"\b(left|right|center|short|third base|second base|wall|gap|corner|line\b(?! drive))", without_spots), text
    assert m["batter"].lower() in said
    assert not re.search(r"\bscore[sd]?\b", said) or m["runs"], text
    if re.search(r"\d(?!\d*(?:st|nd|rd|th))", text):
        assert str(m["score_after"][0]) in text and str(m["score_after"][1]) in text, text


@pytest.mark.skipif(not LAHMAN.exists(), reason="Lahman database not found")
def test_one_club_in_two_seasons_is_kept_apart():
    from scripts.record_game import record
    from src.data.lahman import LahmanRepository

    with LahmanRepository(str(LAHMAN)) as repo:
        _, moments = record(repo, "NYA", 1928, "NYA", 1927, 2)
    final = moments[-1]
    assert final["teams"] == ["1928 New York Yankees", "1927 New York Yankees"]
    # Hoyt and others pitched for both; every hit must be charged to one side.
    hits = [sum(int(re.search(r"(\d+) hits?", line).group(1)) for line in final["pitchers"] if f"({team})" in line)
            for team in final["teams"]]
    assert hits == final["hits"][::-1]


@pytest.mark.skipif(not LAHMAN.exists(), reason="Lahman database not found")
def test_adjusted_pitcher_batting_is_never_shown():
    from src.announcer.facts import GameReporter
    from src.data.lahman import LahmanRepository
    from src.game.historical import _use_pitcher_batting
    from src.game.team import Team

    with LahmanRepository(str(LAHMAN)) as repo:
        team = Team.load_from_repository(repo, "CLE", 1956)
        real = team.batting_stats["lemonbo01"]
        team.lineup = SimpleNamespace(slots=[])
        _use_pitcher_batting(team, repo)
    assert team.batting_stats["lemonbo01"].home_runs != real.home_runs
    assert f"{real.home_runs} HR, {real.rbi} RBI" in GameReporter(team, team)._bats(team, "lemonbo01")


def test_a_shared_surname_uses_full_names_from_the_start():
    from src.announcer.facts import _Names

    def player(pid, first, last):
        return SimpleNamespace(player_id=pid, name_first=first, name_last=last)

    names = _Names(SimpleNamespace(roster=[player("a", "Albie", "Lopez")]),
                   SimpleNamespace(roster=[player("b", "Javy", "Lopez"), player("c", "Fred", "McGriff")]))
    assert [names(p) for p in "abc"] == ["Albie Lopez", "Javy Lopez", "McGriff"]


def test_the_hour_long_cache_is_asked_for_and_priced():
    sent = {}

    def create(**request):
        sent.update(request)
        usage = SimpleNamespace(
            input_tokens=0, output_tokens=0, cache_read_input_tokens=0,
            cache_creation_input_tokens=1_000_000,
            cache_creation=SimpleNamespace(ephemeral_1h_input_tokens=1_000_000))
        return SimpleNamespace(usage=usage, stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text="Out.")])

    pytest.importorskip("anthropic")
    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    slow = ClaudeModel(client=client, slow_game=True)
    messages = [{"role": "user", "content": "x" * 1000}]
    assert slow.reply("s", messages).cost == pytest.approx(8.0)  # twice the input price
    assert sent["cache_control"] == sent["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert slow.ceiling("s", messages) > ClaudeModel(client=client).ceiling("s", messages)


def test_a_failing_model_rests_longer_each_time_and_recovers():
    now = [0.0]
    outages = Outages(lambda: now[0])
    for _ in range(2):
        outages.failed(fatal=False)
    assert not outages.resting()
    outages.failed(fatal=False)
    now[0] = 29
    assert outages.resting()
    now[0] = 31
    assert not outages.resting()
    outages.failed(fatal=False)
    now[0] = 31 + 59
    assert outages.resting()
    now[0] = 31 + 61
    assert not outages.resting()
    outages.answered()
    outages.failed(fatal=False)
    assert not outages.resting()
    outages.failed(fatal=True)
    now[0] += 599
    assert outages.resting()


LINER = dict(outcome="LINEOUT", what="Gehrig lined out.", fielder="SS", fielder_name="Reese", fielder_last="Reese")
POPPED = dict(outcome="POPUP", what="Gehrig popped out.", fielder="SS", fielder_name="Reese", fielder_last="Reese")
ERROR = dict(outcome="REACHED_ON_ERROR", what="Gehrig reached on an error.", outs_after=1,
             bases_after=["Gehrig", "Ruth", None], **TO_REESE)

WALK = dict(outcome="WALK", what="Gehrig walked.", outs_after=1, bases_after=["Gehrig", "Ruth", None])
PLUNKED = {**WALK, "outcome": "HIT_BY_PITCH", "what": "Gehrig was hit by a pitch."}


@pytest.mark.parametrize("text,changes", [
    ("Gehrig hits it to Reese, and he takes care of it. Two down.", TO_REESE),
    ("Gehrig taps one toward short. Reese throws him out.", TO_REESE),
    ("Gehrig chops it to Reese, over to first, got him.", TO_REESE),
    ("Gehrig gets under one. Reese has it, and that's two.", POPPED),
    ("Gehrig hits it on the nose, but right at Reese. Two away.", LINER),
    ("Gehrig sends one out to Furillo, who gathers it in. Two gone.", FLY),
    ("Gehrig drops one into left, and there are two on for New York.", {**SINGLE, "hit_location": "left field"}),
    ("Gehrig sends one through to center, and New York has two aboard.", {**SINGLE, "hit_location": "center field"}),
    ("Gehrig hits it to Reese, and he drops it! Everybody's safe.", ERROR),
    ("Gehrig grounds one to Reese, and the throw to first beats him.", TO_REESE),
    ("Gehrig bounces to short, Reese to Hodges, and Ruth stays put.", TO_REESE),
    ("Gehrig rips one down the right-field line for a double!",
     dict(outcome="DOUBLE", what="Gehrig doubled.", outs_before=2, bases_after=[None, "Gehrig", "Ruth"],
          hit_location="right-field line")),
    ("Gehrig hits it to Reese, over for one, back to first for two!",
     dict(outcome="GIDP", what="Gehrig grounded into a double play.", **INNING_OVER | {"outs_before": 1}, **TO_REESE)),
    ("Gehrig bounds one down to Reese, over to first, in time.", TO_REESE),
    ("Gehrig hits a high drive, and it's in the seats! 4 to 1, Yankees.", HOMER),
    ("Newcombe blows it by Gehrig, and there are two away.", SWINGING),
    ("Gehrig pops one up to Reese, and that's the inning.", {**POPPED, **INNING_OVER}),
    ("Gehrig sends a fly ball to right, and Furillo is waiting for it.", {**FLY, "hit_location": "right field"}),
    ("Gehrig sends a fly ball out there, and Furillo pulls it in.", FLY),
    ("Gehrig bounces to Reese, over to Hodges, and Ruth is stranded at first.", {**TO_REESE, **INNING_OVER}),
    ("Gehrig singles after grounding out his last time.", SINGLE),
    ("Gehrig singles, and no run scores.", SINGLE),
    ("Gehrig hits it to Reese for the last out. The Dodgers have beaten the Yankees 4 to 2.",
     {**TO_REESE, **INNING_OVER, "game_over": True, "score_before": [4, 2], "score_after": [4, 2]}),
    ("Gehrig grounds out to Reese with one aboard, and New York leaves nobody else to worry about.", TO_REESE),
    ("Gehrig grounds out to Reese. He had reached base every other time. Two down.", TO_REESE),
    ("Strike three on Gehrig, swinging. Two down.", SWINGING),
    ("Gehrig hits it to Reese, who can't get him. He's safe at first.",
     {**SINGLE, "outcome": "INFIELD_SINGLE", "what": "Gehrig beat out an infield single.", **{k: v for k, v in TO_REESE.items() if "field" in k}}),
    ("Gehrig bounces it to Reese. There's one, and there's two!",
     dict(outcome="GIDP", what="Gehrig grounded into a double play.", **INNING_OVER | {"outs_before": 1}, **TO_REESE)),
])
def test_a_result_told_in_the_announcers_own_way_is_clear(text, changes):
    assert problems(text, **changes) == []


@pytest.mark.parametrize("text,changes", [
    ("Gehrig hits it to Reese.", TO_REESE),                                  # and then?
    ("Gehrig skies one, and Reese has it. Two down.", TO_REESE),             # it was on the ground
    ("Gehrig sends one to Reese, caught. Two down.", TO_REESE),
    ("Gehrig bounces one to Reese, and that's two.", LINER),                 # it was in the air
    ("Gehrig hits it to Reese, over to first, two down.", POPPED),
    ("Gehrig hits it to Reese, who drops it! One of the two outs gets away.", TO_REESE),
    ("Gehrig fans. Two down.", TO_REESE),
    ("Gehrig hits it to Reese, and he legs it out. Two down.", TO_REESE),
    ("Gehrig sends one to center, and it's caught.", {**SINGLE, "hit_location": "center field"}),
    ("Gehrig hits it to Reese, who grounded out earlier.", TO_REESE),
    ("Gehrig draws the walk. Two out.", TO_REESE),
    ("Gehrig draws the walk. Two out.", FLY),
    ("Gehrig sends one to Reese, a double play! Two out.", TO_REESE),
    ("Gehrig goes down swinging, two away.", FLY),
    ("Gehrig takes a third strike, called out. Two away.", FLY),
    ("Gehrig sends one down there and beats it out. Two away.", TO_REESE),
    ("Gehrig hits it on a line, and that's two.", FLY),
    ("Gehrig sends one to center, and Snider is under it.", {**SINGLE, "hit_location": "center field"}),
    ("Gehrig lines one to left, right at Meusel.", {**SINGLE, "hit_location": "left field"}),
    ("Gehrig taps one to Reese, and the throw is late, safe. Two down.", TO_REESE),
    ("Gehrig sends one to Furillo, and it falls in. Two gone.", FLY),
    ("Gehrig hits it to Reese, over to Hodges, two away.", LINER),
    ("Gehrig bunts one to Reese, and that's two.", LINER),
    ("Newcombe has had enough of Gehrig, and that's two.", TO_REESE),        # nobody hit anything
    ("Gehrig hits it to center, and he's thrown out.", {**SINGLE, "hit_location": "center field"}),
    ("Gehrig hits it, and he's aboard on the error.", SINGLE),
    ("Newcombe hits Gehrig in the ribs, and he's aboard.", SINGLE),
    ("Gehrig is aboard, and Ruth is forced.", SINGLE),
    ("Gehrig takes his base after the pitch hits him.", WALK),
    ("Newcombe got him, and Gehrig is out.", PLUNKED),
    ("Gehrig hits it to Reese, for one, but they can't get two.",
     dict(outcome="GIDP", what="Gehrig grounded into a double play.", **INNING_OVER | {"outs_before": 1}, **TO_REESE)),
])
def test_an_unclear_or_wrong_result_is_still_refused(text, changes):
    assert any("result clear" in p for p in problems(text, **changes))


def test_the_corner_is_at_the_end_of_the_line():
    double = dict(outcome="DOUBLE", what="Gehrig doubled.", outs_after=1, bases_after=[None, "Gehrig", "Ruth"])
    said = "Gehrig rips it into the corner for a double!"
    assert problems(said, hit_location="right-field line", **double) == []
    assert problems(said, hit_location="right-center gap", **double)


def test_the_last_out_gets_a_proper_line():
    last = play(**{**TO_REESE, **INNING_OVER, "game_over": True, "inning": 9, "half": "bottom",
                   "score_before": [3, 2], "score_after": [3, 2]})
    for seed in "abcdef":
        line = fallback.call(last, seed)
        assert "that's the ball game" in line and "Brooklyn Dodgers 3, New York Yankees 2" in line
        assert checker.check(line, last, checker.Known(last)) == []


def test_beaten_names_the_winner():
    over = {**TO_REESE, **INNING_OVER, "game_over": True, "score_before": [4, 2], "score_after": [4, 2]}
    assert problems("Gehrig grounds out. The Yankees have beaten the Dodgers 4 to 2.", **over)


def test_a_wrong_count_of_men_down_is_still_refused():
    assert problems("Gehrig grounds out, one down in the fourth.")
    assert problems("Gehrig grounds out, one down.")


@pytest.mark.parametrize("text", [
    "Gehrig hits it to Reese, one down.",                                    # the count from before the play
    "Gehrig hits it to Reese, and there's one out.",
    "Gehrig hits it to Reese, and that'll do it for the Yankees.",           # two out, not three
    "Gehrig grounds out, and the inning's over.",
    "Gehrig hits it to Reese, and that's the side.",
    "Gehrig hits it to Reese. Ballgame.",
    "Gehrig hits it to Reese, and Ruth is out at second. Two down.",         # wrong man
    "Hodges scoops it and Reese throws. Two down.",
    "Gehrig grounds to Reese, and there are three on. Two down.",
    "Gehrig grounds out to Reese. Two down, two on.",
])
def test_a_wrong_count_inning_or_man_is_refused_after_a_loosely_told_out(text):
    assert problems(text, **TO_REESE)


def test_an_earlier_time_up_must_have_happened():
    said = "Gehrig grounds out to Reese after {} his last time. Two down."
    assert problems(said.format("homering"), earlier=["flied out in the 1st"], **TO_REESE)
    assert problems(said.format("flying out"), earlier=["flied out in the 1st"], **TO_REESE) == []


def test_a_ball_hit_down_the_line_is_not_a_count():
    double = dict(outcome="DOUBLE", what="Gehrig doubled.", outs_before=0, outs_after=0,
                  bases_after=[None, "Gehrig", "Ruth"], hit_location="right-field line")
    assert problems("Gehrig hits one down the line, and it's a double.", **double) == []


@pytest.mark.parametrize("setup", [
    "That brings up Gehrig.", "Here comes Gehrig.", "Gehrig is next, one out and Ruth on first.",
    "Up next is Gehrig, with Ruth on first.", "One out, and Gehrig steps in.",
])
def test_a_call_may_first_bring_its_batter_up(setup):
    assert problems(f"{setup} He grounds out. Two down.", due="Meusel") == []
    assert problems(f"{setup} Gehrig hits it to Reese, over to first, two down.", due="Meusel", **TO_REESE) == []


def test_a_setup_must_be_true_and_come_first():
    assert problems("Here comes Meusel. Gehrig grounds out. Two down.", due="Meusel")
    assert problems("Gehrig is up, with Meusel on deck. He grounds out. Two down.", due="Meusel") == []
    assert problems("Here comes Ruth. Gehrig grounds out. Two down.", due="Meusel")
    assert problems("Nobody out, and Gehrig is up. He grounds out. Two down.")
    assert problems("Gehrig grounds out. Two down, and that brings up Gehrig.", due="Meusel")
    assert problems("That brings up Gehrig. He's out.", outcome="STRIKEOUT_LOOKING", what="Gehrig struck out looking.")


def test_a_new_half_inning_may_be_set_up_by_team():
    first = dict(first_of_half=True, bases_before=[None] * 3, bases_after=[None] * 3, outs_before=0, outs_after=1, due="Meusel")
    said = "The {} are coming to bat in the bottom of the 4th. Gehrig leads off, and he grounds out."
    assert problems(said.format("Yankees"), **first) == []
    assert problems(said.format("Dodgers"), **first)


@pytest.mark.parametrize("setup, fine", [
    ("Here comes Gehrig, with {} on deck.", True),
    ("Here's Gehrig. {} is next.", True),
    ("Gehrig is coming to bat, {} due up after him.", True),
    ("Here's Gehrig, with {} to follow.", True),
    ("Here comes {}.", False),
])
def test_only_the_man_who_is_due_is_on_deck(setup, fine):
    def wrong(name, **changes):
        names = {n: n for n in ("Gehrig", "Ruth", "Meusel", "Lazzeri")}
        return problems(f"{setup.format(name)} He grounds out. Two down.", last_names=names, **{"due": "Meusel", **changes})

    assert (wrong("Meusel") == []) == fine
    assert wrong("Lazzeri")
    assert wrong("Meusel", due=None)


def test_a_new_half_inning_is_opened_by_the_right_man_and_team():
    first = dict(first_of_half=True, bases_before=[None] * 3, bases_after=[None] * 3, outs_before=0, outs_after=1,
                 due="Meusel", last_names={n: n for n in ("Gehrig", "Meusel", "Ruth")})
    for setup, fine in [
        ("The Yankees are coming to bat, and Gehrig leads off.", True),
        ("Here come the Yankees, Gehrig leading off against Newcombe.", True),
        ("The Yankees are coming to bat, with Ruth up first.", False),
        ("The Dodgers are coming to bat, and Gehrig leads off.", False),
        ("The Dodgers come to bat. Gehrig is up.", False),
    ]:
        assert (problems(f"{setup} Gehrig grounds out. One down.", **first) == []) == fine, setup


@pytest.mark.parametrize("setup", [
    "Ruth singled, and that brings up Gehrig.", "Ruth's single brings up Gehrig.", "Gehrig comes up looking for his first hit."])
def test_a_setup_may_name_a_result_like_this_one(setup):
    single = {**SINGLE, "batter_today": "1 for 3", "batter_before": [0, 2], "due": "Meusel",
              "last_names": {n: n for n in ("Gehrig", "Meusel", "Ruth")}}
    assert problems(f"{setup} He lines a single to the outfield.", **single) == []


def test_an_announcer_who_joins_brings_up_the_batter_himself():
    from src.announcer.facts import GameReporter
    from tests.test_steals import make_team
    from src.game.state import GameState

    reporter = GameReporter(make_team("b"), make_team("h", ("q1",)))
    reporter._up = ("away", "b1")
    reporter.start(GameState())
    assert reporter._up is None


@pytest.mark.parametrize("lead_in", [
    "The pitch...", "Newcombe delivers...", "Newcombe winds and throws...", "Here comes the pitch...",
    "Newcombe comes to the plate...", "Here's the windup, and the pitch to Gehrig..."])
def test_a_few_words_may_lead_into_the_pitch(lead_in):
    assert problems(f"Here's Gehrig. {lead_in} He grounds it to Reese, over to first. Two down.", due="Meusel", **TO_REESE) == []


@pytest.mark.parametrize("text", [
    "Newcombe winds and throws... Gehrig grounds one, Newcombe fields it, over to first. Two down.",
    "The pitch... Gehrig hits it back to Newcombe, a ground ball. Two down.",
    "Newcombe throws... Gehrig hits it on the ground, and Newcombe makes the play. Two down.",
    "The pitch to Lazzeri... Gehrig grounds it to Reese. Two down.",
    "Reese delivers... Gehrig grounds it to Reese. Two down.",
    "The two-two pitch... Gehrig grounds it to Reese. Two down.",
])
def test_a_lead_in_excuses_nothing_else(text):
    last_names = {n: n for n in ("Gehrig", "Newcombe", "Ruth", "Lazzeri", "Reese")}
    assert problems(text, last_names=last_names, **TO_REESE)


TOP_THREE = dict(first_of_half=True, bases_before=[None] * 3, bases_after=[None] * 3, outs_before=0, outs_after=1, due="Meusel",
                 coming_up=["Gehrig", "Meusel", "Lazzeri"], last_names={n: n for n in ("Gehrig", "Meusel", "Lazzeri", "Newcombe")})


@pytest.mark.parametrize("setup, fine", [
    ("Due up for the Yankees: Gehrig, Meusel and Lazzeri.", True),
    ("Gehrig leads off, with Meusel and Lazzeri to follow.", True),
    ("Gehrig leads off for the Yankees. Meusel and Lazzeri come after him.", True),
    ("Gehrig leads off, Meusel is on deck, and Lazzeri is in the hole.", True),
    ("Newcombe will face Gehrig, Meusel and Lazzeri.", True),
    ("With Meusel on deck, Gehrig leads off.", True),
    ("With Meusel and Lazzeri to follow, here's Gehrig to lead off.", True),
    ("Gehrig leads off, and Snider is playing him deep.", True),
    ("Ruth ended the last inning, so it's Gehrig, Meusel and Lazzeri.", True),
    ("It'll be Gehrig, Meusel and Ruth.", False),
    ("Gehrig leads off, with Meusel and Snider to follow.", False),
    ("Gehrig leads off, Meusel is on deck, and Ruth is in the hole.", False),
    ("Gehrig, Meusel and Lazzeri for the Dodgers.", False),
    ("Due up for the Dodgers: Gehrig, Meusel and Lazzeri.", False),
    ("Gehrig leads off, with Lazzeri and Meusel to follow.", False),
    ("Gehrig, Meusel and Ruth are due up.", False),
    ("Gehrig leads off, then Lazzeri.", False),
    ("Meusel and Lazzeri are due up.", False),
])
def test_the_hitters_who_open_a_half_inning_are_named_in_order(setup, fine):
    assert (problems(f"{setup} The pitch... Gehrig grounds out. One down.", **TOP_THREE) == []) == fine


def test_a_list_of_hitters_is_judged_only_up_to_the_result():
    m = {**TOP_THREE, "outcome": "STRIKEOUT_SWINGING", "what": "Gehrig struck out swinging."}
    assert problems("Here comes Meusel, swing and a miss, strike three, and Gehrig is gone. One down.", **m)


def test_a_hitter_may_share_his_name_with_a_club_or_the_pitcher():
    clubs = ["Boston Red Sox", "Chicago White Sox"]
    names = {**{n: n for n in ("Allen", "White", "Bill Wood", "Smoky Wood")}, "Bill Wood": "Wood", "Smoky Wood": "Wood"}
    m = {**TOP_THREE, "teams": clubs, "batting_team": clubs[1], "fielding_team": clubs[0], "due": "White",
         "batter": "Allen", "batter_last": "Allen", "what": "Allen grounded out.", "pitcher": "Smoky Wood", "pitcher_last": "Wood",
         "coming_up": ["Allen", "White", "Bill Wood"], "last_names": names}
    said = " The pitch... Allen grounds out. One down."
    assert problems("The White Sox come to bat, and Allen leads off." + said, **m) == []
    assert problems("Due up for the White Sox: Allen, White and Bill Wood." + said, **m) == []
    assert problems("Allen leads off, with Bill Wood and White to follow." + said, **m)
    line = fallback.call(play(**m), "a")
    assert "Bill Wood" in line and problems(line, **m) == []


def test_the_first_call_of_a_half_inning_may_run_longer():
    words = "He grounds out. " + "The crowd settles in. " * 14 + "One down."
    text = "Gehrig leads off. " + words
    assert 55 < len(text.split()) <= 70
    assert not any("Too long" in p for p in problems(text, **TOP_THREE))
    assert any("Too long" in p for p in problems(text))


def test_the_prompt_asks_for_a_lead_in_and_the_first_hitters():
    from src.announcer.styles import STYLES, system_prompt

    prompt = system_prompt(STYLES["storyteller"])
    assert "LEAD INTO THE PITCH on every play" in prompt and "the hitters listed, by name and in order" in prompt


def test_the_facts_list_the_first_three_hitters_of_a_half_inning():
    from src.announcer.facts import GameReporter
    from src.game.state import GameState
    from tests.test_steals import make_team

    reporter = GameReporter(make_team("b"), make_team("h", ("q1",)))
    before = GameState()
    out = SimpleNamespace(outcome=O.GROUNDOUT, runs_scored=0, advancement=SimpleNamespace(runners_scored=[]))
    first = reporter.play(before, out, dataclasses.replace(before, outs=1), "b8", "q1")
    assert len(first["coming_up"]) == 3 and first["coming_up"][0] == first["batter"] and first["coming_up"][1] == first["due"]
    assert "hitters, in order: " + ", ".join(first["coming_up"]) in render(first)
    after = dataclasses.replace(before, outs=1)
    assert reporter.play(after, out, dataclasses.replace(before, outs=2), "b0", "q1")["coming_up"] == []


def test_every_canned_line_leads_into_the_pitch():
    for seed in "abcdefgh":
        for changes in ({"new_batter": True}, {"new_batter": False}, TOP_THREE):
            m = play(**changes)
            line = fallback.call(m, seed)
            assert re.search(r"(?:pitch|delivers|deals)\.\.\. ", line)
            assert checker.check(line, m, checker.Known(INTRO, m)) == []
    assert "Meusel and Lazzeri" in line


def test_the_facts_say_when_a_batter_needs_bringing_up():
    assert "SET UP FIRST: a new batter, Gehrig." in render(play(new_batter=True))
    assert "SET UP FIRST" not in render(play(new_batter=False))
    first = render(play(new_batter=True, first_of_half=True))
    assert "New York Yankees come to bat in the bottom of the 4th, against Newcombe. Gehrig leads off." in first


def test_a_canned_line_brings_up_a_new_batter_only():
    for seed in "abcdefgh":
        for first in (False, True):
            new = play(new_batter=True, first_of_half=first)
            line = fallback.call(new, seed)
            assert "Gehrig" in line.split(".")[0] + line.split(".")[1]
            assert checker.check(line, new, checker.Known(INTRO, new)) == []
            assert ("bottom of the 4th" in line.lower()) == first
        again = fallback.call(play(new_batter=False), seed)
        assert not re.search(r"steps in|up next|Here's|is up", again)


def test_a_batter_may_be_introduced_by_his_own_position():
    cast_line = ("Reese", "2. Pee Wee Reese, SS; bats right")
    intro = {**INTRO, "cast": {**INTRO["cast"], "away": cast(cast_line)}}
    single = play(**{**SINGLE, "batter": "Reese", "batter_last": "Reese", "what": "Reese singled to the outfield.",
                     "bases_after": ["Reese", "Ruth", None], "fielder": "LF", "last_names": {"Reese": "Reese", "Ruth": "Ruth"}})
    said = "Reese, the veteran {}, takes his turn. A base hit!"
    assert checker.check(said.format("shortstop"), single, checker.Known(intro, single)) == []
    assert checker.check(said.format("second baseman"), single, checker.Known(intro, single))
    assert checker.check("Reese singles, and the shortstop has it.", single, checker.Known(intro, single))


def test_what_a_hit_could_do_is_not_a_hit():
    assert problems("Two on for Gehrig, and a base hit could tie it. He grounds out. Two down.",
                    bases_before=["Ruth", "Combs", None], bases_after=["Ruth", "Combs", None]) == []
    assert problems("Gehrig grounds out. A base hit, and Ruth could score. Two down.")
