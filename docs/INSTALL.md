# Install

Two ways. The installer does the whole thing; the manual path is the same steps
if you would rather run them yourself.

---

## 0. Prepare the host

Get the repo first — every command below runs from inside it:

```bash
git clone <this repo> && cd cubiq
```

**One command:** `./scripts/prepare-ubuntu.sh` does everything in this section
on Ubuntu or Debian — packages, Docker, the `docker` group, Docker waiting for
NTP, a size limit on every container's log — and skips what is already done. Then **log out, log back in, and `cd` into
the repo again.** The steps below are what it runs, for any other distribution or
if you would rather see each one.

A fresh Ubuntu Server has almost none of this. By hand:

```bash
sudo apt update && sudo apt install -y git make jq python3-venv curl
```

| | Why |
|---|---|
| `git` | clone and update the repo |
| `make` | every documented command — `make up`, `make seed`, `make render` |
| `jq` | `make state`, `make check`, `make config-get` format their output with it |
| `python3-venv` | **a separate package on Ubuntu.** `install.py` step 6 cannot create its test environment without it |
| `curl` | used by the docs' verification commands |

Then Docker, with the Compose v2 plugin:

```bash
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER"
# then log out and back in — group membership is read at login
# (newgrp docker does it without reconnecting, where that command exists)
docker compose version   # must be 2.20 or newer — compose.yaml uses `include:`
```

Start Docker only after the clock is synced — a VM that boots with a wrong clock
otherwise poisons Prometheus with future-dated samples
([why](install/01-prerequisites.md#start-docker-only-after-the-clock-is-synced)):

```bash
sudo systemctl enable systemd-time-wait-sync.service
sudo mkdir -p /etc/systemd/system/docker.service.d
printf '[Unit]\nAfter=time-sync.target\nWants=time-sync.target\n' \
  | sudo tee /etc/systemd/system/docker.service.d/wait-for-time.conf
sudo systemctl daemon-reload
```

Give every container's log a limit — Docker never rotates it by default
([why](install/01-prerequisites.md#give-every-containers-log-a-limit)). Only where `/etc/docker/daemon.json`
does not exist yet; otherwise add the two keys to it:

```bash
printf '{ "log-driver": "json-file", "log-opts": { "max-size": "200m", "max-file": "5" } }\n' \
  | sudo tee /etc/docker/daemon.json
sudo dockerd --validate --config-file=/etc/docker/daemon.json && sudo systemctl restart docker
```

And the kernel setting that decides whether syslog and flow survive:

```bash
sudo python3 install.py --fix-sysctl
```

> Devices push syslog and flow over **UDP**, which has no retransmit. Stock
> Ubuntu's socket buffer is 208 KiB against the 8 MiB the collectors request,
> and the kernel clamps the request **silently** — no error, no log line. This
> writes `/etc/sysctl.d/99-darqcube.conf` so it survives a reboot.

`install.py --check` verifies all of the above and changes nothing.

---

## 1. The short way

```bash
cd ~/cubiq    # after re-login you start in your home folder
cp site.example.yml site.yml && chmod 600 site.yml
${EDITOR:-nano} site.yml          # six required values — see "What to fill in"
python3 install.py
```

**Your devices** are not in `site.yml`. The repo ships no inventory, so a fresh
install starts with an empty Infrahub. Add them — before or after installing —
either in the Infrahub UI, or in YAML:

```bash
cp source-of-truth/devices/examples/*.yml source-of-truth/devices/
${EDITOR:-nano} source-of-truth/devices/sites.yml     # your sites and tags
${EDITOR:-nano} source-of-truth/devices/devices.yml   # your devices
make seed && make render                              # only if installed already
```

These files are yours and gitignored. The step-by-step, UI or YAML:
[administration/infrahub-guide.md](administration/infrahub-guide.md).
Rebuilding an existing deployment on a new VM — copying `.env` and the device
files — is [how-to/move-to-a-new-host.md](how-to/move-to-a-new-host.md).

Every command in this guide runs **from the repo folder**. A new login starts
in your home directory, where `python3 install.py` fails with
`can't open file '/home/<you>/install.py'` — `cd` into the repo first.

That is the whole installation. It runs seven steps and stops at the first one
that cannot succeed:

| | Step | Does |
|---|---|---|
| 1 | preflight | OS, Docker, Compose version, RAM, disk, ports, kernel UDP buffers |
| 2 | configure | creates `.env`, generates the secrets, prompts for the five values only you know |
| 3 | build | builds the Logstash and automation images |
| 4 | start | `docker compose up -d --wait` — blocks until every container is healthy |
| 5 | initialise | loads the Infrahub schema; seeds and renders any devices you have added — none on a fresh clone, which ships only examples |
| 6 | verify | creates a venv and runs pytest against the running stack |
| 7 | report | where everything is, and what to point your devices at |

Re-running is safe. Nothing that already holds a real value is overwritten, so
after fixing whatever it complained about you just run it again.

```bash
python3 install.py --check        # preflight only, changes nothing
python3 install.py --yes          # never prompt (fails instead of asking)
python3 install.py --skip-tests   # stop after step 5
python3 install.py --step 6       # run one step on its own
```

### Before you start

The installer builds and checks the stack. Four things are yours, because they
depend on your environment and nothing in the repository can do them for you:

| You provide | Why it is yours | Where it is covered |
|---|---|---|
| **A VM of the right size** | the preflight **warns** below the minimum but does not stop — the install then fails part-way (disk full, out of memory) | sizing below; [prerequisites](install/01-prerequisites.md#sizing) |
| **Ubuntu 22.04 or 24.04** | the only tested OS. `prepare-ubuntu.sh` and every command here use `apt`; on another Linux, translate the packages and Docker install yourself — untested | [prerequisites](install/01-prerequisites.md#host-packages) |
| **Network reachability, both directions** | devices must reach this VM (syslog, flow) **and** this VM must reach the devices (SNMP, SSH). Usually two firewall rules; the stack cannot open either, and a gap shows only as missing data | [devices/README.md — Reachability](devices/README.md#reachability--both-directions-and-they-are-different) |
| **The devices' own configuration** | SNMPv3 user, syslog destination, SSH account, NTP — on each device, matching `site.yml` | [devices/](devices/) |


- **Ubuntu Linux** (22.04 or 24.04), 8 vCPU / 24 GB RAM / 200 GB disk for the
  full 400-device ceiling. A lab of a dozen devices runs happily on 4 / 16 / 80.
  The preflight **warns** about less but carries on — and a VM below the minimum
  fails part-way through the build (disk full) or at start (out of memory).
  Resize it in the hypervisor first; growing the disk also needs a step inside
  Ubuntu — [prerequisites](install/01-prerequisites.md#growing-the-disk).
- **Docker Engine 24+** with the Compose v2.20+ plugin — `compose.yaml` uses
  `include:`. Install: `curl -fsSL https://get.docker.com | sh`
- **Kernel UDP buffers.** Devices push syslog and flow over UDP, and an
  undersized socket buffer drops datagrams with no error and no retransmit.
  The installer checks this and can fix it:

  ```bash
  sudo python3 install.py --fix-sysctl
  ```

  It writes `/etc/sysctl.d/99-darqcube.conf` so the setting survives a reboot.
  Stock Ubuntu ships `net.core.rmem_max = 212992`; the stack needs 8388608.

---

## 2. Fill out `site.yml`

One file describes one deployment. `install.py` reads it and generates `.env`;
**nothing else in the repository is touched**, so `git pull` stays clean and the
documentation you are reading never becomes customer-specific.

```bash
cp site.example.yml site.yml
chmod 600 site.yml
```

> **`site.yml` contains credentials.** It is gitignored, and `install.py`
> refuses to run if it has been committed anyway. Treat it as a credential:
> don't paste it into a ticket, and delete it when the engagement ends.

### What to fill in

Six are **required**: `site.collector_ip`, `devices.ssh_user`,
`devices.ssh_password`, `devices.snmpv3.auth`, `devices.snmpv3.priv`, and a
`site.name` you choose. Everything else has a working default.

| Field | What it is | Where to get it | If it's wrong |
|---|---|---|---|
| `site.name` | short name for this deployment | you choose — e.g. `acme-hq` | appears as a label on every metric |
| `site.collector_ip` | **this VM's routable IP** | `ip -4 addr show scope global` | **the most common mistake.** Devices send syslog and flow to an address nothing is listening on. Neither end reports an error — `install.py` checks the address is actually on this host |
| `site.device_subnets` | the management subnets your devices live on | the customer's network team | only used to sanity-check reachability; nothing is configured from it |
| `devices.ssh_user` / `ssh_password` | the account the stack uses to SSH to every device | create it on the devices first — see [devices/](devices/) | automation cannot fetch or push configuration |
| `devices.snmpv3.user` / `auth` / `priv` | SNMPv3 credentials | must match exactly what you set on the devices | no metrics at all; SNMP failures look like timeouts |
| `devices.gnmi_user` / `gnmi_password` | optional, Cisco IOS-XE only | leave blank unless using `telemetry_mode: gnmi` | — |
| `scale.expected_devices` | roughly how many devices this site polls | the customer's inventory | picks polling interval, SNMP shard size and concurrency for you — see below |
| `scale.metrics_retention` / `logs_retention` | how long to keep data | disk you have | ~105,000 series at 60s is about 4 GB per 15 days |
| `ports.standard` | `true` for the usual ports, `false` for the non-colliding set | whether anything else uses 3000/8000/514 on this host | port conflicts at startup; `syslog` on 514 also needs root |
| `alerts.webhook_url` | where alerts are delivered | optional | empty means alerts stay in the Alertmanager UI — no external dependency |
| `ai_platform.enabled` | run the seven MCP servers | optional | `false` removes no other feature |
| `ai_platform.publish` / `auth` | open MCP to an ai-platform on another machine, and how callers are checked | optional — normally generated on the ai-platform host by `scripts/ai-platform-connect.py` | off = MCP answers on this host only — [how-to/connect-an-ai-platform.md](how-to/connect-an-ai-platform.md) |
| `ai_platform.allow_write` | may an AI push configuration to devices (the owner's choice: an ai-platform overlay cannot set it; `make writes-on` / `writes-off` switch it on a running stack) | **leave `false` unless you mean it** | `true` registers the write tool; `false` means it does not exist to be called |
| `source_of_truth.auto_render` | re-render collectors automatically on Infrahub changes | optional, default `false` | `true` adds the `auto-render` profile; then `make auto-render` once — [how-to/auto-render.md](how-to/auto-render.md) |

### `expected_devices` does the tuning for you

It sets three things you would otherwise get right by reading
[scale.md](scale.md) and doing arithmetic:

| Devices | Polling | SNMP shard | Automation concurrency |
|---|---|---|---|
| up to 50 | 30s | 150 | 8 |
| up to 400 | 60s | 150 | 16 |
| over 400 | 120s | 200 | 24 — and it warns you, this is past the tested ceiling |

### Re-running is safe

`install.py` reads `site.yml` every time and regenerates `.env`, but **keeps the
nine secrets it already generated** — regenerating those would orphan the data
already in Neo4j and Postgres. Change a value in `site.yml`, re-run, and only
that value moves.

### If you would rather not use a site file

`install.py` prompts for the five values it cannot generate and puts the rest on
defaults. Fine for a one-off; the site file is better when you deploy more than
once, because it is also the record of what you deployed.

---

## 3. The manual way, if you prefer

Same steps, run yourself. Useful if you want to understand what the installer
is doing, or to do it piecemeal.

```bash
# 1. preflight
./scripts/preflight.sh

# 2. configure
./scripts/gen-secrets.sh          # .env with generated secrets
${EDITOR:-nano} .env              # fill in the five values above

# 3 + 4. build and start
make up                           # build + up -d --wait

# 5. initialise
make schema                       # load the Infrahub schema
cp source-of-truth/devices/examples/*.yml source-of-truth/devices/
${EDITOR:-nano} source-of-truth/devices/devices.yml   # your devices (gitignored)
make seed                         # devices.yml -> Infrahub
make render                       # Infrahub -> Telegraf and Logstash

# 6. verify
make test
```

**`make render` is the step people forget.** Without it a device exists in
Infrahub and is polled by nothing.

---

## 4. Then configure the devices

Each device needs an SSH user, SNMPv3, a syslog destination and flow export:

- [Cisco IOS-XE](devices/cisco-ios-xe.md)
- [Huawei VRP](devices/huawei-vrp.md)
- [MikroTik RouterOS](devices/mikrotik-routeros.md)

**The device's hostname must exactly match its `name` in `devices.yml`** — it
is the key that joins a log line to a metric to an Infrahub record.

```bash
make test-devices     # once devices are configured
```

Adding sites and devices — in the Infrahub UI or in YAML, reviewed on an
Infrahub branch before it reaches the collectors — and checking every stage
end to end: [administration/infrahub-guide.md](administration/infrahub-guide.md).
The web UIs and their ports: [architecture.md](architecture.md#web-uis-and-apis).

---

## 5. Verify end to end

The installer's step 6 proves the **stack** works. Once devices are configured,
prove the **path from devices to dashboards** — in this order, because each
stage depends on the one before:

```bash
make verify                     # services healthy, wired, devices in Infrahub, Loki has device labels
```

| Stage | Check | Pass |
|---|---|---|
| Inventory | `make verify` → "N device(s) in the source of truth" | your device count |
| Collector config | `ls observability/telegraf/generated/` | `snmp-*.conf`, `devices.json` |
| Metrics | Prometheus: `count by (device) (device_uptime)` and `count(interface_oper_status)` | every device; every interface |
| Logs | on a Cisco device `conf t` then `end`; Grafana → Explore → Loki: `{device="<name>"} \|= "%SYS-5-CONFIG_I"` | the line within seconds, with `site` and `role` |
| Automation | `make state DEV=<name>` and `make check DEV=<name>` | parsed state and rule results, not an error |
| Everything | `make test` | all pass — the Loki test passes rather than skips |

The full exercise, with what each failure means:
[administration/infrahub-guide.md — Verify end to end](administration/infrahub-guide.md#6-verify-end-to-end).

---

## Other ways to run it

| | |
|---|---|
| Containers on a Docker engine you already have — OrbStack, Docker Desktop — no VM, no `install.py` | [how-to/run-on-a-docker-engine.md](how-to/run-on-a-docker-engine.md) |
| Rebuild an existing deployment on a new host, keeping its settings and inventory | [how-to/move-to-a-new-host.md](how-to/move-to-a-new-host.md) |

---

## Scale

Sized and tested to **400 devices**. See [scale.md](scale.md) for the numbers,
what changes as you grow, and where the ceiling actually is.

Defaults in `.env.example` are the 400-device settings. For a small lab you can
drop `SNMP_INTERVAL` to `30s` for a livelier demo.

---

## Ports

Non-standard by default (Grafana 13000, Infrahub 18000, …) so the stack can run
alongside something already using the usual ones. To use standard ports, set
each to the value in its comment or delete the ports section of `.env` —
[how-to/change-ports.md](how-to/change-ports.md).

---

## Day to day

```bash
make help               # every command, with a one-line description
make install            # same as: python3 install.py
make preflight          # check the host without changing anything
make ps                 # what is running
make logs SVC=grafana   # follow one service
make restart SVC=telegraf   # restart one service after a config edit
make down               # stop, keep all data
make clean              # stop and DELETE all data and fetched configs (asks first)
```

If something is missing: [how-to/troubleshooting.md](how-to/troubleshooting.md).

## Component reference

| Component | Page |
|---|---|
| VM prerequisites, Docker | [install/01-prerequisites.md](install/01-prerequisites.md) |
| Infrahub — the source of truth | [install/02-infrahub.md](install/02-infrahub.md) |
| Telegraf — SNMP, gNMI, flow | [install/03-telegraf.md](install/03-telegraf.md) |
| Prometheus and Loki — storage | [install/04-prometheus-loki.md](install/04-prometheus-loki.md) |
| Logstash — syslog | [install/05-logstash.md](install/05-logstash.md) |
| Grafana and Alertmanager | [install/06-grafana-alertmanager.md](install/06-grafana-alertmanager.md) |
| Automation — Nornir, Netmiko, TextFSM, TTP | [install/07-automation.md](install/07-automation.md) |
| MCP servers | [install/08-mcp.md](install/08-mcp.md) |
