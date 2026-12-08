"""Outcome metrics of the manual lane, appended to one JSONL file: how long a finished clip took, and how long a fix took to go live.

Two numbers, each judged against the median of the recent ones (维护者 2010-06-10: measure results, not volume):
  * clip: `total_s`, from the clip state's `created_at` (it entered the lane) to the review step's `at` (the package is ready;
    the upload waits for authorisation and is not production).  Waits are inside the number: it is the latency to a finished
    package.  `slowest_step` names the longest gap between consecutive step finishes, and the per-step model-call counts and
    over-budget steps (call_budget) are recorded beside it.
  * deploy: for each production deploy, the median over its non-merge commits of (deploy time - commit time).  The deploy time is
    `checked_at_utc` of the deploy's registration record (feature-overlays/overflow-registration-*/registration.json, the only
    durable per-deploy record); it follows the `current` switch by about a minute.
A row is worse when its number is more than FACTOR times the median of the previous WINDOW rows of its kind (needs MIN_BASE of
them).  FACTOR is a first value with no data behind it: it is a flag for a person to look, nothing stops.  The report goes to the
admin inbox when asked (`--admin-project`) and the exit code is 3.

    python -m src.autoslice.manual_lane.pipeline_metrics clips   --task-dir T --out F [--limit N] [--admin-project P]
    python -m src.autoslice.manual_lane.pipeline_metrics deploys --records DIR --repo R --out F [--limit N] [--admin-project P]
    python -m src.autoslice.manual_lane.pipeline_metrics budgets --task-dir T [--clips N] [--write]
    python -m src.autoslice.manual_lane.pipeline_metrics show    --out F [--last N]
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from src.autoslice.base.cpa_gemini_client import JsonMap, JsonObject, JsonValue

from . import call_budget, cost_summary

FACTOR = 2.0
WINDOW = 10
MIN_BASE = 3
UPLOAD = "upload"           # the one step after production: it waits for authorisation, so it is not part of a clip's time
EXIT_WORSE = 3
ADMIN_TASK = "pipeline-metrics"
RunCommand = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _obj(value: object) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _time(text: object) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _iso(stamp: datetime) -> str:
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hours(seconds: object) -> str:
    return f"{seconds / 3600:.2f} h" if isinstance(seconds, (int, float)) else "-"


@dataclass(frozen=True)
class ClipMetric:
    cid: str
    finished_at: str
    total_s: int
    slowest_step: str
    slowest_s: int
    calls: dict[str, int]


def clip_metric(state: JsonMap, clip_dir: Path) -> ClipMetric | None:
    """The finished clip's numbers, or None while its review step is not DONE (the package is not ready)."""
    steps = _obj(state.get("steps"))
    review = _obj(steps.get("review"))
    clip = _obj(state.get("clip"))
    start, end = _time(state.get("created_at")), _time(review.get("at"))
    if review.get("status") != "DONE" or start is None or end is None or not isinstance(clip.get("cid"), str):
        return None
    # A step finished before the state existed was inherited from the clip this one succeeds; it is not this clip's time.
    done = sorted((at, name) for name, block in steps.items()
                  if name != UPLOAD and _obj(block).get("status") == "DONE" and (at := _time(_obj(block).get("at"))) and at >= start)
    gaps = [(int((at - before).total_seconds()), name) for (before, _), (at, name) in zip([(start, ""), *done], done, strict=False)]
    slowest_s, slowest = max(gaps, default=(0, ""))
    calls = call_budget.step_counts(cost_summary.summarize_clip(state, clip_dir, text_receipts={}))
    return ClipMetric(str(clip["cid"]), _iso(end), int((end - start).total_seconds()), slowest, slowest_s, calls)


@dataclass(frozen=True)
class Deploy:
    commit: str
    deployed_at: datetime


def read_deploys(records: Path) -> tuple[list[Deploy], int]:
    """(deploys oldest first, number of records that do not name exactly one repository commit).

    Each record is <records>/<name>/registration.json.  Several records of one commit: the first is when it went live."""
    first: dict[str, datetime] = {}
    ignored = 0
    for path in sorted(records.glob("*/registration.json")):
        doc = _obj(json.loads(path.read_text(encoding="utf-8")))
        workers = doc.get("workers")
        commits = {c for w in (workers if isinstance(workers, list) else [])
                   if isinstance(c := _obj(_obj(w).get("installation")).get("commit"), str)}
        at = _time(doc.get("checked_at_utc"))
        if doc.get("status") != "REGISTERED" or len(commits) != 1 or at is None:
            ignored += 1
            continue
        commit = next(iter(commits))
        first[commit] = min(at, first.get(commit, at))
    return sorted((Deploy(c, at) for c, at in first.items()), key=lambda d: d.deployed_at), ignored


def _commit_times(repo: Path, before: str, after: str) -> list[int]:
    """Committer times of the non-merge commits the deploy `after` brought over the deploy `before`."""
    run = subprocess.run(["git", "-C", str(repo), "log", "--no-merges", "--format=%ct", f"{before}..{after}"],
                         capture_output=True, text=True, check=False)
    if run.returncode != 0:
        raise ValueError(f"git log {before[:9]}..{after[:9]} failed in {repo}: {run.stderr.strip()[-200:]}")
    return [int(line) for line in run.stdout.split()]


def deploy_row(repo: Path, before: Deploy, after: Deploy) -> JsonObject:
    times = _commit_times(repo, before.commit, after.commit)
    leads = sorted(int(after.deployed_at.timestamp()) - t for t in times)
    row: JsonObject = {"kind": "deploy", "commit": after.commit, "prev_commit": before.commit,
                       "deployed_at": _iso(after.deployed_at), "n_commits": len(leads)}
    if leads:
        row.update(lead_median_s=int(statistics.median(leads)), lead_min_s=leads[0], lead_max_s=leads[-1])
    return row


def clip_row(metric: ClipMetric) -> JsonObject:
    calls: JsonObject = dict(metric.calls)
    over: list[JsonValue] = [f"{o.step} {o.calls}/{o.budget}" for o in call_budget.over_counts(metric.calls)]
    return {"kind": "clip", "cid": metric.cid, "finished_at": metric.finished_at, "total_s": metric.total_s,
            "slowest_step": metric.slowest_step, "slowest_s": metric.slowest_s, "calls": calls, "over_budget": over}


# kind -> (the identity of a row, the time it is ordered by, the one number)
KINDS: dict[str, tuple[str, str, str]] = {"clip": ("cid", "finished_at", "total_s"), "deploy": ("commit", "deployed_at", "lead_median_s")}


def read_rows(path: Path) -> list[JsonObject]:
    if not path.is_file():
        return []
    rows: list[JsonObject] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                row = json.loads(line)
            except ValueError as exc:
                raise ValueError(f"{path}:{number}: not JSON ({exc})") from exc
            if not isinstance(row, dict) or row.get("kind") not in KINDS:
                raise ValueError(f"{path}:{number}: a metrics row needs kind clip or deploy")
            rows.append(row)
    return rows


def judge(row: JsonObject, earlier: Sequence[JsonObject]) -> str:
    """Why `row` is worse than the recent median, or '' (also when there are not yet MIN_BASE rows to compare with)."""
    identity, when, number = KINDS[str(row["kind"])]
    value = row.get(number)
    base = [v for r in sorted((r for r in earlier if r.get("kind") == row["kind"]), key=lambda r: str(r.get(when)))
            if type(v := r.get(number)) is int][-WINDOW:]
    if type(value) is not int or len(base) < MIN_BASE:
        return ""
    median = statistics.median(base)
    if value <= FACTOR * median:
        return ""
    label = "总耗时" if row["kind"] == "clip" else "改到上线（该次上线各提交的中位数）"
    return f"{row[identity]} {label} {_hours(value)}，近 {len(base)} 条中位数 {_hours(median)}，超过 {FACTOR} 倍"


def append_rows(out: Path, new: Sequence[JsonObject], recorded_at: str) -> list[str]:
    """Append the rows not yet in `out` (same kind and identity), oldest first, each judged against the rows before it.
    Returns the worse-than-median reports of the appended rows."""
    rows = read_rows(out)
    seen = {(r["kind"], r.get(KINDS[str(r["kind"])][0])) for r in rows}
    reports: list[str] = []
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8") as sink:
        for row in sorted(new, key=lambda r: (str(r.get(KINDS[str(r["kind"])][1])))):
            if (row["kind"], row.get(KINDS[str(row["kind"])][0])) in seen:
                continue
            reason = judge(row, rows)
            full: JsonObject = {**row, "recorded_at": recorded_at, "worse": reason}
            sink.write(json.dumps(full, ensure_ascii=False, sort_keys=True) + "\n")
            rows.append(full)
            seen.add((row["kind"], row.get(KINDS[str(row["kind"])][0])))
            if reason:
                reports.append(reason)
    return reports


def finished_clips(task: Path) -> list[ClipMetric]:
    """Every clip of the task whose review step is DONE, oldest finish first; a state that cannot be read is an error."""
    found: list[ClipMetric] = []
    for path in sorted((task / "state").glob("*.json")):
        state = _obj(json.loads(path.read_text(encoding="utf-8")))
        if (metric := clip_metric(state, task / "clips" / path.stem)) is not None:
            found.append(metric)
    return sorted(found, key=lambda m: m.finished_at)


def post_to_admin(project: str, task: str, status: str, summary: str, evidence: Path, *, question: str = "",
                  quiet_done: bool = False, run: RunCommand | None = None) -> None:
    """The one way the lane puts an event in the admin inbox: `admin-inbox post` (the event of a task is replaced by the next post
    of the same task).  A refused post is an error, never skipped."""
    run = run or (lambda argv: subprocess.run(list(argv), capture_output=True, text=True, check=False))
    done = run(["admin-inbox", "post", "--project", project, "--task", task, "--status", status, "--summary", summary,
                *(["--question", question] if question else []), "--evidence", str(evidence), *(["--quiet-done"] if quiet_done else [])])
    if done.returncode != 0:
        raise OSError(f"admin-inbox post failed (rc={done.returncode}): {(done.stderr or done.stdout).strip()[-300:]}")


def alert_admin(project: str, reports: Sequence[str], evidence: Path, run: RunCommand | None = None) -> None:
    """Put the worse-than-median reports where the admin sees them: the admin inbox, as a decision to look into it."""
    post_to_admin(project, ADMIN_TASK, "needs_decision", f"流水线指标变差 {len(reports)} 项：" + "；".join(reports)[:600], evidence,
                  question="耗时或上线时间比近期中位数慢，要不要查？指标文件在证据里，数字不会自己恢复。", run=run)


def table(rows: Sequence[JsonObject]) -> str:
    lines = ["| 种类 | 对象 | 时间(UTC) | 数 | 备注 |", "|---|---|---|---:|---|"]
    for r in rows:
        identity, when, number = KINDS[str(r["kind"])]
        note = f"最慢一步 {r.get('slowest_step')} {_hours(r.get('slowest_s'))}" if r["kind"] == "clip" else (
            f"{r.get('n_commits')} 个提交，最快 {_hours(r.get('lead_min_s'))}，最慢 {_hours(r.get('lead_max_s'))}")
        over = r.get("over_budget")
        extra = ("；超预算 " + "，".join(map(str, over))) if isinstance(over, list) and over else ""
        worse = f"；**变差：{r['worse']}**" if r.get("worse") else ""
        lines.append(f"| {r['kind']} | {r[identity]} | {r.get(when)} | {_hours(r.get(number))} | {note}{extra}{worse} |")
    return "\n".join(lines)


def _report(reports: Sequence[str], out: Path, project: str | None) -> int:
    for line in reports:
        print("变差：" + line)
    if reports and project:
        alert_admin(project, reports, out)
    return EXIT_WORSE if reports else 0


def _clips(args: argparse.Namespace) -> int:
    finished = finished_clips(Path(args.task_dir))[-args.limit:]
    reports = append_rows(Path(args.out), [clip_row(m) for m in finished], _iso(datetime.now(timezone.utc)))
    print(f"{len(finished)} 条已完成的片（review 步 DONE）")
    return _report(reports, Path(args.out), args.admin_project)


def _deploys(args: argparse.Namespace) -> int:
    deploys, ignored = read_deploys(Path(args.records))
    rows = [deploy_row(Path(args.repo), before, after) for before, after in zip(deploys, deploys[1:], strict=False)][-args.limit:]
    reports = append_rows(Path(args.out), rows, _iso(datetime.now(timezone.utc)))
    print(f"{len(deploys)} 次上线记录，{ignored} 条不是单一仓库提交的记录已略过")
    return _report(reports, Path(args.out), args.admin_project)


def _budgets(args: argparse.Namespace) -> int:
    recent = finished_clips(Path(args.task_dir))[-args.clips:]
    per_clip = {m.cid: m.calls for m in recent}
    doc = call_budget.build_doc(per_clip, _iso(datetime.now(timezone.utc)))
    text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if args.write:
        call_budget.BUDGET_FILE.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


def _show(args: argparse.Namespace) -> int:
    print(table(read_rows(Path(args.out))[-args.last:]))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("clips", help="append the finished clips' total time, slowest step and call counts")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--admin-project")
    p.set_defaults(run=_clips)
    p = sub.add_parser("deploys", help="append each deploy's commit-to-live time")
    p.add_argument("--records", required=True, help="feature-overlays directory holding overflow-registration-*/registration.json")
    p.add_argument("--repo", required=True, help="a git checkout that has the deployed commits")
    p.add_argument("--out", required=True)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--admin-project")
    p.set_defaults(run=_deploys)
    p = sub.add_parser("budgets", help="the per-step call budgets from the latest finished clips")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--clips", type=int, default=10)
    p.add_argument("--write", action="store_true", help=f"write {call_budget.BUDGET_FILE.name}")
    p.set_defaults(run=_budgets)
    p = sub.add_parser("show", help="the last rows of a metrics file as a table")
    p.add_argument("--out", required=True)
    p.add_argument("--last", type=int, default=5)
    p.set_defaults(run=_show)
    args = parser.parse_args(argv)
    return int(args.run(args))


if __name__ == "__main__":
    sys.exit(main())
