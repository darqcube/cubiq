# MCP servers

## What they do here

Expose the rest of the stack to an AI platform as bounded tools. Seven containers
from **one image**; `MCP_SERVER` picks the module, `PORT` picks the port.

**Optional by design.** Drop `mcp` from `COMPOSE_PROFILES` and nothing else
loses a feature — nothing in the stack depends on them.

| Server | Port | Backend | Tools |
|---|---|---|---|
| `mcp-infrahub` | 9001 | Infrahub | 9 |
| `mcp-prometheus` | 9002 | Prometheus (and Alertmanager's silences) | 8 |
| `mcp-loki` | 9003 | Loki | 4 |
| `mcp-grafana` | 9004 | Grafana | 2 (3 with graphs on) |
| `mcp-netmiko` | 9005 | automation API | 3 (8 with writes on) |
| `mcp-assurance` | 9006 | automation API | 4 |
| `mcp-pyats` | 9007 | automation API (pyATS/Genie) | 3 |

## Configuration

| Where | What |
|---|---|
| `mcp/common.py` | transport, auth, argument bounds |
| `mcp/servers/*.py` | one module per server |
| `mcp/serve.py` | entry point |
| `.env` → `MCP_AUTH_TOKEN` | shared bearer token, all seven: the **read** scope |
| `.env` → `MCP_EXECUTE_TOKEN` | shared bearer token with the **execute** scope (the change tools) |
| `.env` → `MCP_AUTH_MODE` | `token` (the shared tokens), `oidc` (each caller's own JWT), or `both` |
| `.env` → `MCP_OIDC_*` | the identity provider and each client's scope, from `agenticops.yml` |
| `.env` → `MCP_ALLOW_WRITE` | whether the change tools exist |
| `.env` → `MCP_BIND_IP` / `MCP_ALLOWED_HOSTS` | where the ports are published, and the Host headers answered |
| `.env` → `MCP_MAX_RESPONSE_BYTES` | cap on one tool result — lower it for small local models |

## This host only, unless published

All seven are reached over the Docker network (`http://mcp-prometheus:9002/mcp`)
and published on `MCP_BIND_IP`, which defaults to `127.0.0.1` — this host only.
An ai-platform on another machine needs them published on this host's network
address, and the servers told to answer to it: both come from
`ai_platform.publish` in `site.yml`; who may call comes from `agenticops.yml` —
[../how-to/connect-an-ai-platform.md](../how-to/connect-an-ai-platform.md).

The MCP SDK refuses any request whose `Host` header is not on the server's
allow-list, with **421**. Loopback and the compose names are always on it;
`MCP_ALLOWED_HOSTS` adds the published address.

## No passthrough tools

No tool takes a raw PromQL, LogQL, GraphQL or CLI string. Every query is
composed server-side from validated arguments.

This is not conservatism. One passthrough tool makes every other boundary in the
stack decorative, and it is very hard to remove once something depends on it. If
a question cannot be answered by the existing tools, add a **specific** tool for
it.

A test enforces this by inspecting every tool signature.

## Secrets never leave through a configuration

`get_device_config` on `mcp-netmiko` replaces every password, secret, key, SNMP
community and NHRP key value with `<hidden>` (`mcp/redact.py`), and says how many
in `secrets_hidden`. The keyword stays: `secret 9 <hidden>`, `password
irreversible-cipher <hidden>`, `snmp-server community <hidden> RO`, so whether a
password is hashed, or a community exists, can still be judged.

- **Why here, not in the AI platform:** an agent quotes its evidence, and a prompt
  asking it not to quote a hash does not hold every time. Masked at the source, a
  value cannot reach any agent, chat or log.
- **The automation API keeps the real configuration:** the change tools' digest
  check compares it.
- **Not masked:** BGP communities, tunnel keys and NHRP network ids: they are
  routing data that troubleshooting needs.
- **Tests:** `automation/tests/test_redact.py` (no stack needed).

## Whether a line is there: decided by code

`check_device_config` on `mcp-netmiko` answers the question a compliance check
asks most: is this exact line in this part of the configuration? A model reading
a whole configuration answers it badly: it takes `switchport port-security
maximum 2` for `switchport port-security`, and can quote a line the device does
not have. Here the caller writes the checks (from its own standard) and code
decides.

- **A check:** an `id` (the caller's, such as a rule id), a `section` and a
  `kind`. Sections: `global`, `interface <exact name>`, `every <block prefix>`
  (every `line vty` block; met only if each one meets it). Kinds: `has` (an exact
  line), `lacks` (no line starts with a prefix), `has_prefix`, `at_least` (a
  count), `each_has` (every line with a prefix has given words),
  `number_at_most` (the number after a prefix, with a default when absent).
- **The answer:** `met`, `not_met` or `error` for each check, with the exact lines
  that decided it and their line numbers, and the counts. A missing section or a
  check that cannot be read is an `error`, never a pass; a bad check does not
  stop the others; its note shows the check written right (with the caller's
  own values where they are clear), because a model corrects a check from the
  error it gets back. At most 100 checks a call, one configuration fetch.
- **Exact text only:** leading and trailing spaces ignored, case kept, a prefix
  matches whole words (`logging host` is not `logging hostname-format`). No
  regular expressions: a caller writes them wrong, a bad one can hang the server,
  and a reviewer cannot read them.
- **Not a passthrough:** a check is matched against text the server fetched;
  nothing a caller sends reaches the device.
- **On the masked configuration:** a check cannot confirm a secret value (a
  right guess and a wrong one both read `not_met`), and evidence never carries
  one.
- **Both IOS and VRP:** a header at the left margin and its indented lines;
  `!` and `#` are separators; an IOS banner's text is not configuration.
- **Read scope:** any authenticated caller, like `get_device_config`.
- **Tests:** `automation/tests/test_configcheck.py` (no stack needed).

## Who logged in: counted by code

`audit_logins` on `mcp-loki` answers an access review's questions: who logged in
over SSH, from where, how often, which logins failed, and which configuration
changes were made. A model handed a few hundred raw log lines miscounts them: it
groups some, misses others and takes one row's time for another's. Here code
reads every line and the model quotes the result.

- **With a device:** `logins` and `failed` (the totals), every failed login
  (newest first, with its user, source and reason), successful logins grouped by
  user and source address (`logins`, `first_utc`, `last_utc`), and the
  configuration changes, each with its own user and address. Every row keeps its
  log line, so a report can quote it.
- **Without a device (the fleet):** `logins` and `failed` per device
  (`by_device`) and the failed logins only: a fleet's day of logins, most of them
  automation, does not belong in one answer.
- **Lines, by vendor:** Cisco IOS `SEC_LOGIN` (`LOGIN_SUCCESS`, `LOGIN_FAILED`,
  written with `login on-success log` and `login on-failure log`) and `CONFIG_I`;
  Huawei VRP `SSH_USER_LOGIN` (`_FAIL`, `_FAIL_MULTI`) and `CMDRECORD`, leaving
  out commands that change nothing (`display`, `screen-length`, `system-view`,
  `quit`, `return`). The VRP fields follow Huawei's documented format: check them
  against a line from your own release.
- **The answer's sentences, written by code:** `summary` is the first line ("5 SSH
  logins on switch1 in 1h, 1 failed"; "No SSH login lines on switch1 in 1h") and
  `notes` the closing lines: an incomplete read, rows not listed, and each quiet-mode
  or unreadable line quoted (at most 5, the rest counted); empty when there is
  nothing to add. A model asked to put three numbers into a sentence miscopied one
  (5 logins written as 1); it copies the sentence instead.
- **The answer's tables, written by code:** `tables` is Markdown made from the rows
  returned: failed logins, successful logins and changes for one device, logins per
  device and failed logins for the fleet. Each log line is quoted under its table,
  an empty table reads "none", and VRP's commands get their own column. A model
  building tables from rows once left rows out; it copies them instead. `summary`,
  `tables` and `notes` come first in the result, in that order.
- **Nothing dropped without a word:** a field a line does not hold reads `not in
  the line`, never taken from another line; a known event that is not a login (an
  IOS quiet-mode line) is in `other`; a line it cannot read is in `unparsed`, raw.
- **Complete, or said so:** every page of lines is read, each line once, up to
  10,000 a term, and the lines read are checked against the log store's own
  count. `"complete": false` means the window held more: the totals then come
  from that count and the rows from the newest lines. At most 50 failed logins
  and 50 changes are returned; the rest are counted in `failed_logins_more` and
  `changes_more`.
- **Read scope:** any authenticated caller, like `search_device_logs`. Window at
  most 24h.
- **Tests:** `automation/tests/test_loginaudit.py` (no stack needed) and
  `automation/tests/test_loginaudit_mcp.py` (the MCP image, a fake log store).

## Log times an AI can quote

Every line from `mcp-loki` (`search_device_logs`, `get_recent_errors`) carries
`time` (Unix seconds, for sorting and arithmetic) and `time_utc` (`2026-12-20
15:18:50 UTC`, `mcp/logtime.py`). An agent quotes `time_utc` as given: a model
converting Unix seconds itself gets the hour or the date wrong often enough to
mislead an audit.

- **Tests:** `automation/tests/test_logtime.py` (no stack needed).

## The change tools

`stage_device_change`, `commit_device_change`, `rollback_device_change` and
`withdraw_device_change` on `mcp-netmiko` are the only tools that change
anything.

```bash
MCP_ALLOW_WRITE=false     # default — the tools are NOT REGISTERED
```

With the default they are absent from `tools/list` entirely. Not "present but
refuse" — absent, so a caller that does not know about them cannot discover
them. Turning automation loose on device configuration should be a deliberate
act, not a side effect of a container starting.

```bash
make writes-on            # MCP_ALLOW_WRITE=true, recreates mcp-netmiko
```

The second gate is the **execute scope**: the execute token, or a client
`agenticops.yml` gives execute. Every other caller is refused by every change
tool, whatever roles its token carries. A change is staged (nothing sent), then
committed once with its fingerprint and an idempotency key; the running config
is archived first, and the size is capped by `MAX_CONFIG_LINES`:
[../how-to/run-changes.md](../how-to/run-changes.md). The automation API
underneath has no authentication of its own, so it is published on loopback
only (`AUTOMATION_BIND_IP`).

**Device groups** (`mcp-infrahub`, read): `list_device_groups` lists Infrahub's
standard groups and the devices in each (made in Infrahub's UI, or by `make seed`
from a `groups:` file); `get_device` gives a device's own `groups`. A connected
platform uses them to know which team owns which devices. Infrahub's internal
groups are left out, and only devices are listed as members.

**Silences** (`mcp-prometheus`): `list_silences` (read) shows the silences in
force; `silence_device` quiets one device's alerts at Alertmanager for 1 to 168
hours, so no receiver is notified (maintenance), and `end_silence` ends one early.
Making or ending a silence needs the execute scope, checked before Alertmanager is
called. Only by the `device` label, never a regex; the reason and who asked are
kept with the silence. A connected platform decides who may ask (AgenticOps: an
incident resolved as Maintenance); Cubiq only that the caller holds execute.

## Verify

```bash
make mcp-check
```

A real client handshake against each server — initialize, then `tools/list` —
not just `/healthz`, which answers even when every MCP call is refused. With
writes off, netmiko lists 3 tools; with writes on, 8.

```bash
.venv/bin/python -m pytest automation/tests/test_mcp.py automation/tests/test_mcp_transport.py -v
```

## Problems

| Symptom | Cause |
|---|---|
| 401 on every call | missing or wrong bearer credential — the shared token in `token` mode, a valid JWT from the configured issuer in `oidc` mode (`docker compose logs mcp-netmiko` says why) |
| 421 Misdirected Request | the `Host` the client used is not allowed — set `ai_platform.publish` so `MCP_ALLOWED_HOSTS` names this host's address |
| 406 / stream errors | add `Accept: application/json, text/event-stream` |
| A server exits at start | `MCP_SERVER` is not one of the seven valid names, `MCP_AUTH_TOKEN` is empty, or `oidc` mode has no platform (`MCP_OIDC_PLATFORMS` empty: `agenticops.yml` `platforms:`, then `python3 install.py --step 2`) |
| `mcp-netmiko` / `mcp-pyats` tools fail | the automation container is down — they front its API |
| a change tool says the caller "needs execute" | the credential has the read scope: the read token, or a client not listed with `execute` in `agenticops.yml` — intended |
| the change tools missing | `MCP_ALLOW_WRITE` is not `true` (this is the default, and intended) |
