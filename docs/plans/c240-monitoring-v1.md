# C240 monitoring dashboard (v1)

**Status (2026-12-17):** installed and running, on the user's go. Grafana at
`https://10.40.0.167:3000` (self-signed TLS, login required). This document records the
design, the decisions and the rollback.

**Source of the files (since 2026-12-22):** the private repository
`tehroot/pdf-ingest-grafana-dashboards`. It holds the dashboards, the exporters, and the
Prometheus, Grafana and compose files. The host uses copies in `/srv/monitoring`. Do not
add dashboards or monitoring configuration to this repository, because it is public.

**Request (user):** "a quick and dirty companion dashboard for the C240, I want disk
performance, load, network traffic, all the pertinent stats ... can use grafana or
something ... doesn't need to be excessively heavy weight".

## 1. Stack choice

**node_exporter + Prometheus + Grafana, as one small Docker Compose project (`c240mon`),
with host networking.** Every listener is on `127.0.0.1`, except Grafana on the LAB address
(§6).

| Option | For | Against |
|---|---|---|
| **node_exporter + Prometheus + Grafana** (chosen) | Standard. The stock "Node Exporter Full" dashboard (grafana.com id 1860) shows CPU, memory, disks (IOPS, throughput, latency), network, ZFS ARC, temperatures. Prometheus can also scrape Qdrant's own `/metrics`. Each part is one container with a hard memory limit. Rollback is one `docker compose down`. | 3 containers instead of 1. |
| netdata | One service, auto-detects all, per-second data. | Its v2 local dashboard asks for a cloud sign-in; the Debian package UI is limited; telemetry must be turned off; harder to put a hard memory cap on its many plugins. No simple path for the Qdrant key. |

## 2. Data flow

```mermaid
flowchart LR
    subgraph host["C240 (host network)"]
        K["kernel: /proc, /sys<br/>diskstats, netdev, hwmon,<br/>/proc/spl/kstat/zfs"] --> NE["node_exporter<br/>127.0.0.1:9100<br/>limit 128 MB"]
        Q1["pdf-rag-qdrant<br/>127.0.0.1:6333/metrics"]
        Q2["pdf-rag-qdrant-pooled<br/>127.0.0.1:6335/metrics"]
        NE --> PR["Prometheus<br/>127.0.0.1:9090<br/>15 s scrape, 15 d retention<br/>limit 1 GB"]
        Q1 -->|"api-key: read-only key file"| PR
        Q2 -->|"api-key"| PR
        PR --> GF["Grafana<br/>10.40.0.167:3000 (HTTPS)<br/>limit 512 MB"]
        IP["optional: ipmitool timer<br/>fans, PSU, inlet temp<br/>textfile .prom"] -.-> NE
    end
    MAC["browser on the WORK VLAN<br/>https://10.40.0.167:3000"] -->|"existing VLAN rule + 1 host firewall rule"| GF
```

## 3. What the dashboard shows

| Item | Source | Notes |
|---|---|---|
| CPU load, per-core use, steal, iowait | node_exporter `cpu`, `loadavg` | 96 logical CPUs |
| Memory, swap | `meminfo` | swap use is a warning sign for Qdrant |
| ZFS ARC size, hit rate, L2ARC size and hit rate | `zfs` collector (arcstats) | read only |
| Disk IOPS, throughput, latency (await), utilisation per device | `diskstats` | tank mirrors (4 HDD), the L2ARC NVMe, the md127 NVMe mirror under `/srv/qdrant-pooled`, the boot SSD |
| ZFS pool and dataset I/O | `zfs` collector (objset counters) + the sum of the member disks | OpenZFS 2.3 has no pool-level I/O kstat; per-disk panels cover it |
| Network per interface | `netdev` | `eno2` = LAB (1 GbE), `eno1` = 10 GbE direct link to big-dumb, Docker bridge |
| Temperatures | `hwmon` | CPU (coretemp), NVMe, PCH; HDD temperatures and fans need IPMI or SMART (optional) |
| Qdrant | Qdrant `/metrics` on both instances | REST and gRPC request rates and p95 latency, memory, points per collection |
| Filesystems | `filesystem` | `/`, `/srv/qdrant-pooled`, tank datasets |

Dashboards: "C240 overview" (the home dashboard: CPU, memory, ZFS, disks, network,
temperatures, Qdrant) and the stock "Node Exporter Full".

## 4. Facts read from the host (2026-12-17, read only)

- Debian 13, Docker 29.9, compose plugin 5.6, cgroup v2, Docker data root on the boot SSD.
  282 GB RAM, 134 GB available.
- Ports 3000, 9090, 9100 were free.
- Egress from the LAB is an allowlist. Docker Hub answers; grafana.com, ghcr.io and quay.io
  do not. So the images come from Docker Hub (`prom/node-exporter`, `prom/prometheus`,
  `grafana/grafana`), and the dashboard JSON is fetched on a WORK machine and copied.
- Qdrant `/metrics` answers 401 without a key. Prometheus sends the **read-only** key from
  a root-made file (`http_headers` with `files`), made on the host from the stack's `.env`.
  The key never goes into a repo, a command line or a message.
- `lm-sensors`, `smartmontools`, `ipmitool` are installed. No node_exporter or netdata before.

## 5. Cost

| Part | Memory limit | CPU limit | Disk | Measured after start |
|---|---:|---:|---|---:|
| node_exporter | 128 MB | 0.5 | none | 14 MB |
| Prometheus | 1 GB | 1.0 | ≤ 5 GB (15 d or 5 GB retention), Docker volume | 42 MB, ~6,300 series |
| Grafana | 512 MB | 1.0 | ~50 MB volume | 275 MB |
| **Total** | **≤ 1.7 GB hard cap** | ≤ 2.5 cores | ≤ 5 GB | |

Scrape: 15 s for node_exporter, 30 s for Qdrant. Swap is not allowed (`memswap_limit` =
`mem_limit`).

## 6. Access

**User requirement (2026-12-17):** the URL must open from the WORK VLAN without the SSH
jump host.

```mermaid
flowchart LR
    MAC["browser on the WORK VLAN"] -->|"tcp 3000"| OPN["VLAN firewall<br/>an existing WORK → LAB rule<br/>already passes TCP 3000<br/>(no change)"]
    OPN --> NFT["C240 nftables input<br/>policy drop<br/>NEW: accept tcp 3000<br/>from the WORK subnet only"]
    NFT --> GF["Grafana on 10.40.0.167:3000<br/>HTTPS, login required"]
    GF --> PR["Prometheus 127.0.0.1:9090"]
    PR --> NE["node_exporter 127.0.0.1:9100"]
```

| Layer | Change |
|---|---|
| VLAN firewall | **none**: an existing WORK → LAB rule already passes TCP 3000 |
| C240 nftables `inet host_filter` | **one rule**: accept TCP 3000 from the WORK subnet, in the input chain after the other WORK rules. In the persistent file (backup first, `nft -c -f`, then `nft -f`; the file replaces only `inet host_filter`, so the Docker and libvirt tables stay) and at runtime. A ruleset export after the change. The user approved the exact rule text |
| Grafana | listens on the LAB address only (`10.40.0.167:3000`), not on `eno1` (the direct link to big-dumb). If the address is not up yet at boot, Docker restarts Grafana until it is |

- Why not Docker port publishing: a published port bypasses the host input chain. That
  avoids the nftables rule, but the exposure is then implicit. The explicit rule is
  auditable, and Prometheus and node_exporter stay on `127.0.0.1`.
- **TLS (user decision):** a self-signed certificate (EC P-256, 10 years, SAN = the LAB
  address), made on the host. Without TLS, the login password crosses the WORK VLAN in clear
  text. The browser shows a warning once until the certificate is trusted.
- **Login is required.** Devices other than the user's are also on the WORK VLAN. Anonymous
  access, sign-up, telemetry and update checks are off. The admin password is generated on
  the host into a root-only file; the user reads it once with sudo and can change it.
- Prometheus (9090) and node_exporter (9100) are not reachable from WORK.

## 7. Files on the host

The source is `tehroot/pdf-ingest-grafana-dashboards`, except for `secrets/` and `textfile/`,
which exist only on the host. This is the first installation. The jobs dashboard and the
job exporter came later, and the README of that repository describes them.

```
/srv/monitoring/
  compose.yml                       # 3 services, network_mode host, mem/cpu limits
  prometheus/prometheus.yml         # scrape jobs; key path only, no key
  grafana/provisioning/datasources/prometheus.yml
  grafana/provisioning/dashboards/dashboards.yml
  grafana/dashboards/c240-extras.json       # "C240 overview", the home dashboard
  grafana/dashboards/node-exporter-full.json
  textfile/                                 # for the optional IPMI/SMART timers
  secrets/                                  # Qdrant read key, Grafana admin password, TLS key + cert
```

The secret files are made on the host and never copied. Each is readable only by root and
the one container user that needs it (Prometheus: `nobody`; Grafana: uid 472).

## 8. Install (as done on 2026-12-17)

1. On a WORK machine: fetch the dashboard JSON; copy the folder to the host. (Now: clone the
   monitoring repository and copy its folders to the locations in its README.)
2. Host, as root: install the folder to `/srv/monitoring` (root-owned); make the secret files;
   `promtool check config`; `docker compose -p c240mon -f /srv/monitoring/compose.yml up -d`.
   A separate project name, so the `pdf-rag` project is never touched.
3. The image pull on the host failed: the Docker Hub CDN timed out through the LAB egress
   allowlist. Fallback used: `docker pull --platform linux/amd64` and `docker save` on a
   WORK machine, copy, `docker load` on the host, then `up -d --pull never`.
4. Host, as root: the nftables rule (§6).
5. Checks (all passed): the 4 Prometheus targets "up" (node, Prometheus, both Qdrant
   instances); memory far below the limits (§5); from WORK, `/api/health` 200, plain HTTP
   400, `/api/search` without login 401, 9090 not reachable, Qdrant 6333 unchanged; the
   `pdf-rag` containers unchanged.

## 9. Rollback

`docker compose -p c240mon -f /srv/monitoring/compose.yml down -v`, `rm -rf /srv/monitoring`,
`docker image rm` of the 3 images, and delete the nftables rule for port 3000 (in the file,
then `nft -f`; or restore the backup). No change to the pdf-rag compose project, Qdrant,
tank or the VLAN firewall.

## 10. Optional, later

| Item | How | Cost |
|---|---|---|
| Fans, PSU, inlet temperature | a systemd timer runs `ipmitool sdr` every 60 s into a node_exporter textfile | local IPMI only; no CIMC change |
| HDD SMART temperature and errors | smartctl_exporter or a textfile timer | read-only SMART queries |
| Per-container CPU and memory | cAdvisor (image not on Docker Hub: copy with `docker save`) | ~150 MB |

## 11. Not touched

tank data, `tank/qdrant-tq`, the Qdrant configuration and containers, the tank L2ARC
devices (read stats only), the md127 mirror (read stats only), the VLAN firewall. nftables
got only the one rule in §6.
