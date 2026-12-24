"""The AI radio announcer: facts, checking, saving and falling back."""

from pathlib import Path

import pytest

from src.announcer import Announcer, CommentaryStore, checker, fallback
from src.announcer.facts import describe_play, render
from src.announcer.model import ModelError, Reply, cost_of
from src.simulation.outcomes import AtBatOutcome as O

LAHMAN = Path(__file__).parent.parent / "data" / "lahman.sqlite"
TEAMS = ["Brooklyn Dodgers", "New York Yankees"]


def play(**changes):
    m = {
        "kind": "play", "weight": "routine", "inning": 4, "half": "bottom",
        "first_of_half": False, "batting_team": TEAMS[1], "fielding_team": TEAMS[0],
        "teams": TEAMS, "batter": "Gehrig", "pitcher": "Newcombe",
        "outcome": "GROUNDOUT", "engine_outcome": "GROUNDOUT",
        "what": "Gehrig grounded out.", "careful": None, "runs": 0, "scored": [],
        "outs_before": 1, "outs_after": 2,
        "bases_before": ["Ruth", None, None], "bases_after": ["Ruth", None, None],
        "score_before": [1, 2], "score_after": [1, 2],
        "hit_location": None, "fielder": None,
        "batter_today": "0 for 2", "pitcher_today": "3 and 2/3 innings",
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
    return checker.check(text, m, checker.numbers_in(render(m)))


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
        ("Gehrig, a .412 hitter, grounds out.", {}, "numbers"),
        ("Gehrig, after forty-seven homers, grounds out.", {}, "numbers"),
        ("Gehrig grounds out on a curveball.", {}, "pitch type"),
        ("Two-and-one the count, and Gehrig grounds out.", {}, "count"),
        ("Gehrig grounds out and the ball game is over!", {}, "game is not over"),
        ("A three-run homer for Gehrig! 4 to 1!", HOMER, "2 scored"),
        ("A solo homer for Gehrig! 4 to 1!", HOMER, "solo"),
        ("", {}, "empty"),
        ("**Gehrig** grounds out.", {}, "plain spoken"),
    ])
    def test_rejects_contradictions(self, text, changes, expected):
        assert expected in " ".join(problems(text, **changes))

    def test_earlier_numbers_may_be_recalled(self):
        m = play()
        assert checker.check("Gehrig, with his 47 homers, grounds out.", m, {"47"}) == []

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
        first = Announcer(model=FakeModel(GOOD, BAD, BAD), store=store)
        texts = [first.call(m).text for m in moments]
        silent = FakeModel()  # would raise if asked for anything
        again = Announcer(model=silent, store=store)
        calls = [again.call(m) for m in moments]
        assert [c.text for c in calls] == texts
        assert all(c.saved for c in calls) and again.spent == 0

    def test_a_different_past_is_not_reused(self):
        store = CommentaryStore(":memory:")
        Announcer(model=FakeModel(GOOD), store=store).call(play())
        a = Announcer(model=FakeModel(GOOD, GOOD), store=store)
        a.call(play(inning=2))
        assert not a.call(play()).saved

    def test_outage_falls_back_without_saving(self):
        store = CommentaryStore(":memory:")
        call = Announcer(model=FakeModel(ModelError("down")), store=store).call(play())
        assert call.source == "template" and call.error == "down"
        assert Announcer(model=FakeModel(GOOD), store=store).call(play()).source == "model"

    def test_fatal_error_stops_asking(self):
        model = FakeModel(ModelError("no key", fatal=True))
        a = Announcer(model=model)
        assert [a.call(play(inning=i)).source for i in (1, 2, 3)] == ["template"] * 3
        assert len(model.requests) == 1

    def test_budget_stops_spending(self):
        model = FakeModel(GOOD)
        a = Announcer(model=model, budget=0.01)
        assert a.call(play()).source == "model"
        assert a.call(play(inning=6)).error == "game budget reached"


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
            known = set()
            for m in moments:
                known |= checker.numbers_in(render(m))
                text = fallback.call(m, f"{seed}")
                assert checker.check(text, m, known) == [], (text, m)
