"""UTC timestamp parsing and formatting shared by every retro source."""

from __future__ import annotations

from datetime import datetime, timezone
import re

DURATION = re.compile(r"^(\d+)([smhdw])$")
UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_epoch(value: object) -> float | None:
    """Parse an ISO-8601 string (naive means UTC) into epoch seconds, or ``None``."""

    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def normalize(value: object) -> str | None:
    """Return ``value`` as a canonical UTC timestamp when it is a valid ISO-8601 string."""

    epoch = parse_epoch(value)
    return None if epoch is None else iso(epoch)


def parse_window(value: str, now: float) -> float | None:
    """Parse a look-back such as ``7d`` or an ISO date into the window's start epoch."""

    match = DURATION.match(value.strip())
    if match:
        return now - int(match.group(1)) * UNIT_SECONDS[match.group(2)]
    return parse_epoch(value)
