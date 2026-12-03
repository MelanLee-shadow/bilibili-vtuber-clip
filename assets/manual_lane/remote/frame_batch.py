"""frame_batch.py: the one way a frame-reading tool on the media host runs its frames (read_screen_subtitles.py,
look_at_frames.py).  It lives beside them and pick_frame.py.

A reading pass may hold any number of frames, and the vision route's pace is not ours (Antigravity first, at most
MANUAL_LANE_AGY_CONCURRENCY at once, then CPA), so no one wall time fits every pass.  Two rules keep a pass from losing
its work to the time limit of the script that runs it (926880_m, 2026-12-02: 286 frames, s4-screen-cue stopped at its
fixed 1800 s with nothing kept):

- every finished frame is appended at once to OUT.json.rows.jsonl under the pass's stamp (the frames asked, the
  question and the reader, fixed by the caller) and its run (FRAMES.json "run": one call of the caller).  A later run
  reads from there instead of asking again: in the same caller run every kept frame, so a round never asks a frame
  twice; in another (the step resumed after a stop) only a frame read cleanly by the first model, so a failed frame or
  one answered by the fallback model is asked again, as the caller's own reading cache does;
- a frame not yet started when the run's own budget (FRAMES.json "budget_s") is spent is not asked: its row is
  ok=false, error="deferred", and the caller runs the tool again for the rest.

OUT.json then holds every frame (read now, read by an earlier run, or deferred) and only this run's paid calls.
"""
import base64
import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pick_frame

DEFERRED = "deferred"


def reusable(rec, stamp, run):
    """Whether a kept record answers this run (see the module note)."""
    return (isinstance(rec, dict) and rec.get("stamp") == stamp and isinstance(rec.get("row"), dict)
            and (rec.get("run") == run or (not rec.get("fallback") and
                 (rec["row"].get("ok") is True or
                  (rec["row"].get("source") == "unresolved" and rec["row"].get("error") == "spatial_unresolved")))))


def _done_rows(partial, stamp, run, ids):
    done = {}
    try:
        with open(partial, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue   # a line cut short by a stopped run
                if reusable(rec, stamp, run) and rec["row"].get("id") in ids:
                    done[rec["row"]["id"]] = rec["row"]
    except OSError:
        pass
    return done


def inputs(argv):
    cut, directory, request, output = argv[1:5]
    os.makedirs(directory, exist_ok=True)
    with open(request, encoding="utf-8") as fh:
        doc = json.load(fh)
    return cut, directory, doc, output


def vision_route():
    return os.environ.get("CPA_BASE_URL", "").rstrip("/"), os.environ.get("CPA_API_KEY", "")


def picture(cut, frame_dir, item, prepared):
    path = Path(frame_dir) / f"{item['id']}.jpg"
    if prepared:
        return base64.b64encode(path.read_bytes()).decode("ascii")
    return pick_frame.extract(cut, float(item["t"]), str(path))


def prepare_ocr(doc, cut, frame_dir, analyze):
    """Extract once, then analyze the batch once across all budget rounds of this run."""
    cache = Path(frame_dir) / ".ocr-plan.json"
    identity = [doc.get("stamp"), doc.get("run")]
    if all(identity) and cache.is_file():
        try:
            saved = json.loads(cache.read_bytes())
            if saved["identity"] == identity:
                return saved["plan"]
        except (ValueError, KeyError):
            pass
    frames, failures = [], {}
    for item in doc["frames"]:
        path = str(Path(frame_dir) / f"{item['id']}.jpg")
        try:
            pick_frame.extract(cut, float(item["t"]), path)
            frames.append(dict(item, path=path))
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            failures[item["id"]] = dict(item, ok=False, error=type(exc).__name__)
    plan = analyze(frames)
    plan["failures"] = failures
    if all(identity):
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps({"identity": identity, "plan": plan}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cache)
    return plan


def run(doc, out_json, read_one, workers, header):
    """Read doc["frames"] with read_one(item) -> row, `workers` at a time; write OUT.json = header + frames + calls."""
    items = doc["frames"]
    stamp = str(doc.get("stamp") or "")
    run_id = str(doc.get("run") or "")
    budget = float(doc.get("budget_s") or 0)
    partial = out_json + ".rows.jsonl"
    done = _done_rows(partial, stamp, run_id, {i["id"] for i in items}) if stamp else {}
    lock = threading.Lock()
    started = time.monotonic()

    def one(item):
        if item["id"] in done:
            return done[item["id"]]
        if budget and time.monotonic() - started > budget:
            return {"id": item["id"], "t": item["t"], "ok": False, "error": DEFERRED}
        row = read_one(item)
        if stamp:
            # this frame's calls carry its moment; another frame at the same moment only makes this one re-read later
            fallback = any(c.get("t") == item["t"] and c.get("fallback_from") for c in list(pick_frame.CALLS))
            with lock, open(partial, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"stamp": stamp, "run": run_id, "fallback": fallback, "row": row},
                                    ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        return row

    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(one, items))   # input order kept
    if "ocr_model" in header:
        header = dict(header, ocr_frames=sum(r.get("source") == "local_ocr" for r in rows),
                      vision_frames=sum(r.get("source") == "vision" for r in rows))
    with open(out_json + ".tmp", "w", encoding="utf-8") as fh:
        json.dump({**header, "model": pick_frame.answered_model(), "frames": rows, "calls": pick_frame.CALLS},
                  fh, ensure_ascii=False, indent=1)
    os.replace(out_json + ".tmp", out_json)
    deferred = sum(1 for r in rows if r.get("error") == DEFERRED)
    print(f"{out_json}: frames={len(rows)} ok={sum(1 for r in rows if r['ok'])} earlier={len(done)} "
          f"deferred={deferred}")
    return rows
