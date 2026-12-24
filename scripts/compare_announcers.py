#!/usr/bin/env python
"""Announce the same recorded game with several models and compare them.

    python scripts/compare_announcers.py docs/samples/announcer/game.json

Spends real money through the Claude API, up to about --budget dollars in all.
Set ANNOUNCER_API_KEY (or ANTHROPIC_API_KEY) first. Writes one transcript per
model and results.json beside the game file. Finished calls are
saved in data/commentary.sqlite, so running it again only pays for what is
missing (and for the review).
"""

import argparse
import json
import re
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from src.announcer import Announcer, CommentaryStore, fallback  # noqa: E402
from src.announcer.facts import render  # noqa: E402
from src.announcer.model import ClaudeModel, cost_of  # noqa: E402
from src.announcer.styles import STYLES  # noqa: E402

# Share of the generation budget each model may use, roughly by its price.
MODELS = {"claude-haiku-5-5": 0.1, "claude-sonnet-5-6": 0.3, "claude-opus-5-6": 0.6}
REVIEWER = "claude-opus-5-6"
REVIEW_TOKENS = 8000
REVIEW_SHARE = 0.22  # of the whole budget, kept back for the review

REVIEW_PROMPT = """You are reviewing radio commentary of a simulated baseball game. You get the facts of each numbered moment, then the commentary for each. You do not know who wrote it.

First, list every place where the commentary contradicts the facts or states a baseball detail the facts do not support (wrong result, runs, outs, runners, score or statistic; an invented field, fielder, pitch, count, or piece of history). Mood, crowd noise and how hard a ball was hit are allowed. Quote the words. Do not list matters of taste.

Then score it from 1 to 10 on each scale, where 5 is a competent canned play-by-play system and 10 is a great human radio announcer on a good night:
- radio: sounds spoken, clear to someone who cannot see the game
- story: threads that build and pay off across the game
- variety: fresh wording, no tics or repeated images
- judgment: restraint on routine plays, lift on big ones
Finish with one or two sentences on its main strength and main weakness."""

_SCORE = {"type": "integer"}
REVIEW_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["errors", "radio", "story", "variety", "judgment", "summary"],
    "properties": {
        "errors": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["moment", "quote", "why"],
            "properties": {"moment": _SCORE, "quote": {"type": "string"}, "why": {"type": "string"}},
        }},
        "radio": _SCORE, "story": _SCORE, "variety": _SCORE, "judgment": _SCORE,
        "summary": {"type": "string"},
    },
}


def announce(name, moments, style, store, budget):
    # A new name each run: here the budget is for the run, not the game.
    announcer = Announcer(style, ClaudeModel(name), store, budget, game=f"compare {name} {uuid4()}")
    calls, seconds = [], []
    for i, moment in enumerate(moments, 1):
        started = time.monotonic()
        call = announcer.call(moment)
        if not call.saved:
            seconds.append(time.monotonic() - started)
        calls.append(call)
        if i % 20 == 0 or i == len(moments):
            print(f"  {name}: {i}/{len(moments)}, ${announcer.spent:.3f}", flush=True)
    return calls, seconds, announcer.spent


def heading(m):
    if m["kind"] == "play" and m["first_of_half"]:
        n = m["inning"]
        return f"\n## {m['half'].title()} of inning {n}: {m['batting_team']} batting\n"
    return "\n## Sign-off\n" if m["kind"] == "signoff" else ""


def transcript(title, moments, texts, notes=None):
    lines = [f"# {title}", ""]
    for i, (m, text) in enumerate(zip(moments, texts)):
        lines.append(heading(m))
        lines.append(text + (f" *({notes[i]})*" if notes and notes[i] else "") + "\n")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n"


def review(moments, texts):
    """One blind review. Returns (review dict or None, dollars)."""
    client = ClaudeModel(REVIEWER)._connect()
    facts = "\n\n".join(f"[{i}]\n{render(m)}" for i, m in enumerate(moments))
    said = "\n\n".join(f"[{i}] {t}" for i, t in enumerate(texts))
    # Streaming is not needed at this size.
    response = client.with_options(timeout=300).messages.create(
        model=REVIEWER, max_tokens=REVIEW_TOKENS,
        system=REVIEW_PROMPT,
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": REVIEW_SCHEMA}},
        messages=[{"role": "user", "content": [
            {"type": "text", "text": f"FACTS\n\n{facts}", "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": f"COMMENTARY\n\n{said}"},
        ]}],
    )
    u = response.usage
    cost = cost_of(REVIEWER, {
        "input": u.input_tokens, "output": u.output_tokens,
        "cache_write": u.cache_creation_input_tokens or 0,
        "cache_read": u.cache_read_input_tokens or 0,
    })
    if response.stop_reason != "end_turn":
        print(f"  review stopped early: {response.stop_reason}")
        return None, cost
    return json.loads("".join(b.text for b in response.content if b.type == "text")), cost


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("game", type=Path)
    parser.add_argument("--style", default="storyteller", choices=sorted(STYLES))
    parser.add_argument("--budget", type=float, default=5.0, help="dollars, for everything")
    parser.add_argument("--moments", type=int, help="announce only the first N, as a cheap trial")
    args = parser.parse_args()

    moments = json.loads(args.game.read_text(encoding="utf-8"))[: args.moments]
    out = args.game.parent if not args.moments else args.game.parent / "trial"
    out.mkdir(exist_ok=True)
    store = CommentaryStore()
    pot = args.budget * (1 - REVIEW_SHARE)

    with ThreadPoolExecutor(len(MODELS)) as pool:
        jobs = {n: pool.submit(announce, n, moments, args.style, store, pot * share)
                for n, share in MODELS.items()}
        runs = {n: job.result() for n, job in jobs.items()}

    results = {}
    texts = {"templates": [fallback.call(m, f"sample-{i}") for i, m in enumerate(moments)]}
    (out / "templates.md").write_text(
        transcript("Templates only (no model)", moments, texts["templates"]), encoding="utf-8")
    for name, (calls, seconds, spent) in runs.items():
        errors = sorted({c.error for c in calls if c.error})
        if errors:
            print(f"  {name}: {errors}")
        replay = announce(name, moments, args.style, store, 0.0)[0] if not errors else None
        texts[name] = [c.text for c in calls]
        notes = ["" if c.source == "model" else "template" for c in calls]
        (out / f"{name}.md").write_text(
            transcript(f"{name}, {STYLES[args.style].label}", moments, texts[name], notes),
            encoding="utf-8")
        results[name] = {
            "cost": round(spent, 4),
            "from_store": sum(c.saved for c in calls),
            "accepted_first_try": sum(c.source == "model" and not c.problems for c in calls),
            "accepted_after_retry": sum(c.source == "model" and bool(c.problems) for c in calls),
            "templates_used": sum(c.source == "template" for c in calls),
            "seconds_median": round(statistics.median(seconds), 1) if seconds else None,
            "seconds_slowest": round(max(seconds), 1) if seconds else None,
            "replay_free": bool(replay) and all(c.saved for c in replay)
            and [c.text for c in replay] == texts[name],
            "rejections": [
                {"moment": i, "problems": c.problems, "text": c.rejected} for i, c in enumerate(calls) if c.problems],
            "outages": errors,
        }

    if not any(c.source == "model" for calls, _, _ in runs.values() for c in calls):
        print("No model answered, so there is nothing to compare.")
        return 1

    review_cost = 0.0
    spent = sum(r["cost"] for r in results.values())
    # The most a review can cost: its prompt (~3.5 characters a token) plus a full reply.
    for name, said in texts.items():
        size = sum(len(render(m)) for m in moments) + sum(map(len, said)) + 3000
        ceiling = cost_of(REVIEWER, {"input": 0, "cache_write": int(size / 3), "cache_read": 0,
                                     "output": REVIEW_TOKENS})
        if spent + review_cost + ceiling > args.budget:
            print(f"  skipping review of {name}: it could pass the budget")
            continue
        try:
            verdict, cost = review(moments, said)
        except Exception as exc:  # keep the paid-for results if a review fails
            print(f"  review of {name} failed: {type(exc).__name__}: {exc}")
            continue
        review_cost += cost
        results.setdefault(name, {"cost": 0.0})["review"] = verdict
        print(f"  reviewed {name}: ${cost:.3f}", flush=True)
    results["_review_cost"] = round(review_cost, 4)
    results["_style"] = args.style
    (out / "results.json").write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")
    print(f"Total spent this run: ${spent + review_cost:.2f}. Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
