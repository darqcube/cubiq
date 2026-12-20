"""Secret values out of a device configuration, before any MCP caller sees it.

An agent quotes its evidence, and a configuration's evidence includes password hashes, keys and community
strings. A prompt asking it not to is not enough: masking here keeps them off every screen, whatever is asked.

Only the value goes. The keyword and its type stay (`secret 9 <hidden>`, `password irreversible-cipher <hidden>`,
`snmp-server community <hidden> RO`), so a rule such as "passwords are stored hashed" or "no community strings"
can still be judged from the text.

The automation API keeps the real configuration: the change flow's digest check compares it.
"""
from __future__ import annotations

import re

HIDDEN = "<hidden>"

# Within one line only ([ \t], never \s): a rule must not reach into the next line.
# Words that follow a keyword below but are not a secret value.
_NOT_A_VALUE = (r"(?!" + re.escape(HIDDEN) + r"|(?:irreversible-)?cipher\b|simple\b|generate\b|zeroize\b|chain\b"
                r"|config-key\b|pubkey-chain\b|md5\b|sha\S*|address\b|encryption\b|import\b|export\b"
                r"|read\b|write\b|level\b|version\b|vrf\b|informs\b|traps\b|\d+$)")

# Each pattern: group 1 is kept, group 2 is the value. Order matters: the first rules mask what later ones skip.
_RULES: tuple[re.Pattern[str], ...] = tuple(re.compile(p, re.MULTILINE) for p in (
    # Huawei VRP: password irreversible-cipher X, cipher X, authentication-mode sha cipher X
    r"(\b(?:irreversible-)?cipher[ \t]+)(\S+)",
    # Cisco SNMPv3 users: auth sha X, priv aes 128 X
    r"(\bauth[ \t]+(?:md5|sha\S*)[ \t]+)(\S+)",
    r"(\bpriv[ \t]+(?:3des|des|aes(?:[ \t]+\d+)?)[ \t]+)(\S+)",
    # secret 9 X, password 7 X, password simple X, password X, super password level 3 X
    r"(\b(?:secret|password)[ \t]+(?:level[ \t]+\d+[ \t]+)?(?:(?:\d{1,2}|simple)[ \t]+)?)" + _NOT_A_VALUE + r"(\S+)",
    # snmp-server community X RO, snmp-agent community read simple X (SNMP only: a BGP community is not a secret)
    r"(\bsnmp-(?:server|agent)[ \t]+community[ \t]+(?:(?:read|write)[ \t]+)?(?:simple[ \t]+)?)" + _NOT_A_VALUE
    + r"(\S+)",
    # DMVPN: ip nhrp authentication X
    r"(\bnhrp[ \t]+authentication[ \t]+)(\S+)",
    # snmp-server host 10.0.0.1 [vrf V] [version 2c] X: the community is positional
    r"(\bsnmp-server host[ \t]+\S+[ \t]+(?:vrf[ \t]+\S+[ \t]+)?(?:(?:informs|traps)[ \t]+)?(?:version[ \t]+(?:1|2c)[ \t]+)?)"
    + _NOT_A_VALUE + r"(\S+)",
    # authentication-key 1 md5 X 7, message-digest-key 1 md5 7 X
    r"(\bmd5[ \t]+(?:\d[ \t]+)?)" + _NOT_A_VALUE + r"(\S+)",
    # key 7 X, key-string 7 X, crypto isakmp key X address ..., pre-shared-key X (key 1 md5 X: the md5 rule)
    r"(\b(?:key-string|pre-shared-key|key)[ \t]+(?!\d+[ \t]+md5\b)(?:\d[ \t]+)?)" + _NOT_A_VALUE + r"(\S+)",
))


def mask_secrets(config: str) -> tuple[str, int]:
    """Return the configuration with every secret value replaced by <hidden>, and how many were replaced."""
    hidden = 0
    for rule in _RULES:
        config, count = rule.subn(lambda m: m.group(1) + HIDDEN, config)
        hidden += count
    return config, hidden
