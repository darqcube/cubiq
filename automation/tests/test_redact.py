"""mcp/redact.py: secret values never leave through get_device_config; keywords and other lines stay.

No stack and no devices: the module has no MCP dependency.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp"))
from redact import HIDDEN, mask_secrets  # noqa: E402

SECRET = "S3cr3tV4lue"

MASKED = [
    # Cisco IOS
    (f"username admin privilege 15 secret 9 $9${SECRET}", "username admin privilege 15 secret 9 <hidden>"),
    (f"enable secret 5 {SECRET}", "enable secret 5 <hidden>"),
    (f"enable password {SECRET}", "enable password <hidden>"),
    (f" password 7 {SECRET}", " password 7 <hidden>"),
    (f" neighbor 10.0.0.1 password 7 {SECRET}", " neighbor 10.0.0.1 password 7 <hidden>"),
    (f"snmp-server community {SECRET} RO 10", "snmp-server community <hidden> RO 10"),
    (f"snmp-server host 10.1.1.1 version 2c {SECRET}", "snmp-server host 10.1.1.1 version 2c <hidden>"),
    (f"snmp-server user U G v3 auth sha {SECRET} priv aes 128 {SECRET}",
     "snmp-server user U G v3 auth sha <hidden> priv aes 128 <hidden>"),
    (f"tacacs-server key 7 {SECRET}", "tacacs-server key 7 <hidden>"),
    (f" key-string 7 {SECRET}", " key-string 7 <hidden>"),
    (f"crypto isakmp key {SECRET} address 0.0.0.0", "crypto isakmp key <hidden> address 0.0.0.0"),
    (f"ntp authentication-key 1 md5 {SECRET} 7", "ntp authentication-key 1 md5 <hidden> 7"),
    (f" ip ospf message-digest-key 1 md5 7 {SECRET}", " ip ospf message-digest-key 1 md5 7 <hidden>"),
    (f" ip nhrp authentication {SECRET}", " ip nhrp authentication <hidden>"),
    (f"snmp-server user monitor MONITOR v3 auth sha {SECRET}", "snmp-server user monitor MONITOR v3 auth sha <hidden>"),
    # Huawei VRP
    (f" local-user admin password irreversible-cipher {SECRET}",
     " local-user admin password irreversible-cipher <hidden>"),
    (f"super password level 15 cipher {SECRET}", "super password level 15 cipher <hidden>"),
    (f"snmp-agent community read cipher {SECRET}", "snmp-agent community read cipher <hidden>"),
    (f"snmp-agent community read simple {SECRET}", "snmp-agent community read simple <hidden>"),
    (f"snmp-agent usm-user v3 U authentication-mode sha cipher {SECRET} privacy-mode aes128 cipher {SECRET}",
     "snmp-agent usm-user v3 U authentication-mode sha cipher <hidden> privacy-mode aes128 cipher <hidden>"),
]

UNCHANGED = [
    "service password-encryption",
    "security passwords min-length 8",
    "crypto key generate rsa modulus 2048",
    "key chain OSPF-KEYS",
    " key 1",
    "snmp-server group MONITOR v3 auth read MONITOR",
    "snmp-server group G v3 priv read V",
    "snmp-server host 192.0.2.10 vrf mgmt version 3 auth MONITOR",
    "ip ssh version 2",
    "line vty 0 4",
    " access-class VTY-ACL in vrf-also",
    " transport input ssh",
    "logging host 192.0.2.10 vrf mgmt transport udp port 514",
    "banner login ^C",
    "interface Ethernet0/1",
    " description UPLINK: router1 Et0/3",
    " switchport port-security maximum 2",
    "stelnet server enable",
    " protocol inbound ssh",
    " acl 2001 inbound",
    # BGP communities are routing data, not secrets
    "ip bgp-community new-format",
    " set community 65000:100 additive",
    " neighbor 10.0.0.1 send-community both",
    # DMVPN identifiers stay: troubleshooting needs them
    " tunnel key 100",
    " ip nhrp network-id 100",
    "crypto isakmp keepalive 10 3",
    " authentication pre-share",
    " hash sha256",
]


@pytest.mark.parametrize("line,expected", MASKED)
def test_secret_values_are_hidden(line: str, expected: str) -> None:
    masked, count = mask_secrets(line)
    assert masked == expected
    assert SECRET not in masked
    assert count >= 1


@pytest.mark.parametrize("line", UNCHANGED)
def test_other_lines_are_left_alone(line: str) -> None:
    assert mask_secrets(line) == (line, 0)


def test_a_whole_configuration_keeps_its_shape() -> None:
    config = "\n".join(line for line, _ in MASKED) + "\n" + "\n".join(UNCHANGED) + "\n"
    masked, count = mask_secrets(config)
    assert SECRET not in masked
    assert masked.count("\n") == config.count("\n")
    assert masked.count(HIDDEN) == count
    for line in UNCHANGED:
        assert line in masked.splitlines()
