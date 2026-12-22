"""loginaudit — who logged in, from where, and what changed: counted by code, never by a model.

A caller fetches a window's login lines and configuration-change lines from the log store; this module reads
each line, counts the logins, groups the successful ones and lists the failed ones and the changes. The numbers
an access review quotes then come from here, the same every time, however many lines there are.

Login lines, by vendor:
  Cisco IOS   %SEC_LOGIN-5-LOGIN_SUCCESS: Login Success [user: u] [Source: a] [localport: 22] at ...
              %SEC_LOGIN-4-LOGIN_FAILED: Login failed [user: u] [Source: a] [localport: 22] [Reason: r] at ...
              (written with `login on-success log` and `login on-failure log`)
  Huawei VRP  SSH/5/SSH_USER_LOGIN: ... (... UserName=u, UserAddress=a, ...)
              SSH/5/SSH_USER_LOGIN_FAIL and SSH_USER_LOGIN_FAIL_MULTI: the same fields and FailedReason=r
Change lines:
  Cisco IOS   %SYS-5-CONFIG_I: Configured from console by u on vty0 (a)
  Huawei VRP  SHELL/5/CMDRECORD: ... (Task=vt0, Ip=a, ..., User=u, ..., Command="c", ...): commands that do not
              change the configuration (display, screen-length, system-view, quit, return) are left out

Nothing is dropped without a word. A field a line does not hold is NOT_IN_LINE, never taken from another line.
A line that matched the search but is neither a login nor a change goes to `unparsed`, raw; a known event that is
not a login (an IOS quiet-mode line) goes to `other`. No device access and no MCP dependency: the log server
fetches the lines.

The answer's sentences and tables are written here too (`summary`, `tables`, `notes`): a model asked to put three
numbers into a sentence miscopied one, and one building tables from rows dropped some, so it copies them instead.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from logtime import utc_text

NOT_IN_LINE = "not in the line"

_CISCO_EVENT = re.compile(r"%SEC_LOGIN-\d-([A-Z_]+):")
_CISCO_RESULT = {"LOGIN_SUCCESS": "succeeded", "LOGIN_FAILED": "failed"}
_CISCO_OTHER = {"QUIET_MODE_ON", "QUIET_MODE_OFF"}
_HUAWEI_EVENT = re.compile(r"SSH/\d/(SSH_USER_LOGIN(?:_FAIL(?:_MULTI)?)?)\b")
_HUAWEI_RESULT = {"SSH_USER_LOGIN": "succeeded", "SSH_USER_LOGIN_FAIL": "failed", "SSH_USER_LOGIN_FAIL_MULTI": "failed"}

_CISCO_CHANGE = re.compile(r"%SYS-\d-CONFIG_I: Configured from (\S+) by (\S+?)(?: on (\S+))?(?: \(([^)]*)\))?\s*$")
_HUAWEI_CHANGE = re.compile(r"/\d/CMDRECORD\b")
# VRP records every command typed: these read or move between views, and change nothing.
_NOT_CHANGES = ("display", "screen-length", "system-view", "quit", "return")


@dataclass(frozen=True)
class Login:
    result: str  # "succeeded" or "failed"
    user: str
    source: str
    reason: str  # NOT_IN_LINE for a success


@dataclass(frozen=True)
class Change:
    user: str
    source: str
    via: str
    command: str  # NOT_IN_LINE for IOS, which logs that a change happened, not what it was


def _bracket(line: str, name: str) -> str:
    """IOS's `[name: value]` field."""
    found = re.search(r"\[" + re.escape(name) + r": ?([^\]]*)\]", line)
    if not found:
        return NOT_IN_LINE
    return found.group(1).strip() or NOT_IN_LINE


def _keyed(line: str, name: str) -> str:
    """VRP's `Name=value` field, the value quoted or up to the next comma or bracket."""
    found = re.search(r"\b" + re.escape(name) + r'=(?:"([^"]*)"|([^,)]*))', line)
    if not found:
        return NOT_IN_LINE
    value = (found.group(1) if found.group(1) is not None else found.group(2)).strip()
    return value or NOT_IN_LINE


def parse_login(line: str) -> Login | str | None:
    """A login line read: a Login; "other" for a known event that is not a login; None for a line it cannot read."""
    cisco = _CISCO_EVENT.search(line)
    if cisco:
        event = cisco.group(1)
        if event in _CISCO_OTHER:
            return "other"
        if event not in _CISCO_RESULT:
            return None
        result = _CISCO_RESULT[event]
        reason = _bracket(line, "Reason") if result == "failed" else NOT_IN_LINE
        return Login(result, _bracket(line, "user"), _bracket(line, "Source"), reason)
    huawei = _HUAWEI_EVENT.search(line)
    if huawei:
        result = _HUAWEI_RESULT[huawei.group(1)]
        reason = _keyed(line, "FailedReason") if result == "failed" else NOT_IN_LINE
        return Login(result, _keyed(line, "UserName"), _keyed(line, "UserAddress"), reason)
    return None


def _is_change_command(command: str) -> bool:
    words = command.split()
    return bool(words) and words[0] not in _NOT_CHANGES


def parse_change(line: str) -> Change | str | None:
    """A change line read: a Change; "other" for a VRP command that changes nothing; None for a line it cannot read."""
    cisco = _CISCO_CHANGE.search(line)
    if cisco:
        _, user, via, source = cisco.groups()
        return Change(user, (source or "").strip() or NOT_IN_LINE, via or NOT_IN_LINE, NOT_IN_LINE)
    if _HUAWEI_CHANGE.search(line):
        command = _keyed(line, "Command")
        if command == NOT_IN_LINE:
            return None
        if not _is_change_command(command):
            return "other"
        return Change(_keyed(line, "User"), _keyed(line, "Ip"), _keyed(line, "Task"), command)
    return None


def _entry(raw: dict[str, Any]) -> tuple[int, str, str]:
    """(time, device, message) of a log-store entry; a malformed one is an error, never skipped."""
    try:
        time, device, message = raw["time"], raw["device"], raw["message"]
    except KeyError as missing:
        raise ValueError(f"a log entry needs time, device and message; missing {missing}") from None
    if not isinstance(time, int) or not isinstance(device, str) or not device or not isinstance(message, str):
        raise ValueError(f"a log entry's time is whole seconds, its device and message text: {raw!r}")
    return time, device, message


def _raw(time: int, device: str, message: str) -> dict[str, str]:
    return {"time_utc": utc_text(time), "device": device, "line": message}


def audit(login_entries: list[dict[str, Any]], change_entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Count, group and list a window's logins and changes. Entries: {"time": Unix seconds, "device", "message"}.

    Returns totals (logins, failed, devices), failed_logins and changes (newest first, each with its own line),
    successful_logins (one row a device, user and source: count, first and last time; most logins first),
    and the lines it did not count: other (known events that are not logins) and unparsed.
    """
    failed: list[tuple[int, dict[str, str]]] = []
    groups: dict[tuple[str, str, str], list[int]] = {}
    other: list[tuple[int, dict[str, str]]] = []
    unparsed: list[tuple[int, dict[str, str]]] = []
    devices: set[str] = set()
    for raw in login_entries:
        time, device, message = _entry(raw)
        login = parse_login(message)
        if login is None:
            unparsed.append((time, _raw(time, device, message)))
            continue
        if isinstance(login, str):  # a known event that is not a login
            other.append((time, {**_raw(time, device, message), "kind": "not a login"}))
            continue
        devices.add(device)
        if login.result == "failed":
            row = {"time_utc": utc_text(time), "device": device, "user": login.user, "source": login.source,
                   "reason": login.reason, "line": message}
            failed.append((time, row))
        else:
            groups.setdefault((device, login.user, login.source), []).append(time)

    changes: list[tuple[int, dict[str, str]]] = []
    for raw in change_entries:
        time, device, message = _entry(raw)
        change = parse_change(message)
        if change is None:
            unparsed.append((time, _raw(time, device, message)))
            continue
        if isinstance(change, str):  # a command that changes nothing
            other.append((time, {**_raw(time, device, message), "kind": "not a change"}))
            continue
        changes.append((time, {"time_utc": utc_text(time), "device": device, "user": change.user,
                               "source": change.source, "via": change.via, "command": change.command,
                               "line": message}))

    successful = [
        {"device": device, "user": user, "source": source, "logins": len(times),
         "first_utc": utc_text(min(times)), "last_utc": utc_text(max(times))}
        for (device, user, source), times in groups.items()
    ]
    successful.sort(key=lambda row: (-row["logins"], row["device"], row["user"], row["source"]))
    newest = lambda rows: [row for _, row in sorted(rows, key=lambda pair: -pair[0])]  # noqa: E731
    succeeded = sum(row["logins"] for row in successful)
    return {
        "logins": succeeded + len(failed),
        "failed": len(failed),
        "devices": len(devices),
        "failed_logins": newest(failed),
        "successful_logins": successful,
        "changes": newest(changes),
        "other": newest(other),
        "unparsed": newest(unparsed),
    }


# --- the answer's sentences ---------------------------------------------------------------------------------------

MAX_QUOTED = 5  # lines quoted in the notes; the rest counted


def _count(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def summary(logins: int, failed: int, devices: int, window: str, device: str | None) -> str:
    """The answer's first line: the totals in one sentence, for a model to copy rather than compose."""
    where = f"on {device}" if device is not None else f"on {_count(devices, 'device', 'devices')}"
    if logins == 0:
        return f"No SSH login lines {where if device is not None else 'on any device'} in {window}"
    return f"{_count(logins, 'SSH login', 'SSH logins')} {where} in {window}, {failed:,} failed"


def notes(result: dict[str, Any], complete: bool, lines_read: int, listed: int) -> list[str]:
    """Plain sentences for what an answer must say besides its tables; none when there is nothing to say.

    `result` is audit()'s, before its lists are cut to `listed` rows (the tool returns at most that many).
    """
    out: list[str] = []
    if not complete:
        out.append(f"The window held more lines than one call reads: only the newest {lines_read:,} were read. The "
                   "totals are the log store's own count; the tables cover the newest lines.")
    for key, what in (("failed_logins", "failed login"), ("changes", "configuration change")):
        more = len(result.get(key, [])) - listed
        if more > 0:
            out.append(f"{_count(more, 'more ' + what, 'more ' + what + 's')} not listed.")
    quiet = [row for row in result.get("other", []) if row.get("kind") == "not a login"]
    for title, rows in (("Not a login, not counted", quiet), ("Could not be read, not counted", result.get("unparsed", []))):
        for row in rows[:MAX_QUOTED]:
            out.append(f'{title} ({row["device"]}, {row["time_utc"]}): "{row["line"]}"')
        if len(rows) > MAX_QUOTED:
            out.append(f"{_count(len(rows) - MAX_QUOTED, 'more line', 'more lines')} of that kind not quoted.")
    return out


# --- the answer's tables ------------------------------------------------------------------------------------------

def _cell(value: Any) -> str:
    """A table cell: a `|` would end it and a line break the row."""
    return " ".join(str(value).replace("|", "\\|").splitlines())


def _code(text: str) -> str:
    """A log line as inline code, whatever it holds: a fence longer than its longest run of backticks. A line break
    is a space (as Markdown renders it in code anyway), so a line cannot end the list."""
    text = " ".join(text.splitlines())
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    pad = " " if longest else ""
    return f"{'`' * (longest + 1)}{pad}{text}{pad}{'`' * (longest + 1)}"


def _table(title: str, columns: list[str], rows: list[list[Any]], lines: list[str] | None = None) -> str:
    """A heading, its table ("none" when there are no rows), and the log line behind each row."""
    if not rows:
        return f"### {title}\nnone"
    out = [f"### {title}", "| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    out += ["| " + " | ".join(_cell(value) for value in row) + " |" for row in rows]
    if lines:
        out += [""] + [f"- {_code(line)}" for line in lines]
    return "\n".join(out)


def tables(result: dict[str, Any], by_device: list[dict[str, Any]] | None, listed: int) -> str:
    """The answer's tables in Markdown, for a model to copy rather than build: one device's three (failed logins,
    successful logins, changes) or, with `by_device`, the fleet's two (logins per device, failed logins).

    `result` is audit()'s with its final totals, before its lists are cut: each table lists the first `listed` rows,
    as the tool returns them, and the notes count the rest.
    """
    failed = result["failed_logins"][:listed]
    failed_table = _table("Failed logins", ["Time (UTC)", "Device", "User", "From", "Reason"],
                          [[r["time_utc"], r["device"], r["user"], r["source"], r["reason"]] for r in failed],
                          [r["line"] for r in failed])
    if by_device is not None:
        per_device = _table("Logins per device", ["Device", "Logins", "Failed"],
                            [[r["device"], f"{r['logins']:,}", f"{r['failed']:,}"] for r in by_device])
        return f"{per_device}\n\n{failed_table}"
    successful = _table("Successful logins", ["Device", "User", "From", "Logins", "First (UTC)", "Last (UTC)"],
                        [[r["device"], r["user"], r["source"], f"{r['logins']:,}", r["first_utc"], r["last_utc"]]
                         for r in result["successful_logins"]])
    changes = result["changes"][:listed]
    commands = any(r["command"] != NOT_IN_LINE for r in changes)  # VRP logs the command; IOS does not
    columns = ["Time (UTC)", "Device", "By", "From"] + (["Command"] if commands else [])
    rows = [[r["time_utc"], r["device"], r["user"], r["source"]] + ([r["command"]] if commands else [])
            for r in changes]
    changes_table = _table("Configuration changes", columns, rows, [r["line"] for r in changes])
    return f"{failed_table}\n\n{successful}\n\n{changes_table}"
