"""An OPEN recording gap reaches the admin, again while it stays open, and never twice for one look.

The lane's discover ledger lists every gap of a day (`recording_coverage.gaps`, status OPEN / WAIVED / FILLED;
docs/pipeline/10-source-recording.md).  Nothing read that list: 12-05's 66 missing minutes sat OPEN for a day and a half.  Here
each OPEN gap becomes one event of the admin inbox (`admin_inbox.open_event`, the one place the repository writes there), keyed
by its day and interval, so a second post of the same gap replaces the first instead of adding to it (a reminder also wakes the admin again).

The media host that runs the rounds has no admin inbox; the machine that has one reads the ledger (`--ledger`, or `--ssh HOST:PATH`
over a read-only `cat`) the way the slice monitor reads the host, and posts.  What it already posted is in its own state file:

* a gap not in the state is posted at once;
* a gap in the state is posted again once `REMIND_AFTER_S` has passed since its last post and it is still OPEN, or at once when the state of
  its official replay changed since (found, downloader missing, refused, landed: replay_rescue_state.describe), so a failure the admin has
  to fix reaches them when it happens;
* a gap in the state that is no longer OPEN (filled, waived, narrowed away) gets one quiet closing event and leaves the state.

    python -m src.autoslice.manual_lane.gap_alert post --project P --state F (--ledger PATH | --ssh HOST:PATH) [--now EPOCH]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from .admin_inbox import RunCommand, close_event, open_event
from .discover_coverage import Gap, gap_label
from .replay_rescue_state import replay_key, replay_text

# 6 hours: the slice monitor lists a host alert for this long after its last write and drops it after
# (scripts/slice_monitor.py run_autoslice_probe, `fresh = (now - mtime) < 6 * 3600`): an alert nobody renewed in that
# time is over for the one reading it, so a gap still OPEN is put in front of the admin again at the same period.
REMIND_AFTER_S: Final = 6 * 3600
STATE_SCHEMA: Final = "manual-lane.gap-alerts.v1"
EVENT_SCHEMA: Final = "manual-lane.gap-event.v1"
TASK_PREFIX: Final = "recording-gap"


@dataclass(frozen=True)
class GapEvent:
    date: str
    gap: Gap
    replay: str          # the state of the official replay for this gap (replay_rescue_state.replay_text): what the rescue has done about it
    replay_key: str = ""  # replay_rescue_state.replay_key: changes when that state really changes

    @property
    def key(self) -> str:
        return f"{self.date}|{self.gap['start']}|{self.gap['end']}"

    @property
    def task(self) -> str:
        return f"{TASK_PREFIX}-{self.date}-{self.gap['start'][11:19].replace(':', '')}"

    def document(self, first_at: float, reminders: int) -> dict[str, Any]:
        gap = self.gap
        return {"schema": EVENT_SCHEMA, "date": self.date, "start": gap["start"], "end": gap["end"], "seconds": gap["seconds"],
                "files": gap["files"], "official_replay": self.replay, "first_posted_at": first_at, "reminders": reminders}

    def summary(self) -> str:
        gap = self.gap
        return (f"{self.date} 录像缺口 {gap_label(gap)}（{gap['seconds']:g} 秒）还是 OPEN；相关录像：{'、'.join(gap['files']) or '没有'}；"
                f"官方回放：{self.replay}")

    question = ("缺口由自动补救处理（先别处录像，再官方回放）；上面「官方回放」一栏是它的状态。要自己处理、或这段不要了（登记放弃："
                "recording-gap-waivers.json）才需要回答；不处理它会一直是 OPEN，等它的片也一直停着。")


def open_gaps(days: Mapping[str, Any]) -> list[GapEvent]:
    """Every OPEN gap of the discover ledger's `days`, oldest first."""
    found = [GapEvent(date, gap, replay_text(day, gap), replay_key(day, gap)) for date, day in days.items()
             for gap in day.get("recording_coverage", {}).get("gaps", []) if gap.get("status") == "OPEN"]
    return sorted(found, key=lambda e: (e.date, e.gap["start"], e.gap["end"]))


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema": STATE_SCHEMA, "gaps": {}}
    state: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    if state.get("schema") != STATE_SCHEMA:
        raise ValueError(f"unexpected schema in {path}: {state.get('schema')!r}")
    return state


def post_due(days: Mapping[str, Any], state_path: Path, *, project: str, now: float, run: RunCommand | None = None) -> dict[str, list[str]]:
    """Post what is due for the ledger's `days`; returns the tasks posted ("opened", "reminded") and closed ("closed").  The state
    is written after each post, so a post that fails is tried again by the next call and the ones before it are not repeated."""
    state = load_state(state_path)
    known: dict[str, Any] = state["gaps"]
    events = {e.key: e for e in open_gaps(days)}
    done: dict[str, list[str]] = {"opened": [], "reminded": [], "closed": []}
    evidence_dir = state_path.parent
    for key, event in events.items():
        seen = known.get(key)
        if seen is not None and now - float(seen["last_at"]) < REMIND_AFTER_S and seen.get("replay_key") == event.replay_key:
            continue
        first_at = float(seen["first_at"]) if seen is not None else now
        reminders = int(seen["reminders"]) + 1 if seen is not None else 0
        evidence = evidence_dir / f"{event.task}.json"
        evidence.write_text(json.dumps(event.document(first_at, reminders), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        open_event(project, event.task, event.summary(), evidence=evidence, question=event.question, renew=seen is not None, run=run)
        known[key] = {"task": event.task, "first_at": first_at, "last_at": now, "reminders": reminders, "replay_key": event.replay_key}
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        done["reminded" if seen is not None else "opened"].append(event.task)
    for key in [k for k in known if k not in events]:
        task = str(known[key]["task"])
        evidence = evidence_dir / f"{task}.json"
        close_event(project, task, f"{key.split('|')[0]} 录像缺口 {key.split('|')[1]}–{key.split('|')[2]} 不再是 OPEN（已补上、已放弃或缺口已缩小）",
                    evidence=evidence, quiet=True, run=run)
        del known[key]
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        done["closed"].append(task)
    return done


def read_ledger_days(ledger: Path | None, ssh: str | None) -> Mapping[str, Any]:
    """The discover ledger's days, from a file or read-only over ssh (`HOST:PATH`)."""
    if (ledger is None) == (ssh is None):
        raise ValueError("name the ledger once: --ledger PATH or --ssh HOST:PATH")
    if ssh is not None:
        host, _, remote = ssh.partition(":")
        done = subprocess.run(["ssh", host, "cat", remote], capture_output=True, text=True, check=True, timeout=60)
        text = done.stdout
    else:
        assert ledger is not None
        text = ledger.read_text(encoding="utf-8")
    days: Mapping[str, Any] = json.loads(text)["days"]
    return days


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="post the OPEN recording gaps of the discover ledger to the admin inbox")
    sub = parser.add_subparsers(dest="command", required=True)
    post = sub.add_parser("post")
    post.add_argument("--project", required=True)
    post.add_argument("--state", type=Path, required=True)
    post.add_argument("--ledger", type=Path)
    post.add_argument("--ssh", help="HOST:PATH of the discover ledger, read with `ssh HOST cat PATH`")
    post.add_argument("--now", type=float)
    args = parser.parse_args(argv)
    args.state.parent.mkdir(parents=True, exist_ok=True)
    done = post_due(read_ledger_days(args.ledger, args.ssh), args.state, project=args.project,
                    now=time.time() if args.now is None else args.now)
    print(json.dumps(done, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
