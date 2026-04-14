#!/bin/bash
# Hourly btrfs snapshots:
#  - /mnt/data/rick + /mnt/data/labvz: surfaced via Samba shadow_copy2
#  - /mnt/data/configs: disaster recovery for service state (lldap, etc.)
# Snapshot naming: @GMT-YYYY.MM.DD-HH.MM.SS (shadow_copy2 default format)
# Retention: keep last 168 snapshots (7 days of hourly)

set -euo pipefail

RETENTION=168

snapshot() {
  local src="$1"
  local snapdir="$src/.snapshots"
  local name="@GMT-$(date -u +'%Y.%m.%d-%H.%M.%S')"

  mkdir -p "$snapdir"
  btrfs subvolume snapshot -r "$src" "$snapdir/$name"

  # Prune old snapshots beyond retention
  local snaps
  snaps=$(ls -1d "$snapdir"/@GMT-* 2>/dev/null | sort -r | tail -n +$((RETENTION + 1)))
  for old in $snaps; do
    btrfs subvolume delete "$old"
  done
}

snapshot /mnt/data/rick
snapshot /mnt/data/labvz
snapshot /mnt/data/configs
