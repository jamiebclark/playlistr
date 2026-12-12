"""Errors from the music services, shared so the front ends can catch them all at once."""

from __future__ import annotations


class ProviderError(RuntimeError):
    """A music service failed or refused a request. `service` names it in messages."""

    service = "Music service"
