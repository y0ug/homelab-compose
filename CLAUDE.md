# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

Docker Compose homelab stack running on a single host. All services are defined in one `docker-compose.yml` and share a `.env` file for configuration.

## Commands

```bash
# Bring up all services
docker compose up -d

# Bring up a single service
docker compose up -d <service-name>

# Rebuild Caddy image (after changing Dockerfile.caddy or Caddyfile)
docker compose build caddy && docker compose up -d caddy

# View logs
docker compose logs -f <service-name>

# Restart a service
docker compose restart <service-name>
```

## Architecture

**Networking:** Three Docker networks — `proxy` (shared by nearly all services, Caddy routes to them), `monitoring` (Prom/Grafana/Loki/etc. talk to each other here; only Prometheus and Grafana are also attached to `proxy`), and `unifi-internal` (isolated MongoDB for UniFi). qBittorrent uses `network_mode: "service:gluetun"` so all its traffic goes through the VPN; Gluetun exposes qBittorrent's web UI port and has a `qbittorrent` network alias on the `proxy` network so Caddy can reach it. Samba runs with `network_mode: host` to serve SMB directly. Because `compose.monitoring.yml` and `compose.notifications.yml` reference `proxy` as `external: true`, bringing them up standalone requires `proxy` to already exist — use the top-level `docker compose up` so the root file creates it.

**Reverse proxy:** Caddy with the Cloudflare DNS plugin (built via `Dockerfile.caddy` using xcaddy). All sites use the `(internal)` snippet for Cloudflare DNS-based TLS challenges. Subdomains are `<service>.{$DOMAIN}` where `DOMAIN` comes from `.env`.

**External access:** Cloudflare Tunnel (`cloudflared`) provides external ingress without opening ports beyond 80/443.

**Storage layout** (paths from `.env`):
- `CONFIG_ROOT` — per-service config dirs (e.g., `${CONFIG_ROOT}/plex`, `${CONFIG_ROOT}/radarr`)
- `MEDIA_ROOT` — shared media library mounted as `/data` in media services
- `CACHE_ROOT` — download scratch space for qBittorrent and SABnzbd

**Service groups:**
- Media: Plex (with `/dev/dri` HW transcoding), Radarr, Sonarr
- Indexers: Prowlarr, FlareSolverr
- Downloads: qBittorrent (behind Gluetun/AirVPN WireGuard), SABnzbd
- Network: UniFi Controller + MongoDB 7
- Storage: Samba (servercontainers/samba) exposing `/mnt/data/rick` and `/mnt/data/labvz` with btrfs shadow copies
- Monitoring: Prometheus, Grafana, Loki, Promtail, Telegraf, Mosquitto, syslog-ng, mktxp (Mikrotik exporter)
- Notifications: `mqtt-notif` bridges an external MQTT topic to Apprise targets

**UniFi MongoDB init:** `unifi-init-mongo.sh` is bind-mounted as an init script and creates the `unifi` user with `dbOwner` on `unifi`, `unifi_stat`, and `unifi_audit` databases.

**Monitoring wiring:** Grafana is configured via provisioning files under `monitoring/grafana/provisioning/` — datasources and dashboards are loaded on startup, so dashboards added to `monitoring/grafana/provisioning/dashboards/**/*.json` appear automatically after a Grafana restart. Grafana uses anonymous-admin auth (login form disabled) and is intended to sit behind Caddy. Prometheus scrape config lives in `monitoring/prometheus/prometheus.yml`; syslog-ng listens on host 514/udp and 601/tcp and forwards to Promtail → Loki. Telegraf subscribes to the local `mosquitto` broker to ingest Shelly/MQTT telemetry and also bridges notifications to the external MQTT server referenced by `MQTT_NOTIF_*`.

**Samba snapshots:** `btrfs-snapshot.sh` is a host-side cron script (not a container) that takes hourly read-only btrfs snapshots of `/mnt/data/rick` and `/mnt/data/labvz` into `.snapshots/@GMT-*`, keeping 168 (7 days hourly). Samba's `vfs_objects = shadow_copy2` surfaces these as Windows "Previous Versions". The naming format is load-bearing — do not rename without also updating `shadow:` options in `compose.storage.yml`.

## Key Files

- `docker-compose.yml` — root entry point, defines shared networks and `include:`s the group files
- `compose.infra.yml` — Caddy, Cloudflare Tunnel
- `compose.media.yml` — Plex, Radarr, Sonarr
- `compose.downloads.yml` — Gluetun, qBittorrent, SABnzbd, Prowlarr, FlareSolverr
- `compose.network.yml` — UniFi Controller, MongoDB
- `compose.storage.yml` — Samba (host networking, btrfs shadow copies)
- `compose.monitoring.yml` — Prometheus, Grafana, Loki, Promtail, Telegraf, Mosquitto, syslog-ng, mktxp
- `compose.notifications.yml` — mqtt-notif (MQTT → Apprise bridge)
- `Caddyfile` — reverse proxy routes
- `Dockerfile.caddy` — custom Caddy build with Cloudflare DNS module
- `.env` / `.env.example` — all secrets and path configuration
- `unifi-init-mongo.sh` — MongoDB bootstrap for UniFi
- `btrfs-snapshot.sh` — host cron script for hourly Samba shadow-copy snapshots
- `monitoring/` — bind-mounted configs for the monitoring stack (Prometheus, Loki, Promtail, Telegraf, syslog-ng, Mosquitto, plus Grafana provisioning and dashboard JSON)
- `smb.conf` — reference/legacy Samba config (runtime config is generated by the container from env vars)
