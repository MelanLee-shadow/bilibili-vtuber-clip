#!/bin/bash
# CloudDrive upload-fatal sentinel.
#
# Scans recent clouddrive2 logs for fatal upload errors (for example 123's
# upload_complete "etag和计算的文件md5不一致") and appends one alert line per new
# victim to $ALERT.  It never copies a recording (维护者 2010-05-19: 失败只重传，不留
# 补救目录): on OCI3 the spool mover keeps the sealed original at
# $LOCAL_ORIGINAL_ROOT/<rest> until 115 and 123 both prove it, and uploads it
# again.  A victim with no local original is NEEDS HUMAN.
#
# History: on 2009-12-07 the Free host recorded straight into the FUSE mount, a
# fatal upload left the bytes only in clouddrive2's cache, and this sentinel
# copied them out into a rescue directory.  That direct-write chain is retired.
set -u

BASE="${UPLOAD_SENTINEL_BASE:-/opt/bilive/autoslice}"
ALERT="${UPLOAD_SENTINEL_ALERT:-$BASE/reports/ALERT_UPLOAD_FATAL.txt}"
SEEN="${UPLOAD_SENTINEL_SEEN:-$BASE/upload-fatal-sentinel.seen}"
SINCE="${UPLOAD_SENTINEL_SINCE:-30m}"
CONTAINER="${UPLOAD_SENTINEL_CONTAINER:-clouddrive2}"
LOG_DIR="${UPLOAD_SENTINEL_LOG_DIR:-/path/to/clouddrive2/config/log}"
LOCAL_ORIGINAL_ROOT="${UPLOAD_SENTINEL_LOCAL_ORIGINAL_ROOT:-/opt/bilive/recording-spool}"

DOCKER_BIN="${UPLOAD_SENTINEL_DOCKER_BIN:-docker}"

ts() { date -u +"%Y-%m-%dT%H:%M:%SZ"; }
say() { echo "[$(ts)] $*"; }
alert() {
    mkdir -p "$(dirname "$ALERT")"
    echo "$(ts) $*" >> "$ALERT"
    say "$*"
}

current_log_date="$(date +%Y-%m-%d)"
previous_log_date="$(date -d '1 day ago' +%Y-%m-%d 2>/dev/null || true)"

# Docker keeps the recent window; CloudDrive2's files are bounded to exactly
# today's and yesterday's daily logs.  Missing files/directories are normal.
failures=$(
    {
        "$DOCKER_BIN" logs "$CONTAINER" --since "$SINCE" 2>&1
        for log_date in "$current_log_date" "$previous_log_date"; do
            [ -n "$log_date" ] || continue
            log_file="$LOG_DIR/$log_date.log"
            [ -f "$log_file" ] && cat "$log_file"
        done
    } |
        sed -E $'s/\x1b\\[[0-9;]*m//g' |
        grep -E 'upload error for /' |
        grep -E 'UploadError\(Fatal|PermissionDenied\(' |
        sed -E 's/.*upload error for (.+): (UploadError|PermissionDenied).*/\1/' |
        sort -u
) || true
[ -n "$failures" ] || exit 0

mkdir -p "$(dirname "$SEEN")"
touch "$SEEN"

while IFS= read -r cloud_path; do
    [ -n "$cloud_path" ] || continue
    case "$cloud_path" in
        /*) ;;
        *) continue ;;
    esac
    case "$cloud_path" in
        */../*|*/..|../*|..) continue ;;
    esac
    if grep -Fxq "$cloud_path" "$SEEN"; then
        continue
    fi
    echo "$cloud_path" >> "$SEEN"
    rest="${cloud_path#/*/*/}"
    local_original="$LOCAL_ORIGINAL_ROOT/$rest"
    if [ "$rest" != "$cloud_path" ] && [ -f "$local_original" ] && [ ! -L "$local_original" ]; then
        alert "upload FATAL for $cloud_path — local original kept at $local_original; the mover uploads it again"
    else
        alert "upload FATAL for $cloud_path — no local original under $LOCAL_ORIGINAL_ROOT — NEEDS HUMAN"
    fi
done <<< "$failures"

exit 0
