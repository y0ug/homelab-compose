# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

Docker Compose homelab stack. All services are defined in one `docker-compose.yml`. Non-secret host config lives in `hosts/<hostname>.env` (committed, one file per machine); secrets live in Bitwarden Secrets Manager and are injected at runtime by the `./dc` wrapper.

## Commands

Always use `./dc` instead of raw `docker compose`. The wrapper:
1. Sources `$HOME/.bws.env` for the BWS access token and project ID.
2. Selects `hosts/$(hostname -s).env` as the compose `--env-file` (fails loudly if missing).
3. Runs `bws run -- docker compose --env-file hosts/<host>.env ...`, so BWS-managed secrets are injected as env vars.

Raw `docker compose` will leave every `${SECRET}` unset and also won't pick up the host env file — containers will fail to start.

```bash
# Bring up all services
./dc up -d

# Bring up a single service
./dc up -d <service-name>

# Rebuild Caddy image (after changing Dockerfile.caddy or Caddyfile)
./dc build caddy && ./dc up -d caddy

# View logs
./dc logs -f <service-name>

# Restart a service (no BWS needed — env is baked into the container at create time)
docker compose restart <service-name>
```

## Secrets

Secrets live in Bitwarden Secrets Manager, not the host env file. The BWS access token and project ID are in `$HOME/.bws.env` (mode 600, outside the repo). `hosts/<hostname>.env` holds only non-secret host configuration (paths, domain, TZ, PUID, MQTT endpoint, etc.).

BWS-managed keys currently seeded: `CF_API_TOKEN`, `CLOUDFLARE_TUNNEL_TOKEN`, `AUTHENTIK_SECRET_KEY`, `AUTHENTIK_POSTGRES_PASSWORD`, `AUTHENTIK_BOOTSTRAP_PASSWORD`, `GATUS_POSTGRES_PASSWORD`, `GATUS_TELEGRAM_TOKEN`, `GATUS_TELEGRAM_CHATID`, `MONGO_ROOT_PASSWORD`, `MONGO_UNIFI_PASSWORD`, `VPN_WIREGUARD_PRIVATE_KEY`, `VPN_WIREGUARD_PRESHARED_KEY`, `SAMBA_RICK_PASSWORD`, `SAMBA_RICK_RO_PASSWORD`, `MQTT_NOTIF_USERNAME`, `MQTT_NOTIF_PASSWORD`, `MQTT_NOTIF_APPRISE_URL`, `MOSQUITTO_SHELLY_PASSWORD`, `MOSQUITTO_PROM_PASSWORD`.

Compose interpolates `${VAR}` at `up`/`create` time only, so secrets get baked into containers when they're created. Container restarts, Docker daemon restarts, and host reboots do NOT require BWS access — only `./dc up`, `./dc build`, and anything else that recreates a container does. That's why there's no systemd unit wiring BWS into boot.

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
