#!/usr/bin/env bash
# One-shot queue: wait for any running reencode-media.sh (Catching Fire) to
# finish, then launch the --min-size 12 sweep of the remaining remuxes.
# Named so it does NOT contain the string "reencode-media.sh" -> the pgrep below
# only matches the real encoder, never this waiter.
set -u
cd /home/deploy/compose
while pgrep -f 'reencode-media\.sh' >/dev/null; do sleep 120; done
echo "[$(date '+%F %T')] queue: previous run done, starting --min-size 12 sweep" >> reencode-media.log
DUR_TOLERANCE=10 exec ./reencode-media.sh --min-size 12
