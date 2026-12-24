#!/usr/bin/env python3
"""Infrahub -> collector configuration.

This is the interconnect. It is why an SNMP metric and a syslog line from the
same device both arrive labelled with the same device/site/role: both Telegraf
and Logstash read the identity table this script writes.

Reads : Infrahub (active, via SDK) + platforms.yml + telegraf/profiles/*.tmpl
Writes: /generated/
    snmp-interfaces.conf   IF-MIB for the whole fleet (one input)
    snmp-<platform>.conf   CPU + memory, one input per platform
    gnmi.conf              devices with telemetry_mode=gnmi
    netflow-dedicated.conf one NetFlow listener per device with flow_port set
    intent.conf + intent.influx  one intent_device series per active device —
                           what SHOULD be reporting, so dashboards and alerts can
                           name a device that is in Infrahub but silent — one
                           intent_link series per end of each active cable, one
                           intent_overlay_end series per end of each active tunnel
                           overlay, and intent_render: when this render ran
    services-dst.json      server ip:port/proto -> application (flow requests)
    services-src.json      the same, keyed for flow replies
    netflow-applications.conf  the lookups that apply them — only when services exist
    devices.json           identity table for Telegraf processors.lookup
    devices.yml            the same table for the Logstash translate filter
    alertmanager.yml       Alertmanager's config, from its template (then Alertmanager
                           is reloaded): every alert to the stack's receiver and the platform's

Run with: make render   (after every `make seed` or Infrahub change)
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict

import yaml
from infrahub_sdk import Config, InfrahubClientSync

INFRAHUB_URL = os.environ.get("INFRAHUB_ADDRESS", "http://infrahub-server:8000")
TOKEN = os.environ.get("INFRAHUB_API_TOKEN") or os.environ.get("INFRAHUB_INITIAL_ADMIN_TOKEN")
BRANCH = os.environ.get("INFRAHUB_BRANCH", "main")

PLATFORMS_FILE = os.environ.get("PLATFORMS_FILE", "/platforms.yml")
PROFILE_DIR = os.environ.get("PROFILE_DIR", "/profiles")
OUT_DIR = os.environ.get("RENDER_OUT_DIR", "/generated")

# Agents per [[inputs.snmp]] instance. Each instance is its own gather loop, so
# sharding keeps one unreachable device from eating the whole fleet's poll
# window, and makes a Telegraf error line say WHICH group of devices is slow.
# 150 x 30 interfaces is a comfortable walk inside a 60s interval.
SHARD_SIZE = int(os.environ.get("SNMP_SHARD_SIZE", "150"))

# SNMPv3 security, per level. Telegraf takes sec_level once per [[inputs.snmp]],
# so each level gets its own inputs — a device polled at the wrong level is
# silently dropped by the agent and shows only as a timeout. The file suffix
# keeps authPriv (the default, and nearly every device) on the original names.
SECURITY = {
    "auth_priv": ("", [
        'sec_level = "authPriv"',
        'auth_protocol = "SHA"',
        'auth_password = "${SNMPV3_AUTH}"',
        'priv_protocol = "AES"',
        'priv_password = "${SNMPV3_PRIV}"',
    ]),
    # For images with no privacy support at all (Cisco L2 IOL rejects `priv`).
    # Never a fleet-wide fallback: it sends every poll unencrypted.
    "auth_no_priv": ("-authnopriv", [
        'sec_level = "authNoPriv"',
        'auth_protocol = "SHA"',
        'auth_password = "${SNMPV3_AUTH}"',
    ]),
}
DEFAULT_SECURITY = "auth_priv"

# Dedicated NetFlow listeners. Flow records normally resolve to a device by
# their source address. Behind NAT (a lab on a laptop, a remote site through a
# firewall) every exporter arrives from the same address, so a device with
# flow_port set gets its own listener, tagged with its name. The range is the
# one compose publishes; render warns about a port outside it rather than
# writing a listener no packet can reach.
FLOW_FIRST = os.environ.get("FLOW_DEDICATED_FIRST", "")
FLOW_LAST = os.environ.get("FLOW_DEDICATED_LAST", "")

# Flow -> application. Runs between conf.d/netflow.conf's converter (order 3,
# which makes protocol a tag) and its override (order 7, which drops the
# addresses). A request's server is its destination, a reply's its source;
# the reply table's tags are named reply_* so the request's labels win when a
# flow matches both, and anything unmatched becomes application="other".
GEN = "/etc/telegraf/telegraf.d/generated"
APPLICATION_PROCESSORS = f'''[[processors.lookup]]
  order = 4
  namepass = ["netflow"]
  files = ["{GEN}/services-dst.json"]
  format = "json"
  key = '{{{{.Field "dst"}}}}:{{{{.Field "dst_port"}}}}/{{{{.Tag "protocol"}}}}'

[[processors.lookup]]
  order = 5
  namepass = ["netflow"]
  files = ["{GEN}/services-src.json"]
  format = "json"
  key = '{{{{.Field "src"}}}}:{{{{.Field "src_port"}}}}/{{{{.Tag "protocol"}}}}'

[[processors.starlark]]
  order = 6
  namepass = ["netflow"]
  source = \'\'\'
def apply(metric):
    t = metric.tags
    t["application"] = t.get("application") or t.get("reply_application") or "other"
    t["criticality"] = t.get("criticality") or t.get("reply_criticality") or "none"
    t.pop("reply_application", None)
    t.pop("reply_criticality", None)
    return metric
\'\'\'
'''

# Alertmanager's config is its template: every alert goes to the stack's own receiver and to a connected platform's.
# Which alerts matter to whom is the platform's policy (2.0.0): the devices' auto_investigate attributes stay in
# Infrahub as data a platform may read, and no longer route anything here.
ALERTMANAGER_TEMPLATE = os.environ.get("ALERTMANAGER_TEMPLATE", "/alertmanager-src/alertmanager.yml.tmpl")
ALERTMANAGER_RELOAD_URL = os.environ.get("ALERTMANAGER_RELOAD_URL", "http://alertmanager:9093/-/reload")

HEADER = (
    "# GENERATED by render-inventory.py — DO NOT EDIT.\n"
    "# Your changes are lost on the next `make render`.\n"
    "# Edit platforms.yml, the templates in observability/telegraf/profiles/,\n"
    "# or the device in Infrahub instead.\n\n"
)


def _readable(path: str) -> None:
    """World-readable, explicitly.

    This runs as root inside infrahub-server, but Logstash reads the identity
    table as uid 1000. If a restrictive umask left the file 0600, Logstash's
    translate filter would fail to load it and every log line would arrive
    labelled `unknown` — with nothing reporting why.
    """
    os.chmod(path, 0o644)


# Each receiver's webhooks, written by config-init (they only name the URL and token files it writes): inserted
# after the marker line, exactly as config-init does, so a render never drops them. Empty: no integration.
RECEIVER_FRAGMENTS = {"# NOTIFY_WEBHOOK": "alertmanager-notify.yml", "# PLATFORM_WEBHOOKS": "alertmanager-platforms.yml"}


def render_alertmanager(template: str, fragments: dict[str, str] | None = None) -> str:
    """The template, marked as generated, with each receiver's webhooks (`fragments`: marker -> its text) inserted
    after its marker line."""
    fragments = {m: t for m, t in (fragments or {}).items() if t.strip()}
    out = []
    for line in template.splitlines(keepends=True):
        out.append(line)
        for marker, text in fragments.items():
            if marker in line:
                out.append(text if text.endswith("\n") else text + "\n")
    return HEADER + "".join(out)


def reload_alertmanager() -> str:
    """Ask Alertmanager to load the new config. It checks it first and keeps the old one if it is wrong."""
    if not ALERTMANAGER_RELOAD_URL:
        return ""
    try:
        urllib.request.urlopen(urllib.request.Request(ALERTMANAGER_RELOAD_URL, method="POST"), timeout=10).close()
        return ""
    except urllib.error.HTTPError as exc:
        return f"Alertmanager refused the new config ({exc.code}: {exc.read()[:200]!r}) — it keeps the previous one"
    except (urllib.error.URLError, OSError) as exc:
        return f"Alertmanager not reloaded ({exc}) — it loads the new config at its next start"


def ip_of(dev) -> str:
    """management_ip without the /prefix an IPHost attribute may carry."""
    ip = str(getattr(getattr(dev, "management_ip", None), "value", "") or "").strip()
    return ip.split("/")[0]


def security_of(dev) -> str:
    """The device's SNMPv3 level; the schema default when unset."""
    return getattr(getattr(dev, "snmp_security", None), "value", None) or DEFAULT_SECURITY


def target_of(dev) -> str:
    """The address to poll: management_host when set, else management_ip."""
    host = str(getattr(getattr(dev, "management_host", None), "value", "") or "").strip()
    return host or ip_of(dev)


def flow_port_of(dev) -> int | None:
    """The device's dedicated NetFlow port, or None when it shares the default one."""
    value = getattr(getattr(dev, "flow_port", None), "value", None)
    return int(value) if value not in (None, "") else None


def fetch_services(client) -> list:
    """Services with their host and application resolved. Optional in the
    schema: a deployment that models none — or an Infrahub without the kind —
    gets empty tables, and every flow stays application="other"."""
    try:
        return client.filters(kind="NetworkService", branch=BRANCH,
                              prefetch_relationships=True, populate_store=True)
    except Exception as exc:  # SchemaNotFoundError, or an older schema
        print(f"   (no services: {exc})", file=sys.stderr)
        return []


def fetch_cables(client) -> list:
    """Cables with both devices resolved. Optional like services: none modelled,
    or an Infrahub without the kind, means no intent_link series."""
    try:
        return client.filters(kind="NetworkCable", branch=BRANCH,
                              prefetch_relationships=True, populate_store=True)
    except Exception as exc:  # SchemaNotFoundError, or an older schema
        print(f"   (no cables: {exc})", file=sys.stderr)
        return []


def cable_ends(cables, rendered: set[str]) -> tuple[list[dict], list[str]]:
    """One record per end of each active cable, seen from that end's device.

    Both ends, so the series joins either device's interface metrics on
    (device, ifName). An end on a device that is not rendered (not active, or
    not pollable) is left out: nothing would ever report its port.
    """
    ends, warnings = [], []
    for cable in cables:
        name = cable.name.value
        if (getattr(cable.status, "value", "active") or "active") != "active":
            continue
        a = cable.a_device.peer if cable.a_device else None
        b = cable.b_device.peer if cable.b_device else None
        a_port, b_port = getattr(cable.a_port, "value", None), getattr(cable.b_port, "value", None)
        if a is None or b is None or not a_port or not b_port:
            warnings.append(f"cable {name}: a device or port is missing — not rendered")
            continue
        for (dev, port), (peer, peer_port) in (((a.name.value, a_port), (b.name.value, b_port)),
                                               ((b.name.value, b_port), (a.name.value, a_port))):
            if dev in rendered:
                ends.append({"device": dev, "ifName": port, "neighbor": peer, "neighbor_port": peer_port,
                             "cable": name})
    return ends, warnings


def fetch_overlay_ends(client) -> list:
    """Overlay ends with their overlay and device resolved. Optional like cables: none modelled,
    or an Infrahub without the kind, means no intent_overlay_end series."""
    try:
        return client.filters(kind="NetworkOverlayEnd", branch=BRANCH,
                              prefetch_relationships=True, populate_store=True)
    except Exception as exc:  # SchemaNotFoundError, or an older schema
        print(f"   (no overlays: {exc})", file=sys.stderr)
        return []


def overlay_ends(ends, rendered: set[str]) -> tuple[list[dict], list[str]]:
    """One record per end of each active overlay: the device's tunnel interface (ifName, so it joins
    the interface metrics), the port it is sourced from, hub or spoke, and the overlay's purpose.

    An overlay is rendered whole or not at all: one with no hub end, an end missing its device, tunnel
    interface or source port, or one tunnel interface in two ends is warned about and left out, so no
    consumer draws half an overlay. An end on a device that is not rendered is left out, with a warning.
    """
    by_overlay: dict[str, list] = defaultdict(list)
    purpose: dict[str, str] = {}
    for end in ends:
        overlay = end.overlay.peer if end.overlay else None
        if overlay is None:
            continue   # the schema requires one: an end without it is not part of any design
        name = overlay.name.value
        if (getattr(overlay.status, "value", "active") or "active") != "active":
            continue
        purpose[name] = getattr(overlay.purpose, "value", None) or "other"
        by_overlay[name].append(end)

    records, warnings = [], []
    for name in sorted(by_overlay):
        rows, problems = [], []
        for end in by_overlay[name]:
            device = end.device.peer.name.value if end.device else None
            tunnel = getattr(end.tunnel_interface, "value", None)
            source = getattr(end.source_port, "value", None)
            if not device or not tunnel or not source:
                problems.append(f"end {end.name.value} lacks a device, tunnel interface or source port")
                continue
            rows.append({"device": device, "ifName": tunnel, "source_port": source, "overlay": name,
                         "side": getattr(end.side, "value", None) or "spoke", "purpose": purpose[name]})
        if not any(r["side"] == "hub" for r in rows):
            problems.append("no hub end")
        keys = [(r["device"], r["ifName"]) for r in rows]
        problems += [f"{d} {i} is in two ends" for d, i in sorted({k for k in keys if keys.count(k) > 1})]
        if problems:
            warnings.append(f"overlay {name}: {'; '.join(problems)} — not rendered")
            continue
        for r in rows:
            if r["device"] in rendered:
                records.append(r)
            else:
                warnings.append(f"overlay {name}: {r['device']} is not rendered — its end {r['ifName']} left out")
    return records, warnings


def service_tables(services) -> tuple[dict, dict, list[str]]:
    """ip:port/proto -> {application, criticality}, once per flow direction.

    A request's server is its destination; a reply's server is its source.
    The reply table names its tags reply_* so a server-to-server flow that
    matches both keeps the request's labels (netflow.conf merges them).
    """
    dst, src, warnings = {}, {}, []
    for svc in services:
        name = svc.name.value
        host = svc.host.peer if svc.host else None
        app = svc.application.peer if svc.application else None
        if host is None or app is None:
            warnings.append(f"service {name}: host or application missing — not labelled")
            continue
        if (getattr(host.status, "value", "active") or "active") != "active":
            continue
        address = str(getattr(host.address, "value", "") or "").split("/")[0]
        if not address:
            warnings.append(f"service {name}: host {host.name.value} has no address — not labelled")
            continue
        key = f"{address}:{svc.port.value}/{svc.protocol.value or 'tcp'}"
        criticality = getattr(app.criticality, "value", None) or "medium"
        dst[key] = {"application": app.name.value, "criticality": criticality}
        src[key] = {"reply_application": app.name.value, "reply_criticality": criticality}
    return dst, src, warnings


def fetch_devices(client):
    """Active, monitored devices with their site relationship resolved.

    prefetch_relationships=True is REQUIRED: without it `dev.site.peer` raises
    NodeNotFoundError, because the SDK never loaded the peer into its store.
    """
    return client.filters(
        kind="NetworkDevice",
        branch=BRANCH,
        status__value="active",
        prefetch_relationships=True,
        populate_store=True,
    )


def resource_tables(platform: str, spec: dict) -> str:
    """Build the CPU and memory tables for one platform.

    Two separate tables because Prometheus sees <measurement>_<field>: the
    measurement `cpu` with field `usage` is what produces the metric name
    `cpu_usage`, identically on every vendor despite three different MIBs.

    Memory fields vary by what the vendor actually exposes (used/free, or
    used/total, or a ready-made percentage). The memory_kind tag records which,
    and Prometheus recording rules do the conversion — see rules/recording.yml.
    """
    lines = [
        '  [[inputs.snmp.table]]',
        '    name = "cpu"',
        '    index_as_tag = true',
        '',
        '    [[inputs.snmp.table.field]]',
        '      name = "usage"',
        f'      oid = "{spec["cpu"]["oid"]}"',
        '',
        '  [[inputs.snmp.table]]',
        '    name = "memory"',
        '    index_as_tag = true',
    ]
    mem = spec["memory"]
    for key in ("used", "free", "total"):
        if key in mem:
            lines += [
                '',
                '    [[inputs.snmp.table.field]]',
                f'      name = "{key}"',
                f'      oid = "{mem[key]}"',
            ]
    if spec.get("bgp"):
        # BGP4-MIB bgpPeerTable — standard, so one definition serves every
        # platform that sets `bgp: true`. One series per peer: bounded.
        # local_addr (the session's own address) places the session on an
        # interface — the network map draws tunnel links from it.
        # state 6 = established; admin_status 2 = start (configured up).
        lines += ['', '  [[inputs.snmp.table]]', '    name = "bgp_peer"']
        for name, oid, tag in (("peer", "1.3.6.1.2.1.15.3.1.7", True), ("state", "1.3.6.1.2.1.15.3.1.2", False),
                               ("admin_status", "1.3.6.1.2.1.15.3.1.3", False), ("remote_as", "1.3.6.1.2.1.15.3.1.9", False),
                               ("established_seconds", "1.3.6.1.2.1.15.3.1.16", False),
                               ("local_addr", "1.3.6.1.2.1.15.3.1.5", True)):
            lines += ['', '    [[inputs.snmp.table.field]]', f'      name = "{name}"', f'      oid = "{oid}"']
            if tag:
                lines.append('      is_tag = true')
    if spec.get("ospf"):
        # OSPF-MIB ospfNbrTable (RFC 1850, standard): one series per adjacency. neighbor is the neighbour's interface
        # address, router_id its OSPF router id. state: 1 down .. 4 twoWay .. 8 full. A dead adjacency is removed
        # from the table, so the rules also treat a neighbour seen in the last hour and gone now as down.
        lines += ['', '  [[inputs.snmp.table]]', '    name = "ospf_neighbor"']
        for name, oid, tag in (("neighbor", "1.3.6.1.2.1.14.10.1.1", True), ("router_id", "1.3.6.1.2.1.14.10.1.3", True),
                               ("state", "1.3.6.1.2.1.14.10.1.6", False)):
            lines += ['', '    [[inputs.snmp.table.field]]', f'      name = "{name}"', f'      oid = "{oid}"']
            if tag:
                lines.append('      is_tag = true')
    if spec.get("ipsla"):
        # CISCO-RTTMON-MIB: the latest result of every IP SLA operation the
        # device runs. index = operation id (always unique); tag = the probe's
        # name from `tag` in its config — label probes by it in dashboards.
        # rtt_type 1 = icmp-echo, 6 = tcp-connect; sense 1 = ok.
        lines += ['', '  [[inputs.snmp.table]]', '    name = "ipsla"', '    index_as_tag = true']
        for name, oid, tag in (("probe", "1.3.6.1.4.1.9.9.42.1.2.1.1.3", True),
                               ("rtt_type", "1.3.6.1.4.1.9.9.42.1.2.1.1.4", True),
                               ("rtt_ms", "1.3.6.1.4.1.9.9.42.1.2.10.1.1", False),
                               ("sense", "1.3.6.1.4.1.9.9.42.1.2.10.1.2", False)):
            lines += ['', '    [[inputs.snmp.table.field]]', f'      name = "{name}"', f'      oid = "{oid}"']
            if tag:
                lines.append('      is_tag = true')
    if spec.get("neighbors"):
        if spec["neighbors"] != "lldp":
            raise ValueError(f"{platform}: snmp.neighbors must be 'lldp' (got {spec['neighbors']!r})")
        # LLDP-MIB (standard): who is on the other end of each physical link.
        # lldpRemTable index = <timeMark>.<localPortNum>.<remIndex>; the local
        # port's name comes from lldpLocPortTable (its id is the ifName where
        # lldpLocPortIdSubtype is 5, interfaceName). neighbor_name is the
        # neighbour's sysName, matched to the `hostname` label of the device
        # that reports it. `seen` (lldpRemChassisIdSubtype) is only there
        # because a series needs a numeric field: its existence is the link.
        lines += ['', '  [[inputs.snmp.table]]', '    name = "neighbor"', '    index_as_tag = true']
        for name, oid, tag in (("neighbor_name", "1.0.8802.1.1.2.1.4.1.1.9", True),
                               ("neighbor_port", "1.0.8802.1.1.2.1.4.1.1.7", True),
                               ("seen", "1.0.8802.1.1.2.1.4.1.1.4", False)):
            lines += ['', '    [[inputs.snmp.table.field]]', f'      name = "{name}"', f'      oid = "{oid}"']
            if tag:
                lines.append('      is_tag = true')
        lines += ['', '  [[inputs.snmp.table]]', '    name = "lldp_port"', '    index_as_tag = true',
                  '', '    [[inputs.snmp.table.field]]', '      name = "ifName"',
                  '      oid = "1.0.8802.1.1.2.1.3.7.1.3"', '      is_tag = true',
                  '', '    [[inputs.snmp.table.field]]', '      name = "id_subtype"',
                  '      oid = "1.0.8802.1.1.2.1.3.7.1.2"']
        # Tunnels carry no LLDP, so the map takes overlay links from routing:
        # each BGP session's local address (bgp_peer local_addr) and the peer
        # address resolve to interfaces through ipAddrTable (IP -> ifIndex)
        # and ifIndex -> ifName.
        lines += ['', '  [[inputs.snmp.table]]', '    name = "ip_address"', '    index_as_tag = true',
                  '', '    [[inputs.snmp.table.field]]', '      name = "ifindex"',
                  '      oid = "1.3.6.1.2.1.4.20.1.2"', '      is_tag = true',
                  '', '    [[inputs.snmp.table.field]]', '      name = "seen"',
                  '      oid = "1.3.6.1.2.1.4.20.1.4"',
                  '', '  [[inputs.snmp.table]]', '    name = "if_index"', '    index_as_tag = true',
                  '', '    [[inputs.snmp.table.field]]', '      name = "ifName"',
                  '      oid = "1.3.6.1.2.1.31.1.1.1.1"', '      is_tag = true',
                  '', '    [[inputs.snmp.table.field]]', '      name = "value"',
                  '      oid = "1.3.6.1.2.1.2.2.1.1"']
    return "\n".join(lines)


def main() -> int:
    if not TOKEN:
        print("!! INFRAHUB_API_TOKEN not set", file=sys.stderr)
        return 2

    with open(PLATFORMS_FILE) as fh:
        platforms = yaml.safe_load(fh)

    client = InfrahubClientSync(address=INFRAHUB_URL, config=Config(api_token=TOKEN))
    devices = fetch_devices(client)

    if not devices:
        print("!! no active devices in Infrahub — nothing to render.", file=sys.stderr)
        print("   Add them in the Infrahub UI, or in source-of-truth/devices/*.yml then: make seed",
              file=sys.stderr)
        print("   (start from source-of-truth/devices/examples/)", file=sys.stderr)
        return 1

    os.makedirs(OUT_DIR, exist_ok=True)

    # Previous output that this run does not write again is removed at the
    # end. Without that, shrinking the fleet (or dropping a platform) leaves an
    # orphaned shard file behind and Telegraf keeps polling devices that are no
    # longer in the source of truth. Never removed up front: Telegraf watches
    # this directory, and a reload while a file was gone dropped that input
    # until Telegraf restarted (intent.conf, 2026-11-05).
    previous = [f for f in os.listdir(OUT_DIR)
                if f.startswith(("snmp-", "gnmi", "netflow-", "intent")) and f.endswith((".conf", ".influx"))]

    identity: dict[str, dict] = {}
    # Both keyed by SNMP security level first: one level per Telegraf input.
    by_platform: dict[tuple[str, str], list] = defaultdict(list)
    snmp_targets: dict[str, list] = defaultdict(list)
    gnmi_targets: list[str] = []
    intended: list[dict] = []
    tunnels: list[dict] = []
    flow_ports: dict[int, str] = {}
    warnings: list[str] = []

    for dev in devices:
        name = dev.name.value
        platform = dev.platform.value
        target = target_of(dev)
        site = dev.site.peer.name.value if dev.site.peer else "unknown"
        role = dev.role.value
        mode = getattr(dev.telemetry_mode, "value", "snmp") or "snmp"

        if platform not in platforms:
            warnings.append(f"{name}: platform '{platform}' has no entry in platforms.yml — skipped")
            continue
        if not target:
            warnings.append(f"{name}: no management_ip or management_host — skipped")
            continue

        # The identity table is keyed by the poll target AND the device name,
        # because Telegraf's SNMP metrics match on the agent address while
        # Logstash matches on the hostname a syslog line carries. When the
        # target is a DNS name, the IP is a key too: flow records match on
        # the exporter's source address, which is never a name.
        record = {"device": name, "site": site, "role": role, "platform": platform}
        identity[target] = record
        identity[name] = record
        if ip_of(dev):
            identity[ip_of(dev)] = record
        intended.append({**record, "telemetry": mode})

        # Before the telemetry branch: flow is independent of SNMP vs gNMI.
        port = flow_port_of(dev)
        if port is not None:
            if not getattr(getattr(dev, "flow_enabled", None), "value", False):
                warnings.append(f"{name}: flow_port {port} set but flow_enabled is false — listener not rendered")
            elif port in flow_ports:
                warnings.append(f"{name}: flow_port {port} already used by {flow_ports[port]} — listener not rendered")
            elif FLOW_FIRST and FLOW_LAST and not int(FLOW_FIRST) <= port <= int(FLOW_LAST):
                warnings.append(
                    f"{name}: flow_port {port} is outside the published range "
                    f"{FLOW_FIRST}-{FLOW_LAST} — no packet could reach it; listener not rendered"
                )
            else:
                flow_ports[port] = name

        if mode == "gnmi":
            if not platforms[platform].get("gnmi"):
                warnings.append(
                    f"{name}: telemetry_mode=gnmi but platform '{platform}' does not "
                    f"support gNMI — no metrics will be collected for this device"
                )
                continue
            port = platforms[platform].get("gnmi_port", 57400)
            gnmi_targets.append(f"{target}:{port}")
        else:
            level = security_of(dev)
            if level not in SECURITY:
                warnings.append(f"{name}: snmp_security '{level}' is not known to the renderer — skipped")
                continue
            snmp_targets[level].append(target)
            by_platform[(level, platform)].append(target)

    written: list[str] = []

    def write(filename: str, body: str):
        path = os.path.join(OUT_DIR, filename)
        with open(path, "w") as fh:
            fh.write(HEADER + body)
        _readable(path)
        written.append(filename)

    def agents(targets: list[str]) -> str:
        return ", ".join(f'"udp://{t}:161"' for t in sorted(targets))

    def shards(targets: list[str]) -> list[list[str]]:
        ordered = sorted(targets)
        return [ordered[i:i + SHARD_SIZE] for i in range(0, len(ordered), SHARD_SIZE)]

    def security(level: str) -> str:
        return "\n".join(f"  {line}" for line in SECURITY[level][1])

    # --- interfaces: IF-MIB is identical on every platform, so the fleet is
    # split by COUNT rather than by vendor — and by security level, since
    # each Telegraf input has one. Each shard is an independent gather loop.
    with open(os.path.join(PROFILE_DIR, "_interfaces.conf.tmpl")) as fh:
        tmpl = fh.read()
    for level, targets in sorted(snmp_targets.items()):
        groups = shards(targets)
        for n, group in enumerate(groups, 1):
            suffix = SECURITY[level][0] + ("" if len(groups) == 1 else f"-{n}")
            body = tmpl.replace("__AGENTS__", agents(group)).replace("__SECURITY__", security(level))
            write(f"snmp-interfaces{suffix}.conf", body)

    # --- cpu + memory: one input per platform ---------------------------
    with open(os.path.join(PROFILE_DIR, "_resources.conf.tmpl")) as fh:
        res_tmpl = fh.read()

    for (level, platform), targets in sorted(by_platform.items()):
        spec = platforms[platform]["snmp"]
        groups = shards(targets)
        for n, group in enumerate(groups, 1):
            suffix = SECURITY[level][0] + ("" if len(groups) == 1 else f"-{n}")
            body = (
                res_tmpl.replace("__AGENTS__", agents(group))
                .replace("__SECURITY__", security(level))
                .replace("__PLATFORM__", platform)
                .replace("__MEMORY_KIND__", spec["memory"]["kind"])
                .replace("__RESOURCE_TABLES__", resource_tables(platform, spec))
            )
            write(f"snmp-{platform}{suffix}.conf", body)

    # --- gNMI ------------------------------------------------------------
    if gnmi_targets:
        write(
            "gnmi.conf",
            "[[inputs.gnmi]]\n"
            f'  addresses = [{", ".join(chr(34) + t + chr(34) for t in sorted(gnmi_targets))}]\n'
            '  username = "${GNMI_USER}"\n'
            '  password = "${GNMI_PASSWORD}"\n'
            '  encoding = "proto"\n'
            '  redial = "10s"\n\n'
            "  [[inputs.gnmi.subscription]]\n"
            '    name = "interface"\n'
            '    origin = "openconfig"\n'
            '    path = "/interfaces/interface/state/counters"\n'
            '    subscription_mode = "sample"\n'
            '    sample_interval = "30s"\n',
        )

    # --- dedicated NetFlow listeners -------------------------------------
    # The flow_exporter tag is what processors.lookup keys on ahead of the
    # source address (conf.d/outputs.conf), so these records get the same
    # device/site/role labels as everything else.
    if flow_ports:
        blocks = []
        for port, name in sorted(flow_ports.items()):
            blocks.append(
                "[[inputs.netflow]]\n"
                f'  service_address = "udp://:{port}"\n'
                '  protocol = "netflow v9"\n'
                '  read_buffer_size = "8MiB"\n'
                "  [inputs.netflow.tags]\n"
                f'    flow_exporter = "{name}"\n'
            )
        write("netflow-dedicated.conf", "\n".join(blocks))

    # --- application tables for flow labelling ----------------------------
    # Tables first, then the processors that read them — and the processors
    # only when there is something to match. processors.lookup refuses to
    # start on a missing file, so the static conf.d never references these.
    services_dst, services_src, svc_warnings = service_tables(fetch_services(client))
    warnings.extend(svc_warnings)
    for filename, table in (("services-dst.json", services_dst), ("services-src.json", services_src)):
        path = os.path.join(OUT_DIR, filename)
        with open(path, "w") as fh:
            json.dump(table, fh, indent=2, sort_keys=True)
        _readable(path)
        written.append(filename)
    if services_dst:
        write("netflow-applications.conf", APPLICATION_PROCESSORS)

    # --- intent: what SHOULD be reporting ---------------------------------
    # The data file and the input that reads it are written together, so
    # conf.d never names a file that make render has not created yet.
    if intended:
        def esc(v: str) -> str:   # influx line protocol tag-value escaping
            return str(v).replace("\\", "\\\\").replace(",", "\\,").replace("=", "\\=").replace(" ", "\\ ")
        rendered = {r["device"] for r in intended}
        ends, cable_warnings = cable_ends(fetch_cables(client), rendered)
        warnings.extend(cable_warnings)
        tunnels, overlay_warnings = overlay_ends(fetch_overlay_ends(client), rendered)
        warnings.extend(overlay_warnings)
        path = os.path.join(OUT_DIR, "intent.influx")
        with open(path, "w") as fh:
            # rank: the device's position in name order. PromQL cannot compare
            # strings, and the link rules need it to keep each link once.
            for rank, rec in enumerate(sorted(intended, key=lambda r: r["device"])):
                tags = ",".join(f"{k}={esc(rec[k])}" for k in ("device", "site", "role", "platform", "telemetry"))
                fh.write(f"intent_device,{tags} present=1i,rank={rank}i\n")
            # intent_link_present: each cable end, from its own device's side.
            for rec in sorted(ends, key=lambda r: (r["device"], r["ifName"])):
                tags = ",".join(f"{k}={esc(rec[k])}" for k in ("device", "ifName", "neighbor", "neighbor_port", "cable"))
                fh.write(f"intent_link,{tags} present=1i\n")
            # intent_overlay_end_present: each end of each active overlay, on its own device.
            for rec in sorted(tunnels, key=lambda r: (r["overlay"], r["device"], r["ifName"])):
                tags = ",".join(f"{k}={esc(rec[k])}" for k in ("device", "ifName", "source_port", "overlay", "side",
                                                               "purpose"))
                fh.write(f"intent_overlay_end,{tags} present=1i\n")
            # When this copy of Infrahub was made: Telegraf re-reads this file every 30 s, so without it an old
            # copy would look as current as a new one.
            fh.write(f"intent_render timestamp_seconds={int(time.time())}i\n")
        _readable(path)
        written.append("intent.influx")
        write("intent.conf",
              "[[inputs.file]]\n"
              f'  files = ["/etc/telegraf/telegraf.d/generated/intent.influx"]\n'
              '  data_format = "influx"\n'
              # Well inside prometheus_client's 60 s expiration: at 60 s the
              # series raced its own expiry and flickered out of Prometheus.
              '  interval = "30s"\n')

    # --- identity table, in both formats ---------------------------------
    write_json = os.path.join(OUT_DIR, "devices.json")
    with open(write_json, "w") as fh:
        json.dump(identity, fh, indent=2, sort_keys=True)
    _readable(write_json)
    written.append("devices.json")

    # Logstash's translate filter wants a flat key -> value mapping, so the
    # record is flattened into one delimited string and split in the pipeline.
    flat = {k: f"{v['device']}|{v['site']}|{v['role']}|{v['platform']}" for k, v in identity.items()}
    with open(os.path.join(OUT_DIR, "devices.yml"), "w") as fh:
        yaml.safe_dump(flat, fh, default_flow_style=False, sort_keys=True)
    _readable(os.path.join(OUT_DIR, "devices.yml"))
    written.append("devices.yml")

    # --- Alertmanager: its template, reloaded --------------------------------
    if os.path.exists(ALERTMANAGER_TEMPLATE):
        with open(ALERTMANAGER_TEMPLATE) as fh:
            template = fh.read()
        path = os.path.join(OUT_DIR, "alertmanager.yml")
        fragments = {}
        for marker, name in RECEIVER_FRAGMENTS.items():
            fragment = os.path.join(OUT_DIR, name)
            fragments[marker] = open(fragment).read() if os.path.exists(fragment) else ""
        with open(path, "w") as fh:
            fh.write(render_alertmanager(template, fragments))
        _readable(path)
        written.append("alertmanager.yml")
        problem = reload_alertmanager()
        if problem:
            warnings.append(problem)
    else:
        warnings.append(f"no Alertmanager template at {ALERTMANAGER_TEMPLATE} — alertmanager.yml not rendered")

    for stale in set(previous) - set(written):
        os.remove(os.path.join(OUT_DIR, stale))

    # --- report -----------------------------------------------------------
    print(f"Rendered {len(devices)} device(s) from Infrahub into {OUT_DIR}:")
    for name in written:
        print(f"    {name}")
    print()
    for (level, platform), targets in sorted(by_platform.items()):
        n = len(shards(targets))
        extra = f" across {n} shards" if n > 1 else ""
        print(f"    snmp  {platform:10} {level:13} {len(targets)} device(s){extra}")
    if gnmi_targets:
        print(f"    gnmi  {'':10} {len(gnmi_targets)} device(s)")
    print("    alerts every alert to the stack's receiver and the connected platform's")
    if flow_ports:
        print(f"    flow  {'dedicated':10} {len(flow_ports)} listener(s)")
    if services_dst:
        apps = len({v["application"] for v in services_dst.values()})
        print(f"    flow  {'apps':10} {len(services_dst)} service endpoint(s), {apps} application(s)")
    if tunnels:
        print(f"    intent {'overlays':9} {len({t['overlay'] for t in tunnels})} overlay(s), {len(tunnels)} end(s)")

    if warnings:
        print("\n!! warnings:", file=sys.stderr)
        for warning in warnings:
            print(f"   {warning}", file=sys.stderr)

    print("\nTelegraf picks this up within 30s (--watch-config poll).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
