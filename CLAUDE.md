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

**After editing a bind-mounted config file, `docker restart` the service — an app-level reload is not enough.** Every single-file bind mount here (`Caddyfile`, `prometheus.yml`, `alertmanager.yml`, `blackbox.yml`, `server.yml`, …) is bound by *inode*, and editors replace the file rather than writing through it, so the container keeps reading the file it was started with. `caddy reload`, `POST /-/reload` and `SIGHUP` all succeed and log "configuration loaded" while re-reading the **old** contents — the failure is completely silent. Directory mounts (`monitoring/grafana/provisioning`, `monitoring/ntfy/templates`) don't have this problem.

## Secrets

Secrets live in Bitwarden Secrets Manager, not the host env file. The BWS access token and project ID are in `$HOME/.bws.env` (mode 600, outside the repo). `hosts/<hostname>.env` holds only non-secret host configuration (paths, domain, TZ, PUID, MQTT endpoint, etc.).

BWS-managed keys used by the stack: `CF_API_TOKEN`, `CLOUDFLARE_TUNNEL_TOKEN`, `GATUS_POSTGRES_PASSWORD`, `GATUS_TELEGRAM_TOKEN`, `GATUS_TELEGRAM_CHATID`, `MONGO_ROOT_PASSWORD`, `MONGO_UNIFI_PASSWORD`, `VPN_WIREGUARD_PRIVATE_KEY`, `VPN_WIREGUARD_PRESHARED_KEY`, `SAMBA_RICK_PASSWORD`, `SAMBA_RICK_RO_PASSWORD`, `MQTT_NOTIF_USERNAME`, `MQTT_NOTIF_PASSWORD`, `MQTT_NOTIF_APPRISE_URL`, `MOSQUITTO_SHELLY_PASSWORD`, `MOSQUITTO_PROM_PASSWORD`, `MOSQUITTO_Z2M_PASSWORD`, `NUT_API_PASSWORD`, `RAUTHY_ENC_KEYS`, `RAUTHY_ENC_KEY_ACTIVE`, `RAUTHY_BOOTSTRAP_ADMIN_PASSWORD`, `RAUTHY_SMTP_USER`, `RAUTHY_SMTP_PASSWORD`, `GRAFANA_OIDC_CLIENT_SECRET`, `TAILSCALE_AUTHKEY`, `NTFY_AUTH_USERS`, `NTFY_AUTH_TOKENS`.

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
- Network: Tailscale/Headscale subnet router plus UniFi Controller + MongoDB 7. `tailscaled` runs on host networking with `/dev/net/tun`, registers against `TAILSCALE_LOGIN_SERVER`, and advertises `TAILSCALE_ROUTES` from `hosts/<hostname>.env`; the Headscale preauth key is injected from BWS as `TAILSCALE_AUTHKEY`.
- Storage: Samba (servercontainers/samba) exposing `/mnt/data/rick` and `/mnt/data/labvz` with btrfs shadow copies
- Monitoring: Prometheus, Grafana, Loki, Promtail, Telegraf, Mosquitto, syslog-ng, mktxp (Mikrotik exporter)
- Alerting: `alertmanager` (rules live outside the repo in `${CONFIG_ROOT}/prometheus/rules/*.yml`) fans the `default` receiver out to two channels — email via Scaleway TEM on **port 587 with STARTTLS** (Rauthy uses 465/implicit TLS on the same provider; Alertmanager has no implicit-TLS mode and fails on 465, so do not copy the port between them) and push via `ntfy`. `blackbox` probes the *outcome* of auth rather than container liveness: a gated site must return 302 to Rauthy's authorize endpoint, so both a dead gate (502) and a missing one (200) fail the probe. Both secrets are 0400 files inside the already-mounted `${CONFIG_ROOT}/alertmanager` (`smtp_password`, `ntfy_token`), which is why `monitoring/alertmanager/alertmanager.yml` is committable.
- Push notifications: `ntfy` (`binwiederhier/ntfy`, pinned) listens on `:2586` — not `:80`, because it runs as `PUID:PGID` and a non-root process in Docker can't bind a privileged port. Alertmanager POSTs to `http://ntfy:2586/alerts?template=mazenet-alerts`; without a `template=` the phone receives raw webhook JSON. `mazenet-alerts` is `monitoring/ntfy/templates/mazenet-alerts.yml` (mounted at ntfy's default `template-dir`, `/etc/ntfy/templates`, and selected by filename) — a local copy of ntfy's built-in `alertmanager` template (server v2.14+) that drops the built-in's bogus `Ends at: 0001-01-01…` line and maps severity to ntfy priority (`critical` → 5, `warning` → 4, resolved/unlabelled → 3). Priority can only be set from a template or per-request, so the alternative would be one Alertmanager receiver per severity. Reverting to `?template=alertmanager` needs no other change. `auth-default-access: deny-all`, and users/tokens are provisioned declaratively from BWS (`NTFY_AUTH_USERS` as `user:<bcrypt>:role`, hash from `ntfy user hash`; `NTFY_AUTH_TOKENS` as `user:<token>:label`, token from `ntfy token generate` — hand-rolled tokens are rejected, they must be exactly 32 chars including the `tk_` prefix), so they survive a wipe of `${CONFIG_ROOT}/ntfy`. Both users must have role `user`, **not** `admin`: ntfy refuses to boot with "only regular users can have ACL entries" if an admin appears in `auth-access`. The `alertmanager` user has **write-only** access to the `alerts` topic, so a leaked publish token can't read the alert history back. `upstream-base-url: https://ntfy.sh` is required for iOS: ntfy.sh receives a poll request carrying the message ID and a topic hash — never the title or body — and the phone then fetches the message from this server; removing it doesn't break iOS but delays delivery by up to ~30 min. The public hostname `ntfy.{$EXTERNAL_DOMAIN}` (what the phones point at) is routed by the dashboard-managed cloudflared **straight to `ntfy:2586`, bypassing Caddy**; Caddy only serves the internal `ntfy.{$DOMAIN}` alias, with `flush_interval -1` so subscription streams aren't buffered. Non-secret config in `monitoring/ntfy/server.yml`; `/metrics` is unauthenticated so it sits on a second listener (`:9095`) that is never published or proxied, scraped by Prometheus as job `ntfy`.
- Power: `nut-upsd` (NUT server talking to the USB-attached APC UPS via `usbhid-ups`) + `nut-exporter` (Prometheus exporter on port 9199, scraped at `/ups_metrics?ups=hmsrv01-ups`). USB is passed via `devices: /dev/bus/usb:/dev/bus/usb` + `cap_add: SYS_RAWIO` so device-number changes on replug don't break the container. Also `upsnap` (Wake-on-LAN web app, `ghcr.io/seriousm4x/upsnap:5`): runs with `network_mode: host` + `cap_add: NET_RAW` because magic packets won't traverse a NAT'd bridge. To keep the UI off the LAN, `UPSNAP_HTTP_LISTEN` binds to `172.17.0.1:8090` (the docker0 host-side gateway IP) — that is what Docker's `host-gateway` magic resolves to, so Caddy reaches it via `host.docker.internal:8090` (enabled by `extra_hosts: host.docker.internal:host-gateway` on the caddy service), while LAN hosts on 10.83.x.x have no route to it. `UPSNAP_SCAN_RANGE` (set in `hosts/<host>.env`) controls device discovery.
- Notifications: `mqtt-notif` bridges an external MQTT topic to Apprise
  targets. `alert-webhook` receives standard Alertmanager firing/resolved JSON
  at `https://alerts.${EXTERNAL_DOMAIN}/v1/alerts/{staging,production}`, requires
  distinct bearer tokens, journals only bounded privacy-safe lifecycle metadata
  in SQLite and forwards state transitions through the same Apprise target. A
  dedicated outbound-only `alert-webhook-tunnel` publishes that one hostname
  directly to the receiver; Caddy and the home-media tunnel are not involved.
- IoT: `zigbee2mqtt` (Koenkk image) talking to an AVATTO GW90-Ti Zigbee coordinator over TCP at `avatto-gw90-ti.local:6638` (zstack adapter, transmit_power=20). The hostname is pinned via `extra_hosts` to `10.83.20.109` because docker bridge networks have no mDNS resolver. MQTT goes to the local `mosquitto` on the `monitoring` network as user `z2m`; HA discovery is enabled (`homeassistant/#`). Frontend at `:8080` is on the `proxy` network, exposed by Caddy at `zigbee2mqtt.{$DOMAIN}` behind Rauthy forward-auth (client_id `zigbee2mqtt`). All Z2M settings are env-var overrides (`ZIGBEE2MQTT_CONFIG_*`); on first start Z2M materialises them into `${CONFIG_ROOT}/zigbee2mqtt/data/configuration.yaml` (mode 0600 — contains the MQTT password in cleartext) and runs an onboarding wizard that generates the Zigbee network keys. Telegraf subscribes to `zigbee2mqtt/+` (single-level, so it only catches device payloads, not `zigbee2mqtt/bridge/*`) and exports JSON fields as `zigbee2mqtt_<field>{device=<friendly_name>}` Prometheus metrics; bool fields (`contact`, `tamper`, `battery_low`, `occupancy`) are parsed as int so they survive the prometheus_client output. Dashboard at `monitoring/grafana/provisioning/dashboards/zigbee/zigbee2mqtt.json`. One-time setup: (1) seed BWS key `MOSQUITTO_Z2M_PASSWORD`, (2) add `z2m` to the mosquitto password file with `mosquitto_passwd` (the prom user also needs read on `zigbee2mqtt/#` — already in the ACL), (3) create the `zigbee2mqtt` OIDC client in the Rauthy admin UI (forward-auth client, no PKCE, placeholder secret, redirect_uri `https://zigbee2mqtt.{$DOMAIN}/auth/v1/clients/zigbee2mqtt/forward_auth/callback`).
- Home Assistant: `homeassistant` (`ghcr.io/home-assistant/home-assistant:stable`) on bridge + `proxy` networks with port `8123` exposed (same pattern as Plex/UniFi — mobile Companion app can't follow OIDC redirects, so HA is **not** behind Rauthy forward-auth). Caddy serves `homeassistant.{$DOMAIN}` via plain `reverse_proxy`. `${CONFIG_ROOT}/homeassistant/configuration.yaml` is pre-seeded with `default_config:` + `http.use_x_forwarded_for` + `trusted_proxies: 172.18.0.0/16` so HA accepts headers from Caddy. MQTT broker (mosquitto) and Z2M-discovered devices are wired up through HA's UI MQTT integration on first run; HA auto-imports Zigbee devices via the `homeassistant/#` discovery topics that Z2M publishes.

**Auth / SSO:** Rauthy (single container, SQLite via Hiqlite, `ghcr.io/sebadob/rauthy`) is the source of truth for users, groups, and OIDC clients. Login page and admin UI live at `auth.{$DOMAIN}`. Two auth modes are used:

1. **Forward-auth** for apps that don't speak OIDC natively — Radarr, Sonarr, Prowlarr, qBittorrent (both `qbittorrent.` and `torrent.` aliases, backed by separate Rauthy clients), SABnzbd (both `sabnzbd.` and `usenet.` aliases, separate clients), Prometheus. Caddy's `(rauthy-forward-auth)` snippet takes two args — the OIDC client ID and the upstream `host:port` — and wires both the forward-auth check AND the per-subdomain `/auth/v1/clients/*` callback handle that Rauthy's cookie model requires. Per-client `restrict_group_prefix` on each Rauthy client rejects users whose groups don't match at the auth layer (not just at the app layer).
2. **Native OIDC** for Grafana — `GF_AUTH_GENERIC_OAUTH_*` pointing at Rauthy. Grafana receives the `groups` claim and uses `ROLE_ATTRIBUTE_PATH` to map `monitoring-admin` → Admin, everyone else → Viewer. PKCE (`USE_PKCE=true`) and `client_secret_post` auth are mandatory. Grafana's OIDC client_secret **must be exactly 64 characters** — Rauthy enforces equality, not a minimum.

Plex and UniFi are intentionally **not** protected because their native/mobile clients can't follow forward-auth redirects. Samba is also unaltered — NTLM hashes make OIDC/LDAP unification impractical. UpSnap likewise sits behind plain `reverse_proxy` (no forward-auth): its built-in PocketBase auth is mandatory and can't be disabled, and it doesn't honour upstream forward-auth headers, so layering Rauthy on top just produced a double-login. The dormant `upsnap` Rauthy client (in `bootstrap/clients.json`) can be removed via the admin UI if you want to clean up.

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
- `compose.monitoring.yml` — Prometheus, Grafana, Loki, Promtail, Telegraf, Mosquitto, syslog-ng, mktxp, Alertmanager, blackbox, ntfy
- `compose.power.yml` — NUT server (`nut-upsd`) + Prometheus exporter (`nut-exporter`) for the USB APC UPS, plus `upsnap` (Wake-on-LAN UI)
- `compose.iot.yml` — Zigbee2MQTT (TCP-attached AVATTO GW90-Ti coordinator)
- `compose.homeassistant.yml` — Home Assistant Core
- `compose.notifications.yml` — mqtt-notif (MQTT → Apprise bridge)
- `monitoring/alert-webhook/` — authenticated Alertmanager receiver and tests
- `monitoring/alertmanager/alertmanager.yml` — routing + the email and ntfy receivers (secrets are files in `${CONFIG_ROOT}/alertmanager`)
- `monitoring/ntfy/server.yml` — non-secret ntfy config; users/tokens come from BWS
- `monitoring/ntfy/templates/mazenet-alerts.yml` — how an Alertmanager payload is rendered on the phone, including severity → priority
- `Caddyfile` — reverse proxy routes
- `Dockerfile.caddy` — custom Caddy build with Cloudflare DNS module
- `.env` / `.env.example` — all secrets and path configuration
- `unifi-init-mongo.sh` — MongoDB bootstrap for UniFi
- `btrfs-snapshot.sh` — host cron script for hourly Samba shadow-copy snapshots
- `monitoring/` — bind-mounted configs for the monitoring stack (Prometheus, Loki, Promtail, Telegraf, syslog-ng, Mosquitto, plus Grafana provisioning and dashboard JSON)
- `smb.conf` — reference/legacy Samba config (runtime config is generated by the container from env vars)
