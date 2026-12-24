"""Offline tests for render-inventory.py.

The Infrahub SDK is stubbed, so these run with no stack and no network — which
means the renderer's logic is testable long before Infrahub is up, and a
regression is caught in seconds rather than after a deploy.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import sys
import types
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


class Attr:
    def __init__(self, value):
        self.value = value


class Peer:
    def __init__(self, name):
        self.name = Attr(name)


class Rel:
    def __init__(self, name):
        self.peer = Peer(name)


class Device:
    """Stands in for an infrahub_sdk InfrahubNode."""

    def __init__(self, name, platform, ip, site, role, mode="snmp", host=None, security=None,
                 flow=False, flow_port=None, investigate=False, interfaces=None, protocols=None):
        self.name = Attr(name)
        self.platform = Attr(platform)
        self.management_ip = Attr(ip)
        self.management_host = Attr(host)
        self.snmp_security = Attr(security)
        self.role = Attr(role)
        self.telemetry_mode = Attr(mode)
        self.flow_enabled = Attr(flow)
        self.flow_port = Attr(flow_port)
        self.auto_investigate = Attr(investigate)
        self.auto_investigate_interfaces = Attr(interfaces)
        self.auto_investigate_protocols = Attr(protocols)
        self.site = Rel(site)


def load_renderer(monkeypatch, devices, out_dir, services=(), cables=(), overlay_ends=()):
    """Import render-inventory.py with the SDK replaced by a stub."""
    sdk = types.ModuleType("infrahub_sdk")

    class StubClient:
        def __init__(self, *a, **kw):
            pass

        def filters(self, **kw):
            return {"NetworkService": list(services), "NetworkCable": list(cables),
                    "NetworkOverlayEnd": list(overlay_ends)}.get(kw.get("kind"), devices)

    sdk.InfrahubClientSync = StubClient
    sdk.Config = lambda **kw: None
    monkeypatch.setitem(sys.modules, "infrahub_sdk", sdk)

    monkeypatch.setenv("INFRAHUB_API_TOKEN", "test")
    monkeypatch.setenv("PLATFORMS_FILE", str(ROOT / "platforms.yml"))
    monkeypatch.setenv("PROFILE_DIR", str(ROOT / "observability/telegraf/profiles"))
    monkeypatch.setenv("RENDER_OUT_DIR", str(out_dir))
    monkeypatch.setenv("ALERTMANAGER_TEMPLATE", str(ROOT / "observability/alertmanager/alertmanager.yml.tmpl"))
    monkeypatch.setenv("ALERTMANAGER_RELOAD_URL", "")   # no Alertmanager in unit tests

    spec = importlib.util.spec_from_file_location(
        "render_inventory", ROOT / "source-of-truth/scripts/render-inventory.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


THREE = [
    Device("router1", "ios_xe", "10.0.0.11/24", "hq", "core"),
    Device("sw-hw-01", "vrp", "10.0.0.21", "hq", "access"),
    Device("mt-01", "routeros", "10.0.0.31", "branch-01", "wan"),
]


def test_renders_one_resource_file_per_platform(monkeypatch, tmp_path):
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0

    produced = {p.name for p in tmp_path.iterdir()}
    assert produced == {
        "snmp-interfaces.conf",
        "snmp-ios_xe.conf",
        "snmp-vrp.conf",
        "snmp-routeros.conf",
        "services-dst.json",
        "services-src.json",
        "intent.conf",
        "intent.influx",
        "devices.json",
        "devices.yml",
        "alertmanager.yml",
    }


def test_interfaces_input_covers_every_device(monkeypatch, tmp_path):
    """IF-MIB is shared: one input must list all three agents, not one each."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    mod.main()
    body = (tmp_path / "snmp-interfaces.conf").read_text()
    for ip in ("10.0.0.11", "10.0.0.21", "10.0.0.31"):
        assert f'"udp://{ip}:161"' in body
    assert body.count("[[inputs.snmp]]") == 1


def test_management_ip_prefix_is_stripped(monkeypatch, tmp_path):
    """An IPHost attribute may carry /24 — polling that address would fail."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    mod.main()
    body = (tmp_path / "snmp-interfaces.conf").read_text()
    assert '"udp://10.0.0.11:161"' in body
    assert "10.0.0.11/24" not in body


def test_identity_table_keyed_by_both_ip_and_name(monkeypatch, tmp_path):
    """Telegraf matches on agent IP, Logstash on hostname — both must resolve."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    mod.main()
    identity = json.loads((tmp_path / "devices.json").read_text())
    assert identity["10.0.0.11"]["device"] == "router1"
    assert identity["router1"]["device"] == "router1"
    assert identity["router1"]["site"] == "hq"
    assert identity["mt-01"]["role"] == "wan"


def test_management_host_is_polled_instead_of_the_ip(monkeypatch, tmp_path):
    devices = [Device("router1", "ios_xe", "10.0.0.11", "hq", "core-wan", host="router1.lab.example")]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    mod.main()
    body = (tmp_path / "snmp-interfaces.conf").read_text()
    assert '"udp://router1.lab.example:161"' in body
    assert "10.0.0.11" not in body


def test_polled_by_name_still_resolves_flows_by_ip(monkeypatch, tmp_path):
    """SNMP metrics key on the agent (the DNS name); flow records key on the
    exporter's source address. Both must find the same identity."""
    devices = [Device("router1", "ios_xe", "10.0.0.11/24", "hq", "core-wan", host="router1.lab.example")]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    mod.main()
    identity = json.loads((tmp_path / "devices.json").read_text())
    assert identity["router1.lab.example"]["device"] == "router1"
    assert identity["10.0.0.11"]["device"] == "router1"


def test_device_with_only_a_management_host(monkeypatch, tmp_path):
    devices = [Device("router1", "ios_xe", None, "hq", "core-wan", host="router1.lab.example")]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    assert mod.main() == 0
    assert '"udp://router1.lab.example:161"' in (tmp_path / "snmp-interfaces.conf").read_text()


def test_default_security_is_auth_priv_with_no_placeholder_left(monkeypatch, tmp_path):
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    mod.main()
    for conf in tmp_path.glob("snmp-*.conf"):
        body = conf.read_text()
        assert "__SECURITY__" not in body, conf.name
        assert 'sec_level = "authPriv"' in body, conf.name
        assert 'priv_password = "${SNMPV3_PRIV}"' in body, conf.name


def test_auth_no_priv_device_gets_its_own_inputs(monkeypatch, tmp_path):
    """Telegraf has one sec_level per input. A device that cannot encrypt must
    be polled from a separate authNoPriv input — never by lowering the rest."""
    devices = [
        Device("router1", "ios_xe", "10.0.0.11", "hq", "core-wan"),
        Device("sw1", "ios_xe", "10.0.0.31", "hq", "core-dc", security="auth_no_priv"),
    ]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    assert mod.main() == 0

    produced = {p.name for p in tmp_path.glob("snmp-*.conf")}
    assert produced == {
        "snmp-interfaces.conf", "snmp-ios_xe.conf",
        "snmp-interfaces-authnopriv.conf", "snmp-ios_xe-authnopriv.conf",
    }
    for name in ("snmp-interfaces.conf", "snmp-ios_xe.conf"):
        body = (tmp_path / name).read_text()
        assert '"udp://10.0.0.11:161"' in body and "10.0.0.31" not in body
        assert 'sec_level = "authPriv"' in body
    for name in ("snmp-interfaces-authnopriv.conf", "snmp-ios_xe-authnopriv.conf"):
        body = (tmp_path / name).read_text()
        assert '"udp://10.0.0.31:161"' in body and "10.0.0.11" not in body
        assert 'sec_level = "authNoPriv"' in body
        assert "priv_" not in body, "authNoPriv must not carry a privacy protocol or password"
    # Same identity table either way — labels do not depend on the level.
    assert json.loads((tmp_path / "devices.json").read_text())["sw1"]["role"] == "core-dc"


def test_schema_security_levels_match_the_renderer(monkeypatch, tmp_path):
    """A level in the schema the renderer cannot write would skip the device."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    schema = yaml.safe_load((ROOT / "source-of-truth/schema/darqcube.yml").read_text())
    device = next(n for n in schema["nodes"] if n["name"] == "Device")
    attr = next(a for a in device["attributes"] if a["name"] == "snmp_security")
    assert {c["name"] for c in attr["choices"]} == set(mod.SECURITY)
    assert attr["default_value"] == mod.DEFAULT_SECURITY


def test_memory_kind_reaches_the_config(monkeypatch, tmp_path):
    """The unit each vendor reports must survive into the collector as a tag,
    or the Prometheus recording rule cannot tell bytes from percent."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    mod.main()
    assert 'memory_kind = "percent"' in (tmp_path / "snmp-vrp.conf").read_text()
    assert 'memory_kind = "used_free"' in (tmp_path / "snmp-ios_xe.conf").read_text()
    assert 'memory_kind = "used_total"' in (tmp_path / "snmp-routeros.conf").read_text()


def test_gnmi_device_is_not_also_polled_by_snmp(monkeypatch, tmp_path):
    """telemetry_mode is exclusive — collecting both would double-count."""
    devices = [Device("router1", "ios_xe", "10.0.0.11", "hq", "core", mode="gnmi")]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    mod.main()
    assert (tmp_path / "gnmi.conf").exists()
    assert not (tmp_path / "snmp-interfaces.conf").exists()


def test_gnmi_on_unsupported_platform_warns_and_skips(monkeypatch, tmp_path, capsys):
    """RouterOS has no gNMI. Asking for it must be loud, not silently empty."""
    devices = [Device("mt-01", "routeros", "10.0.0.31", "hq", "wan", mode="gnmi")]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    mod.main()
    err = capsys.readouterr().err
    assert "does not support gNMI" in err
    assert not (tmp_path / "gnmi.conf").exists()


def test_unknown_platform_warns_and_skips(monkeypatch, tmp_path, capsys):
    devices = [Device("x1", "ios_xr", "10.0.0.99", "hq", "core")]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    mod.main()
    assert "has no entry in platforms.yml" in capsys.readouterr().err


def test_schema_platforms_match_platforms_yml():
    """A platform in one place and not the other means a device can be seeded
    that no collector will ever poll — and it fails silently."""
    schema = yaml.safe_load((ROOT / "source-of-truth/schema/darqcube.yml").read_text())
    device = next(n for n in schema["nodes"] if n["name"] == "Device")
    attr = next(a for a in device["attributes"] if a["name"] == "platform")
    assert {c["name"] for c in attr["choices"]} == set(
        yaml.safe_load((ROOT / "platforms.yml").read_text())
    )


def test_no_schema_name_is_shorter_than_three_characters():
    """Infrahub rejects the whole schema load with string_too_short for an
    attribute or relationship name under 3 characters (e.g. os, ip)."""
    schema = yaml.safe_load((ROOT / "source-of-truth/schema/darqcube.yml").read_text())
    for node in schema["nodes"]:
        for item in node.get("attributes", []) + node.get("relationships", []):
            assert len(item["name"]) >= 3, f"{node[name]}.{item[name]} is too short for Infrahub"


def test_no_schema_description_hits_the_128_char_limit():
    """Infrahub rejects the ENTIRE schema load with string_too_long and does
    not name the field, so this is checked here instead of by bisecting."""
    text = (ROOT / "source-of-truth/schema/darqcube.yml").read_text()
    schema = yaml.safe_load(text)
    too_long = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "description" and isinstance(value, str) and len(value) >= 128:
                    too_long.append(value)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(schema)
    assert not too_long, f"descriptions >=128 chars: {too_long}"


# --- where the output lives, and who can read it --------------------------
# Found by cloning fresh from GitHub. The renderer wrote into a Docker NAMED
# volume, while test_wiring.py, verify.sh and seven docs all read the host
# directory observability/telegraf/generated/ — which nothing ever wrote to.
# A perfect install would have failed its own step 6 verification.

def test_all_three_containers_share_the_documented_host_directory():
    """infrahub-server writes, Telegraf and Logstash read — the same HOST path
    the docs, tests and verify.sh describe, not a named volume none can see."""
    services = {}
    for path in (ROOT / "compose").glob("*.yaml"):
        services.update((yaml.safe_load(path.read_text()) or {}).get("services", {}) or {})

    def mounts_for(svc, target):
        for spec in services[svc].get("volumes", []):
            src, _, rest = spec.partition(":")
            if rest.split(":")[0] == target:
                return src
        return None

    expected = "../observability/telegraf/generated"
    assert mounts_for("infrahub-server", "/generated") == expected
    assert mounts_for("telegraf", "/etc/telegraf/telegraf.d/generated") == expected
    assert mounts_for("logstash", "/usr/share/logstash/lookup") == expected


def test_rendered_files_are_world_readable_even_under_a_strict_umask(monkeypatch, tmp_path):
    """The renderer runs as root; Logstash reads as uid 1000. Under a 077 umask
    a plain open() gives 0600, which uid 1000 cannot read on Linux — every log
    line would then arrive labelled `unknown`, with no error anywhere. Verified
    on a real Linux filesystem; macOS bind mounts do not enforce it, which is
    why this is a unit test and not left to a dev box to notice."""
    import os
    import stat

    old = os.umask(0o077)
    try:
        mod = load_renderer(monkeypatch, THREE, tmp_path)
        assert mod.main() == 0
    finally:
        os.umask(old)

    for f in tmp_path.iterdir():
        mode = stat.S_IMODE(f.stat().st_mode)
        assert mode & stat.S_IROTH, f"{f.name} is {oct(mode)} — not readable by Logstash (uid 1000)"


def test_the_output_directories_exist_in_a_fresh_clone():
    """Both are gitignored except a .gitkeep. Without it the directory is
    absent after `git clone`, and `make config-get` tees into a path that does
    not exist yet."""
    import subprocess
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout
    if not tracked:
        pytest.skip("not a git checkout")
    for keep in ("observability/telegraf/generated/.gitkeep", "automation/configs/.gitkeep"):
        assert keep in tracked.splitlines(), f"{keep} is not committed"


# --- make clean -------------------------------------------------------------
# `down -v` removes named volumes only. The two folders a container writes
# into the repo are bind mounts, so `make clean` has to empty them itself —
# otherwise the last install's rendered config keeps driving the collectors.

WRITTEN = ("observability/telegraf/generated", "automation/configs", "observability/grafana/provisioning/dashboards/generated")


def _clean_sandbox(tmp_path):
    (tmp_path / "Makefile").write_text((ROOT / "Makefile").read_text())
    for d in WRITTEN:
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / ".gitkeep").touch()
        (tmp_path / d / "leftover.json").write_text("{}")
    return tmp_path


def _make_clean(cwd, answer, compose="true"):
    import subprocess
    return subprocess.run(["make", "-s", "clean", f"COMPOSE={compose}"], cwd=cwd,
                          input=answer, capture_output=True, text=True)


def test_make_clean_empties_the_written_folders_but_keeps_gitkeep(tmp_path):
    cwd = _clean_sandbox(tmp_path)
    r = _make_clean(cwd, "y\n")
    assert r.returncode == 0, r.stderr
    for d in WRITTEN:
        assert sorted(p.name for p in (cwd / d).iterdir()) == [".gitkeep"], d


def test_make_clean_declined_deletes_nothing(tmp_path):
    cwd = _clean_sandbox(tmp_path)
    r = _make_clean(cwd, "n\n")
    assert "cancelled" in r.stdout
    for d in WRITTEN:
        assert (cwd / d / "leftover.json").exists(), d


def test_make_clean_deletes_nothing_if_compose_down_fails(tmp_path):
    cwd = _clean_sandbox(tmp_path)
    r = _make_clean(cwd, "y\n", compose="false")
    assert r.returncode != 0
    for d in WRITTEN:
        assert (cwd / d / "leftover.json").exists(), d


def test_make_clean_targets_the_directories_compose_writes_to():
    """CLEAN_DIRS must name the same folders compose bind-mounts read-write."""
    make = (ROOT / "Makefile").read_text()
    clean_dirs = set(re.search(r"^CLEAN_DIRS := (.+)$", make, re.M).group(1).split())
    assert clean_dirs == set(WRITTEN)


def test_snmp_templates_never_use_name_override():
    """name_override renames every metric an input emits, tables included:
    interface_oper_status arrived as device_oper_status, so every interface
    alert and dashboard panel matched nothing. Verified against a real device
    with Telegraf 1.34 — `name` renames only the top-level fields."""
    for tmpl in (ROOT / "observability/telegraf/profiles").glob("*.tmpl"):
        assert not re.search(r"^\s*name_override\s*=", tmpl.read_text(), re.M), tmpl.name


def test_metric_names_the_rules_and_dashboards_use_are_produced():
    """Every interface_<field> the alert rules and dashboards query must be a
    field of the `interface` table, or it silently returns nothing."""
    tmpl = (ROOT / "observability/telegraf/profiles/_interfaces.conf.tmpl").read_text()
    table = tmpl.split('name = "interface"', 1)[1]
    fields = set(re.findall(r'^\s+name = "([a-z_]+)"', table, re.M))
    used = set()
    for path in [*(ROOT / "observability/prometheus").rglob("*.yml"),
                 *(ROOT / "observability/grafana").rglob("*.json")]:
        used |= set(re.findall(r"\binterface_([a-z_]+)", path.read_text()))
    assert used, "no interface_* metric referenced — test is not looking in the right place"
    assert used <= fields, f"queried but never produced: {sorted(used - fields)}"


def test_identity_table_exists_before_the_collectors_start():
    """Telegraf refuses to start without devices.json (processors.lookup fails
    on a missing file), and a fresh install renders nothing — the repo ships no
    inventory. config-init creates an empty table first, and never replaces a
    rendered one; Telegraf and Logstash wait for it."""
    services = yaml.safe_load((ROOT / "compose/observability.yaml").read_text())["services"]
    init = services["config-init"]
    assert "../observability/telegraf/generated:/generated" in init["volumes"]
    script = init["command"][-1]
    for f in ("devices.json", "devices.yml"):
        assert f in script
    assert '[ ! -e "/generated/$$f" ]' in script, "must only create a missing table"
    for svc in ("telegraf", "logstash"):
        dep = services[svc]["depends_on"]["config-init"]
        assert dep["condition"] == "service_completed_successfully", svc


# --- dedicated NetFlow listeners (exporters behind NAT) ---------------------

def test_flow_port_renders_a_tagged_listener_per_device(monkeypatch, tmp_path):
    """Behind NAT every exporter shares one source address, so the listener port
    is the identity: one input per device, tagged with its name."""
    devices = [
        Device("edge-01", "ios_xe", "10.0.0.11", "branch-01", "wan", flow=True, flow_port=12057),
        Device("edge-02", "ios_xe", "10.0.0.12", "branch-02", "wan", flow=True, flow_port=12056),
        Device("core-01", "ios_xe", "10.0.0.21", "hq", "core", flow=True),   # shared listener
    ]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    assert mod.main() == 0
    body = (tmp_path / "netflow-dedicated.conf").read_text()
    assert body.count("[[inputs.netflow]]") == 2
    assert body.index("udp://:12056") < body.index("udp://:12057"), "sorted by port"
    assert 'service_address = "udp://:12057"' in body and 'flow_exporter = "edge-01"' in body
    assert 'flow_exporter = "edge-02"' in body and "core-01" not in body
    # The tag value must be a key of the identity table, or the lookup finds nothing.
    identity = json.loads((tmp_path / "devices.json").read_text())
    assert identity["edge-01"]["site"] == "branch-01"


def test_no_dedicated_file_without_flow_ports(monkeypatch, tmp_path):
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    assert not (tmp_path / "netflow-dedicated.conf").exists()


def test_stale_dedicated_listeners_are_removed(monkeypatch, tmp_path):
    """Dropping the last flow_port must also drop its listener file."""
    (tmp_path / "netflow-dedicated.conf").write_text("stale")
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    assert not (tmp_path / "netflow-dedicated.conf").exists()


def test_flow_port_without_flow_enabled_warns(monkeypatch, tmp_path, capsys):
    devices = [Device("edge-01", "ios_xe", "10.0.0.11", "b1", "wan", flow=False, flow_port=12056)]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    mod.main()
    assert "flow_enabled is false" in capsys.readouterr().err
    assert not (tmp_path / "netflow-dedicated.conf").exists()


def test_duplicate_flow_port_warns_and_keeps_the_first(monkeypatch, tmp_path, capsys):
    devices = [
        Device("edge-01", "ios_xe", "10.0.0.11", "b1", "wan", flow=True, flow_port=12056),
        Device("edge-02", "ios_xe", "10.0.0.12", "b2", "wan", flow=True, flow_port=12056),
    ]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    mod.main()
    assert "already used by edge-01" in capsys.readouterr().err
    assert "edge-02" not in (tmp_path / "netflow-dedicated.conf").read_text()


def test_flow_port_outside_the_published_range_warns(monkeypatch, tmp_path, capsys):
    """A listener on a port compose does not publish would receive nothing."""
    monkeypatch.setenv("FLOW_DEDICATED_FIRST", "12056")
    monkeypatch.setenv("FLOW_DEDICATED_LAST", "12060")
    devices = [Device("edge-01", "ios_xe", "10.0.0.11", "b1", "wan", flow=True, flow_port=13000)]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    mod.main()
    assert "outside the published range 12056-12060" in capsys.readouterr().err
    assert not (tmp_path / "netflow-dedicated.conf").exists()


def test_flow_lookup_prefers_the_dedicated_listener_tag():
    """The NAT's source address must not win over the listener's device tag."""
    body = (ROOT / "observability/telegraf/conf.d/outputs.conf").read_text()
    assert """key = '{{ or (.Tag "flow_exporter") (.Tag "source") }}'""" in body


def test_compose_publishes_the_dedicated_flow_range():
    body = (ROOT / "compose/observability.yaml").read_text()
    assert "${FLOW_DEDICATED_FIRST:-2056}-${FLOW_DEDICATED_LAST:-2105}:" in body


# --- application labels for flows -------------------------------------------

class Host:
    def __init__(self, name, address, status="active"):
        self.name = Attr(name)
        self.address = Attr(address)
        self.status = Attr(status)


class App:
    def __init__(self, name, criticality="medium"):
        self.name = Attr(name)
        self.criticality = Attr(criticality)


class One:
    def __init__(self, peer):
        self.peer = peer


class Service:
    def __init__(self, name, host, app, port, protocol="tcp"):
        self.name = Attr(name)
        self.host = One(host)
        self.application = One(app)
        self.port = Attr(port)
        self.protocol = Attr(protocol)


def test_service_tables_key_the_server_side_of_both_directions(monkeypatch, tmp_path):
    db = Host("srv-db-01", "10.0.10.12/32")
    erp = App("erp", "critical")
    services = [Service("db-pg", db, erp, 5432), Service("dns-udp", Host("dns-01", "10.0.10.13"), App("dns"), 53, "udp")]
    mod = load_renderer(monkeypatch, THREE, tmp_path, services)
    assert mod.main() == 0
    dst = json.loads((tmp_path / "services-dst.json").read_text())
    src = json.loads((tmp_path / "services-src.json").read_text())
    assert dst["10.0.10.12:5432/tcp"] == {"application": "erp", "criticality": "critical"}
    assert src["10.0.10.12:5432/tcp"] == {"reply_application": "erp", "reply_criticality": "critical"}
    assert dst["10.0.10.13:53/udp"]["application"] == "dns", "/32 stripped, protocol kept"


def test_service_tables_exist_even_when_nothing_is_modelled(monkeypatch, tmp_path):
    """processors.lookup refuses to start on a missing file."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    for name in ("services-dst.json", "services-src.json"):
        assert json.loads((tmp_path / name).read_text()) == {}


def test_service_on_a_host_without_address_or_inactive_is_skipped(monkeypatch, tmp_path, capsys):
    services = [Service("a", Host("h1", None), App("x"), 80),
                Service("b", Host("h2", "10.0.0.2", status="maintenance"), App("y"), 80)]
    mod = load_renderer(monkeypatch, THREE, tmp_path, services)
    assert mod.main() == 0
    assert json.loads((tmp_path / "services-dst.json").read_text()) == {}
    assert "has no address" in capsys.readouterr().err






def test_flow_queries_use_the_metric_name_prometheus_stores():
    """The aggregator's flow_bytes_total field is exposed as
    netflow_flow_bytes_total. The bare name matched nothing, so the
    NoFlowsReceived alert fired forever and the flow panel stayed empty."""
    paths = [*(ROOT / "observability/prometheus").rglob("*.yml"),
             *(ROOT / "observability/grafana").rglob("*.json"),
             ROOT / "mcp/servers/prometheus.py"]
    for path in paths:
        text = path.read_text()
        bare = re.findall(r"(?<![a-z_])flow_(?:bytes|packets)_total", text)
        assert not bare, f"{path.name}: queries flow_*_total without the netflow_ prefix"

def test_static_flow_config_keeps_labels_bounded_and_references_no_generated_file():
    """conf.d is live the moment it is pulled; a lookup table it named would not
    exist until make render, and Telegraf refuses to start on a missing file."""
    conf = (ROOT / "observability/telegraf/conf.d/netflow.conf").read_text()
    assert "services-dst.json" not in conf and "services-src.json" not in conf
    assert 'tag = ["protocol", "direction"]' in conf
    taginclude = re.search(r"taginclude = \[(.*?)\]", conf).group(1)
    for label in ("application", "criticality", "protocol", "direction"):
        assert f'"{label}"' in taginclude
    for banned in ("src", "dst", "src_port", "dst_port"):
        assert f'"{banned}"' not in taginclude, "a per-flow value became a label"
    assert 'fieldpass = ["in_bytes", "in_packets"]' in conf


def test_application_processors_render_only_with_services(monkeypatch, tmp_path):
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    assert not (tmp_path / "netflow-applications.conf").exists()

    services = [Service("db-pg", Host("srv-db-01", "10.0.10.12"), App("erp", "critical"), 5432)]
    mod = load_renderer(monkeypatch, THREE, tmp_path, services)
    assert mod.main() == 0
    body = (tmp_path / "netflow-applications.conf").read_text()
    assert body.count("[[processors.lookup]]") == 2 and "[[processors.starlark]]" in body
    assert '{{.Field "dst"}}:{{.Field "dst_port"}}/{{.Tag "protocol"}}' in body
    assert "services-dst.json" in body and "services-src.json" in body
    orders = [int(n) for n in re.findall(r"order = (\d+)", body)]
    static = (ROOT / "observability/telegraf/conf.d/netflow.conf").read_text()
    converter = int(re.search(r"\[\[processors.converter\]\]\s*\n\s*order = (\d+)", static).group(1))
    override = int(re.search(r"\[\[processors.override\]\]\s*\n\s*order = (\d+)", static).group(1))
    assert all(converter < n < override for n in orders), "lookups must run after protocol is a tag, before addresses go"


def test_dropping_the_last_service_removes_the_processors(monkeypatch, tmp_path):
    (tmp_path / "netflow-applications.conf").write_text("stale")
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    assert not (tmp_path / "netflow-applications.conf").exists()


def test_snmp_timing_comes_from_env_with_a_bounded_worst_case():
    """Hardcoded 10s x 1 retry failed a device on two lost UDP replies.
    The timing is per deployment now; the default keeps a dead device's cost
    at the 20 s docs/scale.md is sized for."""
    for tmpl in ("_interfaces.conf.tmpl", "_resources.conf.tmpl"):
        body = (ROOT / "observability/telegraf/profiles" / tmpl).read_text()
        # The :- defaults matter: a make render before make up (no env yet) must still load.
        assert 'timeout = "${SNMP_TIMEOUT:-5s}"' in body and "retries = ${SNMP_RETRIES:-3}" in body, tmpl
    env = yaml.safe_load((ROOT / "compose/observability.yaml").read_text())["services"]["telegraf"]["environment"]
    timeout = int(re.match(r"\$\{SNMP_TIMEOUT:-(\d+)s\}", env["SNMP_TIMEOUT"]).group(1))
    retries = int(re.match(r"\$\{SNMP_RETRIES:-(\d+)\}", env["SNMP_RETRIES"]).group(1))
    assert retries >= 3, "fewer retries fails a device on ordinary UDP loss"
    assert timeout * (retries + 1) <= 20, "a dead device would hold its shard longer than scale.md allows"
    example = (ROOT / ".env.example").read_text()
    assert f"SNMP_TIMEOUT={timeout}s" in example and f"SNMP_RETRIES={retries}" in example


DASHBOARDS = ROOT / "observability/grafana/provisioning/dashboards/darqcube"


def test_dashboards_are_valid_and_point_at_provisioned_datasources():
    """A wrong datasource uid or a duplicate dashboard uid fails silently in
    Grafana: the panel just says No data, or one dashboard hides another."""
    datasources = set()
    for f in (ROOT / "observability/grafana/provisioning/datasources").glob("*.y*ml"):
        datasources |= {d["uid"] for d in yaml.safe_load(f.read_text())["datasources"]}
    uids = []
    for f in DASHBOARDS.glob("*.json"):
        d = json.loads(f.read_text())
        uids.append(d["uid"])
        assert d["uid"].startswith("darqcube-"), f.name
        for p in d["panels"]:
            ds = p.get("datasource", {}).get("uid")
            assert ds in datasources, f"{f.name}: panel '{p['title']}' uses unknown datasource {ds}"
        for v in d.get("templating", {}).get("list", []):
            if v.get("type") == "query":
                assert v["datasource"]["uid"] in datasources, f"{f.name}: variable {v['name']}"
    assert len(uids) == len(set(uids)), f"duplicate dashboard uid: {uids}"
    assert {"darqcube-network", "darqcube-devices", "darqcube-netflow", "darqcube-applications", "darqcube-logs",
            "darqcube-interface"} <= set(uids)


def test_graph_panels_keep_their_ids():
    """mcp-grafana renders panels 1 and 2 of Interface Detail by id. Renumber
    them and every graph in chat silently becomes the wrong panel."""
    d = json.loads((DASHBOARDS / "interface.json").read_text())
    panels = {p["id"]: p for p in d["panels"]}
    assert "Traffic" in panels[1]["title"] and "Errors" in panels[2]["title"]
    assert {v["name"]: v.get("multi") for v in d["templating"]["list"]} == {"device": False, "interface": False}
    for p in d["panels"]:
        for t in p["targets"]:
            assert t["expr"].startswith("sum by (device, ifName) ("), (
                f"panel {p['id']}: unaggregated — a relabel within the window draws duplicate lines")


def _compare_constants() -> dict:
    """COMPARE_QUERIES and SLA_PANELS from mcp-grafana's source (its imports
    need the MCP image; the literals do not)."""
    tree = ast.parse((ROOT / "mcp/servers/grafana.py").read_text())
    return {t.id: ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
            for t in node.targets if isinstance(t, ast.Name) and t.id in ("COMPARE_QUERIES", "SLA_PANELS")}


def test_link_comparison_dashboards_match_the_tool():
    """render_link_comparison renders Link Share whole (pies 1 and 2) and
    panels 1-3 of Link SLA by id, and states the numbers from its own copy of
    each query. Exact-match labels only: a name is never a regex."""
    c = _compare_constants()
    share = json.loads((DASHBOARDS / "link-share.json").read_text())
    sla = json.loads((DASHBOARDS / "link-sla.json").read_text())
    assert share["uid"] == "darqcube-link-share" and sla["uid"] == "darqcube-link-sla"
    assert [(p["id"], p["type"]) for p in share["panels"]] == [(1, "piechart"), (2, "piechart")]
    assert {p["id"] for p in sla["panels"]} == set(c["SLA_PANELS"].values())

    def query(kind, var):
        return c["COMPARE_QUERIES"][kind].format(link=f"${var}", w="$__range")

    for panel, var in zip(share["panels"], ("link_a", "link_b")):
        assert [t["expr"] for t in panel["targets"]] == [query("traffic_share", var)]
    by_id = {p["id"]: p for p in sla["panels"]}
    for kind, pid in c["SLA_PANELS"].items():
        assert [t["expr"] for t in by_id[pid]["targets"]] == [query(kind, "link_a"), query(kind, "link_b")]
    # Drop-downs of what exists, never a typed default: a placeholder name
    # matches nothing and opens the dashboard empty.
    for d, source in ((share, "label_values(interface_in_octets, ifAlias)"),
                      (sla, "label_values(ipsla_sense, probe)")):
        assert [(v["name"], v["type"], v["query"]) for v in d["templating"]["list"]] == [
            ("link_a", "query", source), ("link_b", "query", source)]
        for p in d["panels"]:
            for t in p["targets"]:
                assert "=~" not in t["expr"], f"{d['uid']} panel {p['id']}: regex match on a name"


def test_render_queue_matches_grafanas_limit():
    """mcp-grafana queues renders for as many slots as Grafana allows. More
    slots and Grafana answers the extra renders with a "limit reached"
    picture; fewer and graphs wait for capacity that is free."""
    grafana = yaml.safe_load((ROOT / "compose/observability.yaml").read_text())["services"]["grafana"]
    mcp = yaml.safe_load((ROOT / "compose/mcp.yaml").read_text())["services"]["mcp-grafana"]
    assert (mcp["environment"]["MCP_RENDER_LIMIT"]
            == grafana["environment"]["GF_RENDERING_CONCURRENT_RENDER_REQUEST_LIMIT"])


def test_grafana_opens_on_a_shipped_dashboard():
    env = yaml.safe_load((ROOT / "compose/observability.yaml").read_text())["services"]["grafana"]["environment"]
    home = env["GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH"]
    assert home.startswith("/etc/grafana/provisioning/dashboards/darqcube/")
    assert (DASHBOARDS / home.rsplit("/", 1)[1]).exists(), "home dashboard file is not shipped"


def test_every_loki_panel_has_a_non_empty_matcher():
    """{device=~"$device"} alone fails in Loki once the variable expands to .*
    — the panel shows nothing and only the query inspector says why."""
    for f in DASHBOARDS.glob("*.json"):
        for p in json.loads(f.read_text())["panels"]:
            if p.get("datasource", {}).get("type") != "loki":
                continue
            for target in p.get("targets", []):
                assert 'device=~".+"' in target["expr"], f"{f.name}: '{p['title']}' has no non-empty matcher"


# --- intent vs reality --------------------------------------------------------

def test_intent_lists_every_rendered_device_with_its_labels(monkeypatch, tmp_path):
    """One intent_device series per active device: what SHOULD report. The
    labels are the identity table's, so it joins the metrics on device."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    lines = [l for l in (tmp_path / "intent.influx").read_text().splitlines() if l.startswith("intent_device,")]
    assert len(lines) == 3
    router1 = next(l for l in lines if l.startswith("intent_device,device=router1,"))
    assert router1 == "intent_device,device=router1,site=hq,role=core,platform=ios_xe,telemetry=snmp present=1i,rank=1i"  # rank is name order: mt-01 comes first
    conf = (tmp_path / "intent.conf").read_text()
    assert "/etc/telegraf/telegraf.d/generated/intent.influx" in conf and 'data_format = "influx"' in conf


class Cable:
    """Stands in for a NetworkCable node."""

    def __init__(self, name, a, a_port, b, b_port, status="active"):
        self.name, self.status = Attr(name), Attr(status)
        self.a_device, self.a_port = Rel(a), Attr(a_port)
        self.b_device, self.b_port = Rel(b), Attr(b_port)


def test_intent_lists_each_end_of_every_active_cable(monkeypatch, tmp_path):
    """intent_link_present: one series per cable end, from that end's device, so
    either device's interface metrics join it on (device, ifName)."""
    cables = [Cable("router1-sw", "router1", "Gi0/1", "sw-hw-01", "GE0/0/1"),
              Cable("old", "router1", "Gi0/2", "mt-01", "ether1", status="decommissioned"),
              Cable("to-unknown", "mt-01", "ether2", "x9", "Et1")]
    mod = load_renderer(monkeypatch, THREE, tmp_path, cables=cables)
    assert mod.main() == 0
    links = [l for l in (tmp_path / "intent.influx").read_text().splitlines() if l.startswith("intent_link,")]
    assert links == [
        "intent_link,device=mt-01,ifName=ether2,neighbor=x9,neighbor_port=Et1,cable=to-unknown present=1i",
        "intent_link,device=router1,ifName=Gi0/1,neighbor=sw-hw-01,neighbor_port=GE0/0/1,cable=router1-sw present=1i",
        "intent_link,device=sw-hw-01,ifName=GE0/0/1,neighbor=router1,neighbor_port=Gi0/1,cable=router1-sw present=1i",
    ]   # decommissioned: none; x9 is not rendered, so only mt-01's end


def test_rewritten_files_are_never_removed_first(monkeypatch, tmp_path):
    """Telegraf watches the directory: a reload while intent.conf was deleted (render removed every file first and
    wrote them again) dropped the intent input until Telegraf restarted. A file written again is overwritten in place;
    only what this run no longer writes is removed, at the end."""
    removed = []
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    (tmp_path / "snmp-gone.conf").write_text("stale")
    real_remove = mod.os.remove
    monkeypatch.setattr(mod.os, "remove", lambda path: (removed.append(os.path.basename(path)), real_remove(path)))
    assert mod.main() == 0
    assert removed == ["snmp-gone.conf"]


def test_no_cables_modelled_renders_no_links(monkeypatch, tmp_path):
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    assert "intent_link" not in (tmp_path / "intent.influx").read_text()


class Overlay:
    """Stands in for a NetworkOverlay node."""

    def __init__(self, name, purpose="datacenter", status="active"):
        self.name, self.purpose, self.status = Attr(name), Attr(purpose), Attr(status)


class OverlayEnd:
    """Stands in for a NetworkOverlayEnd node: its overlay and device are relationships."""

    def __init__(self, name, overlay, device, tunnel, source, side="spoke"):
        self.name, self.side = Attr(name), Attr(side)
        self.tunnel_interface, self.source_port = Attr(tunnel), Attr(source)
        self.overlay = types.SimpleNamespace(peer=overlay)
        self.device = Rel(device)


def overlay_lines(tmp_path) -> list[str]:
    return [l for l in (tmp_path / "intent.influx").read_text().splitlines() if l.startswith("intent_overlay_end,")]


def test_intent_lists_each_end_of_every_active_overlay(monkeypatch, tmp_path):
    """intent_overlay_end_present: one series per end, on its own device, keyed by the tunnel's ifName so it joins the
    interface metrics; the source port, hub or spoke, and the overlay's purpose are labels."""
    hq, old = Overlay("dmvpn-hq"), Overlay("dmvpn-old", status="decommissioned")
    ends = [OverlayEnd("router1-tu0", hq, "router1", "Tu0", "Gi0/1", side="hub"),
            OverlayEnd("mt-01-gre1", hq, "mt-01", "gre1", "ether1"),
            OverlayEnd("router1-tu9", old, "router1", "Tu9", "Gi0/2", side="hub")]
    mod = load_renderer(monkeypatch, THREE, tmp_path, overlay_ends=ends)
    assert mod.main() == 0
    assert overlay_lines(tmp_path) == [
        "intent_overlay_end,device=mt-01,ifName=gre1,source_port=ether1,overlay=dmvpn-hq,side=spoke,purpose=datacenter present=1i",
        "intent_overlay_end,device=router1,ifName=Tu0,source_port=Gi0/1,overlay=dmvpn-hq,side=hub,purpose=datacenter present=1i",
    ]   # decommissioned: none


def test_an_overlay_without_a_hub_is_not_rendered(monkeypatch, tmp_path, capsys):
    hq = Overlay("dmvpn-hq")
    ends = [OverlayEnd("mt-01-gre1", hq, "mt-01", "gre1", "ether1")]
    mod = load_renderer(monkeypatch, THREE, tmp_path, overlay_ends=ends)
    assert mod.main() == 0
    assert overlay_lines(tmp_path) == []
    assert "overlay dmvpn-hq: no hub end — not rendered" in capsys.readouterr().err


def test_an_overlay_with_an_incomplete_end_is_not_rendered_at_all(monkeypatch, tmp_path, capsys):
    """Whole or not at all: drawing the hub without the spoke that lacks its source port would show half a design."""
    hq = Overlay("dmvpn-hq")
    ends = [OverlayEnd("router1-tu0", hq, "router1", "Tu0", "Gi0/1", side="hub"),
            OverlayEnd("mt-01-gre1", hq, "mt-01", "gre1", None)]
    mod = load_renderer(monkeypatch, THREE, tmp_path, overlay_ends=ends)
    assert mod.main() == 0
    assert overlay_lines(tmp_path) == []
    assert "end mt-01-gre1 lacks a device, tunnel interface or source port — not rendered" in capsys.readouterr().err


def test_one_tunnel_interface_in_two_ends_is_not_rendered(monkeypatch, tmp_path, capsys):
    hq = Overlay("dmvpn-hq")
    ends = [OverlayEnd("router1-tu0", hq, "router1", "Tu0", "Gi0/1", side="hub"),
            OverlayEnd("router1-tu0-again", hq, "router1", "Tu0", "Gi0/2")]
    mod = load_renderer(monkeypatch, THREE, tmp_path, overlay_ends=ends)
    assert mod.main() == 0
    assert overlay_lines(tmp_path) == []
    assert "router1 Tu0 is in two ends" in capsys.readouterr().err


def test_an_end_on_a_device_not_rendered_is_left_out_with_a_warning(monkeypatch, tmp_path, capsys):
    hq = Overlay("dmvpn-hq")
    ends = [OverlayEnd("router1-tu0", hq, "router1", "Tu0", "Gi0/1", side="hub"),
            OverlayEnd("x9-tu1", hq, "x9", "Tu1", "Gi0/2")]
    mod = load_renderer(monkeypatch, THREE, tmp_path, overlay_ends=ends)
    assert mod.main() == 0
    assert [l.split(",")[1] for l in overlay_lines(tmp_path)] == ["device=router1"]
    assert "overlay dmvpn-hq: x9 is not rendered — its end Tu1 left out" in capsys.readouterr().err


def test_no_overlays_modelled_renders_none(monkeypatch, tmp_path):
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    assert overlay_lines(tmp_path) == []


def test_the_intent_copy_says_when_it_was_made(monkeypatch, tmp_path):
    """Telegraf re-reads intent.influx every 30 s, so an old copy would look current: the render writes its own time."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    monkeypatch.setattr(mod.time, "time", lambda: 1_766_570_000.7)
    assert mod.main() == 0
    assert "intent_render timestamp_seconds=1766570000i" in (tmp_path / "intent.influx").read_text().splitlines()


def test_schema_overlay_fields_match_the_renderer():
    """The renderer reads these names: a rename in the schema alone would render no overlays and say nothing."""
    nodes = {n["name"]: n for n in yaml.safe_load((ROOT / "source-of-truth/schema/darqcube.yml").read_text())["nodes"]}
    end = {a["name"]: a for a in nodes["OverlayEnd"]["attributes"]}
    assert {"tunnel_interface", "source_port", "side"} <= set(end)
    assert [c["name"] for c in end["side"]["choices"]] == ["hub", "spoke"]
    assert not end["tunnel_interface"].get("optional") and not end["source_port"].get("optional")
    assert {r["name"]: r["peer"] for r in nodes["OverlayEnd"]["relationships"]} == {
        "overlay": "NetworkOverlay", "device": "NetworkDevice"}
    overlay = {a["name"] for a in nodes["Overlay"]["attributes"]}
    assert {"purpose", "status"} <= overlay


@pytest.mark.parametrize("rules_test", ["cables.test.yml", "overlays.test.yml"])
def test_intent_rules_behave(rules_test):
    """promtool unit tests (observability/prometheus/tests/): each cable end, and each overlay end, takes its port's
    state, a port never reported is down, and one down long ago is still down (LLDP forgets after 30 minutes)."""
    import shutil
    import subprocess
    if not shutil.which("docker"):
        pytest.skip("docker not available")
    version = re.search(r"^PROMETHEUS_VERSION=(\S+)", (ROOT / ".env.example").read_text(), re.M)
    image = f"prom/prometheus:{version.group(1)}" if version else "prom/prometheus"
    r = subprocess.run(["docker", "run", "--rm", "-v", f"{ROOT / 'observability/prometheus'}:/p:ro",
                        "--entrypoint", "promtool", image, "test", "rules", f"/p/tests/{rules_test}"],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr


def test_intent_escapes_tag_values():
    """A site called 'branch 01, east' must not break line protocol."""
    src = (ROOT / "source-of-truth/scripts/render-inventory.py").read_text()
    assert 'replace(",", "\\\\,")' in src and 'replace(" ", "\\\\ ")' in src


def test_skipped_devices_are_not_intended(monkeypatch, tmp_path):
    """A device the renderer cannot poll (unknown platform) must not be
    reported as silent forever."""
    devices = [*THREE, Device("x1", "ios_xr", "10.0.0.99", "hq", "core")]
    mod = load_renderer(monkeypatch, devices, tmp_path)
    mod.main()
    assert "device=x1" not in (tmp_path / "intent.influx").read_text()


# --- BGP peers ----------------------------------------------------------------

def test_bgp_table_only_for_platforms_that_declare_it(monkeypatch, tmp_path):
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    platforms = yaml.safe_load((ROOT / "platforms.yml").read_text())
    for platform in ("ios_xe", "vrp", "routeros"):
        body = (tmp_path / f"snmp-{platform}.conf").read_text()
        has = 'name = "bgp_peer"' in body
        assert has == bool(platforms[platform]["snmp"].get("bgp")), platform
    body = (tmp_path / "snmp-ios_xe.conf").read_text()
    for oid in ("1.3.6.1.2.1.15.3.1.2", "1.3.6.1.2.1.15.3.1.7", "1.3.6.1.2.1.15.3.1.3"):
        assert oid in body


def test_bgp_and_intent_rules_use_metrics_that_are_produced():
    rules = (ROOT / "observability/prometheus/rules/recording.yml").read_text() + \
            (ROOT / "observability/prometheus/rules/alerts.yml").read_text()
    for metric in ("bgp_peer_state", "bgp_peer_admin_status", "intent_device_present"):
        assert metric in rules
    assert "BGPPeerDown" in rules and "DeviceNotReporting" in rules


def test_prometheus_output_outlives_a_poll_cycle():
    """At the 60 s default, expiry equalled SNMP_INTERVAL and a slightly late
    poll dropped the device out of Prometheus until the next one."""
    conf = (ROOT / "observability/telegraf/conf.d/outputs.conf").read_text()
    m = re.search(r'expiration_interval = "(\d+)([sm])"', conf)
    assert m, "expiration_interval must be set explicitly"
    seconds = int(m.group(1)) * (60 if m.group(2) == "m" else 1)
    assert seconds >= 2 * 60 + 20, "must outlive the longest SNMP_INTERVAL (60 s) plus a retry round"


def test_ipsla_table_only_for_platforms_that_declare_it(monkeypatch, tmp_path):
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    platforms = yaml.safe_load((ROOT / "platforms.yml").read_text())
    for platform in ("ios_xe", "vrp", "routeros"):
        body = (tmp_path / f"snmp-{platform}.conf").read_text()
        assert ('name = "ipsla"' in body) == bool(platforms[platform]["snmp"].get("ipsla")), platform
    body = (tmp_path / "snmp-ios_xe.conf").read_text().split('name = "ipsla"', 1)[1]
    assert "index_as_tag = true" in body.split("[[inputs.snmp.table.field]]", 1)[0], "operation id must keep probes apart"
    for oid in ("1.3.6.1.4.1.9.9.42.1.2.1.1.3", "1.3.6.1.4.1.9.9.42.1.2.10.1.1", "1.3.6.1.4.1.9.9.42.1.2.10.1.2"):
        assert oid in body


def test_ipsla_rules_and_alerts_exist():
    rules = (ROOT / "observability/prometheus/rules/recording.yml").read_text()
    alerts = (ROOT / "observability/prometheus/rules/alerts.yml").read_text()
    for rec in ("ipsla:ok", "ipsla:success:ratio15m", "ipsla:success:ratio5m", "ipsla:rtt_ms:avg10m",
                "ipsla:jitter_ms:stddev10m"):
        assert f"record: {rec}" in rules
    assert "WANLatencyHigh" in alerts
    for profile in ("standard", "demo"):
        assert "IPSLAProbeFailing" in (ROOT / f"observability/prometheus/profiles/{profile}.yml").read_text()



# --- discovered links (LLDP + BGP) ---------------------------------------------

def test_intent_rank_follows_name_order(monkeypatch, tmp_path):
    """The map draws each link once by comparing ranks — PromQL cannot compare
    strings, so the rank must be name order."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    lines = [l for l in (tmp_path / "intent.influx").read_text().splitlines() if l.startswith("intent_device,")]
    names = [re.search(r"device=([^,]+)", l).group(1) for l in lines]
    ranks = [int(re.search(r"rank=(\d+)i", l).group(1)) for l in lines]
    assert names == sorted(names) and ranks == list(range(len(lines)))


def test_neighbor_tables_only_for_platforms_that_declare_them(monkeypatch, tmp_path):
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    platforms = yaml.safe_load((ROOT / "platforms.yml").read_text())
    for platform in ("ios_xe", "vrp", "routeros"):
        body = (tmp_path / f"snmp-{platform}.conf").read_text()
        declared = bool(platforms[platform]["snmp"].get("neighbors"))
        for table in ("neighbor", "lldp_port", "ip_address", "if_index"):
            assert (f'name = "{table}"' in body) == declared, (platform, table)
    body = (tmp_path / "snmp-ios_xe.conf").read_text()
    for oid in ("1.0.8802.1.1.2.1.4.1.1.9", "1.0.8802.1.1.2.1.4.1.1.7",   # lldpRemSysName, lldpRemPortId
                "1.0.8802.1.1.2.1.3.7.1.3",                              # lldpLocPortId
                "1.3.6.1.2.1.4.20.1.2",                                  # ipAdEntIfIndex
                "1.3.6.1.2.1.15.3.1.5"):                                 # bgpPeerLocalAddr
        assert oid in body
    assert "1.3.6.1.4.1.9.9.23" not in body, "CDP is not polled"


def test_unknown_neighbor_protocol_is_refused():
    assert "snmp.neighbors must be 'lldp'" in (ROOT / "source-of-truth/scripts/render-inventory.py").read_text()


def test_link_rules_use_metrics_that_are_produced():
    rules = yaml.safe_load((ROOT / "observability/prometheus/rules/recording.yml").read_text())
    links = next(g for g in rules["groups"] if g["name"] == "links")["rules"]
    names = [r["record"] for r in links]
    for rec in ("ip:address:info", "link:end:info", "link:end:out_bps", "link:end:in_bps", "link:end:up",
                "link:end:score", "link:info", "network:links:count", "network:links_down:count"):
        assert rec in names
    assert {r["labels"]["kind"] for r in links if r["record"] == "link:end:info"} == {"lldp", "bgp"}
    # a rule may only use rules defined above it (a group evaluates in order)
    for i, r in enumerate(links):
        for later in set(names[i + 1:]) - set(names[: i + 1]):
            assert not re.search(re.escape(later) + r"\b(?!:)", r["expr"]), (r["record"], later)
    text = " ".join(r["expr"] for r in links)
    for metric in ("neighbor_seen", "lldp_port_id_subtype", "ip_address_seen", "if_index_value",
                   "bgp_peer_admin_status", "bgp_peer_state", "intent_device_rank", "device_uptime", "interface_oper_status"):
        assert metric in text


def test_shared_segments_counted_by_neighbour_name():
    """A re-learned LLDP neighbour gets a new remIndex; counting entries made
    every such port look like a shared segment and dropped the link."""
    rules = yaml.safe_load((ROOT / "observability/prometheus/rules/recording.yml").read_text())
    lldp = next(r for g in rules["groups"] for r in g["rules"]
                if r.get("record") == "link:end:info" and r.get("labels", {}).get("kind") == "lldp")
    assert "group by (device, port, neighbor_name)" in lldp["expr"]


def test_link_rules_behave(tmp_path):
    """promtool unit test (observability/prometheus/tests/links.test.yml): a
    re-learned LLDP neighbour stays a link, tunnel traffic is read from the
    spoke end, a BGP session going down counts as a link down."""
    import shutil
    import subprocess
    if not shutil.which("docker"):
        pytest.skip("docker not available")
    version = re.search(r"^PROMETHEUS_VERSION=(\S+)", (ROOT / ".env.example").read_text(), re.M)
    image = f"prom/prometheus:{version.group(1)}" if version else "prom/prometheus"
    r = subprocess.run(["docker", "run", "--rm", "-v", f"{ROOT / 'observability/prometheus'}:/p:ro",
                        "--entrypoint", "promtool", image, "test", "rules", "/p/tests/links.test.yml"],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr


def test_flow_totals_count_each_window_once():
    """Flow bytes are a gauge per 60 s window. Each window must be stored once
    (Telegraf exports its timestamp) and totals must sum windows: a mean of the
    samples x minutes counted a lone burst (an OSPF refresh every 30 minutes)
    as if it lasted the whole window, about 30 times too much."""
    outputs = (ROOT / "observability/telegraf/conf.d/outputs.conf").read_text()
    flows = outputs[outputs.index('listen = ":9274"'):]
    assert 'namepass = ["netflow"]' in flows and "export_timestamp = true" in flows
    assert 'namedrop = ["netflow"]' in outputs[:outputs.index('listen = ":9274"')]
    assert "telegraf:9274" in (ROOT / "observability/prometheus/prometheus.yml").read_text()
    sources = [ROOT / "mcp/servers/prometheus.py",
               *sorted((ROOT / "observability/grafana/provisioning/dashboards").rglob("*.json"))]
    for path in sources:
        assert not re.search(r"avg_over_time\(netflow_", path.read_text()), path.name


def test_flow_totals_behave():
    """promtool unit test (observability/prometheus/tests/flows.test.yml): a lone
    burst counts once, a steady flow every minute, empty minutes as zero."""
    import shutil
    import subprocess
    if not shutil.which("docker"):
        pytest.skip("docker not available")
    version = re.search(r"^PROMETHEUS_VERSION=(\S+)", (ROOT / ".env.example").read_text(), re.M)
    image = f"prom/prometheus:{version.group(1)}" if version else "prom/prometheus"
    r = subprocess.run(["docker", "run", "--rm", "-v", f"{ROOT / 'observability/prometheus'}:/p:ro",
                        "--entrypoint", "promtool", image, "test", "rules", "/p/tests/flows.test.yml"],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr


# --- Alerts: every alert to both receivers; auto_investigate is Infrahub data, read by a platform ---------------
INVESTIGATE = [
    Device("router1", "ios_xe", "10.0.0.11", "hq", "core-wan", investigate=True, interfaces="Tu.*, Et0/1",
           protocols="bgp"),
    Device("router2", "ios_xe", "10.0.0.12", "branch-01", "branch-wan", investigate=True),
    Device("switch1", "ios_xe", "10.0.0.21", "hq", "access"),   # not set: off
]


def test_no_snmp_table_takes_the_hostname_tag(monkeypatch, tmp_path):
    """A table that inherits `hostname` (sysName) gets a second series whenever that one request times out alone: on
    2026-11-16 a recovered link stayed "down" in the copy and kept InterfaceDown re-arming. Tables are identified by
    the device and their own index tags; `hostname` stays on device_uptime, which the LLDP neighbour match reads."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    assert mod.main() == 0
    rendered = [f for f in tmp_path.iterdir() if f.suffix == ".conf"]
    assert rendered, "nothing rendered"
    for f in rendered + sorted((ROOT / "observability/telegraf/profiles").glob("*.tmpl")):
        assert 'inherit_tags = ["hostname"]' not in f.read_text(), f.name
    profile = (ROOT / "observability/telegraf/profiles/_interfaces.conf.tmpl").read_text()
    assert 'name = "hostname"' in profile and "is_tag = true" in profile, "device_uptime keeps hostname"


def test_every_alert_goes_to_both_receivers_whatever_the_device_says(monkeypatch, tmp_path):
    """Which alert matters to whom is the platform's policy since 2.0.0: auto_investigate stays in Infrahub as data,
    and routes nothing here."""
    mod = load_renderer(monkeypatch, INVESTIGATE, tmp_path)
    assert mod.main() == 0
    text = (tmp_path / "alertmanager.yml").read_text()
    config = yaml.safe_load(text)
    assert {r["name"] for r in config["receivers"]} == {"notify", "platform"}
    platform = config["route"]["routes"][0]
    assert (platform["receiver"], platform["continue"]) == ("platform", True)
    # The device's own syslog line (source=syslog) goes to the platforms at once, one group per link or neighbour.
    assert platform["routes"] == [{"matchers": ['source="syslog"'], "group_by": ["alertname", "device", "ifName", "peer",
                                                                                 "router_id"],
                                   "group_wait": "0s", "group_interval": "10s"}]
    assert "investigate" not in text and 'device="router1"' not in text
    assert text == mod.HEADER + (ROOT / "observability/alertmanager/alertmanager.yml.tmpl").read_text()


def test_the_config_never_holds_a_webhook_url(monkeypatch, tmp_path):
    """A URL may carry a shared secret: Alertmanager reads each from the file config-init writes. Nothing set up (no
    ALERT_WEBHOOK_URL, no platform): neither receiver has an integration, so nothing is sent at all. The own receiver
    used to post to Alertmanager's /-/ready, which answers 405: a failed delivery for every alert group."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    mod.main()
    config = yaml.safe_load((tmp_path / "alertmanager.yml").read_text())
    files = {r["name"]: r.get("webhook_configs") for r in config["receivers"]}
    assert files == {"notify": None, "platform": None}


PLATFORMS_FRAGMENT = """    webhook_configs:
      - url_file: /etc/alertmanager/platform-lab-url
        send_resolved: true
        http_config:
          authorization:
            credentials_file: /etc/alertmanager/platform-lab-token
"""


def test_a_render_keeps_the_platforms_webhooks(monkeypatch, tmp_path):
    """config-init writes the connected platforms' webhooks to alertmanager-platforms.yml; a render (auto-render runs
    on every change) must insert them exactly as config-init does, or alerts would stop reaching the platforms."""
    (tmp_path / "alertmanager-platforms.yml").write_text(PLATFORMS_FRAGMENT)
    (tmp_path / "alertmanager-notify.yml").write_text(
        "    webhook_configs:\n      - url_file: /etc/alertmanager/webhook-url\n        send_resolved: true\n")
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    mod.main()
    config = yaml.safe_load((tmp_path / "alertmanager.yml").read_text())
    notify = next(r for r in config["receivers"] if r["name"] == "notify")
    assert notify["webhook_configs"] == [{"url_file": "/etc/alertmanager/webhook-url", "send_resolved": True}]
    platform = next(r for r in config["receivers"] if r["name"] == "platform")
    assert platform["webhook_configs"] == [{"url_file": "/etc/alertmanager/platform-lab-url", "send_resolved": True,
                                            "http_config": {"authorization": {
                                                "credentials_file": "/etc/alertmanager/platform-lab-token"}}}]
    assert "alertmanager-platforms.yml" in os.listdir(tmp_path), "a render never removes config-init's file"


def config_init_script() -> str:
    """config-init's shell script, as compose runs it ($$ is compose's escape for $)."""
    compose = yaml.safe_load((ROOT / "compose/observability.yaml").read_text())
    return compose["services"]["config-init"]["command"][2].replace("$$", "$")


def run_config_init(tmp_path, env: dict):
    import shutil
    import subprocess
    if not shutil.which("docker"):
        pytest.skip("docker not available")
    out, generated = tmp_path / "out", tmp_path / "generated"
    out.mkdir(exist_ok=True)
    generated.mkdir(exist_ok=True)
    image = yaml.safe_load((ROOT / "compose/observability.yaml").read_text())["services"]["config-init"]["image"]
    args = ["docker", "run", "--rm", "-v", f"{ROOT / 'observability/alertmanager/alertmanager.yml.tmpl'}:/src/alertmanager.yml.tmpl:ro",
            "-v", f"{out}:/out", "-v", f"{generated}:/generated"]
    for key, value in env.items():
        args += ["-e", f"{key}={value}"]
    done = subprocess.run(args + [image, "sh", "-c", config_init_script()], capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stdout + done.stderr
    return out, generated, done.stdout


def test_config_init_writes_one_webhook_per_platform_with_its_token(tmp_path):
    secret = "t0ken-" + "x" * 30
    out, generated, log = run_config_init(tmp_path, {
        "PLATFORM_ALERT_WEBHOOKS": "lab=http://192.0.2.1:9100/alertmanager,staging=http://192.0.2.2:9100/alertmanager",
        "PLATFORM_ALERT_TOKENS": f"lab={secret}"})
    assert (out / "platform-lab-url").read_text() == "http://192.0.2.1:9100/alertmanager"
    assert (out / "platform-lab-token").read_text() == secret
    assert not (out / "platform-staging-token").exists()
    assert secret not in log, "a token is never printed"
    assert "no token: python3 install.py --platform-token staging" in log
    text = (generated / "alertmanager.yml").read_text()
    assert secret not in text and "192.0.2.1" not in text, "the config names files, never a URL or a token"
    platform = next(r for r in yaml.safe_load(text)["receivers"] if r["name"] == "platform")
    assert [w["url_file"] for w in platform["webhook_configs"]] == ["/etc/alertmanager/platform-lab-url",
                                                                   "/etc/alertmanager/platform-staging-url"]
    assert platform["webhook_configs"][0]["http_config"]["authorization"]["credentials_file"] == \
        "/etc/alertmanager/platform-lab-token"
    assert "http_config" not in platform["webhook_configs"][1]


def test_config_init_with_no_platform_sends_nothing_and_clears_old_files(tmp_path):
    """A platform removed from agenticops.yml: its URL and token files go at the next start, and so does its entry."""
    out, generated, _ = run_config_init(tmp_path, {"PLATFORM_ALERT_WEBHOOKS": "lab=http://192.0.2.1/a",
                                                   "PLATFORM_ALERT_TOKENS": "lab=" + "k" * 20})
    assert (out / "platform-lab-url").exists() and (out / "platform-lab-token").exists()
    out, generated, log = run_config_init(tmp_path, {})
    assert not any(f.name.startswith("platform-") for f in out.iterdir())
    platform = next(r for r in yaml.safe_load((generated / "alertmanager.yml").read_text())["receivers"]
                    if r["name"] == "platform")
    assert "webhook_configs" not in platform and "standalone" in log


def test_cubiqs_own_receiver_sends_only_when_its_url_is_set(tmp_path):
    """Empty: no webhook (a POST to /-/ready got 405, logged as a failure for every alert group). Set: one webhook,
    the URL in a file, never in the config or the script."""
    out, generated, log = run_config_init(tmp_path, {})
    notify = next(r for r in yaml.safe_load((generated / "alertmanager.yml").read_text())["receivers"]
                  if r["name"] == "notify")
    assert "webhook_configs" not in notify and not (out / "webhook-url").exists()
    url = "http://192.0.2.50/hook/s3cret-path"
    out, generated, log = run_config_init(tmp_path, {"ALERT_WEBHOOK_URL": url})
    text = (generated / "alertmanager.yml").read_text()
    notify = next(r for r in yaml.safe_load(text)["receivers"] if r["name"] == "notify")
    assert notify["webhook_configs"] == [{"url_file": "/etc/alertmanager/webhook-url", "send_resolved": True}]
    assert (out / "webhook-url").read_text() == url and url not in text and url not in log


def test_config_init_drops_a_platform_name_that_is_not_a_label(tmp_path):
    out, generated, log = run_config_init(tmp_path, {"PLATFORM_ALERT_WEBHOOKS": "../x=http://192.0.2.1/a"})
    assert "not valid" in log and not any(f.name.startswith("platform-") for f in out.iterdir())


def test_alertmanager_accepts_the_config_and_sends_every_alert_to_both(monkeypatch, tmp_path):
    """amtool, with the Alertmanager version the stack runs: the config is valid, and every alert — whatever its device
    or severity — reaches the platform and the stack's own receiver."""
    import shutil
    import subprocess
    if not shutil.which("docker"):
        pytest.skip("docker not available")
    mod = load_renderer(monkeypatch, INVESTIGATE, tmp_path)
    mod.main()
    (tmp_path / "webhook-url").write_text("http://192.0.2.50/hook")
    version = re.search(r"^ALERTMANAGER_VERSION=(\S+)", (ROOT / ".env.example").read_text(), re.M)
    image = f"prom/alertmanager:{version.group(1)}" if version else "prom/alertmanager:v0.28.1"
    run = ["docker", "run", "--rm", "-v", f"{tmp_path / 'alertmanager.yml'}:/etc/alertmanager-generated/alertmanager.yml:ro",
           "-v", f"{tmp_path / 'webhook-url'}:/etc/alertmanager/webhook-url:ro",
           "--entrypoint", "amtool", image]
    check = subprocess.run(run + ["check-config", "/etc/alertmanager-generated/alertmanager.yml"],
                           capture_output=True, text=True, timeout=180)
    assert check.returncode == 0, check.stdout + check.stderr
    for labels in (("alertname=InterfaceDown", "device=router1", "ifName=Tu2"),
                   ("alertname=BGPPeerDown", "device=router2", "severity=critical"),
                   ("alertname=InterfaceDown", "device=switch1", "ifName=Gi1"),
                   ("alertname=WANLatencyHigh", "device=router1")):
        r = subprocess.run(run + ["config", "routes", "test", "--config.file=/etc/alertmanager-generated/alertmanager.yml",
                                  *labels], capture_output=True, text=True, timeout=180)
        assert r.stdout.strip() == "platform,notify", f"{labels}: {r.stdout.strip()!r} {r.stderr[-300:]}"


def test_config_init_writes_the_url_files_and_the_config_every_start():
    """Nothing in Alertmanager's config is per install, so config-init writes it on every start: an upgrade's routing
    takes effect at the next make up, without a render."""
    compose = (ROOT / "compose/observability.yaml").read_text()
    assert "printf '%s' \"$$ALERT_WEBHOOK_URL\" > /out/webhook-url" in compose
    assert "${ALERT_WEBHOOK_URL" not in config_init_script(), "the URL is read at run time, never pasted by compose"
    assert "PLATFORM_ALERT_WEBHOOKS: ${PLATFORM_ALERT_WEBHOOKS:-}" in compose
    assert "PLATFORM_ALERT_TOKENS: ${PLATFORM_ALERT_TOKENS:-}" in compose
    assert "-e '/# NOTIFY_WEBHOOK/r /generated/alertmanager-notify.yml'" in compose
    assert "-e '/# PLATFORM_WEBHOOKS/r /generated/alertmanager-platforms.yml' /src/alertmanager.yml.tmpl" in compose
    assert "${PLATFORM_ALERT_TOKENS" not in config_init_script().replace("$PLATFORM_ALERT_TOKENS", ""), \
        "tokens are read from the environment at run time, never pasted into the script by compose"
    assert "if [ ! -e /generated/alertmanager.yml ]" not in compose
    assert "--config.file=/etc/alertmanager-generated/alertmanager.yml" in compose
    for name in ("compose/source-of-truth.yaml",):
        assert (ROOT / name).read_text().count("../observability/alertmanager:/alertmanager-src:ro") == 2


def test_no_volume_is_mounted_inside_another():
    """A mount under a read-only mount fails at container start ("make mountpoint …: read-only file system"): 1.1.0
    mounted Alertmanager's generated config inside its read-only /etc/alertmanager volume. Docker builds the
    mountpoint only when the container starts, so a config check never sees it."""
    for name in sorted((ROOT / "compose").glob("*.yaml")):
        services = (yaml.safe_load(name.read_text()) or {}).get("services", {})
        for service, spec in services.items():
            targets = [str(v).split(":")[1] for v in spec.get("volumes", []) if isinstance(v, str) and ":" in str(v)]
            for outer in targets:
                for inner in targets:
                    assert inner == outer or not inner.startswith(outer.rstrip("/") + "/"), \
                        f"{name.name} {service}: {inner} is mounted inside {outer}"


def test_ospf_neighbours_are_polled_where_the_platform_declares_ospf_mib(monkeypatch, tmp_path):
    """OSPF-MIB ospfNbrTable on IOS-XE (ospf: true in platforms.yml); a platform without the flag gets no table."""
    mod = load_renderer(monkeypatch, THREE, tmp_path)
    mod.main()
    ios = (tmp_path / "snmp-ios_xe.conf").read_text()
    table = ios.split('name = "ospf_neighbor"', 1)[1]
    for oid in ("1.3.6.1.2.1.14.10.1.1", "1.3.6.1.2.1.14.10.1.3", "1.3.6.1.2.1.14.10.1.6"):
        assert f'oid = "{oid}"' in table
    platforms = yaml.safe_load((ROOT / "platforms.yml").read_text())
    for platform in ("vrp", "routeros"):
        if not platforms[platform]["snmp"].get("ospf"):
            assert 'name = "ospf_neighbor"' not in (tmp_path / f"snmp-{platform}.conf").read_text()


def test_ospf_rules_behave():
    """promtool unit test (observability/prometheus/tests/ospf.test.yml): an adjacency not full, or gone from the
    table, alerts after 2 minutes; two-way is healthy."""
    import shutil
    import subprocess
    if not shutil.which("docker"):
        pytest.skip("docker not available")
    version = re.search(r"^PROMETHEUS_VERSION=(\S+)", (ROOT / ".env.example").read_text(), re.M)
    image = f"prom/prometheus:{version.group(1)}" if version else "prom/prometheus"
    r = subprocess.run(["docker", "run", "--rm", "-v", f"{ROOT / 'observability/prometheus'}:/p:ro",
                        "--entrypoint", "promtool", image, "test", "rules", "/p/tests/ospf.test.yml"],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr


def test_make_render_recreates_infrahub_server_when_platforms_yml_changed():
    """platforms.yml is a single-file bind mount: a checkout replaces the file and the container keeps the old one. 1.4.0's
    first render on a VM left out the OSPF poll that way."""
    makefile = (ROOT / "Makefile").read_text()
    render = makefile[makefile.index("\nrender:"):].split("\n\n", 1)[0]
    assert "cat /platforms.yml" in render and "cmp -s - platforms.yml" in render
    assert "--force-recreate --wait infrahub-server" in render
    assert "../platforms.yml:/platforms.yml:ro" in (ROOT / "compose/source-of-truth.yaml").read_text(), \
        "if platforms.yml is no longer a single-file mount, this check can go"
