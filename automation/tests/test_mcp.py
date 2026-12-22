"""MCP server tests — offline, against the built image.

These check the two properties that make the MCP layer safe to point an AI at:
no tool takes a raw query, and the tools that change device configuration are
absent unless explicitly enabled, and need the execute scope when they are.

Needs darqcube/mcp:local (docker compose build mcp-infrahub). No running stack.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVERS = ROOT / "mcp/servers"
IMAGE = "darqcube/mcp:local"

ALL = ["infrahub", "prometheus", "loki", "grafana", "netmiko", "assurance", "pyats"]

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="docker not available")


def _image_exists() -> bool:
    return subprocess.run(["docker", "image", "inspect", IMAGE],
                          capture_output=True).returncode == 0


def start(server: str, env: dict[str, str] | None = None) -> str:
    """Run one server briefly and return its startup line."""
    if not _image_exists():
        pytest.skip(f"{IMAGE} not built — run: docker compose build mcp-infrahub")
    cmd = ["docker", "run", "--rm", "-e", f"MCP_SERVER={server}", "-e", "PORT=9000",
           "-e", "MCP_AUTH_TOKEN=test", "-e", "GRAFANA_PASSWORD=x", "-e", "INFRAHUB_API_TOKEN=x"]
    for k, v in (env or {}).items():
        cmd += ["-e", f"{k}={v}"]
    cmd += [IMAGE, "timeout", "5", "python", "serve.py"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    return out.stdout + out.stderr


@pytest.mark.parametrize("server", ALL)
def test_server_starts_and_registers_tools(server):
    line = start(server)
    match = re.search(rf"mcp-{server} listening on :9000 with (\d+) tool", line)
    assert match, f"{server} did not start cleanly:\n{line[-800:]}"
    assert int(match.group(1)) > 0, f"{server} registered no tools"


def test_change_tools_are_absent_by_default():
    """The change tools must not be REGISTERED when writes are off — not merely
    refuse when called. A caller that cannot see them cannot invoke them."""
    count = lambda s: int(re.search(r"with (\d+) tool", s).group(1))
    # get_device_config, check_device_config, get_device_state
    assert count(start("netmiko")) == 3
    assert count(start("netmiko", {"MCP_ALLOW_WRITE": "false"})) == 3


def test_change_tools_appear_only_when_explicitly_enabled():
    """Stage, get, commit, rollback, withdraw — and no one-step push, in any mode."""
    on = start("netmiko", {"MCP_ALLOW_WRITE": "true"})
    assert int(re.search(r"with (\d+) tool", on).group(1)) == 8   # the 3 read tools and 5 change tools
    source = (SERVERS / "netmiko.py").read_text()
    assert "push_device_config" not in source


def test_no_change_tool_can_approve():
    """Approval is the connected platform's, never a tool here."""
    source = (SERVERS / "netmiko.py").read_text()
    tools = re.findall(r"@mcp\.tool\(\)\s+def (\w+)", source)
    assert not [t for t in tools if "approve" in t or "reject" in t], tools


def test_one_token_for_both_scopes_is_refused_at_start():
    out = start("netmiko", {"MCP_EXECUTE_TOKEN": "test"})
    assert "MCP_EXECUTE_TOKEN must differ from MCP_AUTH_TOKEN" in out


def test_execute_is_never_a_default_scope():
    platform = {"name": "lab", "issuer": "http://idp.example/r", "jwks_url": "http://idp.example/k",
                "default_scope": "execute"}
    out = start("netmiko", {"MCP_OIDC_PLATFORMS": json.dumps([platform])})
    assert "lab.default_scope must be read or none" in out


# --- static analysis of the tool surface ----------------------------------
# Cheap, and catches the mistake that matters most: a tool that takes a query
# string makes every other bound in the stack decorative.

FORBIDDEN_PARAMS = re.compile(
    r"def \w+\([^)]*\b(query|promql|logql|graphql|expr|command_string|cmd|sql)\s*:", re.S
)


@pytest.mark.parametrize("server", ALL)
def test_no_tool_accepts_a_raw_query(server):
    source = (SERVERS / f"{server}.py").read_text()
    # Only inspect functions decorated as tools.
    for block in source.split("@mcp.tool()")[1:]:
        signature = block[: block.index(":\n") + 2] if ":\n" in block else block[:400]
        assert not FORBIDDEN_PARAMS.search(signature), (
            f"{server}: a tool takes a raw query parameter —\n{signature.strip()[:200]}"
        )


@pytest.mark.parametrize("server", ALL)
def test_every_tool_has_a_docstring(server):
    """A tool with no docstring is unusable by a model: the description is the
    only thing it has to decide whether to call it."""
    source = (SERVERS / f"{server}.py").read_text()
    for block in source.split("@mcp.tool()")[1:]:
        head = block[:600]
        assert '"""' in head, f"{server}: a tool has no docstring:\n{head[:200]}"


def test_device_arguments_are_validated():
    """Device names reach a CLI command or a query selector, and they arrive
    from an AI platform rather than a person."""
    for server in ("netmiko", "assurance", "pyats", "prometheus", "loki", "infrahub"):
        source = (SERVERS / f"{server}.py").read_text()
        assert "identifier(" in source, f"{server}: no argument validation"


def test_infrahub_serves_the_service_model():
    """The AI platform's way into hosts, applications and services. Each tool
    takes one validated name (or none) and builds its query server-side."""
    source = (SERVERS / "infrahub.py").read_text()
    for tool in ("list_applications", "get_application", "get_host",
                 "get_site_services", "get_application_dependencies"):
        assert f"def {tool}(" in source, f"infrahub: {tool} missing"
    for arg in ("application", "host", "site"):
        assert f'identifier({arg}, "{arg}")' in source, f"infrahub: '{arg}' is not validated"



def test_get_host_points_a_router_name_to_get_device():
    """Small models reach for get_host with a router's name. The answer must
    say where it lives rather than a bare 'not found' they cannot act on."""
    if not _image_exists():
        pytest.skip(f"{IMAGE} not built — run: docker compose build mcp-infrahub")
    script = (
        "import json\n"
        "from servers import infrahub as i\n"
        "devices = {'b-south'}\n"
        "def fake(gql, variables=None):\n"
        "    if 'NetworkHost' in gql: return {'NetworkHost': {'edges': []}}\n"
        "    return {'NetworkDevice': {'count': int(variables['n'] in devices)}}\n"
        "i._query = fake\n"
        "import asyncio, inspect\n"
        "def call(name):\n"
        "    r = i.get_host(name)\n"
        "    return asyncio.run(r) if inspect.isawaitable(r) else r\n"
        "print(json.dumps([call('b-south'), call('srv-99')]))\n"
    )
    out = subprocess.run(
        ["docker", "run", "--rm", "-e", "INFRAHUB_API_TOKEN=x", "-e", "MCP_AUTH_TOKEN=test",
         IMAGE, "python", "-c", script], capture_output=True, text=True, timeout=120)
    import json
    lines = out.stdout.strip().splitlines()
    assert lines, out.stderr[-800:]
    router, missing = json.loads(lines[-1])
    assert router["found"] is False and "use get_device" in router["error"]
    assert missing == {"found": False, "host": "srv-99", "error": "not in the source of truth"}



def test_log_lines_carry_their_time_as_utc_text():
    """A small model cannot turn Unix seconds into a date: both log tools give each line's time as UTC text too,
    the same moment as its "time"."""
    if not _image_exists():
        pytest.skip(f"{IMAGE} not built — run: docker compose build mcp-infrahub")
    script = (
        "import json\n"
        "from servers import loki\n"
        "line = lambda s: [str(s * 1_000_000_000), 'x']\n"
        "result = {'data': {'result': [{'stream': {'device': 'switch1', 'severity': 'error'},\n"
        "                                'values': [line(1797779930), line(1798761599)]}]}}\n"
        "loki.api.get = lambda path, params=None: result\n"
        "import asyncio, inspect\n"
        "def call(tool, *args):\n"
        "    r = tool(*args)\n"
        "    return (asyncio.run(r) if inspect.isawaitable(r) else r)['logs']\n"
        "print(json.dumps([call(loki.search_device_logs, 'switch1'), call(loki.get_recent_errors)]))\n"
    )
    out = subprocess.run(["docker", "run", "--rm", "-e", "MCP_AUTH_TOKEN=test", IMAGE, "python", "-c", script],
                         capture_output=True, text=True, timeout=120)
    lines = out.stdout.strip().splitlines()
    assert lines, out.stderr[-800:]
    for logs in json.loads(lines[-1]):
        assert [(e["time"], e["time_utc"]) for e in logs] == [
            (1798761599, "2026-12-31 23:59:59 UTC"), (1797779930, "2026-12-20 15:18:50 UTC")]


def test_pyats_takes_features_not_commands():
    """mcp-pyats names a feature from the platform's allow-list; it never takes
    a Genie command or parser name, which would be a passthrough by another name."""
    source = (SERVERS / "pyats.py").read_text()
    assert 'identifier(feature, "feature")' in source
    assert not re.search(r"def \w+\([^)]*\b(command|parser)\s*:", source)


def test_every_change_tool_checks_the_execute_scope_first():
    """Registration is the first gate; the execute scope is the second, checked before the automation API is called."""
    source = (SERVERS / "netmiko.py").read_text()
    for tool in ("stage_device_change", "commit_device_change", "rollback_device_change", "withdraw_device_change"):
        body = source[source.index(f"def {tool}("):].split("\n    @mcp.tool()")[0]
        assert body.index('require_scope(ctx, "execute")') < body.index("_call("), tool


def test_silences_need_the_execute_scope_and_are_bounded():
    """Making or ending a silence: the execute scope first, before Alertmanager is called; one device, never a regex,
    for at most 7 days (a silence that outlives its reason hides the next real fault)."""
    source = (SERVERS / "prometheus.py").read_text()
    for tool in ("silence_device", "end_silence"):
        body = source[source.index(f"def {tool}("):].split("\n@mcp.tool()")[0]
        assert body.index('require_scope(ctx, "execute")') < body.index("alertmanager."), tool
    assert '"isRegex": False' in source and "SILENCE_MAX_HOURS = 7 * 24" in source
    assert "def list_silences(device: str" in source and "require_scope" not in source[
        source.index("def list_silences("):source.index("def silence_device(")], "reading needs read only"


def test_keep_alive_outlives_a_proxy_pool():
    """uvicorn's 5 s default closes idle connections a gateway still has
    pooled; the next request on one fails with "connection closed before
    message completed". Seen intermittently behind an ai-platform's gateway."""
    source = (ROOT / "mcp/common.py").read_text()
    match = re.search(r"KEEP_ALIVE_SECONDS = (\d+)", source)
    assert match and int(match.group(1)) > 60
    assert "timeout_keep_alive=KEEP_ALIVE_SECONDS" in source


def test_render_tool_is_absent_unless_graphs_are_enabled():
    """Like the write tool: off means not registered, and no image route."""
    count = lambda out: int(re.search(r"with (\d+) tool", out).group(1))
    assert count(start("grafana")) == 2
    # + render_interface_graph, render_link_comparison
    assert count(start("grafana", {"MCP_GRAPHS_ENABLED": "true"})) == 4
    source = (SERVERS / "grafana.py").read_text()
    assert 'PUBLIC_ROUTES = [Route("/g/{name}", _image, methods=["GET"])] if GRAPHS else []' in source


def test_render_tool_takes_no_dashboard_panel_or_query():
    source = (SERVERS / "grafana.py").read_text()
    for tool in ("render_interface_graph", "render_link_comparison"):
        sig = source[source.index(f"def {tool}("):].split(") -> dict:")[0]
        assert not re.search(r"\b(uid|panel|panel_id|dashboard|query|url)\s*:", sig), sig
    assert "interface_name(interface)" in source and 'identifier(device, "device")' in source
    assert 'identifier(link_a, "link_a")' in source and 'identifier(link_b, "link_b")' in source


def test_device_groups_are_read_with_their_devices_only():
    """list_device_groups and get_device's groups: Infrahub's standard groups only (the GraphQL fragment answers empty
    for its internal ones), and a group's members only where they are devices."""
    if not _image_exists():
        pytest.skip(f"{IMAGE} not built — run: docker compose build mcp-infrahub")
    script = (
        "import json\n"
        "from servers import infrahub as i\n"
        "def fake(gql, variables=None):\n"
        "    if gql.lstrip().startswith('{ CoreStandardGroup'):\n"
        "        return {'CoreStandardGroup': {'edges': [\n"
        "            {'node': {'name': 'west', 'description': 'West', 'members': {'edges': [\n"
        "                {'node': {'name': 'r2'}}, {'node': {}}, {'node': {'name': 'r1'}}]}}},\n"
        "            {'node': {'name': 'empty', 'description': None, 'members': {'edges': []}}}]}}\n"
        "    assert '... on CoreStandardGroup' in gql\n"
        "    return {'NetworkDevice': {'edges': [{'node': {'name': 'r1', 'tags': {'edges': []},\n"
        "        'member_of_groups': {'edges': [{'node': {'name': 'west'}}, {'node': {}}, {'node': {'name': 'core'}}]}}}]}}\n"
        "i._query = fake\n"
        "import asyncio, inspect\n"
        "def call(f, *a):\n"
        "    r = f(*a)\n"
        "    return asyncio.run(r) if inspect.isawaitable(r) else r\n"
        "print(json.dumps([call(i.list_device_groups), call(i.get_device, 'r1')]))\n"
    )
    out = subprocess.run(
        ["docker", "run", "--rm", "-e", "INFRAHUB_API_TOKEN=x", "-e", "MCP_AUTH_TOKEN=test",
         IMAGE, "python", "-c", script], capture_output=True, text=True, timeout=120)
    lines = out.stdout.strip().splitlines()
    assert lines, out.stderr[-800:]
    groups, device = json.loads(lines[-1])
    assert groups == {"count": 2, "groups": [{"name": "empty", "description": "", "devices": []},
                                             {"name": "west", "description": "West", "devices": ["r1", "r2"]}]}
    assert device["found"] is True and device["groups"] == ["core", "west"]
    assert "member_of_groups" not in device
