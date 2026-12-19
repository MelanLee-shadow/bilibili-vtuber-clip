"""Batch-wide locks cover only the read-check-write they protect; model calls run outside them (h1213).

12-12 measured: the title lock held the whole title half (reading, writer, judges: 3.5-7.5 min a clip, served one clip at a
time), the review (step 9) held the cover lock for the whole step although it writes no cover (1.5 min a clip), and the
cover frame questions were asked one frame after another (16 questions, 3.4 min).  The mechanical lock: every model call
of these tests asks, at the moment it is made, whether a batch lock is held (the adapter is instrumented), and two clips
of one batch must have model calls in flight at the same time."""
from __future__ import annotations

import fcntl
import importlib.util
import inspect
import json
import threading
import time
from pathlib import Path

import pytest
from fakes import FakeCpa, FakeRemote, fake_title_skill, make_ctx, srt
from test_review_once import _package, _review, _srt

from src.autoslice.manual_lane import cover_scope, stage_package, step6_title, title_batch_lock, title_history
from src.autoslice.manual_lane.runner import StepOutcome

PICK = Path(__file__).resolve().parents[2] / "assets/manual_lane/remote/pick_frame.py"
PAUSE = 0.2
LOCKS = {"title": "_title_batch_lock_owner", "cover": "_cover_batch_lock_owner"}


def lock_held(path: Path) -> bool:
    """Whether another open of the lock file holds it (flock conflicts between open files, also within one process)."""
    with open(path, "a") as probe:
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(probe, fcntl.LOCK_UN)
        return False


class Watched:
    """The CPA adapter of one clip, instrumented: each call is logged with the batch locks this clip holds at that moment (the
    lock's owner mark on the clip, whichever of its threads asks: another clip holding it for its claim is not this clip's call
    under it), the
    time it ran, takes `PAUSE` s as a model call does, and may wait at a `gate` (a test's way to order two clips)."""

    def __init__(self, inner, ctx, locks, log, gate=None):
        self.inner, self.ctx, self.clip, self.locks, self.log, self.gate = inner, ctx, ctx.state.data["clip"]["cid"], locks, log, gate

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def ask(self, *, call_id, **kwargs):
        held = tuple(name for name, marker in self.locks.items() if getattr(self.ctx, marker, None) is not None)    # held by any thread of the clip: a pool thread too
        started = time.monotonic()
        if self.gate:
            self.gate(self.clip, call_id)
        time.sleep(PAUSE)
        answer = self.inner.ask(call_id=call_id, **kwargs)
        self.log.append((self.clip, call_id, started, time.monotonic(), held))
        return answer


def overlap(log, a, b):
    """Whether a call of clip `a` and a call of clip `b` were in flight together."""
    return any(x[2] < y[3] and y[2] < x[3] for x in log if x[0] == a for y in log if y[0] == b)


def answer(body):
    return json.dumps({"candidates": [{"title_body": body, "on_stage": ["李豆沙"], "punchline_person": "她自己说的反应",
                                       "swap_check": {"holds_with_other_host": False}}],
                       "recommended": 0, "cover_lines": ["她嘴硬了"]}, ensure_ascii=False)


def title_clip(tmp_path, cid, bodies, log, gate=None):
    """A clip at step 6's title half.  The clips' subtitles differ: the same prompt is one cached answer (_ask_cpa)."""
    cpa = FakeCpa([answer(b) for b in bodies])
    ctx = make_ctx(tmp_path / cid, remote=FakeRemote(), cpa=cpa)
    ctx.state.data["clip"]["cid"] = cid
    ctx.state.path = tmp_path / "state" / f"{cid}.json"
    ctx.state.save()
    ctx.clip_dir = tmp_path / "clips" / cid
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3 if cid == "a" else 4))
    ctx.adapters.cpa = Watched(cpa, ctx, LOCKS, log, gate)
    return ctx, cpa


def run_together(*jobs):
    results = {}

    def go(name, job):
        results[name] = job()
    threads = [threading.Thread(target=go, args=item) for item in jobs]
    started = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results, time.monotonic() - started


def title_env(tmp_path, monkeypatch):
    fake_title_skill(tmp_path, monkeypatch)
    monkeypatch.setattr(title_history, "load_publication_registry", lambda: {"entries": []})


def test_two_clips_make_their_titles_at_once_and_no_model_call_is_made_under_the_title_lock(tmp_path, monkeypatch):
    title_env(tmp_path, monkeypatch)
    log: list = []
    a, _ = title_clip(tmp_path, "a", ["小李半分钟后真的嘴硬了"], log)
    b, _ = title_clip(tmp_path, "b", ["熊猫头把话说反了"], log)
    results, wall = run_together(("a", lambda: step6_title.pick_title(a)), ("b", lambda: step6_title.pick_title(b)))
    assert not any(isinstance(r, StepOutcome) for r in results.values())
    assert log and not [call for call in log if call[4]], "a model call was made while a batch lock was held"
    assert overlap(log, "a", "b"), "the second clip's model calls did not overlap the first's"
    serial = sum(call[3] - call[2] for call in log)
    assert wall < 0.85 * serial, (wall, serial)
    assert (a.clip_dir / "title/title.txt").read_text().strip() == "【李豆沙】小李半分钟后真的嘴硬了"
    assert not lock_held(title_batch_lock_path(a)) and not lock_held(title_batch_lock_path(b))


def title_batch_lock_path(ctx):
    return ctx.state.path.parent / title_batch_lock.LOCK_NAME


def test_a_pick_that_opens_like_a_title_written_meanwhile_is_made_again_inside_the_lock(tmp_path, monkeypatch):
    """11-23: ten clips of one round opened 「游戏里」.  B's checks ran before A's title was written, so B's claim finds the
    clash and B picks again with the lock held, as the whole title half ran under it before."""
    title_env(tmp_path, monkeypatch)
    log: list = []
    a_done, b_judging = threading.Event(), threading.Event()

    def gate(clip, call_id):
        if clip == "b" and call_id.startswith("title-judge") and not a_done.is_set():
            b_judging.set()        # B has its candidate and its history (the batch has no title yet): A may go
            assert a_done.wait(30)

    a, _ = title_clip(tmp_path, "a", ["游戏里被紫色堵门了"], log)
    b, cpa_b = title_clip(tmp_path, "b", ["游戏里抢一个破石头", "抢一个破石头抢崩溃了"], log, gate)

    def run_a():
        assert b_judging.wait(30)
        out = step6_title.pick_title(a)
        a_done.set()
        return out
    results, _ = run_together(("a", run_a), ("b", lambda: step6_title.pick_title(b)))
    assert not any(isinstance(r, StepOutcome) for r in results.values()), results
    assert (a.clip_dir / "title/title.txt").read_text().strip() == "【李豆沙】游戏里被紫色堵门了"
    assert (b.clip_dir / "title/title.txt").read_text().strip() == "【李豆沙】抢一个破石头抢崩溃了"
    process = results["b"][2]
    assert any("在批锁内重选" in line for line in process)
    b_calls = [call for call in log if call[0] == "b"]
    first_pass = [c for c in b_calls if c[2] < max(x[3] for x in log if x[0] == "a")]
    assert first_pass and not any(c[4] for c in first_pass)             # outside the lock while it was made
    assert any(c[4] == ("title",) for c in b_calls if c[1].startswith("title"))   # the second pick ran under it
    assert len(cpa_b.title_prompts) == 2 and "游戏里被紫色堵门了" in cpa_b.title_prompts[1]


def test_the_title_lock_is_taken_only_where_the_title_is_written():
    source = inspect.getsource(step6_title)
    assert "title_batch_lock.claim(" in source and ".title-batch.lock" not in source
    assert "flock" not in inspect.getsource(step6_title.pick_title)       # the lock is not wrapped around the pick
    assert title_batch_lock.LOCK_NAME == ".title-batch.lock"               # the name the batch has always used


def test_step9_makes_its_model_calls_without_the_cover_lock_and_clips_review_at_once(tmp_path, monkeypatch):
    shared = tmp_path / "state"
    shared.mkdir()
    monkeypatch.setattr(cover_scope, "for_context", lambda ctx: shared)      # one batch: the clips share the lock file
    log: list = []
    clips = {}
    for name in ("a", "b"):
        ctx, cpa, _ = _package(tmp_path / name, monkeypatch, _review(verdict="PASS"), final=_srt([(0.0, 2.0, "甲"), (3.0, 5.0, "乙")]), doubts=[])
        ctx.adapters.cpa = Watched(cpa, ctx, LOCKS, log)
        ctx.adapters.cpa.clip = name
        clips[name] = ctx
    results, _ = run_together(*((n, (lambda c=c: stage_package.step9_review(c))) for n, c in clips.items()))
    assert all(r.ok for r in results.values()), [(r.reason, r.note) for r in results.values()]
    assert log and not [call for call in log if call[4]], "the review asked a model while holding the cover lock"
    assert overlap(log, "a", "b")
    assert "cover_batch_lock" not in inspect.getsource(stage_package)      # it writes no cover; step 6 takes the lock where it claims


def test_step6_takes_the_cover_lock_only_around_the_read_and_claim():
    source = inspect.getsource(step6_title.step6_title_cover)
    assert "cover_batch_lock" in source and source.count("with cover_batch_lock(ctx):") == 1
    assert "_pick_cover_frame" not in source.split("with cover_batch_lock(ctx):", 1)[1].split("picked = pick_title", 1)[0]


# -- the cover frame questions ---------------------------------------------------------------------------------------

def load_picker(monkeypatch):
    monkeypatch.syspath_prepend(str(PICK.parent))
    loader = importlib.util.spec_from_file_location("host_frame_picker_locks", PICK)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    return module


def pick(tmp_path, monkeypatch, workers, scene, near, pause=0.1):
    module = load_picker(monkeypatch)
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    monkeypatch.setattr(module, "video_size", lambda _: (1920, 1080))
    monkeypatch.setattr(module, "find_action", lambda *_: {"t": None})
    monkeypatch.setattr(module, "frame_read_workers", lambda: workers)
    monkeypatch.setattr(module, "extract", lambda _cut, t, path: f"image:{t}")
    monkeypatch.setattr(module, "face_hash", lambda path, box: "0" * 64)
    asked = []

    def ask(_base, _key, image, question, *, kind, t, **_kwargs):
        time.sleep(pause)
        module.CALLS.append({"kind": kind, "t": t, "model": module.MODEL})
        asked.append((t, kind))
        scene_t = scene[t]
        if kind == "clean":
            return "CLEAN" if scene_t.get("clean", True) else "DIRTY"
        face = [1250, 300, 1560, 650]
        if kind == "face":
            return json.dumps({"face": face, "host_state": "HOST_VISIBLE"})
        return json.dumps({"face": [face], "danmaku": [], "person": [[1250, 0, 1560, 1080]], "guest": [], "guest_faces": [],
                           "host_state": "HOST_VISIBLE"})

    monkeypatch.setattr(module, "ask", ask)
    avoid = tmp_path / f"avoid{workers}.json"
    avoid.write_text(json.dumps({"covers": []}))
    out = tmp_path / f"frames{workers}.json"
    started = time.monotonic()
    assert module.main(["pick_frame.py", "cut.mp4", str(tmp_path / f"f{workers}"), str(out), ",".join(map(str, near)), str(avoid)]) == 0
    return json.loads(out.read_text()), asked, time.monotonic() - started


def test_frames_asked_at_once_give_the_choice_and_the_rows_of_asking_them_one_by_one(tmp_path, monkeypatch):
    near = list(range(4, 52, 4))
    scene = {t: {"clean": t >= 40} for t in near}                  # the first nine are dirty; 40 is the frame to take
    serial, serial_asked, serial_wall = pick(tmp_path, monkeypatch, 1, scene, near)
    wide, wide_asked, wide_wall = pick(tmp_path, monkeypatch, 3, scene, near)
    for key in ("chosen", "checked", "boxes", "base", "action", "looked_at", "times"):
        assert wide[key] == serial[key], key
    assert serial["chosen"] == 40
    assert set(serial_asked) <= set(wide_asked) and len(wide_asked) <= len(serial_asked) + 3 * 2     # only frames in flight when it was decided
    assert [c for c in wide["calls"] if not c.get("unused")] and not any(c.get("unused") for c in serial["calls"])
    assert {(c["kind"], c["t"]) for c in wide["calls"] if not c.get("unused")} == {(c["kind"], c["t"]) for c in serial["calls"]}
    assert wide_wall < 0.8 * serial_wall, (wide_wall, serial_wall)


def test_far_frames_asked_at_once_are_chosen_as_when_asked_one_by_one(tmp_path, monkeypatch):
    from test_cover_far_frame import COVERED, FREE, _load_pick, _pick

    runs = []
    for workers in (1, 3):
        module = _load_pick()
        runs.append(_pick(module, monkeypatch, tmp_path / f"w{workers}", far=[110, 140, 170, 200, 230],
                          boxes={170: FREE}, dirty=(110,), no_face=(140,), workers=workers)[0])
    serial, wide = runs
    assert serial["chosen"] == 170 and serial["far_search"] == {"looked": 3, "found": 170}
    for key in ("chosen", "boxes", "base", "far_search", "checked", "far_times"):
        assert wide[key] == serial[key], key
    used = lambda doc: sorted((c["kind"], c["t"]) for c in doc["calls"] if not c.get("unused"))
    assert used(wide) == used(serial)


def test_the_host_face_search_asks_the_same_frames_at_once_and_none_twice(tmp_path, monkeypatch):
    from test_cover_host_frame_selection_1203 import DIRTY, LARGE, SCREEN, SMALL, _frame, _pick

    scene = {12: _frame(SMALL, SCREEN), 16: _frame(None, SCREEN), 20: _frame(LARGE, SCREEN), 24: _frame([1300, 380, 1560, 670], SCREEN),
             28: DIRTY, 32: _frame(SMALL, SCREEN)}
    for w in (1, 2):
        (tmp_path / f"w{w}").mkdir()
    runs = [_pick(tmp_path / f"w{w}", monkeypatch, scene, near=list(scene), workers=w) for w in (1, 2)]
    serial, wide = runs
    assert serial["chosen"] == 20 and serial["host_face_search"]["status"] == "SWITCHED"
    for key in ("chosen", "boxes", "base", "checked", "host_face_search"):
        assert wide[key] == serial[key], key
    asked = [(c["kind"], c["t"]) for c in wide["calls"] if c["kind"] in ("clean", "face")]
    assert len(asked) == len(set(asked)), "a frame was asked twice (read ahead, then again by the host-face search)"
    assert sorted(asked) == sorted((c["kind"], c["t"]) for c in serial["calls"] if c["kind"] in ("clean", "face"))


def test_the_signature_move_sheets_are_asked_at_once_in_the_order_of_the_sheets(tmp_path, monkeypatch):
    module = load_picker(monkeypatch)
    monkeypatch.setattr(module, "duration", lambda cut: 120.0)                  # 60 cells: three sheets of 20
    monkeypatch.setattr(module, "sheet", lambda cut, times, path: f"sheet-{times[0]}")
    asked = []

    def ask(base, key, image, question, **kw):
        time.sleep(0.1)
        asked.append(image)
        return '{"cell": 3, "what": "蹲下抱头"}' if image in ("sheet-1.0", "sheet-81.0") else '{"cell": null}'
    monkeypatch.setattr(module, "ask", ask)
    results = {}
    for workers in (1, 2):
        monkeypatch.setattr(module, "frame_read_workers", lambda w=workers: w)
        asked.clear()
        started = time.monotonic()
        results[workers] = module.find_action("cut.mp4", str(tmp_path), "b", "k"), sorted(asked), time.monotonic() - started
    (serial, serial_asked, serial_wall), (wide, wide_asked, wide_wall) = results[1], results[2]
    assert wide == serial and wide_asked == serial_asked                         # the same sheets, the same answer
    assert wide_wall < serial_wall


def test_the_clips_of_a_batch_add_to_the_days_record_of_missing_pictures_one_at_a_time(tmp_path, monkeypatch):
    """step 6 draws outside the cover lock, so the day file's read-modify-write takes it itself (cover_guests.note_wanted):
    ten clips noting their guests at once leave every clip in the record."""
    from src.autoslice.manual_lane import cover_guests

    (tmp_path / "task" / "state").mkdir(parents=True)
    ctxs = []
    for i in range(10):
        ctx = make_ctx(tmp_path / "scratch" / f"c{i}", remote=FakeRemote(), cpa=FakeCpa([]))
        ctx.clip_dir = tmp_path / "task" / "clips" / f"c{i}"
        ctx.state.path = tmp_path / "task" / "state" / f"c{i}.json"
        ctxs.append(ctx)
    real = cover_guests.json.loads

    def slow(text, *a, **kw):                       # a read that lets the other clips in before its write
        time.sleep(0.02)
        return real(text, *a, **kw)
    monkeypatch.setattr(cover_guests.json, "loads", slow)
    jobs = [(c.clip_dir.name, (lambda c=c: cover_guests.note_wanted(c, [{"name": "某嘉宾", "why": "没有图"}]))) for c in ctxs]
    run_together(*jobs)
    monkeypatch.undo()
    record = json.loads((tmp_path / "task" / cover_guests.WANTED.format(date="2026-10-24")).read_text(encoding="utf-8")) \
        if (tmp_path / "task" / cover_guests.WANTED.format(date="2026-10-24")).exists() else None
    assert record is not None and sorted(record["wanted"]["某嘉宾"]["clips"]) == sorted(c.clip_dir.name for c in ctxs)


def test_prefetch_is_in_order_stops_early_and_raises_where_the_result_is_taken(monkeypatch):
    monkeypatch.syspath_prepend(str(PICK.parent))
    from prefetch import Prefetch

    done = []

    def work(x):
        time.sleep(0.02 * (5 - x))                  # the later ones finish first
        done.append(x)
        if x == 3:
            raise ValueError("frame 3")
        return x * 10
    with Prefetch(range(6), work, 3) as results:
        taken = []
        with pytest.raises(ValueError, match="frame 3"):
            for item, value in results:
                taken.append((item, value))
    assert taken == [(0, 0), (1, 10), (2, 20)]       # in the frames' order, the failure where frame 3's turn came
    with Prefetch(range(4), lambda x: x, 1) as results:
        assert list(results) == [(0, 0), (1, 1), (2, 2), (3, 3)]
