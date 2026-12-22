"""audit_logins, in the MCP image against a fake log store: every page read once, the count check, the fleet's
per-device totals, and the caps. The parsing itself is tested in test_loginaudit.py."""
from __future__ import annotations

import json
import subprocess

import pytest

IMAGE = "darqcube/mcp:local"

# The fake log store: honours the query's term and device, limit, end (inclusive or exclusive) and backward order,
# and counts as count_over_time does. Lines: {"ts": ns, "device", "line"}.
FAKE = r'''
import json, re, sys
from servers import loki
case = json.loads(sys.argv[1])
LINES, INCLUSIVE = case["lines"], case["inclusive"]
loki.PAGE, loki.MAX_LINES = case.get("page", loki.PAGE), case.get("max_lines", loki.MAX_LINES)

def matches(query, row):
    device = re.search(r'device="([^"]+)"', query)
    term = re.search(r'\|= "([^"]+)"', query).group(1)
    return (device is None or row["device"] == device.group(1)) and term in row["line"]

def get(path, params=None):
    q = params["query"]
    if path.endswith("query_range"):
        end = params["end"]
        rows = [r for r in LINES if matches(q, r) and params["start"] <= r["ts"] and (r["ts"] <= end if INCLUSIVE else r["ts"] < end)]
        rows = sorted(rows, key=lambda r: -r["ts"])[: params["limit"]]
        streams = {}
        for r in rows:
            streams.setdefault(r["device"], []).append([str(r["ts"]), r["line"]])
        return {"data": {"result": [{"stream": {"device": d}, "values": v} for d, v in streams.items()]}}
    window = re.search(r"\[(\d+)([smhd])\]", q)
    since = case["now"] - int(window.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[window.group(2)] * 10**9
    counts = {}
    for r in LINES:
        if matches(q, r) and r["ts"] > since:  # count_over_time counts its window only
            counts[r["device"]] = counts.get(r["device"], 0) + 1
    return {"data": {"result": [{"metric": {"device": d}, "value": [0, str(n)]} for d, n in counts.items()]}}

loki.api.get = get
loki.time.time_ns = lambda: case["now"]
import asyncio, inspect
try:
    answer = loki.audit_logins(case.get("window", "1h"), case.get("device"))  # every tool is async once wrapped
    print(json.dumps(asyncio.run(answer) if inspect.isawaitable(answer) else answer))
except Exception as error:
    print(json.dumps({"error": type(error).__name__, "message": str(error)}))
'''

NOW = 1_766_400_000 * 1_000_000_000
OK = "%SEC_LOGIN-5-LOGIN_SUCCESS: Login Success [user: ops] [Source: {src}] [localport: 22] at 10:40:00 UTC"
FAILED = ("%SEC_LOGIN-4-LOGIN_FAILED: Login failed [user: {user}] [Source: 192.0.2.9] [localport: 22] "
          "[Reason: Login Authentication Failed] at 10:41:00 UTC")
QUIET = "%SEC_LOGIN-1-QUIET_MODE_ON: Still timeleft for watching failures is 60 secs"
CHANGE = "%SYS-5-CONFIG_I: Configured from console by ops on vty0 (192.0.2.1)"
VRP_OK = "SSH/5/SSH_USER_LOGIN: The SSH user succeeded in logging in. (UserName=netadmin, UserAddress=192.0.2.20)"
VRP_FAIL = "SSH/5/SSH_USER_LOGIN_FAIL: The SSH user failed to login. (FailedReason=Invalid password, UserName=x, UserAddress=192.0.2.21)"


def at(seconds_ago: int, line: str, device: str = "switch1") -> dict:
    return {"ts": NOW - seconds_ago * 1_000_000_000, "device": device, "line": line}


def hour() -> list[dict]:
    """sw: 18 logins from one address, 2 from another, 1 failed, a quiet-mode line and 3 changes; switch2 noise."""
    rows = [at(100 + 60 * i, OK.format(src="192.0.2.1")) for i in range(18)]
    rows += [at(3000, OK.format(src="192.0.2.90")), at(3100, OK.format(src="192.0.2.90"))]
    rows += [at(50, FAILED.format(user="guest")), at(60, QUIET)]
    rows += [at(10 * i + 5, CHANGE) for i in range(3)]
    rows += [at(30, OK.format(src="192.0.2.1"), device="switch2"), at(4000, OK.format(src="192.0.2.1"))]  # 4000 s: outside
    return rows


def run(case: dict) -> dict:
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode != 0:
        pytest.skip(f"{IMAGE} not built: docker compose build mcp-infrahub")
    out = subprocess.run(["docker", "run", "--rm", "-e", "MCP_AUTH_TOKEN=test", IMAGE, "python", "-c", FAKE,
                          json.dumps({"now": NOW, "inclusive": False, **case})],
                         capture_output=True, text=True, timeout=120)
    lines = out.stdout.strip().splitlines()
    assert lines, out.stderr[-800:]
    return json.loads(lines[-1])


@pytest.mark.parametrize("inclusive", [False, True])
def test_one_device_every_line_read_once_across_pages(inclusive: bool) -> None:
    result = run({"lines": hour(), "device": "switch1", "page": 4, "inclusive": inclusive})
    assert (result["complete"], result["logins"], result["failed"], result["devices"]) == (True, 21, 1, 1)
    assert [(r["source"], r["logins"]) for r in result["successful_logins"]] == [("192.0.2.1", 18), ("192.0.2.90", 2)]
    assert [r["user"] for r in result["failed_logins"]] == ["guest"]
    assert len(result["changes"]) == 3 and len(result["other"]) == 1 and result["unparsed"] == []
    assert result["lines_read"] == 25  # 21 logins, the quiet-mode line, 3 changes: none twice, none outside the hour
    assert result["summary"] == "21 SSH logins on switch1 in 1h, 1 failed"
    assert result["notes"] == [f'Not a login, not counted (switch1, {result["other"][0]["time_utc"]}): "{QUIET}"']
    assert list(result)[:3] == ["summary", "tables", "notes"]  # the answer first, then what it was written from
    out = result["tables"]
    assert out.index("### Failed logins") < out.index("### Successful logins") < out.index("### Configuration changes")
    assert all(f"| {r['source']} | {r['logins']} |" in out for r in result["successful_logins"])
    assert out.count("\n- `") == 1 + 3  # the line behind the failed login and behind each change


def test_more_lines_than_one_call_reads_is_said_and_totals_come_from_the_count() -> None:
    result = run({"lines": hour(), "device": "switch1", "page": 4, "max_lines": 8})
    assert result["complete"] is False
    assert (result["logins"], result["failed"]) == (21, 1)  # the log store's count, not the 8 lines read
    assert sum(r["logins"] for r in result["successful_logins"]) < 20  # the rows: only the newest lines
    assert result["summary"] == "21 SSH logins on switch1 in 1h, 1 failed"  # the count's totals, not the lines read
    assert result["notes"][0].startswith("The window held more lines than one call reads")


def test_the_fleet_counts_per_device_and_lists_failed_logins_only() -> None:
    lines = hour() + [at(200, VRP_OK, "router1"), at(210, VRP_OK, "router1"), at(220, VRP_FAIL, "router1")]
    result = run({"lines": lines})
    assert result["by_device"] == [{"device": "switch1", "logins": 21, "failed": 1},
                                   {"device": "router1", "logins": 3, "failed": 1},
                                   {"device": "switch2", "logins": 1, "failed": 0}]
    assert (result["logins"], result["failed"], result["devices"]) == (25, 2, 3)
    assert [r["device"] for r in result["failed_logins"]] == ["switch1", "router1"]
    assert "successful_logins" not in result and "changes" not in result
    assert (result["summary"], result["notes"]) == ("25 SSH logins on 3 devices in 1h, 2 failed", [])
    assert result["tables"].startswith("### Logins per device\n| Device | Logins | Failed |\n|---|---|---|\n"
                                       "| switch1 | 21 | 1 |\n| router1 | 3 | 1 |\n| switch2 | 1 | 0 |\n\n"
                                       "### Failed logins\n")


def test_failed_logins_past_the_cap_are_counted_not_listed() -> None:
    lines = [at(i + 1, FAILED.format(user=f"u{i}")) for i in range(60)]
    result = run({"lines": lines, "device": "switch1"})
    assert (len(result["failed_logins"]), result["failed_logins_more"], result["failed"]) == (50, 10, 60)
    assert result["failed_logins"][0]["user"] == "u0"  # newest first
    assert result["notes"] == ["10 more failed logins not listed."]
    assert result["tables"].count("\n- `") == 50  # the table lists what the tool returns; the notes count the rest


@pytest.mark.parametrize("case, error", [
    ({"window": "48h"}, "BoundsError"),
    ({"device": 'switch1"} or {device=~".+'}, "BoundsError"),
])
def test_a_bad_window_or_device_is_refused(case: dict, error: str) -> None:
    assert run({"lines": [], **case}).get("error") == error
