"""loginaudit: a window's logins and changes counted by code. The traps first: every count, group and time exact,
a missing field never filled from another line, nothing dropped without a word."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp"))
from loginaudit import (  # noqa: E402
    NOT_IN_LINE, Change, Login, audit, notes, parse_change, parse_login, summary, tables)

T0 = 1_766_400_000  # 2025-12-22 10:40:00 UTC

OK = "%SEC_LOGIN-5-LOGIN_SUCCESS: Login Success [user: ops] [Source: 192.0.2.1] [localport: 22] at 10:40:00 UTC Mon Dec 22 2025"
FAILED = ("%SEC_LOGIN-4-LOGIN_FAILED: Login failed [user: guest] [Source: 192.0.2.9] [localport: 22] "
          "[Reason: Login Authentication Failed] at 10:41:00 UTC Mon Dec 22 2025")
CHANGE = "%SYS-5-CONFIG_I: Configured from console by ops on vty0 (192.0.2.1)"
VRP_OK = ("SSH/5/SSH_USER_LOGIN: The SSH user succeeded in logging in. (ServiceType=stelnet, UserName=netadmin, "
          "UserAddress=192.0.2.20, LocalAddress=192.0.2.2, VpnInstanceName=)")
VRP_FAIL = ("SSH/5/SSH_USER_LOGIN_FAIL: The SSH user failed to login. (ServiceType=stelnet, FailedReason=Invalid "
            "password, UserName=netadmin, UserAddress=192.0.2.21, LocalAddress=192.0.2.2, VpnInstanceName=)")
VRP_FAIL_MULTI = ("SSH/4/SSH_USER_LOGIN_FAIL_MULTI: The SSH user failed to login multiple times. (ServiceType=stelnet, "
                  "FailedReason=Invalid password, UserName=root, UserAddress=192.0.2.22, FailedTimes=3)")
VRP_CMD = ('SHELL/5/CMDRECORD: Record command information. (Task=vt0, Ip=192.0.2.20, VpnName=, User=netadmin, '
           'AuthenticationMethod="Local-user", Command="interface GigabitEthernet0/0/2", Result=Success)')


def entry(seconds: int, message: str, device: str = "switch1") -> dict:
    return {"time": T0 + seconds, "time_utc": "ignored", "device": device, "severity": "info", "message": message}


# --- the traps: counts, groups and times -------------------------------------------------------------------------

def test_every_login_is_counted_and_grouped_exactly() -> None:
    """The miscount this module replaces: 18 logins from one user and address, 2 from another, 1 failed."""
    lines = [entry(60 * i, OK) for i in range(18)]
    lines += [entry(5, OK.replace("192.0.2.1", "192.0.2.90")), entry(900, OK.replace("192.0.2.1", "192.0.2.90"))]
    lines.append(entry(3000, FAILED))
    result = audit(lines, [])
    assert (result["logins"], result["failed"], result["devices"]) == (21, 1, 1)
    assert [(r["source"], r["logins"]) for r in result["successful_logins"]] == [("192.0.2.1", 18), ("192.0.2.90", 2)]
    first = result["successful_logins"][0]
    assert (first["first_utc"], first["last_utc"]) == ("2025-12-22 10:40:00 UTC", "2025-12-22 10:57:00 UTC")
    other = result["successful_logins"][1]
    assert (other["first_utc"], other["last_utc"]) == ("2025-12-22 10:40:05 UTC", "2025-12-22 10:55:00 UTC")


def test_a_group_is_one_device_user_and_source() -> None:
    lines = [entry(0, OK), entry(1, OK, device="switch2"), entry(2, OK.replace("user: ops", "user: audit"))]
    rows = audit(lines, [])["successful_logins"]
    assert sorted((r["device"], r["user"], r["source"], r["logins"]) for r in rows) == [
        ("switch1", "audit", "192.0.2.1", 1), ("switch1", "ops", "192.0.2.1", 1), ("switch2", "ops", "192.0.2.1", 1)]
    assert audit(lines, [])["devices"] == 2


def test_failed_logins_and_changes_are_newest_first_each_with_its_own_line() -> None:
    failed = [entry(10, FAILED), entry(30, FAILED.replace("guest", "root")), entry(20, FAILED.replace("guest", "x"))]
    changes = [entry(5, CHANGE), entry(50, CHANGE.replace("ops", "eng"))]
    result = audit(failed, changes)
    assert [r["user"] for r in result["failed_logins"]] == ["root", "x", "guest"]
    assert result["failed_logins"][0]["line"] == FAILED.replace("guest", "root")
    assert [r["user"] for r in result["changes"]] == ["eng", "ops"]
    assert result["changes"][1]["time_utc"] == "2025-12-22 10:40:05 UTC"


def test_the_time_comes_from_the_entry_seconds_never_its_text() -> None:
    row = audit([entry(0, FAILED)], [])["failed_logins"][0]
    assert row["time_utc"] == "2025-12-22 10:40:00 UTC"


def test_no_lines_is_zero_everywhere() -> None:
    assert audit([], []) == {"logins": 0, "failed": 0, "devices": 0, "failed_logins": [], "successful_logins": [],
                             "changes": [], "other": [], "unparsed": []}


# --- reading each line ---------------------------------------------------------------------------------------------

def test_a_cisco_success_and_failure_with_its_reason() -> None:
    assert parse_login(OK) == Login("succeeded", "ops", "192.0.2.1", NOT_IN_LINE)
    assert parse_login(FAILED) == Login("failed", "guest", "192.0.2.9", "Login Authentication Failed")


@pytest.mark.parametrize("line, expected", [
    (VRP_OK, Login("succeeded", "netadmin", "192.0.2.20", NOT_IN_LINE)),
    (VRP_FAIL, Login("failed", "netadmin", "192.0.2.21", "Invalid password")),
    (VRP_FAIL_MULTI, Login("failed", "root", "192.0.2.22", "Invalid password")),
])
def test_huawei_success_fail_and_fail_multi(line: str, expected: Login) -> None:
    assert parse_login(line) == expected


def test_a_missing_field_is_not_in_the_line_never_borrowed() -> None:
    no_source = "%SEC_LOGIN-4-LOGIN_FAILED: Login failed [user: guest] [localport: 22] at 10:41:00 UTC Mon Dec 22 2025"
    assert parse_login(no_source) == Login("failed", "guest", NOT_IN_LINE, NOT_IN_LINE)
    empty_user = OK.replace("[user: ops]", "[user: ]")
    assert parse_login(empty_user).user == NOT_IN_LINE  # type: ignore[union-attr]
    result = audit([entry(0, OK), entry(1, no_source)], [])
    assert result["failed_logins"][0]["source"] == NOT_IN_LINE


@pytest.mark.parametrize("line, expected", [
    (CHANGE, Change("ops", "192.0.2.1", "vty0", NOT_IN_LINE)),
    ("%SYS-5-CONFIG_I: Configured from console by console", Change("console", NOT_IN_LINE, NOT_IN_LINE, NOT_IN_LINE)),
    ("%SYS-5-CONFIG_I: Configured from memory by ops on vty1", Change("ops", NOT_IN_LINE, "vty1", NOT_IN_LINE)),
    (VRP_CMD, Change("netadmin", "192.0.2.20", "vt0", "interface GigabitEthernet0/0/2")),
])
def test_a_change_with_and_without_an_address(line: str, expected: Change) -> None:
    assert parse_change(line) == expected


@pytest.mark.parametrize("command", ["display current-configuration", "screen-length 0 temporary", "system-view",
                                     "quit", "return"])
def test_a_vrp_command_that_changes_nothing_is_not_a_change(command: str) -> None:
    line = VRP_CMD.replace("interface GigabitEthernet0/0/2", command)
    result = audit([], [entry(0, line)])
    assert result["changes"] == [] and len(result["other"]) == 1 and result["unparsed"] == []


# --- nothing dropped without a word --------------------------------------------------------------------------------

def test_a_quiet_mode_line_is_other_never_a_login() -> None:
    line = "%SEC_LOGIN-1-QUIET_MODE_ON: Still timeleft for watching failures is 60 secs"
    result = audit([entry(0, line), entry(1, OK)], [])
    assert result["logins"] == 1 and [r["line"] for r in result["other"]] == [line] and result["unparsed"] == []


@pytest.mark.parametrize("line", [
    "%SEC_LOGIN-5-SOMETHING_NEW: a later release's event",
    "%SSH-5-SSH2_SESSION: SSH2 Session request from 192.0.2.1 (tty = 0) Succeeded",
])
def test_a_line_it_cannot_read_is_unparsed_raw_and_counts_nothing(line: str) -> None:
    result = audit([entry(0, line)], [entry(1, "%SYS-5-CONFIG_SOMETHING: not a change line")])
    assert result["logins"] == 0 and result["changes"] == []
    assert sorted(r["line"] for r in result["unparsed"]) == sorted([line, "%SYS-5-CONFIG_SOMETHING: not a change line"])


@pytest.mark.parametrize("bad", [
    {"device": "switch1", "message": OK},
    {"time": T0, "message": OK},
    {"time": "soon", "device": "switch1", "message": OK},
    {"time": T0, "device": "", "message": OK},
])
def test_a_malformed_entry_is_an_error_never_skipped(bad: dict) -> None:
    with pytest.raises(ValueError):
        audit([bad], [])


# --- the answer's sentences: a model copies them, so they must be right -------------------------------------------

@pytest.mark.parametrize("args, expected", [
    ((5, 1, 1, "1h", "switch1"), "5 SSH logins on switch1 in 1h, 1 failed"),
    ((1, 0, 1, "1h", "switch1"), "1 SSH login on switch1 in 1h, 0 failed"),
    ((1087, 2, 14, "24h", None), "1,087 SSH logins on 14 devices in 24h, 2 failed"),
    ((3, 3, 1, "6h", None), "3 SSH logins on 1 device in 6h, 3 failed"),
    ((0, 0, 0, "1h", "switch1"), "No SSH login lines on switch1 in 1h"),
    ((0, 0, 0, "24h", None), "No SSH login lines on any device in 24h"),
])
def test_the_summary_is_the_totals_in_one_sentence(args: tuple, expected: str) -> None:
    assert summary(*args) == expected


def test_the_summary_follows_the_audit_exactly() -> None:
    """The miscopy this replaces: 5 logins written as 1."""
    lines = [entry(i, OK) for i in range(4)] + [entry(9, FAILED)]
    r = audit(lines, [])
    assert summary(r["logins"], r["failed"], r["devices"], "1h", "switch1") == "5 SSH logins on switch1 in 1h, 1 failed"


def test_nothing_to_say_is_no_notes() -> None:
    assert notes(audit([entry(0, OK), entry(1, FAILED)], [entry(2, CHANGE)]), True, 3, 50) == []


def test_an_incomplete_read_and_unlisted_rows_are_said() -> None:
    r = audit([entry(i, FAILED) for i in range(7)], [entry(i, CHANGE) for i in range(4)])
    said = notes(r, False, 11, 5)
    assert said[0].startswith("The window held more lines than one call reads: only the newest 11 were read.")
    assert "2 more failed logins not listed." in said and "1 more configuration change not listed." not in said
    assert notes(audit([], [entry(i, CHANGE) for i in range(6)]), True, 6, 5) == ["1 more configuration change not listed."]


def test_a_quiet_mode_line_is_quoted_and_a_vrp_display_command_is_not() -> None:
    quiet = "%SEC_LOGIN-1-QUIET_MODE_ON: Still timeleft for watching failures is 60 secs"
    display = VRP_CMD.replace("interface GigabitEthernet0/0/2", "display version")
    r = audit([entry(0, quiet)], [entry(1, display)])
    assert sorted(row["kind"] for row in r["other"]) == ["not a change", "not a login"]
    assert notes(r, True, 2, 50) == [f'Not a login, not counted (switch1, 2025-12-22 10:40:00 UTC): "{quiet}"']


def test_lines_it_cannot_read_are_quoted_up_to_five_then_counted() -> None:
    bad = [entry(i, f"%SEC_LOGIN-5-SOMETHING_NEW: event {i}") for i in range(7)]
    said = notes(audit(bad, []), True, 7, 50)
    assert len([s for s in said if s.startswith("Could not be read, not counted")]) == 5
    assert said[-1] == "2 more lines of that kind not quoted."


# --- the answer's tables: a model copies them, so every row must be there -----------------------------------------

def test_one_device_s_three_tables_exactly() -> None:
    logins = [entry(0, OK), entry(60, OK), entry(120, OK.replace("192.0.2.1", "192.0.2.90")), entry(180, FAILED)]
    assert tables(audit(logins, [entry(240, CHANGE)]), None, 50) == f"""### Failed logins
| Time (UTC) | Device | User | From | Reason |
|---|---|---|---|---|
| 2025-12-22 10:43:00 UTC | switch1 | guest | 192.0.2.9 | Login Authentication Failed |

- `{FAILED}`

### Successful logins
| Device | User | From | Logins | First (UTC) | Last (UTC) |
|---|---|---|---|---|---|
| switch1 | ops | 192.0.2.1 | 2 | 2025-12-22 10:40:00 UTC | 2025-12-22 10:41:00 UTC |
| switch1 | ops | 192.0.2.90 | 1 | 2025-12-22 10:42:00 UTC | 2025-12-22 10:42:00 UTC |

### Configuration changes
| Time (UTC) | Device | By | From |
|---|---|---|---|
| 2025-12-22 10:44:00 UTC | switch1 | ops | 192.0.2.1 |

- `{CHANGE}`"""


def test_every_group_is_a_row() -> None:
    """The slip this replaces: a model left a table's rows out."""
    logins = [entry(i, OK.replace("192.0.2.1", f"192.0.2.{i + 1}")) for i in range(12)]
    out = tables(audit(logins, []), None, 50)
    assert all(f"| switch1 | ops | 192.0.2.{i + 1} | 1 |" in out for i in range(12))


def test_empty_tables_say_none() -> None:
    assert tables(audit([], []), None, 50) == (
        "### Failed logins\nnone\n\n### Successful logins\nnone\n\n### Configuration changes\nnone")


def test_the_fleet_s_two_tables() -> None:
    by_device = [{"device": "switch1", "logins": 1087, "failed": 2}, {"device": "switch2", "logins": 3, "failed": 0}]
    out = tables(audit([entry(0, FAILED)], []), by_device, 50)
    assert out.startswith("### Logins per device\n| Device | Logins | Failed |\n|---|---|---|\n"
                          "| switch1 | 1,087 | 2 |\n| switch2 | 3 | 0 |\n\n### Failed logins\n")
    assert "Successful logins" not in out and "Configuration changes" not in out
    assert tables(audit([], []), [], 50) == "### Logins per device\nnone\n\n### Failed logins\nnone"


def test_a_table_lists_the_rows_the_tool_returns_and_the_notes_count_the_rest() -> None:
    r = audit([entry(i, FAILED) for i in range(5)], [])
    out = tables(r, None, 2)
    assert out.count("| switch1 | guest |") == 2 and out.count("- `%SEC_LOGIN") == 2
    assert "3 more failed logins not listed." in notes(r, True, 5, 2)


def test_a_vrp_change_has_its_command_and_an_ios_change_has_none() -> None:
    vrp = tables(audit([], [entry(0, VRP_CMD)]), None, 50)
    assert "| Time (UTC) | Device | By | From | Command |" in vrp
    assert "| netadmin | 192.0.2.20 | interface GigabitEthernet0/0/2 |" in vrp
    assert "Command" not in tables(audit([], [entry(0, CHANGE)]), None, 50)


def test_a_pipe_backtick_or_line_break_cannot_break_the_markdown() -> None:
    line = FAILED.replace("guest", "a|b").replace("Login Authentication Failed", "bad `key`\nnext")
    out = tables(audit([entry(0, line)], []), None, 50)
    assert "| a\\|b |" in out and "| bad `key` next |" in out
    assert "- `` " + line.replace("\n", " ") + " ``" in out
