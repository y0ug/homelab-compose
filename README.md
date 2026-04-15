# homelab compose

Docker Compose stack for a single homelab host. Secrets live in Bitwarden
Secrets Manager; non-secret host config lives in `hosts/<hostname>.env`.

## Bootstrap a new host

1. **Install prerequisites**
   ```sh
   # Docker + Compose plugin (follow docs.docker.com for your distro)
   # Bitwarden Secrets Manager CLI
   curl -Lo bws.zip https://github.com/bitwarden/sdk-sm/releases/latest/download/bws-x86_64-unknown-linux-gnu-*.zip
   unzip bws.zip -d ~/.local/bin && chmod +x ~/.local/bin/bws
   ```

2. **Clone the repo**
   ```sh
   git clone <repo-url> ~/compose && cd ~/compose
   ```

3. **Create `~/.bws.env`** (mode 600, never committed)
   ```sh
   cat > ~/.bws.env <<'EOF'
   BWS_ACCESS_TOKEN=0.xxxxxxxx...
   BWS_PROJECT_ID=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
   EOF
   chmod 600 ~/.bws.env
   ```
   Get these from the Bitwarden web vault → Secrets Manager → Machine Accounts.

4. **Create the host env file**
   ```sh
   cp hosts/hmsrv01.env hosts/$(hostname -s).env
   # Edit paths, DOMAIN, TZ, MQTT endpoint for this machine
   ```
   Commit it so the next rebuild is a one-step recovery.

5. **Seed any missing secrets into BWS** (only needed once per project)
   ```sh
   bws secret create <KEY> <VALUE> "$BWS_PROJECT_ID"
   ```
   Required keys are listed in `CLAUDE.md` under *Secrets*.

6. **Bring the stack up**
   ```sh
   ./dc up -d
   ```

## Daily use

| Task                    | Command                              |
| ----------------------- | ------------------------------------ |
| Start everything        | `./dc up -d`                         |
| Start one service       | `./dc up -d <service>`               |
| Rebuild Caddy           | `./dc build caddy && ./dc up -d caddy` |
| Follow logs             | `./dc logs -f <service>`             |
| Restart (no BWS needed) | `docker compose restart <service>`   |

Always use `./dc` for anything that creates or recreates containers — raw
`docker compose` won't have the secrets. Container restarts, daemon
restarts, and reboots don't need BWS because env is baked into containers
at create time.

## Auth (Rauthy)

All sensitive web UIs (Radarr, Sonarr, Prowlarr, qBittorrent, SABnzbd,
Prometheus, Grafana) sit behind Rauthy — a single-container Rust-based
OIDC provider that doubles as a forward-auth gateway. Plex, UniFi, and
Samba are intentionally excluded (native/mobile clients or NTLM).

| Task                          | How                                              |
| ----------------------------- | ------------------------------------------------ |
| Login / SSO                   | `https://auth.{DOMAIN}`                          |
| User / group / client admin   | Same URL, sign in as admin                       |
| Password reset (email)        | Click "Forgot password" on the login page        |

Two auth mechanisms are used depending on the app:

- **Forward-auth** (Radarr, Sonarr, Prowlarr, qBittorrent, SABnzbd,
  Prometheus) — Caddy calls Rauthy's `/auth/v1/clients/<id>/forward_auth`
  endpoint on every request. Per-client `restrict_group_prefix` enforces
  that only users in the matching lldap group can pass.
- **Native OIDC** (Grafana) — Grafana speaks OIDC directly to Rauthy
  via `GF_AUTH_GENERIC_OAUTH_*`. Role mapping from the `groups` claim:
  `monitoring-admin` → Admin, everything else → Viewer.

Groups: `media` (gates the media stack), `monitoring` (Grafana/Prom
Viewer), `monitoring-admin` (Grafana Admin). Declarative bootstrap
lives in `${CONFIG_ROOT}/rauthy/bootstrap/{groups,users,clients}.json`
(outside git — contains cleartext secrets duplicated in BWS). Rauthy
only loads the bootstrap dir on a fresh SQLite DB; to re-apply, wipe
`${CONFIG_ROOT}/rauthy/data/` and restart the container.

Gotchas worth remembering (all encoded in CLAUDE.md):
- Client secrets must be **exactly** 64 characters (`openssl rand -hex 32`).
- Forward-auth clients must carry a (placeholder) secret or Rauthy
  auto-enables PKCE and rejects them at the forward-auth endpoint.
- Hostname aliases (torrent/qbittorrent, usenet/sabnzbd) need
  **separate** Rauthy clients because the first `redirect_uri` must
  match `X-Forwarded-Host`.
- `webauthn.rp_origin` in `rauthy-config.toml` needs an explicit
  `:443` port.
- Rauthy runs as UID 10001; `${CONFIG_ROOT}/rauthy/` must be chowned
  to match.

See `CLAUDE.md` for architecture, networking, and the full list of
BWS-managed secret keys.
