#!/bin/bash
# CloudDrive FUSE mount and recorder-consumer bootstrap watchdog (Free/OCI3).
#
# Two distinct incidents are covered:
#   1. A dead CloudDrive FUSE endpoint can remain bound into recorder containers.
#   2. At host boot, Docker can start consumers before CloudDrive mounts. Docker
#      then creates the nested bind source on the system disk, which makes the
#      CloudDrive mountpoint non-empty and prevents CloudDrive from mounting.
#
# The consumer compose therefore uses restart=on-failure (no daemon-reboot
# autostart). This script is the only boot/start gate:
#   verify an exact CloudFS FUSE mount -> start/recreate consumers -> verify that
#   every container sees a FUSE filesystem.
#
# On a broken mount it stops consumers before touching the mount. Any files
# found underneath an *unmounted* mountpoint are moved to a recoverable
# quarantine; they are never deleted or hidden below a subsequent FUSE mount.
set -u

# OCI3's existing root crontab and the boot unit invoke this script directly.
# Load the optional root-owned authority here so both callers use the same
# paths; with no file, Free keeps its historical defaults below.
WATCHDOG_ENV_FILE=/opt/bilive/autoslice/recording-health.env
if [ -e "$WATCHDOG_ENV_FILE" ] || [ -L "$WATCHDOG_ENV_FILE" ]; then
    [ -f "$WATCHDOG_ENV_FILE" ] && [ ! -L "$WATCHDOG_ENV_FILE" ] || {
        echo "refusing unsafe watchdog env file: $WATCHDOG_ENV_FILE" >&2
        exit 1
    }
    WATCHDOG_ENV_OWNER_MODE="$(stat -c '%u:%a' "$WATCHDOG_ENV_FILE" 2>/dev/null || stat -f '%u:%Lp' "$WATCHDOG_ENV_FILE" 2>/dev/null || true)"
    [ "$WATCHDOG_ENV_OWNER_MODE" = "0:600" ] || {
        echo "refusing unsafe watchdog env owner/mode: $WATCHDOG_ENV_OWNER_MODE" >&2
        exit 1
    }
    set -a
    . "$WATCHDOG_ENV_FILE"
    set +a
fi

MOUNT="${AUTOSLICE_WATCHDOG_MOUNT:-/path/to/cloud-drive}"
PROBE_DIR="${AUTOSLICE_WATCHDOG_PROBE_DIR:-$MOUNT/live-streaming}"
BASE="${AUTOSLICE_WATCHDOG_BASE:-/opt/bilive/autoslice}"
ALERT="${AUTOSLICE_WATCHDOG_ALERT:-$BASE/reports/ALERT_MOUNT_WATCHDOG.txt}"
COOLDOWN_STAMP="${AUTOSLICE_WATCHDOG_COOLDOWN_STAMP:-$BASE/watchdog.last_repair}"
COOLDOWN_S="${AUTOSLICE_WATCHDOG_COOLDOWN_S:-1800}"
MOUNT_RETRIES="${AUTOSLICE_WATCHDOG_MOUNT_RETRIES:-24}"
RECORDER_RETRIES="${AUTOSLICE_WATCHDOG_RECORDER_RETRIES:-4}"
RETRY_SLEEP_S="${AUTOSLICE_WATCHDOG_RETRY_SLEEP_S:-5}"
RECORDER_SETTLE_S="${AUTOSLICE_WATCHDOG_RECORDER_SETTLE_S:-8}"
EXPECTED_SOURCE="${AUTOSLICE_WATCHDOG_EXPECTED_SOURCE:-CloudFS}"
# The mount probe may be a room below the bind root (OCI3 uses the room path
# while Docker binds its parent).  Keep Free's historical default intact.
EXPECTED_RECORDING_BIND_ROOT="${AUTOSLICE_WATCHDOG_EXPECTED_RECORDING_BIND_ROOT:-$PROBE_DIR}"
COMPOSE_FILE="${AUTOSLICE_WATCHDOG_COMPOSE_FILE:-/opt/bilive/compose.yml}"
CLOUDDRIVE_COMPOSE_FILE="${AUTOSLICE_WATCHDOG_CLOUDDRIVE_COMPOSE_FILE:-/path/to/clouddrive2/docker-compose.yml}"
QUARANTINE_ROOT="${AUTOSLICE_WATCHDOG_QUARANTINE_ROOT:-/opt/bilive/mount-fallback-quarantine}"

HEARTBEAT="${AUTOSLICE_WATCHDOG_HEARTBEAT:-$BASE/reports/heartbeat.txt}"
TICK_LOCK="${AUTOSLICE_WATCHDOG_TICK_LOCK:-$BASE/tick.lock}"
DISABLED_FLAG="${AUTOSLICE_WATCHDOG_DISABLED:-$BASE/DISABLED}"
STALL_ALERT="${AUTOSLICE_WATCHDOG_STALL_ALERT:-$BASE/reports/ALERT_RUNNER_STALLED.txt}"
STALL_AFTER_S="${AUTOSLICE_WATCHDOG_STALL_AFTER_S:-1800}"
SELF_HOLDER_RX="${AUTOSLICE_WATCHDOG_SELF_HOLDER_RX:-session_autoslice\.py}"
PROC_LOCKS="${AUTOSLICE_WATCHDOG_PROC_LOCKS:-/proc/locks}"
PROC_ROOT="${AUTOSLICE_WATCHDOG_PROC_ROOT:-/proc}"
MOUNTINFO="${AUTOSLICE_WATCHDOG_MOUNTINFO:-/proc/1/mountinfo}"
FUSE_CONNECTIONS_ROOT="${AUTOSLICE_WATCHDOG_FUSE_CONNECTIONS_ROOT:-/sys/fs/fuse/connections}"
MAINTENANCE_HOLD_ROOT="${AUTOSLICE_WATCHDOG_MAINTENANCE_HOLD_ROOT:-$BASE/reports}"
MAINTENANCE_HOLD_PATH="${AUTOSLICE_WATCHDOG_MAINTENANCE_HOLD_PATH:-}"
MAINTENANCE_HOLD_EXIT_CODE=75

DOCKER_BIN="${AUTOSLICE_WATCHDOG_DOCKER_BIN:-docker}"
STAT_BIN="${AUTOSLICE_WATCHDOG_STAT_BIN:-stat}"
FINDMNT_BIN="${AUTOSLICE_WATCHDOG_FINDMNT_BIN:-findmnt}"
FIND_BIN="${AUTOSLICE_WATCHDOG_FIND_BIN:-find}"
FUSERMOUNT_BIN="${AUTOSLICE_WATCHDOG_FUSERMOUNT_BIN:-fusermount}"
INSTALL_BIN="${AUTOSLICE_WATCHDOG_INSTALL_BIN:-install}"
MV_BIN="${AUTOSLICE_WATCHDOG_MV_BIN:-mv}"
SLEEP_BIN="${AUTOSLICE_WATCHDOG_SLEEP_BIN:-sleep}"
TIMEOUT_BIN="${AUTOSLICE_WATCHDOG_TIMEOUT_BIN:-timeout}"
UMOUNT_BIN="${AUTOSLICE_WATCHDOG_UMOUNT_BIN:-umount}"
PYTHON_BIN="${AUTOSLICE_WATCHDOG_PYTHON_BIN:-python3}"
LS_BIN="${AUTOSLICE_WATCHDOG_LS_BIN:-ls}"
PROBE_TIMEOUT_S="${AUTOSLICE_WATCHDOG_PROBE_TIMEOUT_S:-25}"
# The release transaction passes the CLI its authority binds.  Without it, a
# versioned host (current -> versions/<commit>) uses the published version; only
# a host that never had a versioned deployment keeps the legacy mutable repo.
PROBE_ONLY=0

ts() { date -u +"%Y-%m-%dT%H:%M:%SZ"; }
say() { echo "[$(ts)] $*"; }
alert() {
    mkdir -p "$(dirname "$ALERT")"
    echo "$(ts) $*" >> "$ALERT"
    say "$*"
}

stall_alert() {
    mkdir -p "$(dirname "$STALL_ALERT")"
    echo "$(ts) $*" >> "$STALL_ALERT"
    say "$*"
}

maintenance_hold_block_reason() {
    # Recovery incidents install a root-owned hold below the local reports
    # tree before disabling the mount lane. Both normal watchdog runs and the
    # record-health ``--probe-only`` cron must consume that authority *before*
    # touching CloudFS: even a read-only ``ls`` can leave an unkillable D-state
    # child when the provider endpoint is hung.
    "$PYTHON_BIN" -B - "$MAINTENANCE_HOLD_ROOT" "$MAINTENANCE_HOLD_PATH" <<'PYHOLD'
import json
import os
import stat
import sys
from pathlib import Path

HOLD_SCHEMA = "clouddrive-source-recovery-hold.v1"
ACTIVE = "ACTIVE_MAINTENANCE_HOLD"

def safe_json(path, label):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ValueError(f"{label} metadata unreadable: {type(exc).__name__}") from exc
    mode = stat.S_IMODE(info.st_mode)
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or mode != 0o600
        or info.st_nlink != 1
        or info.st_size > 1_000_000
    ):
        raise ValueError(
            f"{label} metadata unsafe: owner={info.st_uid} mode={mode:o} "
            f"nlink={info.st_nlink} size={info.st_size}"
        )
    payload = path.read_bytes()
    after = os.lstat(path)
    if (
        (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
        != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        or len(payload) != info.st_size
    ):
        raise ValueError(f"{label} changed during read")
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} metadata invalid: {type(exc).__name__}") from exc
    if not isinstance(document, dict):
        raise ValueError(f"{label} metadata invalid: expected object")
    return payload, document


root = Path(sys.argv[1])
explicit = sys.argv[2]
candidates = (
    [Path(explicit)]
    if explicit
    else sorted(root.glob("clouddrive-source-recovery-*/HOLD.json"))
)

for path in candidates:
    try:
        payload, document = safe_json(path, "maintenance hold")
    except FileNotFoundError:
        continue
    except ValueError as exc:
        print(f"{exc}: {path}")
        raise SystemExit(0)
    if document.get("schema_version") != HOLD_SCHEMA:
        print(f"maintenance hold metadata invalid: {path}: unsupported schema")
        raise SystemExit(0)
    if document.get("status") != ACTIVE:
        continue
    if document.get("restoration_required") is not True:
        print(f"maintenance hold metadata invalid: {path}: restoration_required")
        raise SystemExit(0)
    print(f"maintenance hold active: {path}")
    raise SystemExit(0)

raise SystemExit(1)
PYHOLD
}

exit_if_maintenance_hold_blocks_probes() {
    hold_reason=$(maintenance_hold_block_reason)
    hold_rc=$?
    case "$hold_rc" in
        0)
            say "$hold_reason; watchdog probe/repair skipped"
            exit "$MAINTENANCE_HOLD_EXIT_CODE"
            ;;
        1)
            return 0
            ;;
        *)
            say "maintenance hold check failed closed (rc=$hold_rc); watchdog probe/repair skipped"
            exit "$MAINTENANCE_HOLD_EXIT_CODE"
            ;;
    esac
}

tick_lock_holders() {
    # /proc/locks identifies the locked file by MAJ:MIN:INODE (the kernel
    # prints "%02x:%02x:%lu"), so derive the same key from the lock file.
    # the tick lock was held for seven hours by an orphaned process
    # and every blocked cron tick exited silently — nobody could name the
    # holder afterwards because nothing ever recorded it.
    [ -e "$TICK_LOCK" ] || return 0
    [ -r "$PROC_LOCKS" ] || return 0
    dev_hex=$("$STAT_BIN" -c '%D' "$TICK_LOCK" 2>/dev/null) || return 0
    inode=$("$STAT_BIN" -c '%i' "$TICK_LOCK" 2>/dev/null) || return 0
    [ -n "$dev_hex" ] && [ -n "$inode" ] || return 0
    while [ "${#dev_hex}" -lt 4 ]; do dev_hex="0$dev_hex"; done
    maj=${dev_hex%??}
    min=${dev_hex#"$maj"}
    key="$maj:$min:$inode"
    pids=$(
        awk -v key="$key" \
            '{for (i = 2; i <= NF; i++) if ($i == key) print $(i - 1)}' \
            "$PROC_LOCKS" 2>/dev/null
    )
    for pid in $pids; do
        cmd=$(tr '\0' ' ' < "$PROC_ROOT/$pid/cmdline" 2>/dev/null)
        [ -n "$cmd" ] || cmd="(cmdline unreadable)"
        echo "pid=$pid cmd=$cmd"
    done
}

check_runner_not_starved() {
    # A cron tick rejected by `flock -n tick.lock` writes NOTHING: no log line, no
    # heartbeat, no alert.  On that silence hid a seven-hour outage.
    # The heartbeat's own age is the only signal that survives starvation.
    [ -e "$DISABLED_FLAG" ] && return 0   # paused on purpose (deploy/operator)
    [ -f "$HEARTBEAT" ] || return 0       # fresh base: nothing to compare yet
    last=$("$STAT_BIN" -c '%Y' "$HEARTBEAT" 2>/dev/null) || return 0
    [ -n "$last" ] || return 0
    age=$(( $(date +%s) - last ))
    [ "$age" -gt "$STALL_AFTER_S" ] || return 0
    holders=$(tick_lock_holders)
    # The heartbeat is only written at tick END, and a marathon batch legitimately
    # runs for hours (one healthy tick spanned 09:40→11:42).  A tick
    # holding its own lock is working, not starved — the incident shape is a
    # FOREIGN holder, so only that raises the alarm.  Crying wolf on every long
    # batch would retire this alert within a week.
    if echo "$holders" | grep -Eq "$SELF_HOLDER_RX"; then
        say "tick.lock held by the runner's own tick for ${age}s — working, not starved"
        return 0
    fi
    if [ -z "$holders" ]; then
        holders="(none in $PROC_LOCKS — cron itself may be dead)"
    else
        holders=$(echo "$holders" | tr '\n' ';')
    fi
    stall_alert "runner STALLED: heartbeat ${age}s old (> ${STALL_AFTER_S}s) with no DISABLED flag; tick.lock holder(s): $holders — NEEDS HUMAN"
}

mount_value() {
    field=$1
    command -v "$FINDMNT_BIN" >/dev/null 2>&1 || return 1
    if command -v "$TIMEOUT_BIN" >/dev/null 2>&1; then
        "$TIMEOUT_BIN" 10 "$FINDMNT_BIN" -n -T "$MOUNT" -o "$field" \
            2>/dev/null | tr -d '\r\n'
    else
        "$FINDMNT_BIN" -n -T "$MOUNT" -o "$field" \
            2>/dev/null | tr -d '\r\n'
    fi
}

mount_is_real() {
    target=$(mount_value TARGET) || return 1
    fstype=$(mount_value FSTYPE) || return 1
    source=$(mount_value SOURCE) || return 1
    [ "$target" = "$MOUNT" ] || return 1
    case "$fstype" in
        fuse|fuse.*) ;;
        *) return 1 ;;
    esac
    [ "$source" = "$EXPECTED_SOURCE" ]
}

probe_directory_readable() {
    # GNU timeout waits for a D-state FUSE child forever even after SIGKILL.
    # Spawn the probe with close_fds in its own process group; on deadline the
    # controller exits without wait(), allowing the recovery path to abort the
    # exact kernel connection that will finally release the orphaned child.
    "$PYTHON_BIN" -B - "$LS_BIN" "$PROBE_DIR" "$PROBE_TIMEOUT_S" <<'PYPROBE'
import math
import os
import signal
import subprocess
import sys
import time

ls_bin, probe_dir, raw_timeout = sys.argv[1:]
try:
    timeout_seconds = float(raw_timeout)
except ValueError:
    raise SystemExit(2)
if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
    raise SystemExit(2)
with open(os.devnull, "rb") as stdin, open(os.devnull, "wb") as output:
    process = subprocess.Popen(
        [ls_bin, probe_dir],
        stdin=stdin,
        stdout=output,
        stderr=output,
        close_fds=True,
        start_new_session=True,
    )
    deadline = time.monotonic() + timeout_seconds
    while process.poll() is None and time.monotonic() < deadline:
        time.sleep(min(0.1, max(timeout_seconds / 10, 0.01)))
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        raise SystemExit(1)
    raise SystemExit(process.returncode)
PYPROBE
}

probe() {
    mount_is_real && probe_directory_readable
}

consumer_mount_ok() {
    container=$1
    path=$2
    running=$(
        "$TIMEOUT_BIN" 10 "$DOCKER_BIN" inspect \
            -f '{{.State.Running}}' "$container" 2>/dev/null
    ) || return 1
    [ "$running" = "true" ] || return 1
    container_fstype=$(
        "$TIMEOUT_BIN" 25 "$DOCKER_BIN" exec "$container" \
            stat -f -c '%T' "$path" 2>/dev/null | tr -d '\r\n'
    ) || return 1
    case "$container_fstype" in
        fuse*) return 0 ;;
        *) return 1 ;;
    esac
}

consumer_bind_source_ok() {
    container=$1
    path=$2
    template="{{range .Mounts}}{{if eq .Destination \"$path\"}}{{if eq .Type \"bind\"}}{{.Source}}{{end}}{{end}}{{end}}"
    source=$(
        "$TIMEOUT_BIN" 10 "$DOCKER_BIN" inspect -f "$template" "$container" 2>/dev/null
    ) || return 1
    source=$(printf '%s' "$source" | tr -d '\r\n')
    [ "$source" = "$EXPECTED_RECORDING_BIND_ROOT" ]
}

all_consumers_ok() {
    consumer_bind_source_ok bililive_adapter /adapter/Videos &&
        consumer_mount_ok bililive_adapter /adapter/Videos &&
        consumer_bind_source_ok bililive_recorder /rec/Videos &&
        consumer_mount_ok bililive_recorder /rec/Videos &&
        consumer_bind_source_ok bilive_record /app/Videos &&
        consumer_mount_ok bilive_record /app/Videos
}

stop_consumers() {
    for container in bililive_recorder bililive_adapter bilive_record; do
        "$DOCKER_BIN" stop "$container" > /dev/null 2>&1 || true
    done
}

STALE_FUSE_MINOR=""
STALE_FUSE_WAITING="unknown"

resolve_stale_fuse_connection() {
    # Validate the exact host-namespace mount and connection before stopping
    # CloudDrive. Ambiguous ownership must have zero container side effects.
    STALE_FUSE_MINOR=""
    STALE_FUSE_WAITING="unknown"
    [ -f "$MOUNTINFO" ] && [ ! -L "$MOUNTINFO" ] || {
        alert "repair FAILED: host PID 1 mountinfo is unavailable or unsafe — NEEDS HUMAN"
        return 1
    }
    rows=$(
        awk -v target="$MOUNT" -v expected_source="$EXPECTED_SOURCE" '
            $5 == target {
                separator = 0
                for (field = 7; field <= NF; field++) {
                    if ($field == "-") {
                        separator = field
                        break
                    }
                }
                if (separator > 0 && $(separator + 1) ~ /^fuse([.]|$)/ && $(separator + 2) == expected_source && $3 ~ /^[0-9]+:[0-9]+$/) {
                    print $3
                } else {
                    print "UNSAFE"
                }
            }
        ' "$MOUNTINFO"
    ) || {
        alert "repair FAILED: cannot inspect the host PID 1 mount namespace — NEEDS HUMAN"
        return 1
    }
    [ -n "$rows" ] || return 0
    count=$(printf '%s\n' "$rows" | awk 'NF { count += 1 } END { print count + 0 }')
    [ "$count" -eq 1 ] && [ "$rows" != UNSAFE ] || {
        alert "repair FAILED: exact CloudFS mount has ambiguous or unsafe mountinfo — NEEDS HUMAN"
        return 1
    }
    device_minor=${rows#*:}
    case "$device_minor" in
        ''|*[!0-9]*)
            alert "repair FAILED: exact CloudFS mount has an invalid FUSE device id — NEEDS HUMAN"
            return 1
            ;;
    esac
    connection="$FUSE_CONNECTIONS_ROOT/$device_minor"
    abort_file="$connection/abort"
    waiting_file="$connection/waiting"
    if [ ! -e "$connection" ]; then
        say "exact CloudFS mount has no live kernel FUSE connection; continuing with detach"
        return 0
    fi
    [ -d "$connection" ] && [ ! -L "$connection" ] && [ -w "$abort_file" ] && [ ! -L "$abort_file" ] || {
        alert "repair FAILED: FUSE connection $device_minor is unavailable or unsafe — NEEDS HUMAN"
        return 1
    }
    STALE_FUSE_MINOR=$device_minor
    if [ -f "$waiting_file" ] && [ ! -L "$waiting_file" ]; then
        STALE_FUSE_WAITING=$(cat "$waiting_file" 2>/dev/null || echo unknown)
    fi
}

stop_clouddrive() {
    if ! "$DOCKER_BIN" stop clouddrive2 > /dev/null 2>&1; then
        alert "repair FAILED: docker stop clouddrive2 returned non-zero — NEEDS HUMAN"
        return 1
    fi
}

abort_stale_fuse_connection() {
    [ -n "$STALE_FUSE_MINOR" ] || return 0
    connection="$FUSE_CONNECTIONS_ROOT/$STALE_FUSE_MINOR"
    abort_file="$connection/abort"
    # Stopping CloudDrive may itself release the connection. That is already a
    # successful detach precondition, not a reason to recreate a stale id.
    if [ ! -e "$connection" ]; then
        say "stale CloudFS FUSE connection $STALE_FUSE_MINOR disappeared after CloudDrive stopped"
        return 0
    fi
    [ -d "$connection" ] && [ ! -L "$connection" ] && [ -w "$abort_file" ] && [ ! -L "$abort_file" ] || {
        alert "repair FAILED: FUSE connection $STALE_FUSE_MINOR drifted after CloudDrive stopped — NEEDS HUMAN"
        return 1
    }
    if ! printf '1\n' > "$abort_file"; then
        alert "repair FAILED: could not abort stale FUSE connection $STALE_FUSE_MINOR — NEEDS HUMAN"
        return 1
    fi
    alert "aborted stale CloudFS FUSE connection $STALE_FUSE_MINOR (waiting=$STALE_FUSE_WAITING) after CloudDrive stopped"
}

recreate_clouddrive() {
    # Reusing the stopped container can preserve its rshared mount namespace
    # peer and reproduce the dead CloudFS endpoint. Recreate only this service,
    # while pinning the already-present local image and forbidding pull/build.
    if ! "$DOCKER_BIN" compose -f "$CLOUDDRIVE_COMPOSE_FILE" up -d \
        --force-recreate --no-deps --no-build --pull never clouddrive2 \
        > /dev/null 2>&1; then
        alert "repair FAILED: CloudDrive force-recreate returned non-zero — NEEDS HUMAN"
        return 1
    fi
}

verify_consumers() {
    for attempt in $(seq 1 "$RECORDER_RETRIES"); do
        if all_consumers_ok; then
            alert "consumer gate COMPLETE: adapter, recorder and tooling all see CloudFS"
            return 0
        fi
        say "consumer mount verification retry $attempt/$RECORDER_RETRIES"
        "$SLEEP_BIN" "$RETRY_SLEEP_S"
    done
    alert "consumer gate FAILED: one or more consumers do not see a FUSE recording path — NEEDS HUMAN"
    return 1
}

start_consumers() {
    if ! "$DOCKER_BIN" compose -f "$COMPOSE_FILE" up -d --force-recreate; then
        alert "consumer start FAILED: docker compose up returned non-zero — NEEDS HUMAN"
        return 1
    fi
    "$SLEEP_BIN" "$RECORDER_SETTLE_S"
    verify_consumers
}

quarantine_unmounted_contents() {
    # Never move files out of a mounted filesystem. -M checks the exact
    # mountpoint, unlike -T which otherwise falls back to the root filesystem.
    if [ -L "$MOUNT" ]; then
        alert "repair FAILED: unmounted mountpoint is a symlink — NEEDS HUMAN"
        return 1
    fi
    if [ ! -e "$MOUNT" ]; then
        say "unmounted mountpoint disappeared with the stale FUSE endpoint; no fallback entries to preserve"
        return 0
    fi
    if [ ! -d "$MOUNT" ]; then
        alert "repair FAILED: unmounted mountpoint is not a directory — NEEDS HUMAN"
        return 1
    fi
    if "$TIMEOUT_BIN" 10 "$FINDMNT_BIN" -n -M "$MOUNT" > /dev/null 2>&1; then
        alert "repair FAILED: $MOUNT is still a mountpoint after unmount — NEEDS HUMAN"
        return 1
    fi
    case "$QUARANTINE_ROOT" in
        "$MOUNT"|"$MOUNT"/*)
            alert "repair FAILED: quarantine root is inside the mountpoint — NEEDS HUMAN"
            return 1
            ;;
    esac
    first_entry=$(
        "$TIMEOUT_BIN" 10 "$FIND_BIN" "$MOUNT" \
            -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null
    ) || {
        alert "repair FAILED: cannot inspect the unmounted mountpoint — NEEDS HUMAN"
        return 1
    }
    [ -n "$first_entry" ] || return 0

    quarantine="$QUARANTINE_ROOT/$(date -u +%Y%m%dT%H%M%SZ)-$$"
    "$INSTALL_BIN" -d -m 700 "$quarantine" || return 1
    while IFS= read -r -d '' entry; do
        if ! "$MV_BIN" -- "$entry" "$quarantine/"; then
            alert "repair FAILED: could not preserve fallback entry $entry — NEEDS HUMAN"
            return 1
        fi
    done < <("$FIND_BIN" "$MOUNT" -mindepth 1 -maxdepth 1 -print0)
    alert "preserved system-disk fallback entries in $quarantine"
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --probe-only)
            [ "$PROBE_ONLY" -eq 0 ] || {
                echo "duplicate --probe-only" >&2
                exit 2
            }
            PROBE_ONLY=1
            shift
            ;;
        *)
            echo "usage: $0 [--probe-only]" >&2
            exit 2
            ;;
    esac
done

if [ "$PROBE_ONLY" -eq 1 ]; then
    exit_if_maintenance_hold_blocks_probes
    probe
    exit $?
fi

exit_if_maintenance_hold_blocks_probes

# Independent of mount health: a healthy mount with a starved runner is still
# a dead pipeline, and this is the only cron line that keeps running when
# runner.lock is held.
check_runner_not_starved

if probe; then
    if all_consumers_ok; then
        exit 0
    fi
    alert "real CloudFS mount is healthy but recorder consumers are absent or stale; bootstrapping"
    start_consumers
    exit $?
fi

alert "real CloudFS mount probe FAILED ($PROBE_DIR)"
# This ordering is critical: no consumer may recreate nested bind-source
# directories while CloudDrive is trying to mount.
stop_consumers

if [ -f "$COOLDOWN_STAMP" ]; then
    last=$(cat "$COOLDOWN_STAMP" 2>/dev/null || echo 0)
    now=$(date +%s)
    if [ $((now - last)) -lt "$COOLDOWN_S" ]; then
        alert "repair skipped: last repair $((now - last))s ago (< ${COOLDOWN_S}s cooldown); consumers remain stopped — NEEDS HUMAN"
        exit 1
    fi
fi
date +%s > "$COOLDOWN_STAMP"

alert "repair start: consumers stopped; validating stale endpoint ownership"
if ! resolve_stale_fuse_connection; then
    exit 1
fi
alert "repair: stopping CloudDrive before aborting the host-namespace endpoint"
if ! stop_clouddrive; then
    exit 1
fi
if ! abort_stale_fuse_connection; then
    recreate_clouddrive > /dev/null 2>&1 || true
    exit 1
fi
"$FUSERMOUNT_BIN" -uz "$MOUNT" > /dev/null 2>&1 || true
"$UMOUNT_BIN" -l "$MOUNT" > /dev/null 2>&1 || true
if ! quarantine_unmounted_contents; then
    recreate_clouddrive > /dev/null 2>&1 || true
    exit 1
fi

if ! recreate_clouddrive; then
    exit 1
fi

healthy=0
for _ in $(seq 1 "$MOUNT_RETRIES"); do
    if probe; then
        healthy=1
        break
    fi
    "$SLEEP_BIN" "$RETRY_SLEEP_S"
done
if [ "$healthy" -ne 1 ]; then
    alert "repair FAILED: exact CloudFS FUSE mount did not recover — NEEDS HUMAN"
    exit 1
fi

alert "real CloudFS mount recovered; recreating recorder consumers"
start_consumers
