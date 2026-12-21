"""mcp/configcheck.py: a line is there only if that exact line is there; a missing section is an error, never a pass.

No stack and no devices: the module has no MCP dependency.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp"))
from configcheck import MAX_CHECKS, check_config, parse, run_checks  # noqa: E402

IOS = """\
version 17.18
!
hostname edge-sw1
!
username ops privilege 15 secret 9 <hidden>
!
interface Ethernet0/2
 description USER: desk 1
 switchport access vlan 10
 switchport mode access
 switchport port-security
 spanning-tree portfast
 spanning-tree bpduguard enable
!
interface Ethernet0/3
 description USER: desk 2
 switchport access vlan 10
 switchport mode access
 switchport port-security maximum 2
 spanning-tree portfast
 spanning-tree bpduguard enable
!
snmp-server group OPS v3 auth read OPS
snmp-server community <hidden> RO
logging hostname-format short
ntp server 192.0.2.1
ntp server 192.0.2.2
banner login ^C
line vty 0 4
Authorized access only.
^C
!
line con 0
line vty 0 4
 access-class MGMT-ONLY in
 transport input ssh
line vty 5 15
 access-class MGMT-ONLY in
 transport input telnet ssh
end
"""

VRP = """\
#
sysname access-1
#
stp bpdu-protection
#
interface GigabitEthernet0/0/2
 description USER: desk 3
 port default vlan 10
 port-security enable
 stp edged-port enable
#
interface GigabitEthernet0/0/3
 port default vlan 10
 port-security max-mac-num 2
#
user-interface vty 0 4
 acl 2000 inbound
 protocol inbound ssh
#
return
"""


def one(config: str, **check) -> dict:
    check.setdefault("id", "T1")
    [result] = run_checks(config, [check])
    return result


def line_of(config: str, text: str) -> int:
    return [n for n, raw in enumerate(config.splitlines(), start=1) if raw.strip() == text][0]


# --- the traps found in compliance testing -----------------------------------

def test_a_longer_line_is_not_the_line():
    """`switchport port-security maximum 2` does not turn port security on."""
    result = one(IOS, section="interface Ethernet0/3", kind="has", line="switchport port-security")
    assert result["status"] == "not_met"
    assert result["evidence"] == []
    assert "is not there" in result["note"]


def test_the_exact_line_is_found_with_its_number():
    result = one(IOS, section="interface Ethernet0/2", kind="has", line="switchport port-security")
    assert result["status"] == "met"
    assert result["evidence"] == [{"line": line_of(IOS, "switchport port-security"), "text": "switchport port-security"}]


def test_every_block_must_meet_it():
    """`transport input telnet ssh` is not `transport input ssh`: one vty block in two fails the check."""
    result = one(IOS, section="every line vty", kind="has", line="transport input ssh")
    assert result["status"] == "not_met"
    assert [e["text"] for e in result["evidence"]] == ["transport input ssh"]
    assert "line vty 5 15: `transport input ssh` is not there" in result["note"]


def test_evidence_is_always_text_from_the_configuration():
    checks = [
        {"id": "a", "section": "interface Ethernet0/2", "kind": "has", "line": "spanning-tree portfast"},
        {"id": "b", "section": "global", "kind": "lacks", "prefix": "snmp-server community"},
        {"id": "c", "section": "every line vty", "kind": "has_prefix", "prefixes": ["access-class"]},
    ]
    lines = IOS.splitlines()
    for result in run_checks(IOS, checks):
        for item in result["evidence"]:
            assert lines[item["line"] - 1].strip() == item["text"]


# --- sections ------------------------------------------------------------------

def test_a_missing_interface_is_an_error_never_a_pass():
    result = one(IOS, section="interface Ethernet0/9", kind="lacks", prefix="shutdown")
    assert result["status"] == "error"
    assert "no `interface Ethernet0/9`" in result["note"]


def test_no_such_block_is_an_error():
    result = one(IOS, section="every user-interface vty", kind="has", line="protocol inbound ssh")
    assert result["status"] == "error"


def test_an_unknown_section_is_an_error():
    assert one(IOS, section="interfaces", kind="lacks", prefix="shutdown")["status"] == "error"


def test_a_banner_text_is_not_configuration():
    """The banner's `line vty 0 4` text is neither a block nor a top-level line."""
    parsed = parse(IOS)
    assert [b.header.text for b in parsed.blocks if b.header.text.startswith("line vty")] == ["line vty 0 4", "line vty 5 15"]
    assert one(IOS, section="global", kind="lacks", prefix="Authorized")["status"] == "met"
    banner = one(IOS, section="global", kind="has_prefix", prefixes=["banner login", "banner motd"])
    assert banner["status"] == "met"
    assert [e["text"] for e in banner["evidence"]] == ["banner login ^C"]


def test_a_one_line_banner_does_not_swallow_the_next_lines():
    config = "banner motd ^CHello^C\nhostname edge-sw2\n"
    assert one(config, section="global", kind="has", line="hostname edge-sw2")["status"] == "met"


# --- the kinds -------------------------------------------------------------------

def test_lacks_shows_the_offending_line():
    result = one(IOS, section="global", kind="lacks", prefix="snmp-server community")
    assert result["status"] == "not_met"
    assert [e["text"] for e in result["evidence"]] == ["snmp-server community <hidden> RO"]


def test_a_prefix_matches_whole_words_only():
    assert one(IOS, section="global", kind="has_prefix", prefixes=["logging host"])["status"] == "not_met"
    assert one(IOS, section="global", kind="lacks", prefix="logging host")["status"] == "met"


def test_at_least():
    assert one(IOS, section="global", kind="at_least", prefix="ntp server", count=2)["status"] == "met"
    result = one(IOS, section="global", kind="at_least", prefix="ntp server", count=3)
    assert result["status"] == "not_met"
    assert result["note"] == "2 of at least 3"


def test_each_has():
    assert one(IOS, section="global", kind="each_has", prefix="username", words=["secret"])["status"] == "met"
    result = one(IOS, section="global", kind="each_has", prefix="snmp-server group", words=["v3", "priv"])
    assert result["status"] == "not_met"
    assert [e["text"] for e in result["evidence"]] == ["snmp-server group OPS v3 auth read OPS"]


def test_each_has_with_no_such_line_says_so():
    result = one(IOS, section="global", kind="each_has", prefix="local-user", words=["irreversible-cipher"])
    assert result["status"] == "met"
    assert result["note"] == "no line starts with `local-user`"


def test_number_at_most():
    at_two = one(IOS, section="interface Ethernet0/3", kind="number_at_most",
                 prefix="switchport port-security maximum", max=2, default=1)
    assert at_two["status"] == "met"
    assert one(IOS, section="interface Ethernet0/3", kind="number_at_most",
               prefix="switchport port-security maximum", max=1, default=1)["status"] == "not_met"
    absent = one(IOS, section="interface Ethernet0/2", kind="number_at_most",
                 prefix="switchport port-security maximum", max=2, default=1)
    assert absent["status"] == "met"
    assert absent["note"] == "absent: 1 by default"


def test_number_at_most_without_a_number_is_an_error():
    config = "interface Ethernet0/1\n switchport port-security maximum many\n"
    result = one(config, section="interface Ethernet0/1", kind="number_at_most",
                 prefix="switchport port-security maximum", max=2, default=1)
    assert result["status"] == "error"


def test_case_is_kept_and_outer_spaces_ignored():
    config = "interface Ethernet0/1\n switchport port-security   \n"
    assert one(config, section="interface Ethernet0/1", kind="has", line="switchport port-security")["status"] == "met"
    assert one(config, section="interface Ethernet0/1", kind="has", line="Switchport port-security")["status"] == "not_met"


# --- Huawei VRP --------------------------------------------------------------------

def test_vrp_reads_the_same_way():
    assert one(VRP, section="interface GigabitEthernet0/0/2", kind="has", line="port-security enable")["status"] == "met"
    assert one(VRP, section="interface GigabitEthernet0/0/3", kind="has", line="port-security enable")["status"] == "not_met"
    assert one(VRP, section="every user-interface vty", kind="has", line="protocol inbound ssh")["status"] == "met"
    assert one(VRP, section="global", kind="has", line="stp bpdu-protection")["status"] == "met"
    assert one(VRP, section="interface GigabitEthernet0/0/3", kind="number_at_most",
               prefix="port-security max-mac-num", max=2, default=1)["status"] == "met"


# --- bad input -------------------------------------------------------------------------

@pytest.mark.parametrize("check, says", [
    ({"section": "global", "kind": "matches", "line": "x"}, "kind: one of"),
    ({"section": "global", "kind": "has", "line": "x", "regex": "x.*"}, "unknown: regex"),
    ({"section": "global", "kind": "has"}, "missing: line"),
    ({"section": "global", "kind": "at_least", "prefix": "ntp server", "count": True}, "count: a whole number"),
    ({"section": "global", "kind": "at_least", "prefix": "ntp server", "count": 0}, "count: a whole number"),
    ({"section": "global", "kind": "has", "line": "   "}, "line: one line"),
    ({"section": "global", "kind": "has", "line": "a\nb"}, "line: one line"),
    ({"section": "global", "kind": "has_prefix", "prefixes": []}, "prefixes: a list"),
])
def test_a_bad_check_is_an_error_naming_the_problem(check, says):
    result = one(IOS, **check)
    assert result["status"] == "error"
    assert says in result["note"]


def test_a_bad_check_does_not_stop_the_others():
    results = run_checks(IOS, [
        {"id": "bad", "section": "global", "kind": "nope"},
        {"id": "good", "section": "global", "kind": "has", "line": "hostname edge-sw1"},
    ])
    assert [(r["id"], r["status"]) for r in results] == [("bad", "error"), ("good", "met")]


def test_not_a_check_object_is_an_error():
    [result] = run_checks(IOS, ["has hostname"])
    assert result["status"] == "error"


# A model corrects a check from the error it gets back: each error shows a whole correct check. The shapes below are
# the ones a model sent in the field.
@pytest.mark.parametrize("kind, meant", [
    ({"has": {"line": "switchport port-security"}}, "has"),
    ({"has": "switchport port-security"}, "has"),
    ({"has_prefix": ["UPLINK: "]}, "has_prefix"),
    ({"lacks": {"prefix": "switchport port-security"}}, "lacks"),
])
def test_kind_as_an_object_shows_the_check_written_right(kind, meant):
    [result] = run_checks(IOS, [{"id": "P3 Et0/3", "section": "interface Ethernet0/3", "kind": kind}])
    assert result["status"] == "error"
    assert result["note"].startswith("kind is a word, not an object")
    shown = json.loads(result["note"].split(": ", 1)[1])
    assert shown["id"] == "P3 Et0/3" and shown["section"] == "interface Ethernet0/3" and shown["kind"] == meant
    assert run_checks(IOS, [shown])[0]["status"] != "error"


@pytest.mark.parametrize("kind, fields", [
    ({"has": {"line": "spanning-tree portfast"}}, {"line": "spanning-tree portfast"}),
    ({"has": "spanning-tree portfast"}, {"line": "spanning-tree portfast"}),
    ({"has_prefix": ["description USER: "]}, {"prefixes": ["description USER: "]}),
    # Not one to one (count missing): the kind's own example, never a half-guessed check.
    ({"at_least": {"prefix": "ntp server"}}, {"prefix": "ntp server", "count": 2}),
])
def test_the_shown_check_keeps_the_callers_values_when_they_are_clear(kind, fields):
    [result] = run_checks(IOS, [{"id": "x", "section": "global", "kind": kind}])
    shown = json.loads(result["note"].split(": ", 1)[1])
    assert {k: v for k, v in shown.items() if k not in ("id", "section", "kind")} == fields


def test_an_unknown_kind_shows_a_check_that_works():
    [result] = run_checks(IOS, [{"id": "x", "section": "global", "kind": "contains", "line": "x"}])
    shown = json.loads(result["note"].split("such as ", 1)[1])
    assert run_checks(IOS, [shown])[0]["status"] != "error"


def test_a_missing_field_shows_the_kind_written_right():
    [result] = run_checks(IOS, [{"id": "x", "section": "global", "kind": "has", "type": "has"}])
    assert "unknown: type; missing: line; such as" in result["note"]
    shown = json.loads(result["note"].split("such as ", 1)[1])
    assert set(shown) == {"id", "section", "kind", "line"}


@pytest.mark.parametrize("config, checks", [
    ("", [{"id": "a", "section": "global", "kind": "has", "line": "x"}]),
    ("   \n", [{"id": "a", "section": "global", "kind": "has", "line": "x"}]),
    (IOS, []),
    (IOS, {"id": "a"}),
    (IOS, [{"id": str(i), "section": "global", "kind": "has", "line": "x"} for i in range(MAX_CHECKS + 1)]),
])
def test_a_bad_call_is_refused(config, checks):
    with pytest.raises(ValueError):
        run_checks(config, checks)


# --- secrets: checks run on the masked configuration -------------------------------------

SECRET = "S3cr3tV4lue"
RAW = f"username ops privilege 15 secret 9 $9${SECRET}\nsnmp-server community {SECRET} RO\n"


def test_a_check_cannot_confirm_a_secret_value():
    """Guessing the value is no use: the check sees <hidden>, so a right guess and a wrong one read the same."""
    right = {"id": "a", "section": "global", "kind": "has", "line": f"username ops privilege 15 secret 9 $9${SECRET}"}
    wrong = {"id": "b", "section": "global", "kind": "has", "line": "username ops privilege 15 secret 9 $9$guess"}
    community = {"id": "c", "section": "global", "kind": "has_prefix", "prefixes": [f"snmp-server community {SECRET}"]}
    results, hidden = check_config(RAW, [right, wrong, community])
    assert [r["status"] for r in results] == ["not_met", "not_met", "not_met"]
    assert hidden == 2


def test_evidence_never_carries_a_secret_value():
    checks = [{"id": "a", "section": "global", "kind": "each_has", "prefix": "username", "words": ["secret"]},
              {"id": "b", "section": "global", "kind": "lacks", "prefix": "snmp-server community"}]
    results, _ = check_config(RAW, checks)
    texts = [e["text"] for r in results for e in r["evidence"]]
    assert texts == ["username ops privilege 15 secret 9 <hidden>", "snmp-server community <hidden> RO"]
    assert SECRET not in repr(results)

