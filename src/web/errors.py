"""Errors the web layer reports to the browser as plain sentences."""


class WebError(Exception):
    """A request that cannot be carried out; ``str(exc)`` is shown to the user."""

    status = 400


class NotFound(WebError):
    status = 404


class Conflict(WebError):
    """The request is valid but the game or season is not in a state for it."""

    status = 409


class Busy(WebError):
    """The server is at its limit for this kind of work; try again shortly."""

    status = 429


class NoSpeech(WebError):
    """The announcer's voice can't say this line."""

    status = 503
