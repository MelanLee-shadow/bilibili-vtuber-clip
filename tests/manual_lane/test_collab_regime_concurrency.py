"""CE-11 full 50x/20x/50x multithreaded concurrency stress regressions for collab_guests & discover_guests."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from src.autoslice.manual_lane import collab_guests, discover_guests, runner, state


def test_ce11_50x_multithreaded_concurrency_stress(tmp_path: Path) -> None:
    """CE-11 / H1 & H3: 50x sync_day_session_file, 20x estimate_day_session (cpa_max=1), 50x name_guests."""
    date = "2026-12-28"

    # Part A: 50 rounds x 2-thread sync_day_session_file
    for r in range(50):
        task = tmp_path / f"sync_{r}"
        cache = task / collab_guests.CACHE.format(date=date)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps({
                "date": date, "xml_ingested": True, "cpa_asked": True,
                "candidates": {"礼墨Sumi": 8}, "dynamics": {"room_title": "联动"},
                "chat_guests": ["礼墨Sumi"], "confirmed": {"礼墨Sumi": {"by": ["chat"]}},
                "guests": ["礼墨Sumi"], "clips": {},
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        barrier = threading.Barrier(2)
        errs: list[Exception] = []

        def _sync(t: Path = task, b: threading.Barrier = barrier, e: list[Exception] = errs) -> None:
            try:
                b.wait()
                discover_guests.sync_day_session_file(t, date)
            except Exception as exc:  # noqa: BLE001
                e.append(exc)

        ts = [threading.Thread(target=_sync) for _ in range(2)]
        for th in ts:
            th.start()
        for th in ts:
            th.join()
        assert not errs, f"sync_day_session_file round {r} crashed: {errs}"

    # Part B: 20 rounds x 2-thread estimate_day_session on degraded cache with unstarted clip state
    cpa_max = 0
    for r in range(20):
        task = tmp_path / f"est_{r}"
        seg_dir = task / "discover" / date / "seg1"
        seg_dir.mkdir(parents=True)
        (seg_dir / "source.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?><i>'
            '<BililiveRecorderRecordInfo title="跨年礼物交换！" />'
            + "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">礼墨好棒</d>' for i in range(8))
            + "</i>",
            encoding="utf-8",
        )
        cache = task / collab_guests.CACHE.format(date=date)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps({"date": date, "candidates": {"礼墨Sumi": 0}, "dynamics": {"room_title": ""}, "guests": []}),
            encoding="utf-8",
        )
        st_path = task / "state" / "c_t1.json"
        st_path.parent.mkdir(parents=True, exist_ok=True)
        st_path.write_text(
            json.dumps({
                "schema": state.SCHEMA,
                "clip": {"cid": "c_t1", "status": "ACTIVE"},
                "session": {"recording_date": date, "participants": [["李豆沙"]], "speaker_mode": "uniform_host", "guest_evidence": None},
                "steps": {},
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        cpa_cnt = {"n": 0}
        cnt_lock = threading.Lock()
        barrier = threading.Barrier(2)
        errs_b: list[Exception] = []

        def _judge(_p: str, c: dict[str, int] = cpa_cnt, lk: threading.Lock = cnt_lock) -> str:
            with lk:
                c["n"] += 1
            time.sleep(0.01)
            return json.dumps({"in_call": [{"name": "礼墨Sumi", "quotes": ["礼墨好棒"]}], "not_in_call": []}, ensure_ascii=False)

        dummy_adapters: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
        with (
            patch.object(discover_guests, "scan_discover_voiceprints_with_totals", return_value=(False, {}, {})),
            patch.object(collab_guests, "streamers", return_value={"礼墨Sumi": ["礼墨Sumi", "礼墨"]}),
            patch.object(collab_guests, "all_person_surfaces", return_value=["礼墨Sumi", "礼墨"]),
        ):
            def _est(t: Path = task, s: Path = seg_dir, b: threading.Barrier = barrier, e: list[Exception] = errs_b) -> None:
                try:
                    b.wait()
                    discover_guests.estimate_day_session(
                        t, date, [s], dummy_adapters,
                        dynamics_reader=lambda _m: ({}, []),
                        judge_asker=_judge,
                    )
                except Exception as exc:  # noqa: BLE001
                    e.append(exc)

            ts = [threading.Thread(target=_est) for _ in range(2)]
            for th in ts:
                th.start()
            for th in ts:
                th.join()
        assert not errs_b, f"estimate_day_session round {r} crashed: {errs_b}"
        cpa_max = max(cpa_max, cpa_cnt["n"])
    assert cpa_max == 1

    # Part C: 50 rounds x 2-thread name_guests on valid cache WITH discover/<date>
    for r in range(50):
        task = tmp_path / f"ng_{r}"
        (task / "discover" / date).mkdir(parents=True)
        cache = task / collab_guests.CACHE.format(date=date)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps({
                "date": date, "xml_ingested": True, "cpa_asked": True,
                "candidates": {"礼墨Sumi": 8}, "dynamics": {"room_title": "联动"},
                "chat_guests": ["礼墨Sumi"], "confirmed": {"礼墨Sumi": {"by": ["chat"]}},
                "guests": ["礼墨Sumi"], "clips": {},
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        ctxs = []
        for cid in ("c_t1", "c_t2"):
            st_path = task / "state" / f"{cid}.json"
            st_path.parent.mkdir(parents=True, exist_ok=True)
            sess_d: dict[str, Any] = {
                "recording_date": date, "speaker_mode": "uniform_host", "participants": [["李豆沙"]],
                "guest_evidence": None, "enablement_evidence": None, "speaker_rule": "", "own_uploader_mids": [],
            }
            st_path.write_text(
                json.dumps({"schema": state.SCHEMA, "clip": {"cid": cid, "status": "ACTIVE"}, "session": sess_d, "steps": {}}, ensure_ascii=False),
                encoding="utf-8",
            )
            cdir = task / "clips" / cid
            (cdir / "speaker").mkdir(parents=True)
            (cdir / "speaker" / "decision.json").write_text(json.dumps({"mode": "guests_heard_v8"}), encoding="utf-8")
            (cdir / "subs").mkdir(parents=True)
            (cdir / "subs" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n[李豆沙] 嗨\n", encoding="utf-8")
            st_obj = state.ClipState.load(st_path)
            ctxs.append(runner.Ctx(
                state=st_obj, session=st_obj.data["session"], clip_dir=cdir,
                remote_dir=f"test/{date}/{cid}", adapters=SimpleNamespace(lookup=None),  # type: ignore[arg-type]
            ))
        barrier = threading.Barrier(2)
        errs_c: list[Exception] = []
        with (
            patch.object(collab_guests, "streamers", return_value={"礼墨Sumi": ["礼墨Sumi", "礼墨"]}),
            patch.object(collab_guests, "all_person_surfaces", return_value=["礼墨Sumi", "礼墨"]),
        ):
            def _ng(c: runner.Ctx, b: threading.Barrier = barrier, e: list[Exception] = errs_c) -> None:
                try:
                    b.wait()
                    collab_guests.name_guests(c, lambda _cid, _p: {}, heard=True)
                except Exception as exc:  # noqa: BLE001
                    e.append(exc)

            ts = [threading.Thread(target=_ng, args=(ctx_i,)) for ctx_i in ctxs]
            for th in ts:
                th.start()
            for th in ts:
                th.join()
        assert not errs_c, f"name_guests round {r} crashed: {errs_c}"
