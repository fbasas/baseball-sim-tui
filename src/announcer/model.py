"""The Claude client behind the announcer, and what each request cost."""

import os
from dataclasses import dataclass
from typing import Dict, List, Optional

# US dollars per million tokens: input, 5-minute cache write, cache read, output.
# Keeping the cache for an hour instead costs twice the input price to write.
# From https://platform.claude.com/docs/en/about-claude/pricing on 2026-12-24.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50),
    "claude-sonnet-5-6": (2.00, 2.50, 0.10, 10.00),
    "claude-opus-5-6": (4.00, 5.00, 0.20, 20.00),
}
# Haiku 5.5 charges five times as much for prompts over this many tokens. A
# nine-inning game stays far below it.
_HAIKU_TIER = 100_000

_MAX_TOKENS = 4000   # thinking counts toward this; calls are ~100 tokens
# The HTTP library's errors for a connection that was never made.
_NEVER_SENT = {"ConnectError", "ConnectTimeout", "PoolTimeout", "ProxyError", "UnsupportedProtocol"}
_TIMEOUT = 30        # seconds; the median reply took 1.5

DEFAULT_MODEL = "claude-opus-5-6"  # Fred's choice after comparing all three on one game


class ModelError(Exception):
    """The model could not produce a call. ``fatal`` means stop asking.

    ``cost`` is what it cost, or the most it can have cost when that is unknown.
    """

    def __init__(self, message: str, fatal: bool = False, cost: float = 0.0):
        super().__init__(message)
        self.fatal = fatal
        self.cost = cost


@dataclass(frozen=True)
class Reply:
    text: str
    cost: float
    usage: Dict[str, int]


def cost_of(model: str, usage: Dict[str, int]) -> float:
    price_in, price_write, price_read, price_out = PRICES[model]
    dollars = (
        usage["input"] * price_in + usage["cache_write"] * price_write
        + usage.get("cache_write_1h", 0) * price_in * 2 + usage["cache_read"] * price_read + usage["output"] * price_out
    ) / 1_000_000
    prompt = usage["input"] + usage["cache_write"] + usage.get("cache_write_1h", 0) + usage["cache_read"]
    if model == "claude-haiku-5-5" and prompt > _HAIKU_TIER:
        dollars *= 5
    return dollars


class ClaudeModel:
    """Sends one growing conversation per game, so the prompt cache makes the
    earlier part of the game cheap to resend.

    The cache lasts five minutes from the last call. ``slow_game`` keeps it for
    an hour, which costs more per call but far less than losing it every time.
    """

    def __init__(self, name: str = DEFAULT_MODEL, effort: str = "low", client=None, slow_game: bool = False):
        if name not in PRICES:
            raise ValueError(f"No price listed for {name}; add it to PRICES first.")
        self.name, self.effort = name, effort
        self._client = client
        self._cache = {"type": "ephemeral", **({"ttl": "1h"} if slow_game else {})}

    def ceiling(self, system: str, messages: List[dict]) -> float:
        """The most one request can cost: nothing cached and a full-length reply."""
        characters = len(system) + sum(len(m["content"]) for m in messages)
        return cost_of(self.name, {
            "input": 0, "cache_read": 0, "output": _MAX_TOKENS,
            "cache_write": 0 if "ttl" in self._cache else int(characters / 2.5) + 100,
            "cache_write_1h": int(characters / 2.5) + 100 if "ttl" in self._cache else 0,
        })

    def _connect(self):
        if self._client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise ModelError(
                    'The anthropic package is missing. Run: pip install "anthropic>=2,<3"', fatal=True
                ) from exc
            # ANNOUNCER_API_KEY keeps this app's key apart from other tools that
            # read ANTHROPIC_API_KEY. Without it, the SDK looks in its usual places.
            key: Optional[str] = os.environ.get("ANNOUNCER_API_KEY")
            # No automatic retries: each one that times out may be billed unseen.
            options = {"timeout": _TIMEOUT, "max_retries": 0, **({"api_key": key} if key else {})}
            self._client = anthropic.Anthropic(**options)
        return self._client

    def reply(self, system: str, messages: List[dict]) -> Reply:
        """Ask for one call. Raises only ``ModelError``."""
        try:
            client = self._connect()
        except ModelError:
            raise
        except Exception as exc:  # a missing or broken credentials profile
            raise ModelError(f"{type(exc).__name__}: {exc}", fatal=True) from exc
        import anthropic

        try:
            response = client.messages.create(
                model=self.name,
                max_tokens=_MAX_TOKENS,
                system=[{"type": "text", "text": system, "cache_control": self._cache}],
                cache_control=self._cache,
                output_config={"effort": self.effort},
                messages=messages,
            )
        except (
            anthropic.AuthenticationError, anthropic.PermissionDeniedError,
            anthropic.NotFoundError, anthropic.BadRequestError,
        ) as exc:
            raise ModelError(f"{type(exc).__name__}: {exc}", fatal=True) from exc
        except anthropic.APIStatusError as exc:
            raise ModelError(f"{type(exc).__name__}: {exc}") from exc
        except anthropic.APIConnectionError as exc:
            # Once sent, a request may have been answered and billed. If no
            # connection was ever made, it cost nothing.
            unsent = type(exc.__cause__).__name__ in _NEVER_SENT
            cost = 0.0 if unsent else self.ceiling(system, messages)
            raise ModelError(f"{type(exc).__name__}: {exc}", cost=cost) from exc
        except (TypeError, anthropic.AnthropicError) as exc:  # no credentials found
            raise ModelError(f"{type(exc).__name__}: {exc}", fatal=True) from exc
        except Exception as exc:  # such as a proxy's page in place of a reply
            raise ModelError(f"{type(exc).__name__}: {exc}", cost=self.ceiling(system, messages)) from exc

        try:
            u = response.usage
            hour = u.cache_creation.ephemeral_1h_input_tokens if u.cache_creation else 0
            usage = {
                "input": u.input_tokens, "output": u.output_tokens,
                "cache_write": (u.cache_creation_input_tokens or 0) - hour,
                "cache_write_1h": hour,
                "cache_read": u.cache_read_input_tokens or 0,
            }
            cost = cost_of(self.name, usage)
        except (AttributeError, TypeError) as exc:
            raise ModelError("the reply was not a message", cost=self.ceiling(system, messages)) from exc
        # A refusal or a cut-off reply is not a call. The templates cover it.
        if response.stop_reason != "end_turn":
            raise ModelError(f"stopped early: {response.stop_reason}", cost=cost)
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        return Reply(text, cost, usage)
