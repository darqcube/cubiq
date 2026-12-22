# VM prerequisites

## Sizing

| | Minimum | Comfortable |
|---|---|---|
| vCPU | 4 | 8 |
| RAM | 16 GB | 24 GB |
| Disk | 80 GB | 200 GB |

Where it goes: Neo4j takes a 2 GB heap plus 1 GB page cache, Prometheus grows
with retention and device count, Logstash runs a 512 MB JVM, and the automation
image is ~250 MB on disk.

Rough metric sizing: 50 devices × 30 interfaces × 8 metrics at 30s polling is
~1.5 GB/day. The 15-day default retention is therefore ~20 GB. Raise
`SNMP_INTERVAL` before raising the disk.

The installer's preflight **warns** below these figures but does not stop. Below
the minimum the install fails later and less clearly: the image builds fill the
disk, or Infrahub, Neo4j and Logstash are killed for memory at start.

### Growing the disk

Enlarging the virtual disk in the hypervisor does not enlarge the filesystem.
Ubuntu's installer also often gives the root volume only half of the disk. Check,
then grow the partition, the LVM volume and the filesystem in place:

```bash
df -h /                    # what the filesystem has
lsblk                      # what the disk has
sudo growpart /dev/<disk> <n>                          # e.g. /dev/nvme0n1 3 — the partition holding LVM
sudo pvresize /dev/<disk><partition>                   # e.g. /dev/nvme0n1p3
sudo lvextend -r -l +100%FREE /dev/ubuntu-vg/ubuntu-lv # -r grows the filesystem too
```

`growpart` is in `cloud-guest-utils`, present on Ubuntu Server.

## OS

Any Linux with a current Docker. Tested on Ubuntu 24.04. macOS works for
development via Docker Desktop or OrbStack, but syslog and flow need the
device-facing ports reachable from your network.

## Host packages

A fresh Ubuntu Server has almost none of these. `./scripts/prepare-ubuntu.sh`
installs this section and the next (Docker) in one go; by hand:

```bash
sudo apt update && sudo apt install -y git make jq python3-venv curl
```

| Package | Needed for | What happens without it |
|---|---|---|
| `git` | cloning and updating the repo | cannot get the code |
| `make` | every documented command | `make: command not found` on the first instruction you follow |
| `jq` | `make state`, `make check`, `make config-get`, `make snapshot`, `make config-parsed` | those commands print nothing and exit non-zero |
| `python3-venv` | `install.py` step 6 builds a venv for the test suite | the install completes but cannot verify itself — and it fails *after* the ~10 minute build |
| `curl` | the verification commands throughout these docs | `curl: command not found` |

`python3` itself ships with Ubuntu Server, but **`python3-venv` is a separate
package** — that catches people out more than anything else here.

`python3 install.py --check` verifies every one of these and changes nothing.

## Docker

```bash
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER"
# then log out and back in — group membership is read at login
# (newgrp docker does it without reconnecting, where that command exists)
```

Verify — **Compose must be v2.20 or newer**, because `compose.yaml` uses
`include:`:

```bash
docker version
docker compose version
```

## Ports

Defaults ship non-standard so the stack can coexist with something already
running. Device-facing ports are the ones that matter:

| Port | Proto | Direction | For |
|---|---|---|---|
| 1514 | TCP + UDP | device → VM | syslog |
| 12055 / 14739 | UDP | device → VM | NetFlow / IPFIX |
| 12056–12105 | UDP | device → VM | NetFlow, dedicated per device behind NAT (only if used) |
| 161 | UDP | VM → device | SNMP poll |
| 22 | TCP | VM → device | SSH |
| 57400 | TCP | VM → device | gNMI (Cisco only) |

Port 514 needs root on most Linux hosts, which is why 1514 is the default. To
use 514, set `SYSLOG_PORT=514` and either run Docker as root or grant the
capability.

The VM must be able to reach device management IPs on 161 and 22, and devices
must be able to reach the VM on the syslog and flow ports. Those are different
directions and often different firewall rules.

## Time

The host clock must be NTP-synchronised. Use a pool zone near the site — the
country zones at https://www.ntppool.org/zone list them:

```bash
sudo sed -i 's/^#\?NTP=.*/NTP=0.<cc>.pool.ntp.org 1.<cc>.pool.ntp.org 2.<cc>.pool.ntp.org 3.<cc>.pool.ntp.org/' \
  /etc/systemd/timesyncd.conf
sudo timedatectl set-ntp true && sudo systemctl restart systemd-timesyncd
timedatectl                 # expect: System clock synchronized: yes
```

Metrics and logs are correlated by timestamp. A VM with a drifting clock makes
a dashboard look wrong in ways that are hard to attribute.

The devices need NTP too, for a second reason: Logstash files a log line under
the device's own timestamp when it is plausible (see
[05-logstash.md](05-logstash.md)), and only a synchronised clock is.

### Start Docker only after the clock is synced

A VM can boot with the wrong time — VMware gives a guest the host's **local**
time at power-on, so a host five hours east of UTC boots its VM five hours
ahead — and NTP corrects it seconds later. Containers started in between stamp
data with the wrong time. Prometheus is the one that breaks: samples written
hours in the future make every later, correct sample `out of bounds`, and **all
metrics are rejected** until its data is wiped. The Telegraf scrape target shows
`down` with `out of bounds`; Grafana shows nothing.

Make Docker wait for the first NTP sync. `./scripts/prepare-ubuntu.sh` does this;
by hand:

```bash
sudo systemctl enable systemd-time-wait-sync.service     # chrony hosts: chrony-wait.service
sudo mkdir -p /etc/systemd/system/docker.service.d
printf '[Unit]\nAfter=time-sync.target\nWants=time-sync.target\n' \
  | sudo tee /etc/systemd/system/docker.service.d/wait-for-time.conf
sudo systemctl daemon-reload
systemctl show docker -p After | grep -o time-sync.target   # confirms it
```

If it has already happened, clear Prometheus's data — on a new install there is
nothing of value in it:

```bash
docker compose rm -sf prometheus
docker volume rm darqcube_prometheus-data     # <project>_prometheus-data
make up
```

> **Container-based VMs** (OrbStack machines, LXC) cannot set the clock —
> `systemd-timesyncd` refuses to start there by design, and the clock follows
> the host. Check `timedatectl` still says `synchronized: yes`; configure NTP
> on the host itself.

### Give every container's log a limit

Docker's default `json-file` driver never rotates a container's log: one that logs steadily grows until the disk is
full. Before Logstash's monitoring was turned off, its log reached 39 GB in four weeks on one deployment; Infrahub's
task manager logs about 2 GB in the same time. A cap of 200 MB × 5 files keeps at most 1 GB per container, and
`docker logs` still works.

`./scripts/prepare-ubuntu.sh` (step 5) sets it only on a host that runs no container yet: it writes
`/etc/docker/daemon.json`, checks it with `dockerd --validate` and restarts Docker. Anywhere else it changes nothing and
prints the steps instead: a host already running containers (restarting Docker stops them all for a moment, and
syslog and flow are lost meanwhile), a host with its own `daemon.json` (never overwritten), or a Docker without
`--validate`. On a running host, do it in a maintenance window. By hand, on a host without the file:

```bash
printf '{ "log-driver": "json-file", "log-opts": { "max-size": "200m", "max-file": "5" } }\n' \
  | sudo tee /etc/docker/daemon.json
sudo dockerd --validate --config-file=/etc/docker/daemon.json && sudo systemctl restart docker
```

The limit is fixed when a container is created. On a host already running the stack, recreate the containers once
(`docker compose up -d --force-recreate`; the old logs go with them), then check:

```bash
docker inspect -f '{{.HostConfig.LogConfig.Config}}' darqcube-logstash-1   # map[max-file:5 max-size:200m]
```

## Check

```bash
./scripts/preflight.sh
```
