"""A log line's time, readable: the AI quotes it as given and never converts Unix seconds itself."""
from __future__ import annotations

import datetime


def utc_text(seconds: int) -> str:
    """Unix seconds as "YYYY-MM-DD HH:MM:SS UTC"."""
    if seconds < 0:
        raise ValueError(f"a log time is never negative: {seconds}")
    moment = datetime.datetime.fromtimestamp(seconds, tz=datetime.timezone.utc)
    return moment.strftime("%Y-%m-%d %H:%M:%S UTC")
