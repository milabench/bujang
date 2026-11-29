"""Errors raised by the bujang service layer and turned into HTTP responses by the adapters."""

from __future__ import annotations


class BujangError(Exception):
    """An HTTP error: ``status_code`` and the JSON ``payload`` of the response."""

    def __init__(self, status_code: int, payload=None):
        if payload is None:
            payload = {"error": "error"}
        elif isinstance(payload, str):
            payload = {"error": payload}
        super().__init__(payload.get("error") if isinstance(payload, dict) else str(payload))
        self.status_code = status_code
        self.payload = payload
