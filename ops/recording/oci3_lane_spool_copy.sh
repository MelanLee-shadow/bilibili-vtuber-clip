#!/bin/bash
# oci3_lane_spool_copy.sh SPOOL_ROOM_DIR LANE_ROOM_DIR [OWNER]
# The media host records the stream itself (the spool).  The mover clears a segment once the cloud drive has it, which
# can be minutes after the stream ends, long before the clip lane has read the day.  This copies the finished stream
# (video and chat files) into the lane's own directory of recordings, so the lane reads the host's own recording and
# nothing has to be fetched from the other recorder.  Run every couple of minutes (the .timer).
#   - a day directory is claimed (`.source` = spool) as soon as the host is recording it; one marked otherwise (fetched
#     from the other recorder) is left alone: the two recorders cut a stream at different moments, and a day is read
#     from one of them;
#   - the host keeps one copy of a recording (the channel's request): the mover gives the lane a
#     second hard-linked name for every sealed video and chat file of a segment it archives (recording_spool_mover.py
#     --lane-root, link_to_lane: no second copy while 115 is still pending) and, once 115 has the segment, drops its own
#     name instead of deleting the bytes (the channel's request).  123 holds the
#     host's copy back, except in its refusal window / after its stall retries / on a low disk (backup_wait_waived):
#     what 123 still lacks is then made from the 115 original (维护者 U340 / U422).  The
#     mover is the only writer of those links (it re-bases the row's fingerprint with them).
#     This script is the fallback for what the mover does not link: a stream piece it never seals (a reconnect stub),
#     bytes a disposition binds, a lane on another file system.  So a chat file is copied as soon as it is closed (not
#     written in the last QUIET_MIN minutes), but a video only when the stream is over (no video of the day written in
#     the last LIVE_MIN minutes) and it was closed HANDOVER_MIN minutes ago and still is not here (the mover would have
#     linked it long before).  A copy the mover finds later with the same SHA-256 is replaced by a link, so a duplicate
#     made here does not stay.  Such a video copy on the same file system as the spool is logged as
#     LANE_SPOOL_COPY_FALLBACK, because that is the only way this script still spends a second copy of the bytes.
#     The lane does not read a day before its newest file has settled;
#   - a file is copied only when the disk can take it and keep RESERVE_KB free; otherwise it is logged and tried again;
#   - while anything of the day in the spool is not yet here (being recorded, or deferred), `.copy_pending` is touched on
#     every run: the lane lists it with the day's files, so the day does not settle on a partial copy.
set -euo pipefail
SPOOL="${1:?spool room directory}"; LANE="${2:?lane room directory}"; OWNER="${3:-ubuntu:ubuntu}"
QUIET_MIN="${QUIET_MIN:-3}"; LIVE_MIN="${LIVE_MIN:-10}"; HANDOVER_MIN="${HANDOVER_MIN:-60}"; RESERVE_KB="${RESERVE_KB:-8388608}"
[ -d "$SPOOL" ] || exit 0

# Keep GNU find's integer-minute comparison and include only regular spool files.
scan_day() {
  python3 - "$1" "$QUIET_MIN" "$LIVE_MIN" "$HANDOVER_MIN" <<'PY'
import os
import sys
import time

path, quiet, live, handover = sys.argv[1:]
now = time.time()
with os.scandir(path) as entries:
    files = [(e.name, e.stat(follow_symlinks=False)) for e in entries
             if e.name.endswith(('.flv', '.xml')) and e.is_file(follow_symlinks=False)]
streaming = any(name.endswith('.flv') and (now - info.st_mtime) // 60 < int(live) for name, info in files)
for name, info in files:
    age = (now - info.st_mtime) // 60
    due = age > int(quiet) if name.endswith('.xml') else not streaming and age > int(handover)
    print(int(due), name, info.st_size, sep='\t')
PY
}

file_stat() {
  python3 -c 'import os, sys; print(getattr(os.lstat(sys.argv[2]), sys.argv[1]))' "$1" "$2"
}

rsync_flags=(-a --files-from=-)
rsync_help=$(rsync --help)
if [[ "$rsync_help" == *--chown* ]]; then
  rsync_flags+=(--chown="$OWNER" --chmod=Du+rwx,Fu+rw)
fi
while IFS= read -r day_dir; do
  day=$(basename "$day_dir"); target="$LANE/$day"
  if [ -f "$target/.source" ] && [ "$(cat "$target/.source")" != spool ]; then continue; fi
  entries=$(scan_day "$day_dir")
  grep -q $'\t[^\t]*\\.flv\t' <<< "$entries" || continue
  mkdir -p "$target"
  [ -f "$target/.source" ] || echo spool > "$target/.source"
  chown "$OWNER" "$target" "$target/.source"
  files=""; need_kb=0
  missing() { [ ! -f "$target/$1" ] || [ "$(file_stat st_size "$target/$1")" != "$2" ]; }
  while IFS=$'\t' read -r due name size; do
    if [ "$due" = 1 ] && missing "$name" "$size"; then
      files="$files$name"$'\n'; need_kb=$((need_kb + size / 1024 + 1))
    fi
  done <<< "$entries"
  if [ -n "$files" ]; then
    avail_kb=$(LC_ALL=C df -Pk "$LANE" | awk 'NR == 2 && $4 ~ /^[0-9]+$/ {print $4}')
    [ -n "$avail_kb" ] || { echo "LANE_SPOOL_CAPACITY_UNAVAILABLE $LANE" >&2; exit 1; }
    if [ $((need_kb + RESERVE_KB)) -gt "$avail_kb" ]; then
      echo "LANE_SPOOL_COPY_DEFERRED day=$day need_kb=$need_kb avail_kb=$avail_kb reserve_kb=$RESERVE_KB"
    else
      printf "%s" "$files" | rsync "${rsync_flags[@]}" "$day_dir/" "$target/"
      if [[ "$rsync_help" != *--chown* ]]; then
        while IFS= read -r name; do
          chmod u+rw "$target/$name"
          chown "$OWNER" "$target/$name"
        done < <(printf "%s" "$files")
      fi
      echo "LANE_SPOOL_COPY_OK day=$day files=$(printf "%s" "$files" | wc -l) kb=$need_kb"
      # Same file system: the mover would have linked a sealed video; a copy made here is the unlinkable case.
      videos=$(printf "%s" "$files" | grep -c '\.flv$' || true)
      if [ "$videos" -gt 0 ] && [ "$(file_stat st_dev "$day_dir")" = "$(file_stat st_dev "$target")" ]; then
        echo "LANE_SPOOL_COPY_FALLBACK day=$day videos=$videos same_device=1"
      fi
    fi
  fi
  pending=0
  entries=$(scan_day "$day_dir")
  while IFS=$'\t' read -r _due name size; do
    [ -n "$name" ] && missing "$name" "$size" && pending=1
  done <<< "$entries"
  if [ "$pending" = 1 ]; then touch "$target/.copy_pending"; chown "$OWNER" "$target/.copy_pending"; else rm -f "$target/.copy_pending"; fi
done < <(find "$SPOOL" -mindepth 1 -maxdepth 1 -type d -name "20??-??-??" | sort | tail -n 2)
