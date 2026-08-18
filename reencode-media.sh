#!/usr/bin/env bash
#
# reencode-media.sh — shrink oversized 1080p remuxes to HEVC using the Intel
# UHD 630 iGPU (QuickSync/VAAPI). Video -> HEVC (CQP), audio -> AC3 5.1, English
# subs kept. Encodes to a temp file, verifies it, then atomically replaces the
# original. Originals are only removed after every safety check passes.
#
# Usage:
#   ./reencode-media.sh --dry-run          # list what would be done, no encoding
#   ./reencode-media.sh                     # encode + replace in place
#   ./reencode-media.sh --keep              # encode to *.hevc.mkv, keep originals
#   QP=23 MIN_SIZE_GB=25 ./reencode-media.sh
#
set -euo pipefail

# ---- config (override via env) ----------------------------------------------
MEDIA_ROOT="${MEDIA_ROOT:-/mnt/data/media}"
MIN_SIZE_GB="${MIN_SIZE_GB:-30}"     # only touch files bigger than this
QP="${QP:-22}"                       # HEVC quality (lower = better/bigger)
AUDIO_BR="${AUDIO_BR:-448k}"         # AC3 bitrate (5.1)
BAND_LOW_GB="${BAND_LOW_GB:-7}"      # informational target band
BAND_HIGH_GB="${BAND_HIGH_GB:-15}"
DUR_TOLERANCE="${DUR_TOLERANCE:-3}"  # seconds; output duration must match source
FFMPEG_IMAGE="${FFMPEG_IMAGE:-linuxserver/ffmpeg:latest}"
DRI_DEVICE="${DRI_DEVICE:-/dev/dri/renderD128}"
LOG="${LOG:-$(dirname "$(readlink -f "$0")")/reencode-media.log}"
# Scratch MUST be on a filesystem with free space, separate from the (full) media
# volume. Encodes are written here first, then the original is deleted to make
# room and the smaller result copied back into place.
SCRATCH="${SCRATCH:-/home/deploy/reencode-scratch}"

DRY_RUN=0
KEEP_ORIGINAL=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --keep)    KEEP_ORIGINAL=1 ;;
    --qp)      QP="$2"; shift ;;
    --min-size) MIN_SIZE_GB="$2"; shift ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
  shift
done

command -v ffprobe >/dev/null || { echo "ffprobe not found on host" >&2; exit 1; }

log() { echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }
gb()  { awk -v b="$1" 'BEGIN{printf "%.1f", b/1e9}'; }

probe_dur()   { ffprobe -v error -show_entries format=duration -of default=nk=1:nw=1 "$1" 2>/dev/null; }
probe_vcodec(){ ffprobe -v error -select_streams v:0 -show_entries stream=codec_name -of default=nk=1:nw=1 "$1" 2>/dev/null; }

encode() { # <input abs under MEDIA_ROOT> <output abs under SCRATCH>
  docker run --rm --device /dev/dri:/dev/dri \
    -v "$MEDIA_ROOT":/media:ro -v "$SCRATCH":/scratch \
    "$FFMPEG_IMAGE" -hide_banner -loglevel error -stats -y \
    -hwaccel vaapi -hwaccel_output_format vaapi -init_hw_device "vaapi=va:$DRI_DEVICE" \
    -i "/media/${1#"$MEDIA_ROOT"/}" \
    -map 0:v:0 -c:v hevc_vaapi -rc_mode CQP -qp "$QP" \
    -map 0:a:0 -c:a ac3 -ac 6 -b:a "$AUDIO_BR" \
    -map "0:s?" -c:s copy -map_metadata 0 \
    "/scratch/${2#"$SCRATCH"/}"
}

# ---- collect candidates -----------------------------------------------------
mapfile -d '' FILES < <(find "$MEDIA_ROOT" -type f -size +"${MIN_SIZE_GB}"G \
  \( -iname '*.mkv' -o -iname '*.mp4' -o -iname '*.m4v' -o -iname '*.ts' \) -print0 | sort -z)

[[ ${#FILES[@]} -eq 0 ]] && { log "No files over ${MIN_SIZE_GB} GB under $MEDIA_ROOT"; exit 0; }

log "Found ${#FILES[@]} file(s) > ${MIN_SIZE_GB} GB  |  qp=$QP  audio=AC3/$AUDIO_BR  dry_run=$DRY_RUN keep=$KEEP_ORIGINAL"
before_total=0 after_total=0 done=0 skipped=0 failed=0

for src in "${FILES[@]}"; do
  ssz=$(stat -c%s "$src")
  before_total=$((before_total + ssz))
  vc=$(probe_vcodec "$src")
  name=$(basename "$src")

  if [[ "$vc" == "hevc" || "$vc" == "av1" ]]; then
    log "SKIP (already $vc): $name"; skipped=$((skipped+1)); after_total=$((after_total+ssz)); continue
  fi

  if [[ $DRY_RUN -eq 1 ]]; then
    log "WOULD ENCODE ($(gb "$ssz") GB, $vc): $name"; after_total=$((after_total+ssz)); continue
  fi

  tmp="$SCRATCH/enc.$$.mkv"   # on the roomy root fs, NOT the full media volume
  rm -f "$tmp"
  log "ENCODE ($(gb "$ssz") GB, $vc): $name"
  if ! encode "$src" "$tmp"; then
    log "  FAIL: ffmpeg error; removing temp, keeping original"; rm -f "$tmp"; failed=$((failed+1)); after_total=$((after_total+ssz)); continue
  fi

  # ---- verify (all checks pass before the original is ever touched) ---------
  [[ -s "$tmp" ]] || { log "  FAIL: empty output; keeping original"; rm -f "$tmp"; failed=$((failed+1)); after_total=$((after_total+ssz)); continue; }
  sd=$(probe_dur "$src"); od=$(probe_dur "$tmp")
  diff=$(awk -v a="$sd" -v b="$od" 'BEGIN{d=a-b; if(d<0)d=-d; print (d<='"$DUR_TOLERANCE"')?"ok":"bad"}')
  if [[ "$diff" != "ok" ]]; then
    log "  FAIL: duration mismatch (src=${sd}s out=${od}s); keeping original"; rm -f "$tmp"; failed=$((failed+1)); after_total=$((after_total+ssz)); continue
  fi
  osz=$(stat -c%s "$tmp")
  if [[ "$osz" -ge "$ssz" ]]; then
    log "  FAIL: output not smaller ($(gb "$osz") GB >= $(gb "$ssz") GB); keeping original"; rm -f "$tmp"; failed=$((failed+1)); after_total=$((after_total+ssz)); continue
  fi
  band=$(awk -v s="$osz" 'BEGIN{g=s/1e9; print (g>='"$BAND_LOW_GB"' && g<='"$BAND_HIGH_GB"')?"in":"out"}')
  [[ "$band" == "out" ]] && log "  NOTE: $(gb "$osz") GB is outside ${BAND_LOW_GB}-${BAND_HIGH_GB} GB target (kept anyway)"

  # ---- commit: free the original first, then copy the small result back -----
  # The media volume is full, so we must delete the 30+ GB source to make room
  # before writing the ~5 GB output. The verified encode lives on SCRATCH the
  # whole time, so an interrupted copy-back never loses the movie.
  if [[ $KEEP_ORIGINAL -eq 1 ]]; then
    dest="${src%.*}.hevc.mkv"
  else
    dest="$src"; rm -f "$src"
  fi
  if ! cp -f "$tmp" "$dest"; then
    log "  ERROR: copy-back failed (disk full?). Encoded file preserved at: $tmp"
    log "         Original was $([[ $KEEP_ORIGINAL -eq 1 ]] && echo kept || echo REMOVED) — recover with: mv '$tmp' '$dest'"
    failed=$((failed+1)); continue
  fi
  dsz=$(stat -c%s "$dest" 2>/dev/null || echo 0)
  if [[ "$dsz" != "$osz" ]]; then
    log "  ERROR: copy-back size mismatch ($dsz != $osz). Encoded file preserved at: $tmp"
    failed=$((failed+1)); continue
  fi
  rm -f "$tmp"
  log "  OK: $(gb "$ssz") -> $(gb "$osz") GB  ($([[ $KEEP_ORIGINAL -eq 1 ]] && echo "kept original" || echo "replaced in place"))"
  after_total=$((after_total+osz)); done=$((done+1))
done

log "DONE: encoded=$done skipped=$skipped failed=$failed  |  $(gb "$before_total") GB -> $(gb "$after_total") GB (saved $(gb $((before_total-after_total))) GB)"
