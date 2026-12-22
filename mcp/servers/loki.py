"""mcp-loki — what happened, as logs."""
from __future__ import annotations

import os
import time

from common import Backend, build, duration, identifier, limit, literal
from loginaudit import audit, notes, summary, tables
from logtime import utc_text

api = Backend(os.environ.get("LOKI_URL", "http://loki:3100"))
mcp = build("loki")

# No raw-LogQL tool. Each query below is composed from a validated device label
# and a literal search term, with the window and result count capped.


def _range(window: str, count: int, selector: str, term: str | None = None):
    now = time.time_ns()
    seconds = {"s": 1, "m": 60, "h": 3600, "d": 86400}[window[-1]] * int(window[:-1])
    query = selector
    if term:
        # Escaped and passed as a literal filter — never interpolated as LogQL.
        query += ' |= "%s"' % term.replace("\\", "\\\\").replace('"', '\\"')
    body = api.get(
        "/loki/api/v1/query_range",
        params={
            "query": query,
            "start": now - seconds * 1_000_000_000,
            "end": now,
            "limit": count,
            "direction": "backward",
        },
    )
    entries = []
    for stream in body.get("data", {}).get("result", []):
        labels = stream.get("stream", {})
        for ts, line in stream.get("values", []):
            entries.append(
                {
                    "time": int(ts) // 1_000_000_000,
                    "time_utc": utc_text(int(ts) // 1_000_000_000),
                    "device": labels.get("device"),
                    "severity": labels.get("severity"),
                    "message": line,
                }
            )
    entries.sort(key=lambda e: -e["time"])
    return entries


@mcp.tool()
def search_device_logs(
    device: str, term: str | None = None, window: str = "1h", max_results: int | None = None
) -> dict:
    """Search one device's syslog. Each line has "time" (Unix seconds) and "time_utc" (readable): quote time_utc.

    Args:
        device: the device name as labelled in the source of truth.
        term: optional literal substring to match. Not a regex or a query.
        window: time window, e.g. "15m", "6h". Maximum 24h.
        max_results: cap on returned lines (default 100, maximum 1000).
    """
    identifier(device, "device")
    literal(term)
    window = duration(window)
    count = limit(max_results)
    entries = _range(window, count, f'{{device="{device}"}}', term)
    return {"device": device, "window": window, "count": len(entries), "logs": entries}


@mcp.tool()
def get_recent_errors(window: str = "1h", max_results: int | None = None) -> dict:
    """Error-and-worse log lines from every device. Each line has "time" (Unix seconds) and "time_utc" (readable):
    quote time_utc.

    Severity comes from the syslog priority, so this covers emergency, alert,
    critical and error.

    Args:
        window: time window, e.g. "15m", "6h". Maximum 24h.
        max_results: cap on returned lines (default 100, maximum 1000).
    """
    window = duration(window)
    count = limit(max_results)
    selector = '{severity=~"emergency|alert|critical|error"}'
    entries = _range(window, count, selector)
    return {"window": window, "count": len(entries), "logs": entries}


@mcp.tool()
def count_log_pattern(term: str, window: str = "1h") -> dict:
    """Count how many times a literal string appears in logs, per device.

    Useful for "is this happening everywhere or just on one box".

    Args:
        term: literal substring to count. Not a regex.
        window: time window, e.g. "15m", "6h". Maximum 24h.
    """
    literal(term)
    window = duration(window)
    safe = term.replace("\\", "\\\\").replace('"', '\\"')
    body = api.get(
        "/loki/api/v1/query",
        params={"query": f'sum by (device) (count_over_time({{device=~".+"}} |= "{safe}" [{window}]))'},
    )
    rows = [
        {"device": r["metric"].get("device"), "count": int(float(r["value"][1]))}
        for r in body.get("data", {}).get("result", [])
    ]
    return {"term": term, "window": window, "by_device": sorted(rows, key=lambda r: -r["count"])}


# --- the login audit (counted by code: loginaudit.py) -------------------------------------------------------------

LOGIN_TERMS = ("SEC_LOGIN", "SSH_USER_LOGIN")  # Cisco IOS, Huawei VRP: one line a login, succeeded or failed
FAILED_TERMS = ("LOGIN_FAILED", "SSH_USER_LOGIN_FAIL")  # the failed ones only (the second matches _FAIL_MULTI too)
CHANGE_TERMS = ("CONFIG_I", "CMDRECORD")
SUCCESS_TERMS = ("LOGIN_SUCCESS",)  # with FAILED_TERMS and Huawei's SSH_USER_LOGIN: the totals of a partial read
PAGE = 1000
MAX_LINES = 10_000  # a term's lines read in one call; more is a partial read, said so
MAX_ROWS = 50  # failed logins and changes returned; the rest counted in *_more


def _seconds(window: str) -> int:
    return {"s": 1, "m": 60, "h": 3600, "d": 86400}[window[-1]] * int(window[:-1])


def _escaped(term: str) -> str:
    return term.replace("\\", "\\\\").replace('"', '\\"')


def _all_lines(selector: str, term: str, start: int, end: int) -> list[dict]:
    """Every line with the term in [start, end), newest first, in pages, at most MAX_LINES."""
    query = f'{selector} |= "{_escaped(term)}"'
    seen: set[tuple[int, str, str]] = set()
    entries: list[dict] = []
    while len(entries) < MAX_LINES:
        body = api.get("/loki/api/v1/query_range", params={
            "query": query, "start": start, "end": end, "limit": min(PAGE, MAX_LINES - len(entries)),
            "direction": "backward"})
        page = [(int(ts), stream.get("stream", {}).get("device"), line)
                for stream in body.get("data", {}).get("result", []) for ts, line in stream.get("values", [])]
        fresh = [row for row in page if row not in seen]
        if not fresh:
            break
        seen.update(fresh)
        fresh.sort(key=lambda row: -row[0])
        entries += [{"time": ts // 1_000_000_000, "device": device, "message": line} for ts, device, line in fresh]
        if len(page) < PAGE:
            break
        # The next page ends just after this one's oldest line, so a line at the boundary is read again rather than
        # missed; `seen` skips it, so no line is counted twice. A miss still shows: the count check says incomplete.
        end = fresh[-1][0] + 1
    return entries


def _counts(selector: str, term: str, window: str, at: float) -> dict[str, int]:
    """Loki's own count of lines with the term, per device, at the same moment as the read: no line limit."""
    body = api.get("/loki/api/v1/query", params={
        "query": f'sum by (device) (count_over_time({selector} |= "{_escaped(term)}" [{window}]))', "time": at})
    return {r["metric"].get("device"): int(float(r["value"][1])) for r in body.get("data", {}).get("result", [])}


def _per_device(counts: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    """Logins and failed logins per device from the per-term counts. Huawei's SSH_USER_LOGIN counts its failed lines
    too: they are in SSH_USER_LOGIN_FAIL, so they are not added twice."""
    devices = sorted({d for term in ("LOGIN_SUCCESS", *FAILED_TERMS, "SSH_USER_LOGIN") for d in counts[term]})
    n = lambda term, d: counts[term].get(d, 0)  # noqa: E731
    return {d: {"logins": n("LOGIN_SUCCESS", d) + n("LOGIN_FAILED", d) + n("SSH_USER_LOGIN", d),
                "failed": n("LOGIN_FAILED", d) + n("SSH_USER_LOGIN_FAIL", d)} for d in devices}


def _capped(result: dict, key: str) -> None:
    rows = result[key]
    result[key], result[f"{key}_more"] = rows[:MAX_ROWS], max(0, len(rows) - MAX_ROWS)


@mcp.tool()
def audit_logins(window: str = "1h", device: str | None = None) -> dict:
    """Who logged in over SSH, from where, and what changed: counted, grouped and dated by code. Quote it as returned.

    "summary", "tables" and "notes" are the answer, in that order: its first line, its tables in Markdown (each log
    line quoted under its table) and its closing lines (empty when there is nothing to add). Copy each word for word,
    never compose your own; the rows after them are what they were written from.

    With a device: logins (total), failed, every failed login (newest first), successful logins grouped by user and
    source address (logins, first_utc, last_utc), and the configuration changes with their own user and address.
    Without a device (the fleet): logins and failed per device, and the failed logins only.
    "complete": false means the window held more lines than one call reads; the totals then come from the log store's
    own count and the rows from the newest lines. Lines it could not read are in "unparsed", never dropped.

    Args:
        window: time window, e.g. "1h", "6h". Maximum 24h.
        device: one device, as named in the source of truth; omit for the whole fleet.
    """
    window = duration(window)
    selector = '{device=~".+"}' if device is None else f'{{device="{identifier(device, "device")}"}}'
    end = time.time_ns()
    start = end - _seconds(window) * 1_000_000_000
    read = (LOGIN_TERMS + CHANGE_TERMS) if device is not None else FAILED_TERMS
    lines = {term: _all_lines(selector, term, start, end) for term in read}
    counts = {term: _counts(selector, term, window, end / 1_000_000_000)
              for term in dict.fromkeys(LOGIN_TERMS + FAILED_TERMS + CHANGE_TERMS + SUCCESS_TERMS)}
    lines_read = sum(len(rows) for rows in lines.values())
    complete = all(len(lines[term]) >= sum(counts[term].values()) for term in read)

    logins = [e for term in read if term not in CHANGE_TERMS for e in lines[term]]
    result = audit(logins, [e for term in CHANGE_TERMS if term in lines for e in lines[term]])
    per_device = _per_device(counts)
    if device is None or not complete:  # the totals from the log store's count: no line limit
        result["logins"] = sum(row["logins"] for row in per_device.values())
        result["failed"] = sum(row["failed"] for row in per_device.values())
        result["devices"] = sum(1 for row in per_device.values() if row["logins"])
    out: dict = {"window": window, "device": device, "complete": complete, "lines_read": lines_read}
    if device is None:
        out["by_device"] = sorted(({"device": d, **row} for d, row in per_device.items() if row["logins"]),
                                  key=lambda row: (-row["logins"], row["device"]))
        del result["successful_logins"], result["changes"]
    # The answer, from the final totals and the full lists (before they are cut): a model copies it.
    answer = {"summary": summary(result["logins"], result["failed"], result["devices"], window, device),
              "tables": tables(result, out.get("by_device"), MAX_ROWS),
              "notes": notes(result, complete, lines_read, MAX_ROWS)}
    for key in ("failed_logins", "changes", "other", "unparsed"):
        if key in result:
            _capped(result, key)
    return {**answer, **out, **result}
