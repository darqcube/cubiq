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
            other.append((time, _raw(time, device, message)))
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
            other.append((time, _raw(time, device, message)))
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
