"""JSON encoding identical to Flask's ``jsonify`` (non debug): sorted keys, ASCII, compact, trailing newline."""

from __future__ import annotations

import dataclasses
import decimal
import json
import uuid
from datetime import UTC, date, datetime
from email.utils import format_datetime


def _default(o):
    # same conversions as flask.json.provider._default
    if isinstance(o, date):
        if not isinstance(o, datetime):
            o = datetime(o.year, o.month, o.day)
        return _http_date(o)
    if isinstance(o, decimal.Decimal | uuid.UUID):
        return str(o)
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return dataclasses.asdict(o)
    if hasattr(o, "__html__"):
        return str(o.__html__())
    raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")


def _http_date(dt: datetime) -> str:
    # werkzeug.http.http_date
    dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return format_datetime(dt, usegmt=True)


def dumps(obj) -> str:
    """Body of a JSON response, as Flask writes it"""
    return json.dumps(obj, default=_default, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n"
