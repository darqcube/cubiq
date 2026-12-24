# Changelog

Versions are git tags `vMAJOR.MINOR.PATCH` on `main`, newest first here.

- **MAJOR**: something breaks for whoever deploys or calls Cubiq (an API, an MCP tool, a setting or the site file).
- **MINOR**: new features, backward compatible.
- **PATCH**: fixes only.

A platform that depends on a feature names the version it needs (for example: the execute scope needs 2.0.0 or later).

## 2.6.0 (2026-12-24)

**Tunnel overlays in the source of truth, and an intent copy that says when it was made.** Backward compatible with
2.5.0: two schema kinds and three series are added; nothing is removed. Run `make schema`, then `make render`.

### Features
- **Tunnel overlays in Infrahub.** `NetworkOverlay` (name, `purpose`: datacenter, disaster_recovery or other,
  `status`) and `NetworkOverlayEnd` (its overlay, a device, `tunnel_interface` and `source_port` as the device reports
  them, `side`: hub or spoke). Entered in the Infrahub UI; `make seed` has no section for them. MINOR.
- **`intent_overlay_end_present`**: one series per end of each active overlay (`device`, `ifName`, `source_port`,
  `overlay`, `side`, `purpose`), and the recording rule `overlay:end:up`, each end's tunnel state. An overlay with no hub
  end, an end missing a port, or one tunnel interface in two ends is a render warning, and the overlay is left out
  whole. MINOR.
- **`intent_render_timestamp_seconds`**: when the render ran. `intent.influx` is re-read every 30 s, so an old copy
  looked as current as a new one. MINOR.

## 2.5.0 (2026-12-23)

**The login audit writes its own answer, and the MCP servers come back after a reboot.** Backward compatible with
2.4.0: every field stays; three are added.

### Features
- **`audit_logins` returns `summary` and `notes`.** `summary` is the answer's first line, the totals in one sentence
  ("5 SSH logins on switch1 in 1h, 1 failed"); `notes` are its closing lines: an incomplete read, failed logins and
  changes not listed, and each quiet-mode or unreadable line quoted (at most 5, the rest counted). Empty when there is
  nothing to add. A model handed the three numbers once wrote "1 SSH logins" for 5, and often reported empty fields
  by name; now it copies sentences. Each `other` row says what it is (`kind`: "not a login" or "not a change"),
  so a VRP `display` command is never quoted as a finding. MINOR.
- **`audit_logins` returns `tables`:** the answer's tables in Markdown, from the rows it returns (failed logins,
  successful logins and changes for one device; logins per device and failed logins for the fleet), each log line
  quoted under its table, an empty table "none", and VRP's commands in their own column. A model building the tables
  from the rows once left a table's rows out; now it copies them. `summary`, `tables` and `notes` come first in the
  result. MINOR.

### Fixes
- **`make mcp-check` warns when the boot-time heal unit cannot heal** (`darqcube-mcp-heal.service`): not installed,
  not enabled, installed from another folder, or without a retry. A unit installed from a checkout that later moved
  failed at boot before it ran, and a reboot left every MCP server without its published port. A warning, never a
  failure: the unit runs the same check. PATCH.
- **The documented heal unit retries** (`Restart=on-failure`, up to 5 times in 10 minutes) when the host's address
  comes up later than its first try, and the guide says to install it again after moving the checkout
  ([troubleshooting](docs/how-to/troubleshooting.md#mcp-servers-refuse-connections-after-a-reboot)). PATCH.

### Upgrading from 2.4.0
1. `git fetch --tags && git checkout v2.5.0`, then `make mcp-apply` (the MCP image).
2. Check: `audit_logins` answers with `summary`, `tables` and `notes` (for example from your platform).
3. On the stack host, `make mcp-check`: a `warn  darqcube-mcp-heal.service …` line means the unit would not heal
   after a reboot. Install it again as the guide shows (as root, from the checkout's folder).

## 2.4.0 (2026-12-22)

**Who logged in, counted by code.** Backward compatible with 2.3.3: a connected platform needs nothing new unless it
uses `audit_logins`.

### Features
- **`audit_logins` on mcp-loki: an access review's numbers, counted by code.** For one device: the totals, every
  failed login with its reason, successful logins grouped by user and source address with their count and first and
  last time, and the configuration changes with their own user and address. For the fleet: logins and failed per
  device, and the failed logins only. Cisco IOS `SEC_LOGIN` and `CONFIG_I`, Huawei VRP `SSH_USER_LOGIN` and
  `CMDRECORD` (Huawei's fields from its documented format). Every page read, each line once, checked against the log
  store's count: `"complete": false` when a window holds more than one call reads. A model handed raw lines
  miscounted them. Read scope; mcp-loki now lists 4 tools. Guide: `docs/install/08-mcp.md`. MINOR.

### Upgrading from 2.3.3
1. `git fetch --tags && git checkout v2.4.0`, then `make mcp-apply` (the MCP image gains the tool).
2. Check: `make mcp-check` lists `audit_logins` on mcp-loki.

## 2.3.3 (2026-12-22)

**IOS traceback lines filed under their device, and host preparation that never restarts a running Docker.**
Fixes only; backward compatible with 2.3.2.

### Fixes
- **An IOS error's traceback and process lines are filed under their device.** IOS sends them as lines of their own
  (`<pri>seq: host: -Traceback= …`, `-Process= …`), with no timestamp or mnemonic; they fell to the catch-all, which
  keeps no hostname, and landed under `device="unparsed"`. A new pattern, `CISCO_CONTINUATION`, matches only those two
  prefixes, after `CISCO_SYSLOG`; the hostname is optional, so without `logging origin-id hostname` the line is matched
  by its source address. Samples and tests added. PATCH.
- **Host preparation never restarts Docker on a running host.** 2.3.1's step 5 wrote `/etc/docker/daemon.json` and
  restarted Docker wherever the file was missing, which stops every container on the host for a moment. It now sets
  the log limit only on a host with no container yet; on a running host, a host with its own file, or a Docker without
  `dockerd --validate`, it changes nothing and prints the steps for a maintenance window. PATCH.

### Upgrading from 2.3.2
1. `git fetch --tags && git checkout v2.3.3`, then `make restart SVC=logstash` (the pattern is read at start).
2. Check: `{device="unparsed"} |= "Traceback"` in Loki shows nothing new; the lines are under their devices.

## 2.3.2 (2026-12-22)

**Assurance only reads: its pyATS session no longer configures the device.** Fixes only; backward compatible
with 2.3.1. Check each device's console and vty lines after upgrading (step 3).

### Fixes
- **Assurance no longer configures the devices it checks.** pyATS's connection (unicon) entered configuration mode on
  every connect by default: `no logging console`, and `exec-timeout 0` on `line console 0` and `line vty 0 4`. With
  scheduled assurance that was every device, every interval, outside every change path: the device logged
  `%SYS-5-CONFIG_I` each time, and a site's own vty idle timeout was reset to none. The connection now sends no
  configuration commands (`init_config_commands=[]`); its exec commands (`term length 0`, `show version`) stay. A test
  checks the connection's arguments. PATCH.

### Upgrading from 2.3.1
1. `git fetch --tags && git checkout v2.3.2`, then `make restart SVC=automation`.
2. Check: after the next assurance run, `{device=~".+"} |= "CONFIG_I"` in Loki shows nothing new from it.
3. The lines unicon set stay in each device's running configuration until someone changes them: compare
   `logging console` and the `exec-timeout` under `line con 0` and `line vty 0 4` with the site's standard, and correct
   them through the change path if they differ.

## 2.3.1 (2026-12-22)

**Logstash's monitoring off and a limit on every container's log, so a quiet error loop can no longer fill the
disk.** Fixes only; backward compatible with 2.3.0.

### Fixes
- **Logstash: X-Pack monitoring off.** The stack runs no Elasticsearch; with monitoring on, Logstash's license checker
  retried one forever, two error lines each time (about 20,000 lines a minute), and Docker never rotated that log: one
  deployment's grew to 39 GB in four weeks. Syslog parsing and Loki were unaffected. A stack test checks the running
  container has `XPACK_MONITORING_ENABLED=false`. PATCH.
- **Host preparation caps every container's log at 1 GB.** `scripts/prepare-ubuntu.sh` step 5 writes
  `/etc/docker/daemon.json` (`json-file`, 200 MB × 5) where there is none, checks it with `dockerd --validate` and
  restarts Docker; a host's own file is never overwritten (without `log-opts` it warns and prints the keys). Guide:
  `docs/install/01-prerequisites.md`. PATCH.
- **`get_recent_errors` says its lines carry `time_utc`**, as `search_device_logs` already did: a model reads the
  description as the tool's. A test checks both tools' `time_utc` is the same moment as `time`. PATCH.

### Upgrading from 2.3.0
1. `git fetch --tags && git checkout v2.3.1`.
2. `make up`: the changed setting recreates `logstash` only. Check:
   `docker compose logs --since 2m logstash | grep -c licensechecker` prints `0`.
3. The MCP image: `docker compose build mcp-loki && make up` (only a description changed).
4. A host without a Docker log limit: `./scripts/prepare-ubuntu.sh` (step 5), then recreate the containers once
   (`docker compose up -d --force-recreate`). A host that already has `log-opts` needs nothing.

## 2.3.0 (2026-12-22)

**Compliance checks decided by code, alert handling per device, and a device change that stops at the line the device
refuses.** Backward compatible with 2.2.0: a connected platform needs nothing new unless it uses `check_device_config`
or the alert-handling attributes. 2.3.0-rc.1 to rc.3 were the lab's pre-releases; this release adds only the changelog.

### Features
- **`check_device_config` on mcp-netmiko: whether a configuration line is there, decided by code.** The caller sends
  checks (a section: `global`, `interface <name>` or `every <block prefix>`; a kind: `has`, `lacks`, `has_prefix`,
  `at_least`, `each_has`, `number_at_most`); each comes back `met`, `not_met` or `error` with the exact lines that
  decided it and their line numbers. Exact text, no regular expressions; a longer line is a different line; a missing
  section is an error, never a pass; run on the masked configuration. For compliance checks a model cannot be trusted
  to make by reading a whole configuration. Read scope; netmiko now lists 3 tools (8 with writes on). Guide:
  `docs/install/08-mcp.md`. MINOR.
- **How a platform handles a device's alerts: `alert_handling`, `alert_interfaces`, `alert_protocols`** on Device.
  Two questions: which faults count (the two lists; empty: every interface, every protocol) and who investigates one
  that counts (`auto`, `manual` or `off`; unset: the platform's default). Returned by `get_device` and `list_devices`;
  still routed nowhere by the stack. `auto_investigate` and its two lists are deprecated: a platform reads them only
  where `alert_handling` is unset; they leave the schema in the next MAJOR. Guide: `docs/how-to/auto-investigate.md`.
  MINOR.
- **`get_device_config` hides secret values.** An agent quotes its evidence, and a configuration's evidence includes
  password hashes, keys and community strings. Each password, secret, key, SNMP community and NHRP key value comes
  back as `<hidden>`, and `secrets_hidden` says how many; the keyword stays (`secret 9 <hidden>`), so how a password is
  stored can still be judged. BGP communities, tunnel keys and NHRP network ids are left alone. The change tools'
  digest check still uses the real configuration. MINOR.
- **Log lines carry a readable UTC time.** `search_device_logs` and `get_recent_errors` return `time_utc`
  (`2026-12-20 15:18:50 UTC`) beside `time` (Unix seconds), so an agent quotes the time instead of converting it.
  MINOR.

### Fixes
- **A line the device refuses stops the push.** Netmiko was called without an error pattern, so `% Invalid input`
  (or an `end` halfway down, after which every line failed) passed as a successful push. Each platform now declares
  `config_error` in `platforms.yml`; the push stops at the first match and is recorded as failed, naming the line and
  saying it may be partial. A platform without one is refused before the device is read (`NothingSent`, recorded as
  refused like a changed device). A custom `PLATFORMS_FILE` needs the key. PATCH.
- **A device that failed a task is tried again on the next request.** Nornir skips a host that failed a task, and
  the cached inventory kept that for up to `INVENTORY_CACHE_TTL` (60 s): after a refused push, the post-check and any
  call to that device within the minute failed with a bare `'device'` (a lab push test, 2026-12-22). Each request now
  recovers the device first; a task that ran on no host says so. PATCH.
- **A failed task's session is closed.** Nornir closes good hosts only by default, so a session whose task failed
  (a refused push line, a read that timed out) stayed open, and a failed read never reached its close at all. Every
  close now includes failed hosts, and the reads close in `finally`. PATCH.
- **Protected lines: `do reload` and `do write erase` are refused too.** `do` runs an exec command from configuration
  mode; the `reload` and `erase-configuration` rules matched only the bare commands. PATCH.
- **`check_device_config`: a bad check's error shows the check written right**, with the caller's own id, section
  and values where they are clear. A model wrote `kind` as an object (`{"has": {"line": …}}`) and could not
  correct it from "kind: one of …". PATCH.
- **OSPF: no alert for a neighbour caught before its first hello.** A poll that catches an OSPF neighbour before it
  has a router id reports it as `0.0.0.0` in state down, a series of its own beside the neighbour's real one. After a
  host's sleep, four routers' `0.0.0.0` rows stayed down for 2.5 minutes while the adjacency was full, and each raised
  `OSPFNeighborDown`. `ospf:neighbor:down` now ignores a down row while the same neighbour address has a full or
  two-way row (`tests/ospf.test.yml`, router4). PATCH.
- **Host keys: Infrahub's pins win over a stale learned key.** `make pin-host-keys` refused a device whose keys matched
  the ones pinned in Infrahub because pyATS's learned file still held its old key (after the devices were redeployed).
  A pinned device's sessions never read the learned file, so it now counts only for a device with no pins. PATCH.
- **Tests and ignores:** netmiko's tool counts (3, and 8 with writes on) and `stage_device_change` in the wiring test,
  stale since `check_device_config` and 2.0.0; `.gitignore` covers `.env.*` (keeping `.env.example`) and
  `agenticops.yml.*`, the backups an upgrade or a connected platform leaves beside them, which hold the same secrets.
  PATCH.

### Upgrading from 2.2.0
1. **`git fetch --tags && git checkout v2.3.0`.**
2. **The schema:** `make schema` adds `alert_handling`, `alert_interfaces` and `alert_protocols` to Device. Nothing is
   set by it: a device keeps `auto_investigate` until its platform sets `alert_handling`.
3. **Apply:** `python3 install.py --step 2` (it writes `CUBIQ_VERSION`), then `make up` and `make mcp-apply`
   (`check_device_config`, the hidden secrets and `time_utc` are in the MCP image).
4. **`platforms.yml` changed** (`config_error`): `make restart SVC=automation` and `make restart SVC=infrahub-server`.
   It is mounted as a single file, and a running container keeps the old copy.
5. **A custom `PLATFORMS_FILE`** needs `config_error` for each platform, or every push is refused with nothing sent
   (`docs/how-to/add-a-platform.md`).

## 2.2.0 (2026-11-21)

**Device groups from Infrahub, and a fault right after a silence never held back.** Backward compatible with
2.1.0: a connected platform needs nothing new unless it reads device groups (`list_device_groups`, a device's `groups`).

### Features
- **Device groups** from Infrahub's own standard groups: `make seed` writes a `groups:` file (`name`, `description`,
  `devices`; a group's device members become exactly the list, other members are left alone), and mcp-infrahub reads
  them: `list_device_groups` (each group and its devices) and a device's `groups` in `get_device`. Infrahub's
  internal groups are left out. A connected platform uses them for who owns which devices.
  [docs/administration/infrahub-guide.md](docs/administration/infrahub-guide.md)

### Fixes
- **A fault right after a silence is never held back.** Each syslog "down" is its own alert episode (label `episode`,
  resolved by its own "up" line). Alerts that cleared during a silence were never notified as resolved, so
  Alertmanager took the device's next identical alert for one it had notified and held it until its repeat interval
  (up to an hour) — the device unseen just after its maintenance. A new episode is a new alert, sent at once.
  [docs/install/06-grafana-alertmanager.md](docs/install/06-grafana-alertmanager.md)

### Upgrading from 2.1.0
1. **`git fetch --tags && git checkout v2.2.0`.**
2. **Apply:** `python3 install.py --step 2` (it writes `CUBIQ_VERSION` and keeps the platforms' alert tokens), then
   `make up` and `make mcp-apply` (the device-group tools on mcp-infrahub).
3. **The syslog episodes:** `docker compose restart logstash`. Its pipeline is bind-mounted, and `make up` keeps the
   running one.
4. **Optional, device groups:** write `source-of-truth/devices/groups.yml` (the example:
   `source-of-truth/devices/examples/groups.yml`), then `make seed`. Without it, `list_device_groups` lists Infrahub's
   own standard groups, if any.

## 2.1.0 (2026-11-20)

**Silences for maintenance, and every container in the host's time zone.** Backward compatible with 2.0.0: a connected
platform needs nothing new unless it silences a device (the execute scope, as for changes).

### Features
- **Silences at Alertmanager** (mcp-prometheus): `list_silences` (read), `silence_device` and `end_silence` (the
  execute scope, checked before Alertmanager is called). One device's alerts quiet for 1 to 168 hours, so no receiver
  is notified during maintenance; only by the `device` label, never a regex; the reason and who asked kept with it.
  `ALERTMANAGER_URL` (default `http://alertmanager:9093`). Tested inside the image against a recorder
  (`test_silences_mcp.py`). [docs/install/08-mcp.md](docs/install/08-mcp.md)
- A silence names who asked through a client by the client's name when its token carries no username (a service
  account's), never a bare id: "noc-manager via agenticops-control", not "… via 0efb837e-…" (seen in the lab).
- **Containers follow the host's time zone** instead of reading UTC: every service mounts the host's `/etc/localtime`
  and `/etc/timezone` read-only. Set the host's zone once (`timedatectl set-timezone`) and `make up`. Stored data, the
  APIs and the alert times stay UTC. Prometheus, Alertmanager, Loki and Telegraf always write UTC in their own logs, so
  **`make logs` now shows every service in the host's zone** (`make logs UTC=1` as written). `scripts/preflight.sh`
  checks the two files exist, and a test fails when a service lacks the mounts.
  [docs/administration/time-zone.md](docs/administration/time-zone.md)

### Upgrading from 2.0.0
1. **`git fetch --tags && git checkout v2.1.0`.**
2. **Optional, the host's time zone, once:** `sudo timedatectl set-timezone <Area/City>`. Without it the containers
   keep UTC, as before.
3. **Apply:** `python3 install.py --step 2` (it writes `CUBIQ_VERSION` and keeps the platforms' alert tokens), then
   `make up` (every service gains the time-zone mounts) and `make mcp-apply` (the silence tools).

## 2.0.0 (2026-11-19)

**The stack is now Cubiq**, and it **authenticates; it no longer decides policy.** Cubiq is complete standalone; a
platform (AgenticOps, or another of the same shape) connects through one optional file. Approval, change rights, change
windows, four eyes, management interfaces and alert routing are the connected platform's. Breaking: read
*Upgrading* before you move a 1.x install.

### Breaking
- **The connection is `agenticops.yml`** (optional, gitignored, beside `site.yml`; `agenticops.example.yml`):
  `platforms:`, one entry per connected platform by a name you choose (its identity provider, `default_scope` read or
  none, each client's scope: `clients: {id: read|execute}`, and its `alert_webhook`), and `overlay.services`. Absent:
  standalone. Several platforms at once (a production platform and its staging copy): a token's issuer picks the
  platform, whose keys check it and whose clients scope it; two platforms never share an issuer. It replaces `sites/ai-platform.yml` and
  `ai_platform.auth.issuer`, `jwks_url`, `audiences`, `agent_claim`, `ai_platform.alert_webhook_url`; `install.py --ai-platform`
  becomes `--agenticops`. `ai_platform.alert_profile` moves to `alerts.profile`. Publishing, graphs and the result cap
  stay in `site.yml`.
- **Scopes, not roles.** A caller has the `read` or the `execute` scope. Token mode has two secrets: `MCP_AUTH_TOKEN`
  (read) and the new `MCP_EXECUTE_TOKEN` (execute, generated; must differ). With an identity provider the token's client
  (`azp`) decides, from its platform's `clients`; any other valid token gets that platform's `default_scope` (read or
  none, never execute). A person's roles count for nothing. `MCP_OIDC_PLATFORMS` (JSON, written by `install.py`)
  replaces `MCP_OIDC_ISSUER`, `…_JWKS_URL`, `…_AUDIENCES`, `…_DEFAULT_SCOPE`, `…_CLIENT_SCOPES` and `MCP_AGENT_CLAIM`.
  The audit line names the platform and the scope; a change records the platform that staged it (`requester_platform`).
- **Changes: stage, then commit once.** `stage_device_change` reads the device's configuration and returns the
  fingerprint (lines, rollback and that configuration) and `already_present` (the dry run); nothing is sent.
  `commit_device_change(change_id, fingerprint, idempotency_key)` pushes once: a retry with the same key returns the
  first result, another key is refused (409), and a device whose configuration changed since the stage (comments,
  timestamps and `ntp clock-period` ignored) is refused before anything is sent. `rollback_device_change(change_id,
  idempotency_key)` once. Every change tool needs execute; `get_device_change` read. States: staged, committing,
  committed, withdrawn, failed.
- **Gone, to the connected platform:** the approvals path (`/changes…` on mcp-netmiko for people, the approvals
  audience), the change rights (`propose`, `approve`, `commit`, `commit any` roles), the windows, fresh sign-in, four
  eyes, management interfaces (`CHANGE_MANAGEMENT_INTERFACES`, the `management:` section of `protected.yml`),
  `WRITE_MODE=direct` with `push_device_config` and `POST /device/{name}/config`, `make config-put`, and the
  `ChangeWaitingForApproval` alert. `site.yml`'s `changes:` section and role keys stop the install, saying so.
- **Every alert to both receivers.** Alertmanager has `notify` (`ALERT_WEBHOOK_URL`, Cubiq's own) and `platform`
  (one webhook per connected platform, `PLATFORM_ALERT_WEBHOOKS`, from `agenticops.yml`), each sending that
  platform's token as `Authorization: Bearer` (`PLATFORM_ALERT_TOKENS`, set with `install.py --platform-token NAME` from
  standard input: never in YAML, never printed); with no platform connected the receiver has no webhook and sends
  nothing. The same for Cubiq's own receiver with `ALERT_WEBHOOK_URL` empty: no webhook (it used to post to
  Alertmanager's `/-/ready`, which answers 405, so every alert group logged a failed delivery), and the URL is read
  from config-init's environment, no longer pasted into its command. The `investigate` receiver and the routes built from `auto_investigate` are gone. The three `auto_investigate` attributes stay in Infrahub as data a platform reads.
  config-init writes Alertmanager's config from its template on every start.
- **`docs/how-to/approve-changes.md` is `run-changes.md`.**

### Features
- `make change-stage DEV=… FILE=…` and `make change-commit ID=… FP=…`: stage and commit from the Cubiq host.
- `scripts/ai-platform-connect.py` writes `agenticops.yml` (`--name`, `--client ID=SCOPE`, `--default-scope`;
  `--merge FILE` adds a platform to an existing file, keeping the others; an explicit `--jwks-host` always wins), and
  names where each 1.x option went.
- `docs/how-to/connect-an-ai-platform.md` is the guide for connecting AgenticOps directly, without Octelium.
- **Alerts in seconds from the device's own syslog line.** Logstash raises `InterfaceDown`, `BGPPeerDown` and
  `OSPFNeighborDown` the moment the router logs the link or neighbour down (`%LINEPROTO-5-UPDOWN`, `%BGP-5-ADJCHANGE`,
  `%OSPF-5-ADJCHG`; IOS and IOS-XE), with the polled alerts' labels plus `source=syslog`, straight to Alertmanager's
  API; the "up" line resolves it. Their own route sends them to the platforms with no group wait, one group per link
  or neighbour. Polling found a link down about 2¼ minutes after it happened (a poll every 30 s, then the rule's
  `for`): now about a second. The polled alerts stay as confirmation and backstop. Not alerted, as the polled rules:
  an interface an administrator shut, a BGP neighbour shut or deleted in the configuration. Interface names are
  shortened as SNMP's `ifName` (Ethernet0/1 -> Et0/1). `ALERTMANAGER_URL` (default `http://alertmanager:9093`).
- **`get_device_state` has views**: `view="bgp"` or `"ospf"` reads the device's neighbours live (about a second; a
  fixed read-only command per platform in `platforms.yml` `state_views`, IOS-XE first, never one a caller sends; no
  neighbours is an empty list, not an error). `"interfaces"` (the default) is unchanged. A platform verifies a
  syslog alert with it before acting, without waiting for the next poll.

### Fixes
- **No duplicate series when a device's name request times out.** Every SNMP table (interfaces, BGP, OSPF, IP SLA,
  LLDP, addresses) inherited the `hostname` tag (sysName); when that one request timed out while the tables came
  through, their rows arrived without it, a second series that kept its last value: a recovered link stayed "down"
  in the copy and kept `InterfaceDown` re-arming. Tables are identified by the device and their own index tags now;
  `hostname` stays on `device_uptime` (the LLDP neighbour match reads it). After upgrading, the table series start
  anew without `hostname` (the old ones age out in 5 minutes); queries never used it.

### Unchanged on purpose
- The name "Cubiq" is prose only: the compose project (`darqcube`), images, labels, volumes, metrics, env-var and tool
  names stay, so an upgrade keeps every container and its data. Grafana's folder is now shown as **Cubiq** (same
  dashboards, same uids; an empty **DarqCube** folder may remain and can be deleted).
- Protected lines (`reload`, `write erase`, removing a routing process, users and AAA) are still refused at staging.

### Upgrading from 1.5.x
1. **Close what is in flight:** no change may be waiting or approved (withdraw them). One left over is closed when the
   automation API starts ("closed by the move to 2.0.0"): stage it again.
2. **`git fetch --tags && git checkout v2.0.0`.** The repository is `darqcube/cubiq` on GitHub (the old URL redirects).
3. **Move the connection:** generate `agenticops.yml` on the platform's host (`scripts/ai-platform-connect.py …
   --client <control client>=execute`), copy it beside `site.yml`, and delete `sites/ai-platform.yml`.
4. **Edit `site.yml`:** remove the `changes:` section and the `ai_platform.auth` keys other than `mode`; move
   `ai_platform.alert_profile` to `alerts.profile`. `python3 install.py --step 2` names anything left.
5. **Apply:** `python3 install.py --step 2` (it also generates `MCP_EXECUTE_TOKEN`), then `make up` and `make mcp-apply`.
6. **The platform:** it must use the new change tools (fingerprint, idempotency key) and decide from every alert
   itself; AgenticOps 2.0.0 does. Device usernames, Infrahub data and metrics need nothing.

## 1.5.1 (2026-11-05)

### Fixes
- `make render` no longer deletes its Telegraf files before writing them again: a file written again is overwritten in
  place, and only what the run no longer writes is removed, at the end. Telegraf watches the directory and once reloaded
  while `intent.conf` was gone, dropping `intent_device_present` (and 1.5.0's `intent_link_present`) until it restarted.
  After upgrading from 1.5.0 with that symptom: `docker compose restart telegraf`, once.

## 1.5.0 (2026-11-05)

### Features
- **Cables in Infrahub**: a new `NetworkCable` node (two devices, their ports as the devices name them, a status),
  seeded from a `cables:` section like every other kind (`source-of-truth/devices/examples/cables.yml`). A port carries
  one cable at a time; `make seed` refuses a second.
- **`intent_link_present`**: `make render` writes one series per end of each active cable, beside
  `intent_device_present` (labels `device`, `ifName`, `neighbor`, `neighbor_port`, `cable`).
- **`cable:end:up`**: each intended cable end's state from its own port (1 up, 0 down or not reporting), with
  `network:cables_intended:count` and `network:cables_down:count`. Unlike LLDP's links it never ages out, and it covers
  ports with no LLDP neighbour.

### After upgrading
- `make schema`, add your cables (`cp source-of-truth/devices/examples/cables.yml source-of-truth/devices/`, edit),
  `make seed`, `make render`, and reload Prometheus's rules.

## 1.4.2 (2026-11-03)

### Fixes
- `OSPFNeighborDown` no longer fires when the router stops answering SNMP: an adjacency counts as gone only while the
  router still reports its interfaces. A 4-minute polling gap raised it for every adjacency at once; a silent router is
  `DeviceNotReporting`'s. The "OSPF sessions" table on Network Overview follows the same rule.

## 1.4.1 (2026-11-02)

### Fixes
- `make render` recreates infrahub-server first when `platforms.yml` changed since it started: the file is a single-file
  mount, so after `git checkout` of a release the container still read the old one, and the render silently left out
  what the release added (1.4.0's OSPF poll on the first VM that upgraded).

## 1.4.0 (2026-11-02)

### Features
- **OSPF adjacencies**: platforms with `ospf: true` (IOS-XE, verified) poll OSPF-MIB's neighbour table
  (`ospf_neighbor_state`, tags `neighbor`, `router_id`). `ospf:neighbor:down` counts an adjacency neither full nor
  two-way, or gone from the router's table in the last hour; **`OSPFNeighborDown`** fires after 2 minutes.
- **Network Overview**: "OSPF sessions down" and an "OSPF sessions" table (every adjacency, its state, worst first).
- **Auto-investigate**: `ospf` in a device's `auto_investigate_protocols` now routes `OSPFNeighborDown` to
  `investigate`.

### Changes
- A decided change's `ChangeWaitingForApproval` is reported resolved within about a minute (`group_interval: 1m` on its
  route), not at the 5-minute group interval.
- After upgrading: `make render` (the OSPF poll and the Alertmanager config), and reload Prometheus's rules.

## 1.3.0 (2026-11-02)

### Changes
- **`ChangeWaitingForApproval` is one alert per waiting change** (from `change_state`), labelled `change_id`, and
  Alertmanager groups it per change: a change that starts waiting while another waits is sent on its own within
  `group_wait`, instead of waiting for the first one's group. Its summary names the change. Before, one alert counted all
  waiting changes (`sum(changes{state="waiting"})`).

## 1.2.0 (2026-11-02)

### Features
- **`change_state{change_id, state}`** on the automation API's `/metrics`: each change staged in the last 24 hours with
  its current state (only the id and the state). A platform shows the person who asked for a change that it was approved
  without a sign-in to the approvals path. `docs/how-to/approve-changes.md`, "Following one change".
- **`--fresh-signin-claim auth_time|iat`** on `scripts/ai-platform-connect.py`: the overlay carries the sign-in claim, so
  re-applying it no longer puts `auth_time` back on a platform that needs `iat` (every approval was refused as not fresh).

## 1.1.1 (2026-11-02)

### Fixes
- Alertmanager did not start on 1.1.0: its generated config was mounted inside its read-only `/etc/alertmanager`
  volume. It is now mounted at `/etc/alertmanager-generated`; a test refuses any volume mounted inside another.

## 1.1.0 (2026-11-02)

### Features
- **Auto-investigate policy in Infrahub**: three Device attributes (`auto_investigate`, off by default;
  `auto_investigate_interfaces`, `ifName` patterns; `auto_investigate_protocols`) decide which alerts start an AI
  investigation. `make render` turns them into Alertmanager routes to a new `investigate` receiver and reloads
  Alertmanager; every other alert goes to `notify`. Both receivers use the one `ALERT_WEBHOOK_URL`; the body's
  `"receiver"` names the path. BGP is watched today; OSPF, IS-IS, EIGRP and RIP are accepted and reported as not
  watched yet. `docs/how-to/auto-investigate.md`.

### Changes
- Alertmanager reads its config from `observability/telegraf/generated/alertmanager.yml` (written by `make render`;
  config-init copies the template before the first render) and its webhook URL from a file (`url_file`), so the config
  never holds the URL. The receiver formerly named `default` is now `notify`.
- After upgrading: `make schema`, `make render`.

## 1.0.0 (2026-11-01)

The first versioned release: what a single-VM deployment offers an AI platform, with every device change approved by
a person.

### Features
- **Approved changes** (`WRITE_MODE=approved`, the default with writes on): an agent stages a change; a person with the
  approve right approves exactly that change on the approvals path (its own token audience, a sign-in under 5 minutes
  old, four eyes optional); it is committed once, within its window, with its fingerprint unchanged. Rollback once,
  within an hour. Rights (propose, approve, commit, commit any) are roles in the token. Protected lines are refused at
  staging. Every action is recorded with the person and the calling client. `docs/how-to/approve-changes.md`.
- **Learning that a change waits**: `changes{state}` on the automation API's `/metrics`, and the
  `ChangeWaitingForApproval` alert.
- **`CHANGE_FRESH_SIGNIN_CLAIM`** (`auth_time` or `iat`), for identity providers that record no `auth_time` on the
  password grant.
- `WRITE_MODE=direct` keeps the one-step `push_device_config` for platforms that need it.

### Security
- The automation API is published on loopback by default (`AUTOMATION_BIND_IP`): it has no authentication of its own,
  and its one-step push is refused in approved mode.

### Included from before 1.0.0
Source of truth (Infrahub), observability (Telegraf, Logstash, Prometheus, Loki, Alertmanager, Grafana), the automation
API with assurance rules, and seven MCP servers (inventory, metrics, logs, dashboards, device state and changes,
assurance, pyATS) for Cisco IOS-XE, Huawei VRP and MikroTik RouterOS. Earlier history is in `git log`.
