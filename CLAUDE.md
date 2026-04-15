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

BWS-managed keys currently seeded: `CF_API_TOKEN`, `CLOUDFLARE_TUNNEL_TOKEN`, `GATUS_POSTGRES_PASSWORD`, `GATUS_TELEGRAM_TOKEN`, `GATUS_TELEGRAM_CHATID`, `MONGO_ROOT_PASSWORD`, `MONGO_UNIFI_PASSWORD`, `VPN_WIREGUARD_PRIVATE_KEY`, `VPN_WIREGUARD_PRESHARED_KEY`, `SAMBA_RICK_PASSWORD`, `SAMBA_RICK_RO_PASSWORD`, `MQTT_NOTIF_USERNAME`, `MQTT_NOTIF_PASSWORD`, `MQTT_NOTIF_APPRISE_URL`, `MOSQUITTO_SHELLY_PASSWORD`, `MOSQUITTO_PROM_PASSWORD`, `NUT_API_PASSWORD`, `RAUTHY_ENC_KEYS`, `RAUTHY_ENC_KEY_ACTIVE`, `RAUTHY_BOOTSTRAP_ADMIN_PASSWORD`, `RAUTHY_SMTP_USER`, `RAUTHY_SMTP_PASSWORD`, `GRAFANA_OIDC_CLIENT_SECRET`.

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
- Auth: Rauthy (OIDC provider + forward-auth gateway, all-in-one)
- Media: Plex (with `/dev/dri` HW transcoding), Radarr, Sonarr
- Indexers: Prowlarr, FlareSolverr
- Downloads: qBittorrent (behind Gluetun/AirVPN WireGuard), SABnzbd
- Network: UniFi Controller + MongoDB 7
- Storage: Samba (servercontainers/samba) exposing `/mnt/data/rick` and `/mnt/data/labvz` with btrfs shadow copies
- Monitoring: Prometheus, Grafana, Loki, Promtail, Telegraf, Mosquitto, syslog-ng, mktxp (Mikrotik exporter)
- Power: `nut-upsd` (NUT server talking to the USB-attached APC UPS via `usbhid-ups`) + `nut-exporter` (Prometheus exporter on port 9199, scraped at `/ups_metrics?ups=hmsrv01-ups`). USB is passed via `devices: /dev/bus/usb:/dev/bus/usb` + `cap_add: SYS_RAWIO` so device-number changes on replug don't break the container.
- Notifications: `mqtt-notif` bridges an external MQTT topic to Apprise targets

**Auth / SSO:** Rauthy (single container, SQLite via Hiqlite, `ghcr.io/sebadob/rauthy`) is the source of truth for users, groups, and OIDC clients. Login page and admin UI live at `auth.{$DOMAIN}`. Two auth modes are used:

1. **Forward-auth** for apps that don't speak OIDC natively — Radarr, Sonarr, Prowlarr, qBittorrent (both `qbittorrent.` and `torrent.` aliases, backed by separate Rauthy clients), SABnzbd (both `sabnzbd.` and `usenet.` aliases, separate clients), Prometheus. Caddy's `(rauthy-forward-auth)` snippet takes two args — the OIDC client ID and the upstream `host:port` — and wires both the forward-auth check AND the per-subdomain `/auth/v1/clients/*` callback handle that Rauthy's cookie model requires. Per-client `restrict_group_prefix` on each Rauthy client rejects users whose groups don't match at the auth layer (not just at the app layer).
2. **Native OIDC** for Grafana — `GF_AUTH_GENERIC_OAUTH_*` pointing at Rauthy. Grafana receives the `groups` claim and uses `ROLE_ATTRIBUTE_PATH` to map `monitoring-admin` → Admin, everyone else → Viewer. PKCE (`USE_PKCE=true`) and `client_secret_post` auth are mandatory. Grafana's OIDC client_secret **must be exactly 64 characters** — Rauthy enforces equality, not a minimum.

Plex and UniFi are intentionally **not** protected because their native/mobile clients can't follow forward-auth redirects. Samba is also unaltered — NTLM hashes make OIDC/LDAP unification impractical.

Groups (declarative, bootstrapped from `${CONFIG_ROOT}/rauthy/bootstrap/groups.json`): `media`, `monitoring` (viewer), `monitoring-admin` (admin). Clients in `${CONFIG_ROOT}/rauthy/bootstrap/clients.json`, users in `${CONFIG_ROOT}/rauthy/bootstrap/users.json`. Rauthy only loads the bootstrap dir when its SQLite DB is empty — to apply changes, wipe `${CONFIG_ROOT}/rauthy/data/` and recreate the container. The bootstrap dir is outside the git repo because it contains cleartext secrets (rick's password, the Grafana client secret); secrets are duplicated in BWS.

Rauthy hard requirements to remember:
- Forward-auth clients must NOT have PKCE enabled. Setting `secret: null` on a client auto-forces `challenge = "S256"` which blocks forward-auth; every forward-auth client therefore has a placeholder secret even though forward-auth never uses it.
- Each OIDC client's first `redirect_uri` must match the `X-Forwarded-Host` of incoming requests. Hostname aliases (torrent/qbittorrent, usenet/sabnzbd) therefore need **separate clients** with single-hostname redirect_uris, not one client with multiple aliases.
- `webauthn.rp_origin` in `rauthy-config.toml` must include an explicit port (e.g. `:443`), otherwise Rauthy panics at boot.
- Client secrets must be exactly 64 characters. Use `openssl rand -hex 32`.
- The Rauthy container runs as UID 10001; `${CONFIG_ROOT}/rauthy/{data,bootstrap}` must be chowned to match.

`rauthy-config.toml` in the repo holds non-secret defaults ([server], [webauthn], [cluster] single-node placeholders). Secrets come from BWS via the env-var overrides documented in the Rauthy reference config. The Caddyfile also rate-limits `POST /auth/v1/oidc/authorize` and password-reset endpoints on `auth.{$DOMAIN}` to 5 req/min/IP via the `mholt/caddy-ratelimit` xcaddy module. Samba and Plex keep their own credentials.

**UniFi MongoDB init:** `unifi-init-mongo.sh` is bind-mounted as an init script and creates the `unifi` user with `dbOwner` on `unifi`, `unifi_stat`, and `unifi_audit` databases.

**Monitoring wiring:** Grafana is configured via provisioning files under `monitoring/grafana/provisioning/` — datasources and dashboards are loaded on startup, so dashboards added to `monitoring/grafana/provisioning/dashboards/**/*.json` appear automatically after a Grafana restart. Grafana uses **native OIDC against Rauthy** (`GF_AUTH_GENERIC_OAUTH_*`, PKCE + `client_secret_post` mandatory) with role mapping from the `groups` claim: `monitoring-admin` → Admin, everything else → Viewer. Anonymous and basic auth are disabled. Prometheus scrape config lives in `monitoring/prometheus/prometheus.yml`; syslog-ng listens on host 514/udp and 601/tcp and forwards to Promtail → Loki. Telegraf subscribes to the local `mosquitto` broker to ingest Shelly/MQTT telemetry and also bridges notifications to the external MQTT server referenced by `MQTT_NOTIF_*`.

**Btrfs snapshots:** `btrfs-snapshot.sh` is a host-side root cron script (`0 * * * *`) that takes hourly read-only btrfs snapshots of `/mnt/data/rick`, `/mnt/data/labvz` and `/mnt/data/configs` into each subvolume's `.snapshots/@GMT-*`, keeping 168 (7 days hourly). The Samba shares (`rick`, `labvz`) surface their snapshots as Windows "Previous Versions" via `vfs_objects = shadow_copy2`; the `configs` snapshot is purely for disaster recovery (lldap `users.db`, *arr config dirs, Grafana DB, etc. — losing this dir means losing every service's state). The `@GMT-` naming format is load-bearing for the Samba shares — do not rename without also updating `shadow:` options in `compose.storage.yml`. To restore from a snapshot: `sudo cp -a /mnt/data/configs/.snapshots/@GMT-<ts>/<service>/ /mnt/data/configs/<service>/` while the affected container is stopped, then start it again.

## Key Files

- `docker-compose.yml` — root entry point, defines shared networks and `include:`s the group files
- `compose.infra.yml` — Caddy, Cloudflare Tunnel
- `compose.auth.yml` — Rauthy (OIDC provider + forward-auth gateway)
- `rauthy-config.toml` — non-secret Rauthy defaults; secrets injected via env vars from BWS
- `compose.media.yml` — Plex, Radarr, Sonarr
- `compose.downloads.yml` — Gluetun, qBittorrent, SABnzbd, Prowlarr, FlareSolverr
- `compose.network.yml` — UniFi Controller, MongoDB
- `compose.storage.yml` — Samba (host networking, btrfs shadow copies)
- `compose.monitoring.yml` — Prometheus, Grafana, Loki, Promtail, Telegraf, Mosquitto, syslog-ng, mktxp
- `compose.power.yml` — NUT server (`nut-upsd`) + Prometheus exporter (`nut-exporter`) for the USB APC UPS
- `compose.notifications.yml` — mqtt-notif (MQTT → Apprise bridge)
- `Caddyfile` — reverse proxy routes
- `Dockerfile.caddy` — custom Caddy build with Cloudflare DNS module
- `.env` / `.env.example` — all secrets and path configuration
- `unifi-init-mongo.sh` — MongoDB bootstrap for UniFi
- `btrfs-snapshot.sh` — host cron script for hourly Samba shadow-copy snapshots
- `monitoring/` — bind-mounted configs for the monitoring stack (Prometheus, Loki, Promtail, Telegraf, syslog-ng, Mosquitto, plus Grafana provisioning and dashboard JSON)
- `smb.conf` — reference/legacy Samba config (runtime config is generated by the container from env vars)
