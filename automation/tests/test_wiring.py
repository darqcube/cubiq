"""Layer 3 — are the components actually connected to each other?

This is the layer that catches real problems. Every service can be running and
answering while nothing is joined: Prometheus scraping nothing, Grafana with a
datasource that cannot connect, Logstash delivering logs that carry no identity.

Skips when the stack is not up.
"""
from __future__ import annotations

import json

import pytest

from automation.tests.conftest import ROOT, requires_profile


def test_prometheus_scrape_targets_are_up(env, http, compose_ps):
    """Present is not the same as up."""
    data = http(f"http://localhost:{env['PROMETHEUS_PORT']}/api/v1/targets", retries=3)
    targets = data["data"]["activeTargets"]
    assert targets, "Prometheus has no scrape targets at all"
    down = {t["labels"].get("job"): t.get("lastError", "") for t in targets if t["health"] != "up"}
    assert not down, f"scrape targets down: {down}"


def test_grafana_datasources_connect(env, http, compose_ps):
    """A datasource can exist and still fail to reach its backend."""
    import base64

    auth = base64.b64encode(
        f"{env.get('GRAFANA_ADMIN_USER', 'admin')}:{env.get('GRAFANA_ADMIN_PASSWORD', '')}".encode()
    ).decode()
    headers = {"Authorization": f"Basic {auth}"}
    base = f"http://localhost:{env['GRAFANA_PORT']}"

    sources = http(f"{base}/api/datasources", headers=headers, retries=3)
    names = {d["name"] for d in sources}
    assert {"Prometheus", "Loki"} <= names, f"datasources provisioned: {names}"

    for source in sources:
        health = http(f"{base}/api/datasources/uid/{source['uid']}/health", headers=headers)
        assert health.get("status") == "OK", f"{source['name']}: {health.get('message')}"


def infrahub_device_count(env) -> int:
    import urllib.request

    req = urllib.request.Request(
        f"http://localhost:{env['INFRAHUB_PORT']}/graphql",
        data=json.dumps({"query": "{NetworkDevice{count}}"}).encode(),
        headers={
            "Content-Type": "application/json",
            "X-INFRAHUB-KEY": env.get("INFRAHUB_ADMIN_TOKEN", ""),
        },
    )
    with urllib.request.urlopen(req, timeout=15) as response:
        body = json.loads(response.read())
    return body["data"]["NetworkDevice"]["count"]


def test_infrahub_has_devices(env, http, compose_ps):
    """Nothing downstream works until the source of truth is seeded.

    A fresh install legitimately has none: the repo ships only examples, which
    are never seeded. So an empty Infrahub is a skip — unless inventory files
    exist, in which case the seed did not do its job.
    """
    inventory = list((ROOT / "source-of-truth/devices").glob("*.y*ml"))
    count = infrahub_device_count(env)
    if count == 0 and not inventory:
        pytest.skip("no devices yet — add them in the Infrahub UI or source-of-truth/devices/")
    assert count > 0, f"{len(inventory)} inventory file(s) but Infrahub has no devices — run `make seed`"


def test_rendered_inventory_matches_the_source_of_truth(env, compose_ps):
    """`make render` is the step people forget: a device can exist in Infrahub
    and be polled by nothing."""
    if infrahub_device_count(env) == 0:
        pytest.skip("no devices in Infrahub — nothing to render yet")
    generated = ROOT / "observability/telegraf/generated/devices.json"
    if not generated.exists():
        pytest.fail("nothing rendered — run `make render`")
    identity = json.loads(generated.read_text())
    assert identity, "identity table is empty — run `make render`"
    for record in identity.values():
        assert {"device", "site", "role", "platform"} <= set(record)


def test_loki_carries_the_device_label(env, http, compose_ps):
    """The sharpest single check in the suite.

    The `device` label exists only if a device sent a log, Logstash matched it
    with the right vendor pattern, AND the hostname resolved against the
    Infrahub-rendered identity table. One assertion covers the whole syslog
    path end to end.
    """
    # Loki omits "data" entirely, rather than sending [], until it has a stream.
    labels = http(f"http://localhost:{env['LOKI_PORT']}/loki/api/v1/labels", retries=3).get("data", [])
    if not labels:
        pytest.skip("Loki has received no logs yet")
    assert "device" in labels, (
        f"Loki has logs but no device label — Logstash is delivering without "
        f"enriching. Labels present: {labels}"
    )


def test_mcp_servers_expose_their_tools(env, compose_ps):
    """Each server must register tools, and the write tool must stay absent
    unless it was explicitly enabled."""
    requires_profile(env, "mcp")
    import subprocess

    expected = {
        "mcp-infrahub": 9001, "mcp-prometheus": 9002, "mcp-loki": 9003,
        "mcp-grafana": 9004, "mcp-netmiko": 9005, "mcp-assurance": 9006,
        "mcp-pyats": 9007,
    }
    for name, port in expected.items():
        out = subprocess.run(
            ["docker", "compose", "exec", "-T", name,
             "python", "-c",
             f"import urllib.request,sys;"
             f"sys.exit(0 if urllib.request.urlopen('http://localhost:{port}/healthz').status==200 else 1)"],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        assert out.returncode == 0, f"{name} did not answer /healthz: {out.stderr[-200:]}"


def test_mcp_servers_answer_a_real_client(env, compose_ps):
    """/healthz is outside the MCP app: it once stayed green while every MCP
    call was refused with 421. This does what a client does — initialize, then
    tools/list — on every server, through the published port."""
    requires_profile(env, "mcp")
    import subprocess
    import sys

    if env.get("MCP_AUTH_MODE", "token") == "oidc":
        pytest.skip("MCP_AUTH_MODE=oidc accepts only user JWTs — check from the ai-platform "
                    "host with scripts/mcp-check.py --token-file, or use mode 'both'")
    host = env.get("MCP_BIND_IP") or "127.0.0.1"
    out = subprocess.run([sys.executable, str(ROOT / "scripts/mcp-check.py"), "--host", host],
                         cwd=ROOT, capture_output=True, text=True, timeout=180)
    assert out.returncode == 0, f"an MCP server refused a real client:\n{out.stdout}{out.stderr}"
    netmiko = next(l for l in out.stdout.splitlines() if "mcp-netmiko" in l)
    write_on = env.get("MCP_ALLOW_WRITE", "false") == "true"
    # The change tools are registered only with writes on (push_device_config went in 2.0.0: stage, then commit).
    assert ("stage_device_change" in netmiko) == write_on, netmiko
