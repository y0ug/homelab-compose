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

## Auth (lldap + tinyauth)

Most web UIs (Radarr, Sonarr, Prowlarr, qBittorrent, SABnzbd, Grafana,
Prometheus, lldap admin) sit behind a tinyauth forward-auth layer in
Caddy, backed by an lldap user directory. Plex and UniFi are
intentionally excluded so their native/mobile clients keep working.

| Task                  | How                                                  |
| --------------------- | ---------------------------------------------------- |
| Manage users / groups | `https://ldap.{DOMAIN}` (gated by tinyauth)          |
| SSO login page        | `https://auth.{DOMAIN}`                              |
| Reset lldap admin pwd | `docker exec -it lldap lldap_set_password ...`       |

One tinyauth login covers every protected subdomain (cookie scoped to
`${DOMAIN}`). Grafana auto-provisions new lldap users as Admin via the
`Remote-User` header; the other apps still have their own internal login
screens — tinyauth gates access but doesn't propagate identity into them.

`TINYAUTH_SECRET` in BWS **must** be exactly 32 characters, and
`LDAP_SEARCH_FILTER` accepts exactly one `%s` placeholder.

See `CLAUDE.md` for architecture, networking, and the full list of
BWS-managed secret keys.
