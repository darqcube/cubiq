"""configcheck — does a device configuration hold the lines a rule needs? Decided by code, never by a model.

A caller (a person or an agent reading a written standard) sends checks; each names a section of the
configuration and an exact line or prefix. The answer for each is met, not_met or error, with the exact lines
that decided it and their line numbers, so whatever a report quotes is on the device.

Matching is exact text: leading and trailing spaces are ignored, case is kept, and a prefix matches whole words
only (`logging host` matches `logging host 192.0.2.1`, not `logging hostname`). No regular expressions: a caller
writes them wrong, a bad one can hang the server, and a reviewer cannot read them.

Sections:
  global                   the configuration's top-level lines
  interface <exact name>   the lines under that interface
  every <block prefix>     each block whose header starts with the prefix (every `line vty`, every
                           `user-interface vty`); the check is met only if every such block meets it

Kinds:
  has             `line`: this exact line is in the section
  lacks           `prefix`: no line starts with it
  has_prefix      `prefixes`: a line starts with one of them
  at_least        `prefix`, `count`: at least that many lines start with it
  each_has        `prefix`, `words`: every line that starts with it also has each word
  number_at_most  `prefix`, `max`, `default`: the number after the prefix is at most `max`; `default` when absent

Cisco IOS and Huawei VRP read the same way: a header at the left margin and its lines indented under it; `!`
and `#` lines are separators. An IOS banner's text (between `^C` delimiters) belongs to its banner line, never
to the top level. A section that is not there, or a check that cannot be read, is an error: never a pass.

Checks run on the masked configuration only (check_config): a check can never confirm a password, key or
community value, and evidence never carries one. No device access and no MCP dependency: the netmiko
server fetches the configuration.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from redact import mask_secrets

KINDS = ("has", "lacks", "has_prefix", "at_least", "each_has", "number_at_most")
FIELDS = {
    "has": {"line"},
    "lacks": {"prefix"},
    "has_prefix": {"prefixes"},
    "at_least": {"prefix", "count"},
    "each_has": {"prefix", "words"},
    "number_at_most": {"prefix", "max", "default"},
}
COMMON = {"id", "section", "kind"}
# Shown in a bad check's error: a model corrects a check from the error it gets back, not from the tool's description.
EXAMPLES: dict[str, dict[str, Any]] = {
    "has": {"line": "switchport port-security"},
    "lacks": {"prefix": "snmp-server community"},
    "has_prefix": {"prefixes": ["description UPLINK: "]},
    "at_least": {"prefix": "ntp server", "count": 2},
    "each_has": {"prefix": "username", "words": ["secret"]},
    "number_at_most": {"prefix": "switchport port-security maximum", "max": 2, "default": 1},
}
MAX_CHECKS = 100
MAX_TEXT = 200
SEPARATORS = ("!", "#")
BANNER_DELIMITER = "^C"


@dataclass(frozen=True)
class Line:
    number: int
    text: str


@dataclass
class Block:
    header: Line
    lines: list[Line] = field(default_factory=list)


@dataclass(frozen=True)
class Parsed:
    top: list[Line]
    blocks: list[Block]


class CheckError(ValueError):
    """A check that cannot be run as written; reported for that check alone."""


# --- parsing ---------------------------------------------------------------

def _opens_banner(text: str) -> bool:
    """`banner login ^C` with its text on the next lines (a one-line banner holds both delimiters)."""
    return text.startswith("banner ") and text.count(BANNER_DELIMITER) == 1


def parse(config: str) -> Parsed:
    """Split a configuration into its top-level lines and its blocks (a top-level line and the lines under it)."""
    top: list[Line] = []
    blocks: list[Block] = []
    current: Block | None = None
    in_banner = False
    for number, raw in enumerate(config.splitlines(), start=1):
        text = raw.strip()
        if in_banner:
            if current is not None:
                current.lines.append(Line(number, text))
            in_banner = BANNER_DELIMITER not in text
            continue
        if not text or text in SEPARATORS:
            continue
        if raw[0].isspace():
            if current is not None:
                current.lines.append(Line(number, text))
            continue
        line = Line(number, text)
        top.append(line)
        current = Block(line)
        blocks.append(current)
        in_banner = _opens_banner(text)
    return Parsed(top, blocks)


# --- matching ----------------------------------------------------------------

def starts_with(text: str, prefix: str) -> bool:
    """Whole words only: the prefix is the line, or the line goes on after a space."""
    return text == prefix or text.startswith(prefix + " ")


def _sections(parsed: Parsed, section: str) -> list[tuple[str, list[Line]]]:
    if section == "global":
        return [("global", parsed.top)]
    if section.startswith("interface "):
        found = [b for b in parsed.blocks if b.header.text == section]
        if not found:
            raise CheckError(f"no `{section}` in the configuration")
        return [(section, found[0].lines)]
    if section.startswith("every "):
        prefix = section.removeprefix("every ").strip()
        found = [b for b in parsed.blocks if starts_with(b.header.text, prefix)]
        if not prefix or not found:
            raise CheckError(f"no block starting with `{prefix}` in the configuration")
        return [(b.header.text, b.lines) for b in found]
    raise CheckError("section: global, interface <name> or every <block prefix>")


def _judge(kind: str, check: dict[str, Any], lines: list[Line]) -> tuple[bool, list[Line], str]:
    """One section: (met, the lines that decided it, a note)."""
    if kind == "has":
        hits = [ln for ln in lines if ln.text == check["line"]]
        return bool(hits), hits, "" if hits else f"`{check['line']}` is not there"
    if kind == "lacks":
        hits = [ln for ln in lines if starts_with(ln.text, check["prefix"])]
        return not hits, hits, f"{len(hits)} line(s) start with `{check['prefix']}`" if hits else ""
    if kind == "has_prefix":
        hits = [ln for ln in lines if any(starts_with(ln.text, p) for p in check["prefixes"])]
        return bool(hits), hits, "" if hits else "no line starts with " + " or ".join(f"`{p}`" for p in check["prefixes"])
    if kind == "at_least":
        hits = [ln for ln in lines if starts_with(ln.text, check["prefix"])]
        return len(hits) >= check["count"], hits, f"{len(hits)} of at least {check['count']}"
    if kind == "each_has":
        hits = [ln for ln in lines if starts_with(ln.text, check["prefix"])]
        bad = [ln for ln in hits if not set(check["words"]) <= set(ln.text.split())]
        if not hits:
            return True, [], f"no line starts with `{check['prefix']}`"
        return not bad, bad or hits, f"{len(bad)} of {len(hits)} line(s) lack " + ", ".join(check["words"]) if bad else ""
    if kind == "number_at_most":
        return _number_at_most(check, lines)
    raise CheckError(f"kind: one of {', '.join(KINDS)}")


def _number_at_most(check: dict[str, Any], lines: list[Line]) -> tuple[bool, list[Line], str]:
    hits = [ln for ln in lines if starts_with(ln.text, check["prefix"])]
    if not hits:
        return check["default"] <= check["max"], [], f"absent: {check['default']} by default"
    values = []
    for ln in hits:
        rest = ln.text[len(check["prefix"]):].split()
        if not rest or not rest[0].isdigit():
            raise CheckError(f"line {ln.number}: no number after `{check['prefix']}`")
        values.append(int(rest[0]))
    return max(values) <= check["max"], hits, f"{max(values)}, at most {check['max']}"


# --- validation and the entry point ---------------------------------------

def _text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise CheckError(f"{name}: a string")
    text = value.strip()
    if not text or len(text) > MAX_TEXT or "\n" in text:
        raise CheckError(f"{name}: one line, 1 to {MAX_TEXT} characters")
    return text


def _number(value: Any, name: str, least: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise CheckError(f"{name}: a whole number, at least {least}")
    return value


def _texts(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > 10:
        raise CheckError(f"{name}: a list of 1 to 10 strings")
    return [_text(v, name) for v in value]


def example(check: dict[str, Any], kind: str, fields: dict[str, Any] | None = None) -> str:
    """A correct check of this kind, with the caller's own id and section where they are text."""
    shown = {name: check[name] if isinstance(check.get(name), str) else f"<{name}>" for name in ("id", "section")}
    return json.dumps({**shown, "kind": kind, **(fields or EXAMPLES[kind])})


def _nested_fields(kind: str, inner: Any) -> dict[str, Any] | None:
    """The caller's own values from a kind written as an object, when they map onto the kind's fields one to one."""
    if isinstance(inner, dict) and set(inner) == FIELDS[kind]:
        return inner
    if len(FIELDS[kind]) != 1:
        return None
    [name] = FIELDS[kind]
    wants_list = name in ("prefixes", "words")
    if wants_list and isinstance(inner, list) or not wants_list and isinstance(inner, str):
        return {name: inner}
    return None


def _kind_error(check: dict[str, Any]) -> CheckError:
    kind = check.get("kind")
    meant = [name for name in kind if name in KINDS] if isinstance(kind, dict) else []
    if len(meant) == 1:
        written = example(check, meant[0], _nested_fields(meant[0], kind[meant[0]]))
        return CheckError(f"kind is a word, not an object; its fields go beside it: {written}")
    return CheckError(f"kind: one of {', '.join(KINDS)}, such as {example(check, 'has')}")


def validate(check: Any) -> dict[str, Any]:
    """The check with its strings stripped, or CheckError naming what is wrong and showing a correct check."""
    if not isinstance(check, dict):
        raise CheckError("each check: an object, such as " + example({}, "has"))
    kind = check.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise _kind_error(check)
    unknown = set(check) - COMMON - FIELDS[kind]
    missing = (COMMON | FIELDS[kind]) - set(check)
    if unknown or missing:
        raise CheckError(f"{kind} takes id, section, " + ", ".join(sorted(FIELDS[kind]))
                         + (f"; unknown: {', '.join(sorted(unknown))}" if unknown else "")
                         + (f"; missing: {', '.join(sorted(missing))}" if missing else "")
                         + f"; such as {example(check, kind)}")
    clean: dict[str, Any] = {"id": _text(check["id"], "id"), "section": _text(check["section"], "section"), "kind": kind}
    for name in ("line", "prefix"):
        if name in check:
            clean[name] = _text(check[name], name)
    for name in ("prefixes", "words"):
        if name in check:
            clean[name] = _texts(check[name], name)
    if "count" in check:
        clean["count"] = _number(check["count"], "count", 1)
    if "max" in check:
        clean["max"] = _number(check["max"], "max", 0)
        clean["default"] = _number(check["default"], "default", 0)
    return clean


def run_one(parsed: Parsed, check: Any) -> dict[str, Any]:
    """One check's result: status met, not_met or error, the deciding lines, a note."""
    given_id = check.get("id") if isinstance(check, dict) else None
    try:
        clean = validate(check)
        sections = _sections(parsed, clean["section"])
    except CheckError as exc:
        return {"id": given_id, "status": "error", "evidence": [], "note": str(exc)}
    met_all, evidence, notes = True, [], []
    try:
        for name, lines in sections:
            met, deciding, note = _judge(clean["kind"], clean, lines)
            met_all = met_all and met
            evidence += [{"line": ln.number, "text": ln.text} for ln in deciding]
            if note:
                notes.append(f"{name}: {note}" if len(sections) > 1 else note)
    except CheckError as exc:
        return {"id": clean["id"], "status": "error", "evidence": [], "note": str(exc)}
    return {"id": clean["id"], "section": clean["section"], "kind": clean["kind"],
            "status": "met" if met_all else "not_met", "evidence": evidence, "note": "; ".join(notes)}


def run_checks(config: str, checks: Any) -> list[dict[str, Any]]:
    """Every check against one configuration. A bad check is an error for that check alone."""
    if not isinstance(config, str) or not config.strip():
        raise ValueError("config: the device returned an empty configuration")
    if not isinstance(checks, list) or not checks:
        raise ValueError("checks: a list of 1 to 100 checks")
    if len(checks) > MAX_CHECKS:
        raise ValueError(f"checks: at most {MAX_CHECKS} a call")
    parsed = parse(config)
    return [run_one(parsed, check) for check in checks]


def check_config(config: str, checks: Any) -> tuple[list[dict[str, Any]], int]:
    """Mask the device's configuration, then check it: (the results, how many secret values were hidden)."""
    masked, hidden = mask_secrets(config)
    return run_checks(masked, checks), hidden
