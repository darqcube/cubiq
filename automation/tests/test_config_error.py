"""platforms.yml `config_error`: a line the device refused fails the push; nothing else in a push's output does.

Netmiko searches the WHOLE output gathered so far (re.M), from the configuration-mode banner on, after every line.
So a pattern that matches the banner, a warning or a log line printed to the session fails every push, and one that
misses a refusal lets it pass as success. Offline: the samples are each OS's own message forms.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
PLATFORMS = yaml.safe_load((ROOT / "platforms.yml").read_text())

REFUSED = {
    "ios_xe": [
        "switch1(config-if)#swichport mode access\n                  ^\n% Invalid input detected at '^' marker.\n",
        "switch1(config-if)#switchport access\n% Incomplete command.\n",
        "switch1(config)#int e\n% Ambiguous command:  \"int e\"\n",
        "switch1(config-if)#ip address 192.0.2.300 255.255.255.0\n% Invalid input detected at '^' marker.\n",
        "switch1#shutdown\n% Invalid input detected at '^' marker.\n",   # after an early `end`
    ],
    "vrp": [
        "[~switch1-GigabitEthernet0/0/2]port-securty enable\n                      ^\n"
        "Error: Unrecognized command found at '^' position.\n",
        "[~switch1-GigabitEthernet0/0/2]port-security max-mac-num\nError: Incomplete command found at '^' position.\n",
        "[~switch1]interface GigabitEthernet9/9/9\nError: Wrong parameter found at '^' position.\n",
    ],
    "routeros": [
        "[admin@mt-01] > /ip adress add address=192.0.2.1/24\nbad command name adress (line 1 column 5)\n",
        "[admin@mt-01] > /ip address add address=192.0.2.1/24 interface=ether9\n"
        "input does not match any value of interface\n",
        "[admin@mt-01] > /ip address add address=192.0.2.1/24 interface=ether1\nfailure: already have such address\n",
    ],
}

ACCEPTED = {
    "ios_xe": [
        "Enter configuration commands, one per line.  End with CNTL/Z.\n"
        "switch1(config)#interface Ethernet0/2\nswitch1(config-if)#spanning-tree portfast\n"
        "%Warning: portfast should only be enabled on ports connected to a single\n host. Connecting hubs, ...\n"
        "*Dec 21 10:00:00.000: %LINK-3-UPDOWN: Interface Ethernet0/2, changed state to up\n"
        "%LINEPROTO-5-UPDOWN: Line protocol on Interface Ethernet0/2, changed state to up\n"
        "switch1(config-if)#description % Invalid is only text here\nswitch1(config-if)#end\nswitch1#",
    ],
    "vrp": [
        "Enter system view, return user view with return command.\n[~switch1]interface GigabitEthernet0/0/2\n"
        "[~switch1-GigabitEthernet0/0/2]port-security enable\n"
        "Info: The port security function is enabled on the interface.\n"
        "Warning: The configuration will take effect after the interface goes up.\n"
        "[~switch1-GigabitEthernet0/0/2]description Error: only text here\n[~switch1-GigabitEthernet0/0/2]return\n",
    ],
    "routeros": [
        "[admin@mt-01] > /ip address add address=192.0.2.1/24 interface=ether1 comment=\"syntax error test\"\n"
        "[admin@mt-01] > ",
    ],
}


def test_every_platform_declares_a_valid_config_error():
    """A platform without one would be refused at every push (tasks._config_error): adding a vendor needs it."""
    for name, spec in PLATFORMS.items():
        assert spec.get("config_error"), f"{name}: no config_error in platforms.yml"
        re.compile(spec["config_error"])


def test_every_platform_has_samples_here():
    assert set(REFUSED) == set(ACCEPTED) == set(PLATFORMS), "a platform's config_error is untested"


@pytest.mark.parametrize("platform, output", [(p, o) for p, outs in REFUSED.items() for o in outs])
def test_a_refused_line_matches(platform, output):
    assert re.search(PLATFORMS[platform]["config_error"], output, flags=re.M), output


@pytest.mark.parametrize("platform, output", [(p, o) for p, outs in ACCEPTED.items() for o in outs])
def test_a_clean_push_never_matches(platform, output):
    match = re.search(PLATFORMS[platform]["config_error"], output, flags=re.M)
    assert match is None, f"would fail a clean push on {match.group(0)!r}"
