"""mcp/logtime.py: a log line's time as readable UTC text, next to its Unix seconds.

No stack and no devices: the module has no MCP dependency.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp"))
from logtime import utc_text  # noqa: E402


@pytest.mark.parametrize("seconds, text", [
    (0, "1970-01-01 00:00:00 UTC"),
    (1797779930, "2026-12-20 15:18:50 UTC"),
    (1798761599, "2026-12-31 23:59:59 UTC"),
])
def test_utc_text(seconds: int, text: str) -> None:
    assert utc_text(seconds) == text


def test_a_negative_time_is_refused() -> None:
    with pytest.raises(ValueError):
        utc_text(-1)
