"""The announcer's voice, with a stand-in for the speech service. Nothing here is paid for."""

import asyncio
import base64
import gc
import http.client
import io
import json
import urllib.error

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402
from starlette.requests import ClientDisconnect  # noqa: E402

from src.announcer import Announcer, CommentaryStore, checker  # noqa: E402
from src.announcer.delivery import MARKS, guess, script, split  # noqa: E402
from src.announcer.model import Reply  # noqa: E402
from src.announcer.styles import STYLES, system_prompt  # noqa: E402
from src.web import service as web_service, speech as web_speech  # noqa: E402
from src.web.app import create_app  # noqa: E402
from src.web.booth import Booth  # noqa: E402
from src.web.errors import NoSpeech  # noqa: E402
from src.web.speech import RATE, Speech, WordClock, configured  # noqa: E402
from tests.test_web import advance, data_dir, lahman, new_game, ok  # noqa: E402,F401
from tests.test_web_announcer import choose, settled  # noqa: E402

CALL = "[easy] Newcombe deals, [rising] and Ruth hits it high! \n\n[shout] It is GONE. [wink] [settle] Yankees 1, Dodgers 0."


class Service:
    """Speaks a letter every tenth of a second, in chunks of ``size`` letters."""

    def __init__(self, size=7, ):
        self.size = size
        self.said = []
        self.error = None
        self.fail_after = None

    def __call__(self, text):
        self.said.append(text)
        if self.error:
            raise self.error
        for n, at in enumerate(range(0, len(text), self.size)):
            if n == self.fail_after:
                raise ConnectionResetError("gone")
            letters = text[at:at + self.size]
            yield {
                "audio_base64": base64.b64encode(bytes(len(letters) * RATE // 10 * 2)).decode(),
                "alignment": {"characters": list(letters), "character_start_times_seconds":
                              [round((at + i) / 10, 3) for i in range(len(letters))]},
            }


# --- Marks -------------------------------------------------------------------


def test_marks_come_out_of_the_words():
    text, marks = split(CALL)
    assert text == "Newcombe deals, and Ruth hits it high!\n\nIt is GONE. Yankees 1, Dodgers 0."
    assert marks == {0: "easy", 2: "rising", 7: "shout", 10: "settle"}
    assert split("Ruth flies out.") == ("Ruth flies out.", {})
    assert split("Deep.[shout] Gone[settle].") == ("Deep. Gone.", {1: "shout"})
    assert split("Gone. [thrilled]") == ("Gone.", {})  # nothing left to say that way


def test_the_script_puts_directions_before_the_words_and_says_averages():
    said, words = script("Furillo, a .314 hitter.\n\nRuth (.300) and Combs, .305, wait.", {0: "easy", 4: "rising"})
    assert said == (f"[{MARKS['easy']}] Furillo, a three fourteen hitter.\n\n[{MARKS['rising']}] "
                    "Ruth (three hundred) and Combs, three oh five, wait.")
    assert len(words) == 10 and words[2] == "three fourteen"
    assert script(".356 .990 .400", {})[0] == "three fifty-six nine ninety four hundred"


def test_unmarked_calls_get_marks_from_where_the_news_is():
    text = "Ruth is up. He hits one deep and it is gone. Two for Ruth! Yankees by 3."
    assert guess(text, 11, lively=True) == {0: "easy", 3: "rising", 11: "thrilled", 14: "settle"}
    assert guess(text, 11, lively=False) == {0: "easy"}
    assert guess("", 0, lively=True) == {0: "easy"}
    assert guess("Gone!", 1, lively=True) == {0: "rising"}


# --- The announcer writes them -------------------------------------------------


class Model:
    name, effort = "stand-in", "low"

    def __init__(self, text):
        self.text, self.asked = text, []

    def ceiling(self, *_):
        return 0.01

    def reply(self, system, messages):
        self.asked.append((system, [dict(m) for m in messages]))
        return Reply(self.text, 0.01, {})


@pytest.fixture
def moment():
    from tests.test_reveal import MOMENTS
    return MOMENTS[0]


def test_only_a_spoken_game_asks_for_marks():
    for style in STYLES.values():
        plain, spoken = system_prompt(style), system_prompt(style, spoken=True)
        assert "[rising]" not in plain
        assert "[rising]" in spoken and spoken.endswith(style.voice)
        for name in MARKS:
            assert f"[{name}]" in spoken


def test_the_checker_and_the_listener_never_see_marks(monkeypatch, moment):
    checked = []
    monkeypatch.setattr(checker, "check", lambda text, *_: checked.append(text) or [])
    store, model = CommentaryStore(":memory:"), Model(CALL)
    made = Announcer("storyteller", model, store, game="g", spoken=True).call(moment)
    again = Announcer("storyteller", model, store, game="g", spoken=True).call(moment)
    assert checked == [split(CALL)[0]] == [made.text]
    assert made.marked == again.marked == CALL
    assert again.text == made.text and again.saved and len(model.asked) == 1


# --- Timing ------------------------------------------------------------------


@pytest.mark.parametrize("size", [1, 5, 1000])
def test_each_word_is_timed_however_the_letters_arrive(size):
    said, words = script(*split(CALL))
    clock, begun = WordClock(words), []
    for chunk in Service(size)(said):
        begun += clock.hear(chunk["alignment"])
    expected, at = [], 0
    for word in words:
        while said[at] == "[":
            at = said.index("]", at) + 2
        assert said.startswith(word, at)
        expected.append(at / 10)
        at += len(word)
        while at < len(said) and said[at].isspace():
            at += 1
    assert begun == pytest.approx(expected)


def test_letters_that_do_not_match_give_no_times():
    clock = WordClock(["one", "two"])
    assert clock.hear({"characters": list("uno dos"), "character_start_times_seconds": [0.0] * 7}) == []
    assert clock.hear(None) == []


# --- Speaking, and what it costs -----------------------------------------------


def test_sound_is_passed_on_whole_even_when_a_sample_is_split(tmp_path):
    raw = bytes(range(11)) + b"x"
    speech = Speech(tmp_path / "s.sqlite", lambda _: iter(
        {"audio_base64": base64.b64encode(raw[a:b]).decode()} for a, b in ((0, 3), (3, 4), (4, 12))))
    lines = list(speech.speak("g", "Hello.", {}))
    assert lines[-1] == {"done": True}
    pieces = [base64.b64decode(line["audio"]) for line in lines[:-1]]
    assert b"".join(pieces) == raw and all(len(p) % 2 == 0 for p in pieces)


def test_each_game_and_each_day_has_a_cap(tmp_path):
    service = Service()
    cost = len("Hello.") * web_speech.PRICE
    speech = Speech(tmp_path / "s.sqlite", service, game_cap=cost * 1.5, cap_a_day=cost * 2.5)
    list(speech.speak("a", "Hello.", {}))
    with pytest.raises(NoSpeech, match="limit"):
        next(speech.speak("a", "Hello.", {}))
    list(speech.speak("b", "Hello.", {}))
    with pytest.raises(NoSpeech, match="limit"):
        next(speech.speak("c", "Hello.", {}))
    assert len(service.said) == 2


def test_a_refusal_costs_nothing_and_a_cut_off_line_does(tmp_path, caplog):
    service = Service()
    speech = Speech(tmp_path / "s.sqlite", service)
    service.error = urllib.error.HTTPError("https://x", 401, "no", {}, io.BytesIO(b"quota_exceeded"))
    with pytest.raises(NoSpeech, match="can't be reached"):
        next(speech.speak("a", "Hello.", {}))
    assert speech._spending.spent("a") == 0 and "quota_exceeded" in caplog.text
    service.error, service.fail_after = None, 1
    lines = list(speech.speak("a", "Hello there.", {}))
    assert len(lines) == 1 and "done" not in lines[0]
    assert speech._spending.spent("a") > 0


SOUND = {"audio_base64": base64.b64encode(bytes(100)).decode()}


def letters(text):
    return {"characters": list(text), "character_start_times_seconds": [0.0] * len(text)}


@pytest.mark.parametrize("chunks", [
    [], [{"detail": "quota_exceeded"}], ["quota_exceeded"], [{"audio_base64": ""}],
    [http.client.InvalidURL("a space")], [http.client.IncompleteRead(b"")],
])
def test_a_reply_without_sound_is_an_error(tmp_path, chunks):
    speech = Speech(tmp_path / "s.sqlite", lambda _: replies(chunks))
    with pytest.raises(NoSpeech, match="can't be reached"):
        next(speech.speak("a", "Hello there.", {}))
    assert speech._spending.spent("a") > 0  # it may have been charged


@pytest.mark.parametrize("end", [
    None, {"detail": "trouble"}, http.client.IncompleteRead(b""),
])
def test_a_reply_cut_short_never_says_it_is_done(tmp_path, end):
    chunks = [{**SOUND, "alignment": letters("Hello ")}] + ([end] if end else [])
    speech = Speech(tmp_path / "s.sqlite", lambda _: replies(chunks))
    lines = list(speech.speak("a", "Hello there.", {}))
    assert len(lines) == 1 and "done" not in lines[0]


def replies(chunks):
    for chunk in chunks:
        if isinstance(chunk, Exception):
            raise chunk
        yield chunk


def test_a_line_break_in_the_key_does_not_put_it_in_the_log(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", " abc\n def\n")
    assert web_speech._key() == "abcdef"


@pytest.mark.parametrize("env,expected", [
    ({}, False),
    ({"ELEVENLABS_API_KEY": "x"}, True),
    ({"ELEVENLABS_API_KEY": "x", "RAILWAY_SERVICE_ID": "s"}, True),
])
def test_the_voice_needs_its_key(monkeypatch, env, expected):
    for name in ("ELEVENLABS_API_KEY", "RAILWAY_SERVICE_ID"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert configured() is expected


# --- In the web app --------------------------------------------------------------


@pytest.fixture
def serve(lahman, data_dir):  # noqa: F811
    running = []

    def start(service, model=None):
        client = TestClient(create_app(
            lahman, data_dir, make_speech=lambda path: Speech(path, service),
            make_booth=lambda store, path: Booth(store, path, model and (lambda slow: model))))
        client.__enter__()
        running.append(client)
        return client

    yield start
    for client in running:
        client.__exit__(None, None, None)


def say(client, game, entry, text):
    return client.post(f"/api/games/{game['id']}/speech", json={"entry": entry, "text": text})


def test_a_line_is_said_as_it_stands_on_the_screen(serve):
    service = Service()
    client = serve(service)
    assert ok(client.get("/api/options"))["speech"] is True
    game = new_game(client)
    text = game["log"][0]["text"]
    lines = [json.loads(line) for line in say(client, game, 0, text).text.splitlines()]
    assert lines[-1] == {"done": True}
    assert len([t for line in lines[:-1] for t in line["words"]]) == len(text.split())
    assert service.said == [f"[{MARKS['easy']}] {text}"]
    assert say(client, game, 0, text + " More.").status_code == 409
    assert say(client, game, 1, text).status_code == 409
    assert client.post("/api/games/nope/speech", json={"entry": 0, "text": "x"}).status_code == 404
    assert len(service.said) == 1


def test_a_crowd_of_listeners_is_refused_before_it_costs_anything(serve):
    voice = Service()
    client = serve(voice)
    game = new_game(client)
    app = client.app.state.service
    text = game["log"][0]["text"]
    streams = [app.speak(game["id"], 0, text)[1] for _ in range(web_service.SLOW_REQUESTS)]
    assert say(client, game, 0, text).status_code == 429
    assert len(voice.said) == web_service.SLOW_REQUESTS
    streams[0].close()
    assert say(client, game, 0, text).status_code == 200
    voice.error = OSError("down")
    for _ in range(web_service.SLOW_REQUESTS):
        assert say(client, game, 0, text).status_code == 503


@pytest.mark.parametrize("spec", ["2.3", "2.4"])  # the two ways a server reports it
def test_a_listener_who_leaves_gives_the_slot_back_at_once(serve, spec):
    voice = Service(size=1)
    client = serve(voice)
    game = new_game(client)
    slots = client.app.state.service._slow_slots
    body = json.dumps({"entry": 0, "text": game["log"][0]["text"]}).encode()

    async def leave_after_the_first_sound():
        heard = asyncio.Event()
        messages = [{"type": "http.request", "body": body}]

        async def receive():
            if messages:
                return messages.pop()
            await heard.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message.get("body"):
                heard.set()
                if spec == "2.4":
                    raise OSError("gone")

        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": spec},
            "http_version": "1.1", "method": "POST", "scheme": "http", "query_string": b"",
            "path": f"/api/games/{game['id']}/speech", "raw_path": b"", "root_path": "",
            "headers": [(b"content-type", b"application/json")],
        }
        try:
            await client.app(scope, receive, send)
        except (OSError, ClientDisconnect):
            pass
        assert heard.is_set()

    gc.disable()  # or it might tidy up what the app forgot
    try:
        asyncio.run(leave_after_the_first_sound())
        assert slots._value == web_service.SLOW_REQUESTS
    finally:
        gc.enable()


def test_the_ai_announcers_marks_reach_the_voice_but_not_the_screen(serve, monkeypatch):
    monkeypatch.setattr(checker, "check", lambda *_: [])
    service, model = Service(), Model(CALL)
    client = serve(service, model)
    game = new_game(client)
    choose(client, game, "storyteller")
    advance(client, game)
    last = settled(client, game)[-1]
    assert last["state"] == "ai" and last["text"] == split(CALL)[0]
    say(client, game, last["entry"], last["text"])
    assert f"[{MARKS['shout']}] It is GONE." in service.said[-1]
    # What it said before comes back with its marks, so it goes on using them.
    system, messages = model.asked[-1]
    assert "[rising]" in system
    assert CALL in [m["content"] for m in messages if m["role"] == "assistant"]


def test_without_the_key_marks_from_earlier_calls_stay_out_of_the_prompt(serve, monkeypatch):
    monkeypatch.setattr(checker, "check", lambda *_: [])
    client = serve(Service(), Model(CALL))
    game = new_game(client)
    choose(client, game, "storyteller")
    advance(client, game)
    settled(client, game)
    client.__exit__(None, None, None)
    model = Model("Ruth waits.")
    client = serve(None, model)
    advance(client, game)
    settled(client, game)
    said = [m["content"] for m in model.asked[-1][1] if m["role"] == "assistant"]
    assert split(CALL)[0] in said and CALL not in said


def test_a_server_without_the_key_says_nothing(serve):
    client = serve(None)
    assert ok(client.get("/api/options"))["speech"] is False
    game = new_game(client)
    reply = say(client, game, 0, game["log"][0]["text"])
    assert reply.status_code == 503 and "isn't set up" in reply.json()["detail"]
