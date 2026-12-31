"""End-to-end regressions & adversarial self-challenge for 维护者 Boost 1226 Rework Round 1 (P0-1..P2-3)."""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeRemote, make_ctx

from src.autoslice.base import mai_gate as mg
from src.autoslice.base import mai_gate_runtime as mgr
from src.autoslice.manual_lane import (
    adapters,
    cli,
    compilation_coherence_gate as ccg,
    knowledge_observe as ko,
    normalize,
    persona_observe as po,
    presence,
    speaker_v8 as sv,
    stage_package as sp,
    step5_burn as s5,
    subtitle_visual_ass as sva,
    terminal,
    wide_held,
)
from src.autoslice.subtitle_display_limits import DEFAULT_MAX_VISUAL_LINE_CHARS
from src.autoslice.subtitle_rendering import _write_sapphire_ass_from_srt

HOST = sv.HOST
GUEST = sv.GUEST_LABEL
REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DATE = "2026-12-25"
_REAL_PO_AFTER_RUN = po.after_run
_REAL_KO_AFTER_RUN = ko.after_run


def _strip_tags(raw: str) -> str:
    return re.sub(r"\{[^}]*\}", "", raw).strip()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# P0-1: Obj 2 normalize.derive_protected_spans scoping with real danmaku/lines.json
# ---------------------------------------------------------------------------


def test_p0_1_hours_old_and_nearby_grammar_senders_do_not_poison_numeral_conversion(tmp_path: Path) -> None:
    """P0-1 witness + unseen same-clip grammar handles: bystander gifts never break real quantities."""
    clip = tmp_path / "clip_p0_1"
    _write_json(
        clip / "danmaku/lines.json",
        [
            {"t_s": -5400.0, "type": "gift", "sender": "分钟", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": -3200.0, "type": "gift", "sender": "三天", "gift_name": "辣条", "count": 1, "text": ""},
            {"t_s": -5000.0, "type": "gift", "sender": "分钟小猫", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": 5.0, "type": "gift", "sender": "分钟", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": 6.0, "type": "gift", "sender": "五分钟", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": 7.0, "type": "gift", "sender": "小时", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": 8.0, "type": "gift", "sender": "五分钟后", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": 8.5, "type": "gift", "sender": "分钟的", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": 9.0, "type": "gift", "sender": "一万块", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": 9.5, "type": "gift", "sender": "分钟小猫", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": -1800.0, "type": "sc", "sender": "三岁小猫", "text": "主播好"},
            {"t_s": 2.0, "type": "gift", "sender": "十里春风", "gift_name": "花", "count": 1, "text": ""},
            {"t_s": 1.0, "sender": "四月星河", "text": "两千五百块钱太贵了"},
        ],
    )
    _write_json(
        clip / "subs/read_aloud_records.json",
        [{"cue": 8, "record": "两千五百块钱太贵了", "dt_s": -29.0}],
    )
    cues: list[dict[str, Any]] = [
        {"start_s": 10.0, "end_s": 14.0, "text": "我等了二十五分钟才排进去，整整休息了三天"},
        {"start_s": 15.0, "end_s": 17.5, "text": "我就环顾四周五分钟"},
        {"start_s": 18.0, "end_s": 20.5, "text": "等了五分钟小猫就跑了，三小时后才回来"},
        {"start_s": 21.0, "end_s": 23.5, "text": "感谢三岁小猫送的五分钟体验卡"},
        {"start_s": 24.0, "end_s": 26.5, "text": "谢谢三天的舰长，我等了三天"},
        {"start_s": 27.0, "end_s": 29.5, "text": "十里春风刚才说等了五分钟，谢谢等了三天的大佬"},
        {"start_s": 29.6, "end_s": 29.9, "text": "等了二十五分钟的时候花了一万块钱"},
        {"start_s": 30.0, "end_s": 33.0, "text": "弹幕说两千五百块钱太贵了，我等了三分钟"},
    ]
    shaped, _ = normalize.release_shape(cues, one_speaker=True, clip_dir=clip)
    assert shaped[0]["text"] == "我等了25分钟才排进去，整整休息了3天"
    assert shaped[1]["text"] == "我就环顾四周5分钟"
    assert shaped[2]["text"] == "等了5分钟小猫就跑了，3小时后才回来"
    assert shaped[3]["text"] == "感谢三岁小猫送的5分钟体验卡"
    assert shaped[4]["text"] == "谢谢三天的舰长，我等了3天"
    assert shaped[5]["text"] == "十里春风刚才说等了5分钟，谢谢等了3天的大佬"
    assert shaped[6]["text"] == "等了25分钟的时候花了10000块钱"
    assert shaped[7]["text"] == "弹幕说两千五百块钱太贵了，我等了3分钟"
    # Strict idempotence through release_shape and normalize_cues
    shaped2, _ = normalize.release_shape(shaped, one_speaker=True, clip_dir=clip)
    assert [c["text"] for c in shaped2] == [c["text"] for c in shaped]
    normed, _ = normalize.normalize_cues(cues[:2], one_speaker=True, clip_dir=clip)
    assert normed[0]["text"].replace("\n", "") == "我等了25分钟才排进去，整整休息了3天"
    assert normed[1]["text"] == "我就环顾四周5分钟"


# ---------------------------------------------------------------------------
# P0-2: Obj 1 Step 5 cue_pill_spans across real ASS >18-char splits & LIVE_CALLIN isolation
# ---------------------------------------------------------------------------


def test_p0_2_mixed_callin_and_uncoloured_collab_never_leaks_colleague_on_ass_split(tmp_path: Path) -> None:
    """P0-2 witness (both full step5_burn->render_ass path and legacy cue_pill_labels fallback)."""
    ctx = make_ctx(tmp_path / "mixed_split", remote=FakeRemote(), cpa=None)
    ctx.session["recording_date"] = TEST_DATE
    ctx.session["participants"] = [[HOST, "阿白"]]
    _write_json(
        ctx.clip_dir / presence.PATH,
        {
            "verdict": presence.OTHERS_PRESENT,
            "segments": [
                {"start_s": 0.0, "end_s": 15.0, "regime": "LIVE_CALLIN"},
                {"start_s": 15.0, "end_s": 25.0, "regime": "LINKED_COLLAB"},
            ],
        },
    )
    _write_json(
        ctx.clip_dir / "speaker/persons.json",
        [{"start_s": 18.5, "end_s": 20.5, "speaker": GUEST, "person": "阿白"}],
    )
    srt = ctx.clip_dir / "burn/speaker.srt"
    srt.parent.mkdir(parents=True, exist_ok=True)
    srt.write_text(
        f"1\n00:00:01,000 --> 00:00:04,500\n[{HOST}] 我跟你说，昨天那个连线真的特别离谱，笑死我了\n\n"
        f"2\n00:00:05,000 --> 00:00:07,000\n[{GUEST}] 喂喂听得到吗主播\n\n"
        f"3\n00:00:16,000 --> 00:00:18,000\n[{HOST}] 欢迎我们今天的新朋友\n\n"
        f"4\n00:00:18,500 --> 00:00:20,500\n[{GUEST}] 大家好我是新来的阿白\n",
        encoding="utf-8",
    )
    persons_path, _ = s5._person_styles(ctx, srt)
    assert persons_path is not None and persons_path.is_file()
    doc = json.loads(persons_path.read_text(encoding="utf-8"))
    assert len(doc["cue_pill_spans"]) == 4

    ass_path = ctx.clip_dir / "burn/final.ass"
    _write_sapphire_ass_from_srt(
        srt,
        ass_path,
        max_chars_per_line=DEFAULT_MAX_VISUAL_LINE_CHARS,
        person_styles=doc.get("styles"),
        cue_styles=doc.get("cues"),
    )
    _, raw_dlgs = sva.parse_ass_styles_and_dialogues(ass_path.read_text(encoding="utf-8"))
    assert len(raw_dlgs) > 4, "Expected real >18-char >=1.8s ASS cue split (M > N)"

    # Full pipeline path (with cue_pill_spans)
    burn_ass = sva.write_visual_ass_beside(
        ass_path,
        speaker_names=doc.get("names"),
        host_name=doc["host_name"],
        pill_badges=bool(doc.get("pill_badges", True)),
        piece_spans=doc.get("piece_spans"),
        cue_pill_labels=doc.get("cue_pill_labels"),
        cue_pill_spans=doc.get("cue_pill_spans"),
        default_guest_name=doc["default_guest_name"],
    )
    assert burn_ass is not None
    _, evs = sva.parse_ass_styles_and_dialogues(burn_ass.read_text(encoding="utf-8"))
    p0_guest_pills = [_strip_tags(d.text) for d in evs if d.style == "PillText" and d.start_ms == 5000 and d.end_ms == 7000]
    p1_guest_pills = [_strip_tags(d.text) for d in evs if d.style == "PillText" and d.start_ms == 18500 and d.end_ms == 20500]
    assert p0_guest_pills == ["连线"]
    assert p1_guest_pills == ["阿白"]

    # Legacy caller path (omits cue_pill_spans, passes only misaligned cue_pill_labels + global names_map["GUEST"]="阿白")
    vis_legacy = sva.build_visual_ass(
        ass_path.read_text(encoding="utf-8"),
        speaker_names={"LDS": HOST, "GUEST": "阿白"},
        host_name=HOST,
        piece_spans=doc["piece_spans"],
        cue_pill_labels=doc["cue_pill_labels"],
        default_guest_name="嘉宾",
    )
    assert vis_legacy is not None
    _, evs_leg = sva.parse_ass_styles_and_dialogues(vis_legacy)
    p0_leg = [_strip_tags(d.text) for d in evs_leg if d.style == "PillText" and d.start_ms == 5000 and d.end_ms == 7000]
    p1_leg = [_strip_tags(d.text) for d in evs_leg if d.style == "PillText" and d.start_ms == 18500 and d.end_ms == 20500]
    assert p0_leg == ["连线"]
    assert p1_leg == ["阿白"]


def test_p0_2_two_verified_callin_nicks_survive_ass_split_without_loss(tmp_path: Path) -> None:
    """Two-piece LIVE_CALLIN compilation with distinct verified caller nicknames retains both nicks after ASS split."""
    ctx = make_ctx(tmp_path / "dual_callin_split", remote=FakeRemote(), cpa=None)
    ctx.session["recording_date"] = TEST_DATE
    ctx.session["participants"] = [[HOST]]
    _write_json(
        ctx.clip_dir / presence.PATH,
        {
            "verdict": presence.OTHERS_PRESENT,
            "segments": [
                {"start_s": 0.0, "end_s": 15.0, "regime": "LIVE_CALLIN"},
                {"start_s": 15.0, "end_s": 30.0, "regime": "LIVE_CALLIN"},
            ],
        },
    )
    _write_json(
        ctx.clip_dir / "danmaku/lines.json",
        [
            {"t_s": 1.0, "sender": "青柠", "text": "我排队啦"},
            {"t_s": 16.0, "sender": "星河", "text": "轮到我啦"},
        ],
    )
    srt = ctx.clip_dir / "burn/speaker.srt"
    srt.parent.mkdir(parents=True, exist_ok=True)
    srt.write_text(
        f"1\n00:00:01,000 --> 00:00:04,500\n[{HOST}] 我跟你说，今天第一位连线观众马上就要上线啦，准备好了吗\n\n"
        f"2\n00:00:05,000 --> 00:00:09,500\n[{GUEST}] 我是青柠，我今天特别想跟你分享一个超级离谱的日常故事呀\n\n"
        f"3\n00:00:16,000 --> 00:00:18,000\n[{HOST}] 下面有请第二位观众\n\n"
        f"4\n00:00:18,500 --> 00:00:23,000\n[{GUEST}] 我是星河，我也准备了一段特别长特别搞笑的经历想说给你听\n",
        encoding="utf-8",
    )
    persons_path, _ = s5._person_styles(ctx, srt)
    assert persons_path is not None
    doc = json.loads(persons_path.read_text(encoding="utf-8"))
    ass_path = ctx.clip_dir / "burn/final.ass"
    _write_sapphire_ass_from_srt(
        srt,
        ass_path,
        max_chars_per_line=DEFAULT_MAX_VISUAL_LINE_CHARS,
        person_styles=doc.get("styles"),
        cue_styles=doc.get("cues"),
    )
    _, raw_dlgs = sva.parse_ass_styles_and_dialogues(ass_path.read_text(encoding="utf-8"))
    assert len(raw_dlgs) > 4
    burn_ass = sva.write_visual_ass_beside(
        ass_path,
        speaker_names=doc.get("names"),
        host_name=doc["host_name"],
        pill_badges=bool(doc.get("pill_badges", True)),
        piece_spans=doc.get("piece_spans"),
        cue_pill_labels=doc.get("cue_pill_labels"),
        cue_pill_spans=doc.get("cue_pill_spans"),
        default_guest_name=doc["default_guest_name"],
    )
    assert burn_ass is not None
    _, evs = sva.parse_ass_styles_and_dialogues(burn_ass.read_text(encoding="utf-8"))
    p0_pills = [_strip_tags(d.text) for d in evs if d.style == "PillText" and 5000 <= d.start_ms < 10000 and _strip_tags(d.text) != HOST]
    p1_pills = [_strip_tags(d.text) for d in evs if d.style == "PillText" and 18500 <= d.start_ms < 24000 and _strip_tags(d.text) != HOST]
    assert len(p0_pills) >= 2 and set(p0_pills) == {"青柠"}
    assert len(p1_pills) >= 2 and set(p1_pills) == {"星河"}

    # Explicit empty label="" in cue_pill_spans suppresses pills across ALL split fragments of that cue
    suppressed_spans = [
        {**sp_row, "label": "" if sp_row["start_ms"] == 5000 else sp_row["label"]}
        for sp_row in doc["cue_pill_spans"]
    ]
    vis_sup = sva.build_visual_ass(
        ass_path.read_text(encoding="utf-8"),
        speaker_names=doc.get("names"),
        host_name=doc["host_name"],
        piece_spans=doc.get("piece_spans"),
        cue_pill_spans=suppressed_spans,
        default_guest_name=doc["default_guest_name"],
    )
    assert vis_sup is not None
    _, evs_sup = sva.parse_ass_styles_and_dialogues(vis_sup)
    assert [d for d in evs_sup if d.style in ("PillShape", "PillText") and 5000 <= d.start_ms < 10000 and _strip_tags(d.text) != HOST] == []


# ---------------------------------------------------------------------------
# P1-1: Obj 4 root_script dual-UID MAI gate path unity + non-sticky dir + no-O_CREAT lock open
# ---------------------------------------------------------------------------


def test_p1_1_root_env_exports_unifies_mai_gate_dir_across_sudo_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When controller derives MAI gate dir from AUTOSLICE_BASE/WORK_ROOT, root_script exports identical MANUAL_LANE_MAI_GATE_DIR."""
    from src.autoslice.manual_lane import layout as layout_mod

    base_lay = dataclasses.replace(layout_mod.load_layout(), work_root=str(tmp_path / "work"))
    monkeypatch.setattr(layout_mod, "load_layout", lambda _env=None, **_kw: base_lay)
    layout_mod.layout.cache_clear()
    for env_key in ("MANUAL_LANE_MAI_GATE_DIR", "MANUAL_LANE_HOST_SHARED_ROOT", "MANUAL_LANE_WORK_ROOT", "AUTOSLICE_BASE", "PROVIDER_FAILURE_WINDOW_DIR"):
        monkeypatch.delenv(env_key, raising=False)

    # 1) AUTOSLICE_BASE set -> _root_env_exports exports exact resolved path
    base_dir = tmp_path / "autoslice_base"
    base_dir.mkdir()
    monkeypatch.setenv("AUTOSLICE_BASE", str(base_dir))
    expected = str(mgr.resolve_mai_gate_dir())
    assert expected == str(base_dir / "state" / "mai-gate")
    exports = adapters._root_env_exports()
    assert f"MANUAL_LANE_MAI_GATE_DIR={expected}" in exports or f"MANUAL_LANE_MAI_GATE_DIR='{expected}'" in exports

    # 2) Execute real root_script under sudo env-reset shim (drops AUTOSLICE_BASE & TMPDIR!)
    shims = tmp_path / "shims"
    shims.mkdir()
    sudo_shim = shims / "sudo"
    sudo_shim.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "if args[:1] == ['-n']: args = args[1:]\n"
        "env = {'PATH': os.environ['PATH'], 'HOME': os.environ.get('HOME', '/')}\n"
        "os.execvpe(args[0], args, env)\n",
        encoding="utf-8",
    )
    sudo_shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(shims) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(adapters, "REMOTE_SYSTEM_PY", sys.executable)
    monkeypatch.setattr(adapters, "layout", lambda: dataclasses.replace(adapters._LAYOUT, work_root=str(tmp_path / "work")))
    (tmp_path / "work").mkdir()
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    monkeypatch.setattr(remote, "uses_sudo", lambda: True)

    out_file = tmp_path / "root_resolved.txt"
    cmd = (
        f"cd {REPO_ROOT} && {sys.executable} -B -c "
        "\"from src.autoslice.base.mai_gate_runtime import resolve_mai_gate_dir; print(resolve_mai_gate_dir())\""
        f" > {out_file}"
    ).replace("'", "'\\''")
    res = remote.run_script(name="mai-gate-path", body=adapters.root_script(cmd, env=()), timeout=20)
    assert res.rc == 0, res.stderr
    assert out_file.read_text(encoding="utf-8").strip() == expected

    # 3) With all override vars unset & custom TMPDIR, controller and sudo-reset root STILL agree on /tmp/autoslice-mai-gate
    monkeypatch.delenv("AUTOSLICE_BASE", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "custom_tmp"))
    expected_default = str(mgr.resolve_mai_gate_dir())
    res2 = remote.run_script(name="mai-gate-default", body=adapters.root_script(cmd, env=()), timeout=20)
    assert res2.rc == 0, res2.stderr
    assert out_file.read_text(encoding="utf-8").strip() == expected_default


def test_p1_1_bucket_dir_has_no_sticky_bit_and_lock_opens_without_o_creat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P1-1 Linux fs.protected_regular=2 & cross-UID os.replace safety."""
    bdir = tmp_path / "bucket"
    bdir.mkdir()
    os.chmod(bdir, 0o1777)  # pre-existing sticky dir from older deployment
    mg._ensure_shared_dir(bdir)
    mode = stat.S_IMODE(bdir.stat().st_mode)
    assert (mode & stat.S_ISVTX) == 0, f"Sticky bit must be cleared on bucket_dir, got {oct(mode)}"

    lock_path = bdir / "mai-gate.lock"
    # First call creates the lock file
    fd1 = mg._open_lock_fd(lock_path)
    os.close(fd1)
    assert lock_path.is_file()

    # Second call on existing lock file MUST open without O_CREAT (simulating Linux fs.protected_regular=2 EACCES)
    real_open = os.open
    seen_flags: list[int] = []

    def guarded_open(path: str, flags: int, mode_arg: int = 0o777) -> int:
        if path == str(lock_path):
            seen_flags.append(flags)
            if flags & os.O_CREAT:
                raise PermissionError("simulated Linux fs.protected_regular=2 EACCES on O_CREAT")
        return real_open(path, flags, mode_arg)

    monkeypatch.setattr(os, "open", guarded_open)
    fd2 = mg._open_lock_fd(lock_path)
    os.close(fd2)
    assert seen_flags == [os.O_RDWR]


# ---------------------------------------------------------------------------
# P1-2: Obj 3 REVIEW_STRUCTURAL_HOLD downstream status + observer guards + legacy fail-closed
# ---------------------------------------------------------------------------


def test_p1_2_structural_hold_status_and_observer_guards_and_legacy_missing_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Structurally held and legacy unsealed clips are visibly flagged in status and never pollute persona/knowledge."""
    monkeypatch.setattr(cli, "_streak_line", lambda _t: "")
    monkeypatch.setattr(ko, "graph", lambda: ko.Graph([], []))
    monkeypatch.setattr(po, "after_run", _REAL_PO_AFTER_RUN)
    monkeypatch.setattr(ko, "after_run", _REAL_KO_AFTER_RUN)

    class BoomCpa:
        def __init__(self) -> None:
            self.calls = 0

        def ask(self, **_kw: Any) -> dict[str, Any]:
            self.calls += 1
            return {"call_id": "x", "model": "m", "effort": "e", "rc": 0, "elapsed_s": 0.1,
                    "response_text": json.dumps({"traits": [{"statement": "坏片污染", "kind": "喜好", "quotes": ["你好"]}], "items": []}),
                    "stderr_tail": ""}

    def _mk_clip(cid: str, review_doc: dict[str, Any] | None, *, sealed_fmr: bool = False) -> Any:
        from src.autoslice.manual_lane.adapters import Adapters
        from src.autoslice.manual_lane.runner import Ctx
        from src.autoslice.manual_lane.state import ClipState

        cpa = BoomCpa()
        bcut = tmp_path / f"{cid}_bcut.srt"
        bcut.write_text("1\n00:00:01,000 --> 00:00:03,000\n你好\n", encoding="utf-8")
        st = ClipState.create(
            tmp_path / "state" / f"{cid}.json",
            clip={"cid": cid, "recording_date": TEST_DATE, "source_name": "src.flv", "start_ms": 0, "end_ms": 10_000,
                  "start_cue": 1, "end_cue": 1, "hook": "test", "mac_bcut_srt": str(bcut), "remote_dir": f"/r/{cid}"},
            session={"recording_date": TEST_DATE, "speaker_mode": "guests_heard_v8", "enablement_evidence": "test",
                     "participants": [[HOST]], "own_uploader_mids": [1]},
        )
        cdir = tmp_path / "clips" / cid
        cdir.mkdir(parents=True, exist_ok=True)
        ctx = Ctx(state=st, session=st.data["session"], clip_dir=cdir, remote_dir=f"/r/{cid}",
                  adapters=Adapters(remote=FakeRemote(), cpa=cpa))
        (ctx.clip_dir / "speaker").mkdir(parents=True, exist_ok=True)
        (ctx.clip_dir / "speaker/speaker.srt").write_text(f"1\n00:00:01,000 --> 00:00:03,000\n[{HOST}] 你好\n", encoding="utf-8")
        products: dict[str, str] = {}
        if sealed_fmr:
            fmr_dir = sp.package_dir(ctx)
            fmr_dir.mkdir(parents=True, exist_ok=True)
            manifest = fmr_dir / "review_manifest.json"
            manifest.write_text("{}\n", encoding="utf-8")
            products["review_manifest"] = str(manifest)
        if review_doc is not None:
            ctx.state.put(sp.REVIEW_KEY, review_doc)
        ctx.state.record("review", ok=True, reason="", products=products, cpa=[], note="复审结构扣留" if not sealed_fmr else "FMR 已封存")
        ctx.state.save()
        return ctx

    c_hold = _mk_clip("cid_struct_hold", {"story_or_compilation_intact": False, "structural_fault_kind": "COMPILATION_THEME_DRIFT", "structural_reason": "前段麻将寒暄无关"})
    c_legacy = _mk_clip("cid_legacy_inflight", {"cpa": [], "wide_held": {"rounds": []}})  # missing story_or_compilation_intact
    c_sealed = _mk_clip("cid_real_sealed", {"story_or_compilation_intact": True, "structural_fault_kind": None, "structural_reason": None}, sealed_fmr=True)

    # 1) Legacy missing intact fails closed with clear LEGACY_REVIEW_MISSING_STRUCTURAL_INTACT + redo --from 9 diagnostic
    v_leg = ccg.structural_seal_gate(c_legacy.state.data.get("review"))
    assert not v_leg.ok and v_leg.reason_code == "REVIEW_STRUCTURAL_HOLD"
    assert "LEGACY_REVIEW_MISSING_STRUCTURAL_INTACT" in v_leg.detail and "redo --from 9" in v_leg.detail

    # 2) Real FMR layout (`fmr/out/<date>/fm-.../review_manifest.json`) recognized by _is_clip_sealed
    assert wide_held._is_clip_sealed(c_sealed.clip_dir) is True
    assert wide_held._is_clip_sealed(c_hold.clip_dir) is False
    assert wide_held._is_clip_sealed(c_legacy.clip_dir) is False

    # 3) Task-level status & single-clip status distinguish structural hold and legacy hold from sealed clips
    assert cli.cmd_status(argparse.Namespace(task_dir=str(tmp_path), cid=None)) == 0
    out_all = capsys.readouterr().out
    lines_by_cid = {ln.split()[1]: ln for ln in out_all.splitlines() if ln.startswith("片 ")}
    assert "复审结构扣留（未封存，REVIEW_STRUCTURAL_HOLD）" in lines_by_cid["cid_struct_hold"]
    assert "COMPILATION_THEME_DRIFT" in lines_by_cid["cid_struct_hold"]
    assert "复审结构扣留（未封存，REVIEW_STRUCTURAL_HOLD）" in lines_by_cid["cid_legacy_inflight"]
    assert "LEGACY_REVIEW_MISSING_STRUCTURAL_INTACT" in lines_by_cid["cid_legacy_inflight"]
    assert "复审结构扣留" not in lines_by_cid["cid_real_sealed"]

    assert cli.cmd_status(argparse.Namespace(task_dir=str(tmp_path), cid="cid_struct_hold")) == 0
    out_one = capsys.readouterr().out
    assert "REVIEW_STRUCTURAL_HOLD" in out_one and terminal.STOPS["REVIEW_STRUCTURAL_HOLD"].basis in out_one

    # 4) Observers strictly skip structurally held & legacy unsealed clips (0 CPA calls, 0 observations written)
    assert po.after_run(c_hold) == "" and c_hold.adapters.cpa.calls == 0
    assert ko.after_run(c_hold) == "" and c_hold.adapters.cpa.calls == 0
    assert po.after_run(c_legacy) == "" and c_legacy.adapters.cpa.calls == 0
    assert ko.after_run(c_legacy) == "" and c_legacy.adapters.cpa.calls == 0
    assert po.load(tmp_path) == [] and ko.load(tmp_path) == []

    # 5) Sealed clip IS eligible for both persona and knowledge observation (proving guard is non-vacuous)
    assert po.after_run(c_sealed) != "" and c_sealed.adapters.cpa.calls == 1
    assert ko.after_run(c_sealed) != "" and c_sealed.adapters.cpa.calls == 2


# ---------------------------------------------------------------------------
# P1-3: Pipeline authority docs synced & stale sentences removed
# ---------------------------------------------------------------------------


def test_p1_3_pipeline_authority_docs_synced_without_stale_conflicts() -> None:
    sel_doc = (REPO_ROOT / "docs/pipeline/20-selection.md").read_text(encoding="utf-8")
    sub_doc = (REPO_ROOT / "docs/pipeline/40-subtitle-text.md").read_text(encoding="utf-8")
    pkg_doc = (REPO_ROOT / "docs/pipeline/80-package-delivery.md").read_text(encoding="utf-8")
    assert "在 `lead_ins` 与 `topics` 之后、`seat_day` 排座前" not in sel_doc
    assert "选段直接用各成员的\n    起止句，不再问模型" not in sel_doc
    assert "title_pitches -> topics -> topic_coherence -> seat_day" in sel_doc
    assert "discover_topics.trim_and_verify_topics" in sel_doc
    assert "LIVE_CALLIN" in sub_doc and "cue_pill_spans" in sub_doc and "numeral_norm.py" in sub_doc
    assert "REVIEW_STRUCTURAL_HOLD" in pkg_doc and "LEGACY_REVIEW_MISSING_STRUCTURAL_INTACT" in pkg_doc


# ---------------------------------------------------------------------------
# P2-1: Obj 4 UTC [00:00:00Z, 00:00:05Z) clock-skew boundary alignment
# ---------------------------------------------------------------------------


def test_p2_1_utc_midnight_00_00_00_to_00_00_05_boundary_alignment() -> None:
    """Clock 0-4s ahead of Azure 23:59:59Z with short positive Retry-After avoids 24h lock; no-RA stays next-day."""
    msg = "The MAI transcription daily audio duration quota for this user has been reached. The quota resets at 00:00 UTC."
    assert mg.compute_mai_quota_reset_utc(86400.0, 2.0, msg) == pytest.approx(86405.0)
    assert mg.compute_mai_quota_reset_utc(86401.0, 2.0, msg) == pytest.approx(86406.0)
    assert mg.compute_mai_quota_reset_utc(86401.0, 60.0, msg) == pytest.approx(86461.0)
    assert mg.compute_mai_quota_reset_utc(86401.0, None, msg) == pytest.approx(172805.0)
    assert mg.compute_mai_quota_reset_utc(86401.0, 0.0, msg) == pytest.approx(172805.0)
    assert mg.compute_mai_quota_reset_utc(86401.0, 61.0, msg) == pytest.approx(172805.0)
    assert mg.compute_mai_quota_reset_utc(86405.0, 2.0, msg) == pytest.approx(172805.0)


# ---------------------------------------------------------------------------
# P2-2: Step 9 _speaker_edits accepts "连线" & piece-scoped verified caller nick in LIVE_CALLIN
# ---------------------------------------------------------------------------


def test_p2_2_step9_speaker_edits_accepts_callin_label_and_verified_nick_scoped_by_piece(tmp_path: Path) -> None:
    """LIVE_CALLIN allows '连线' and this piece's verified pill nick; rejects cross-piece nicks, unknowns, and HOST_ONLY."""
    clip_dir = tmp_path / "clip_p2_2"
    _write_json(
        clip_dir / presence.PATH,
        {
            "verdict": presence.OTHERS_PRESENT,
            "segments": [
                {"start_s": 0.0, "end_s": 10.0, "regime": "HOST_ONLY"},
                {"start_s": 10.0, "end_s": 25.0, "regime": "LIVE_CALLIN"},
                {"start_s": 25.0, "end_s": 40.0, "regime": "LIVE_CALLIN"},
            ],
        },
    )
    _write_json(
        clip_dir / "burn/speaker.persons.json",
        {
            "host_name": HOST,
            "default_guest_name": "连线",
            "piece_spans": [
                {"start_ms": 0, "end_ms": 10000, "regime": "HOST_ONLY", "pill_badges": False, "default_guest_name": "嘉宾"},
                {"start_ms": 10000, "end_ms": 25000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"},
                {"start_ms": 25000, "end_ms": 40000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"},
            ],
            "cue_pill_spans": [
                {"start_ms": 1000, "end_ms": 3000, "style_is_guest": False, "label": ""},
                {"start_ms": 11000, "end_ms": 14000, "style_is_guest": True, "label": "青柠汽水"},
                {"start_ms": 15000, "end_ms": 18000, "style_is_guest": False, "label": HOST},
                {"start_ms": 26000, "end_ms": 29000, "style_is_guest": True, "label": "星河"},
                {"start_ms": 30000, "end_ms": 33000, "style_is_guest": False, "label": HOST},
            ],
        },
    )
    track: list[Any] = [
        {"start_s": 1.0, "end_s": 3.0, "speaker": HOST, "text": "我今天自己播"},
        {"start_s": 11.0, "end_s": 14.0, "speaker": HOST, "text": "主播你好我是青柠汽水"},
        {"start_s": 15.0, "end_s": 18.0, "speaker": HOST, "text": "豆沙老师我有个问题想问你"},
        {"start_s": 26.0, "end_s": 29.0, "speaker": HOST, "text": "主播我来连麦了"},
        {"start_s": 30.0, "end_s": 33.0, "speaker": HOST, "text": "嗯嗯好的"},
    ]
    edited: dict[int, Any] = {}
    skipped: list[str] = []
    ev_kind = sv.EVIDENCE_KINDS[0]
    fixes: list[Any] = [
        {"cue_id": 1, "speaker": "连线", "evidence": ev_kind, "quote": "我今天自己播"},  # HOST_ONLY -> rejected!
        {"cue_id": 2, "speaker": "青柠汽水", "evidence": ev_kind, "quote": "主播你好我是青柠汽水"},  # piece 1 verified nick -> accepted!
        {"cue_id": 3, "speaker": "连线", "evidence": ev_kind, "quote": "豆沙老师我有个问题想问你"},  # piece 1 '连线' -> accepted!
        {"cue_id": 4, "speaker": "青柠汽水", "evidence": ev_kind, "quote": "主播我来连麦了"},  # piece 1 nick on piece 2 -> rejected!
        {"cue_id": 4, "speaker": "路人丙", "evidence": ev_kind, "quote": "主播我来连麦了"},  # unverified -> rejected!
        {"cue_id": 5, "speaker": "星河", "evidence": "听感不同", "quote": "嗯嗯好的"},  # lacks content evidence -> rejected!
    ]
    changed = sp._speaker_edits(fixes, track, edited, skipped, [None] * len(track), [], clip_dir, linked=False)
    assert changed == 2
    assert edited[2]["speaker"] == GUEST
    assert edited[3]["speaker"] == GUEST
    assert 1 not in edited and 4 not in edited and 5 not in edited
    assert len(skipped) == 4


def test_p2_3_shared_contracts_shim_and_numerals_c901_budget() -> None:
    """Shared _contracts shim enforces require/ensure without icontract; _numerals_impl stays clean."""
    import ast
    from src.autoslice.base import _contracts

    assert callable(_contracts.require) and callable(_contracts.ensure)
    # Verify fallback enforcement in an isolated subprocess with icontract blocked
    probe = (
        "import sys\n"
        "sys.modules['icontract'] = None\n"
        "from src.autoslice.base._contracts import require, ensure\n"
        "@require(lambda x: x > 0)\n"
        "@ensure(lambda result: result >= 2)\n"
        "def f(x): return x + 1\n"
        "assert f(1) == 2\n"
        "try:\n"
        "    f(0)\n"
        "    raise SystemExit(1)\n"
        "except AssertionError:\n"
        "    pass\n"
        "print('FALLBACK_OK')\n"
    )
    res = subprocess.run([sys.executable, "-c", probe], cwd=str(REPO_ROOT), capture_output=True, text=True, check=True)
    assert res.stdout.strip() == "FALLBACK_OK"

    # Verify _numerals_impl is decomposed (branches well under C901=15)
    tree = ast.parse((REPO_ROOT / "src/autoslice/manual_lane/numeral_norm.py").read_text(encoding="utf-8"))
    fn_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_numerals_impl")
    branch_nodes = (ast.If, ast.For, ast.While, ast.ExceptHandler, ast.With, ast.IfExp)
    approx_cc = 1 + sum(isinstance(n, branch_nodes) for n in ast.walk(fn_node))
    assert approx_cc <= 15, f"_numerals_impl complexity regressed: {approx_cc}"


# ---------------------------------------------------------------------------
# Challenger B2 post-reveal confirmed counterexamples (CE-1..CE-4)
# ---------------------------------------------------------------------------


def test_b2_ce1_host_call_re_does_not_swallow_callin_suffixes_and_preserves_exact_nicks(tmp_path: Path) -> None:
    """CE-1: _HOST_CALL_RE must not greedily swallow 上麦/的连麦/你好/呀/吗 and drop verified caller nicks."""
    clip = tmp_path / "ce1_host_call"
    _write_json(
        clip / "danmaku/lines.json",
        [
            {"t_s": 1.0, "sender": "星河", "text": "我准备好了"},
            {"t_s": 2.0, "sender": "青柠", "text": "来啦"},
            {"t_s": 3.0, "sender": "明天", "text": "路过"},
        ],
    )
    for host_line, expected in (
        ("欢迎星河上麦", "星河"),
        ("欢迎星河上麦！", "星河"),
        ("欢迎星河上麦，听得到吗", "星河"),
        ("接通青柠的连麦", "青柠"),
        ("接通青柠的连麦呀", "青柠"),
        ("欢迎星河你好", "星河"),
        ("欢迎星河呀", "星河"),
        ("有请星河，听得到吗", "星河"),
        ("欢迎明天再来玩", None),
    ):
        cues = [
            {"start_s": 4.0, "end_s": 6.0, "text": f"[{HOST}] {host_line}"},
            {"start_s": 6.2, "end_s": 8.0, "text": f"[{GUEST}] 听得到吗"},
        ]
        got = presence.verify_callin_nickname(clip, (0.0, 10.0), cues, {HOST}, set())
        assert got == expected, f"{host_line!r} -> {got!r}, expected {expected!r}"

    # Exact match wins over shorter prefix when a viewer is legitimately named '星河呀'
    clip_exact = tmp_path / "ce1_exact"
    _write_json(
        clip_exact / "danmaku/lines.json",
        [
            {"t_s": 1.0, "sender": "星河", "text": "a"},
            {"t_s": 1.5, "sender": "星河呀", "text": "b"},
        ],
    )
    exact_cues = [
        {"start_s": 4.0, "end_s": 6.0, "text": f"[{HOST}] 欢迎星河呀"},
        {"start_s": 6.2, "end_s": 8.0, "text": f"[{GUEST}] 在的"},
    ]
    assert presence.verify_callin_nickname(clip_exact, (0.0, 10.0), exact_cues, {HOST}, set()) == "星河呀"

    # End-to-end step5_burn + real ASS split with adjacent short guest cue introduced by '欢迎星河上麦'
    ctx = make_ctx(tmp_path / "ce1_e2e", remote=FakeRemote(), cpa=None)
    ctx.session["recording_date"] = TEST_DATE
    ctx.session["participants"] = [[HOST]]
    _write_json(
        ctx.clip_dir / presence.PATH,
        {
            "verdict": presence.OTHERS_PRESENT,
            "segments": [
                {"start_s": 0.0, "end_s": 12.0, "regime": "LIVE_CALLIN"},
                {"start_s": 12.0, "end_s": 22.0, "regime": "LIVE_CALLIN"},
            ],
        },
    )
    _write_json(
        ctx.clip_dir / "danmaku/lines.json",
        [
            {"t_s": 1.0, "sender": "青柠", "text": "第一位"},
            {"t_s": 13.0, "sender": "星河", "text": "第二位"},
        ],
    )
    srt = ctx.clip_dir / "burn/speaker.srt"
    srt.parent.mkdir(parents=True, exist_ok=True)
    srt.write_text(
        f"1\n00:00:01,000 --> 00:00:04,500\n[{HOST}] 我跟你说，今天第一位观众马上连线，大家先别刷屏呀\n\n"
        f"2\n00:00:05,000 --> 00:00:09,000\n[{GUEST}] 我是青柠，我今天准备了一个超级离谱的长故事讲给你听\n\n"
        f"3\n00:00:09,100 --> 00:00:09,600\n[{GUEST}] 真的\n\n"
        f"4\n00:00:13,000 --> 00:00:15,000\n[{HOST}] 欢迎星河上麦\n\n"
        f"5\n00:00:15,200 --> 00:00:15,800\n[{GUEST}] 听得到吗\n",
        encoding="utf-8",
    )
    persons_path, _ = s5._person_styles(ctx, srt)
    assert persons_path is not None
    doc = json.loads(persons_path.read_text(encoding="utf-8"))
    ass_path = ctx.clip_dir / "burn/final.ass"
    _write_sapphire_ass_from_srt(
        srt, ass_path, max_chars_per_line=DEFAULT_MAX_VISUAL_LINE_CHARS,
        person_styles=doc.get("styles"), cue_styles=doc.get("cues"),
    )
    burn_ass = sva.write_visual_ass_beside(
        ass_path, speaker_names=doc.get("names"), host_name=doc["host_name"],
        pill_badges=bool(doc.get("pill_badges", True)), piece_spans=doc.get("piece_spans"),
        cue_pill_labels=doc.get("cue_pill_labels"), cue_pill_spans=doc.get("cue_pill_spans"),
        default_guest_name=doc["default_guest_name"],
    )
    assert burn_ass is not None
    _, evs = sva.parse_ass_styles_and_dialogues(burn_ass.read_text(encoding="utf-8"))
    p1_short = [_strip_tags(d.text) for d in evs if d.style == "PillText" and 15100 <= d.start_ms <= 15900 and _strip_tags(d.text) != HOST]
    assert p1_short == ["星河"]


def test_b2_ce2_callin_guest_aliases_handles_legacy_labels_and_missing_piece_spans(tmp_path: Path) -> None:
    """CE-2: callin_guest_aliases supports legacy cue_pill_labels and single-segment missing piece_spans."""
    ev_kind = sv.EVIDENCE_KINDS[0]

    # (a) Legacy persons.json with cue_pill_labels (no cue_pill_spans) + names['GUEST']='连线'
    c_legacy = tmp_path / "ce2_legacy"
    _write_json(
        c_legacy / presence.PATH,
        {
            "verdict": presence.OTHERS_PRESENT,
            "segments": [
                {"start_s": 0.0, "end_s": 15.0, "regime": "LIVE_CALLIN"},
                {"start_s": 15.0, "end_s": 30.0, "regime": "LIVE_CALLIN"},
            ],
        },
    )
    _write_json(
        c_legacy / "burn/speaker.persons.json",
        {
            "host_name": HOST,
            "default_guest_name": "连线",
            "names": {"LDS": HOST, "GUEST": "连线"},
            "piece_spans": [
                {"start_ms": 0, "end_ms": 15000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"},
                {"start_ms": 15000, "end_ms": 30000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"},
            ],
            "cue_pill_labels": ["青柠", "连线", "青柠"],
        },
    )
    track_leg: list[Any] = [
        {"start_s": 2.0, "end_s": 5.0, "speaker": HOST, "text": "主播你好我是青柠"},
        {"start_s": 6.0, "end_s": 9.0, "speaker": HOST, "text": "豆沙老师我连上麦了"},
        {"start_s": 10.0, "end_s": 13.0, "speaker": HOST, "text": "请问我可以点歌吗"},
    ]
    edited: dict[int, Any] = {}
    skipped: list[str] = []
    changed = sp._speaker_edits(
        [
            {"cue_id": 1, "speaker": "青柠", "evidence": ev_kind, "quote": "主播你好我是青柠"},
            {"cue_id": 2, "speaker": "连线", "evidence": ev_kind, "quote": "豆沙老师我连上麦了"},
            {"cue_id": 3, "speaker": "路人丙", "evidence": ev_kind, "quote": "请问我可以点歌吗"},
        ],
        track_leg, edited, skipped, [None] * 3, [], c_legacy, linked=False,
    )
    assert changed == 2 and edited[1]["speaker"] == GUEST and edited[2]["speaker"] == GUEST and 3 not in edited

    # (b) Legacy cue_pill_labels + burned.srt in mixed LIVE_CALLIN + LINKED_COLLAB strictly isolates by piece
    c_mixed = tmp_path / "ce2_mixed_legacy"
    _write_json(
        c_mixed / presence.PATH,
        {
            "verdict": presence.OTHERS_PRESENT,
            "segments": [
                {"start_s": 0.0, "end_s": 15.0, "regime": "LIVE_CALLIN"},
                {"start_s": 15.0, "end_s": 30.0, "regime": "LINKED_COLLAB"},
            ],
        },
    )
    _write_json(
        c_mixed / "burn/speaker.persons.json",
        {
            "host_name": HOST,
            "default_guest_name": "嘉宾",
            "names": {"LDS": HOST, "GUEST": "阿白"},
            "piece_spans": [
                {"start_ms": 0, "end_ms": 15000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"},
                {"start_ms": 15000, "end_ms": 30000, "regime": "LINKED_COLLAB", "pill_badges": True, "default_guest_name": "嘉宾"},
            ],
            "cue_pill_labels": ["青柠", "阿白"],
        },
    )
    (c_mixed / "burn/speaker.burned.srt").write_text(
        f"1\n00:00:02,000 --> 00:00:05,000\n[{GUEST}] 我是青柠\n\n"
        f"2\n00:00:18,000 --> 00:00:21,000\n[{GUEST}] 我是阿白\n",
        encoding="utf-8",
    )
    aliases_p0 = presence.callin_guest_aliases(c_mixed, 6.0, 9.0)
    assert aliases_p0 == {"连线", "青柠"} and "阿白" not in aliases_p0

    # (c) Single-segment LIVE_CALLIN with cue_pill_spans but NO piece_spans: fixing Step-4-mislabeled HOST cue
    c_single = tmp_path / "ce2_single_no_pieces"
    _write_json(c_single / presence.PATH, {"verdict": presence.OTHERS_PRESENT, "regime": "LIVE_CALLIN", "evidence": [{"kind": presence.VOICE_CLUSTER}]})
    _write_json(
        c_single / "burn/speaker.persons.json",
        {
            "host_name": HOST,
            "default_guest_name": "连线",
            "cue_pill_spans": [
                {"start_ms": 2000, "end_ms": 4000, "style_is_guest": False, "label": HOST},
                {"start_ms": 5000, "end_ms": 8000, "style_is_guest": True, "label": "青柠"},
            ],
        },
    )
    edited2: dict[int, Any] = {}
    skipped2: list[str] = []
    changed2 = sp._speaker_edits(
        [{"cue_id": 1, "speaker": "青柠", "evidence": ev_kind, "quote": "主播你好我是青柠"}],
        [{"start_s": 2.0, "end_s": 4.0, "speaker": HOST, "text": "主播你好我是青柠"}],
        edited2, skipped2, [None], [], c_single, linked=False,
    )
    assert changed2 == 1 and edited2[1]["speaker"] == GUEST and not skipped2


def test_b2_ce3_derive_protected_spans_symmetric_left_numeral_and_ge_bridge_splices(tmp_path: Path) -> None:
    """CE-3: Non-grammar numeral-ending nicks and 个-bridged unit nicks never poison genuine quantities."""
    clip = tmp_path / "ce3_splices"
    _write_json(
        clip / "danmaku/lines.json",
        [
            {"t_s": 5.0, "type": "gift", "sender": "小猫五", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": 6.0, "type": "gift", "sender": "小时猫", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": 7.0, "type": "gift", "sender": "月小猫", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": 8.0, "type": "gift", "sender": "三岁小猫五", "gift_name": "小花花", "count": 1, "text": ""},
            {"t_s": 9.0, "type": "gift", "sender": "三岁小猫一", "gift_name": "小花花", "count": 1, "text": ""},
        ],
    )
    cues: list[dict[str, Any]] = [
        {"start_s": 10.0, "end_s": 13.0, "text": "我家小猫五分钟前刚吃过饭"},
        {"start_s": 14.0, "end_s": 17.0, "text": "我家小猫五点五分钟前刚醒"},
        {"start_s": 18.0, "end_s": 21.0, "text": "我家小猫五小时没吃饭了"},
        {"start_s": 22.0, "end_s": 25.0, "text": "等了两个小时猫就跑了"},
        {"start_s": 26.0, "end_s": 29.0, "text": "过了三个月小猫长大了"},
        {"start_s": 30.0, "end_s": 33.0, "text": "谢谢小猫五送的小花花"},
        {"start_s": 34.0, "end_s": 37.0, "text": "三岁小猫五升级了"},
        {"start_s": 38.0, "end_s": 41.0, "text": "三岁小猫五刚才说等了三分钟"},
        {"start_s": 42.0, "end_s": 45.0, "text": "三岁小猫一天没来"},
    ]
    shaped, _ = normalize.release_shape(cues, one_speaker=True, clip_dir=clip)
    assert [c["text"] for c in shaped] == [
        "我家小猫5分钟前刚吃过饭",
        "我家小猫5.5分钟前刚醒",
        "我家小猫5小时没吃饭了",
        "等了2个小时猫就跑了",
        "过了3个月小猫长大了",
        "谢谢小猫五送的小花花",
        "三岁小猫五升级了",
        "三岁小猫五刚才说等了3分钟",
        "三岁小猫一天没来",
    ]
    shaped2, _ = normalize.release_shape(shaped, one_speaker=True, clip_dir=clip)
    assert [c["text"] for c in shaped2] == [c["text"] for c in shaped]


def test_b2_ce4_remote_python_prevents_profile_env_autoslice_base_split_brain_and_mirror_perms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CE-4: root_script(remote_python(...)) must match controller MAI gate dir even when PROFILE_ENV sets an existing AUTOSLICE_BASE."""
    from src.autoslice.manual_lane import layout as layout_mod

    base_lay = dataclasses.replace(layout_mod.load_layout(), work_root=str(tmp_path / "work"))
    monkeypatch.setattr(layout_mod, "load_layout", lambda _env=None, **_kw: base_lay)
    layout_mod.layout.cache_clear()
    for env_key in ("MANUAL_LANE_MAI_GATE_DIR", "MANUAL_LANE_HOST_SHARED_ROOT", "MANUAL_LANE_WORK_ROOT", "AUTOSLICE_BASE", "PROVIDER_FAILURE_WINDOW_DIR"):
        monkeypatch.delenv(env_key, raising=False)

    oci_base = tmp_path / "opt_bilive_autoslice"
    oci_base.mkdir()
    monkeypatch.setattr(adapters, "PROFILE_ENV", f"AUTOSLICE_PROFILE=lidousha AUTOSLICE_BASE={oci_base}")
    monkeypatch.setattr(adapters, "REMOTE_REPO", str(REPO_ROOT))
    monkeypatch.setattr(adapters, "REMOTE_PY", sys.executable)
    monkeypatch.setattr(adapters, "REMOTE_SYSTEM_PY", sys.executable)
    monkeypatch.setattr(adapters, "layout", lambda: dataclasses.replace(adapters._LAYOUT, work_root=str(tmp_path / "work")))
    (tmp_path / "work").mkdir()

    shims = tmp_path / "shims"
    shims.mkdir()
    sudo_shim = shims / "sudo"
    sudo_shim.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "if args[:1] == ['-n']: args = args[1:]\n"
        "env = {'PATH': os.environ['PATH'], 'HOME': os.environ.get('HOME', '/')}\n"
        "os.execvpe(args[0], args, env)\n",
        encoding="utf-8",
    )
    sudo_shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(shims) + os.pathsep + os.environ["PATH"])
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    monkeypatch.setattr(remote, "uses_sudo", lambda: True)

    expected_ctrl = str(mgr.resolve_mai_gate_dir())
    out_file = tmp_path / "remote_python_gate.txt"
    py_code = "import sys, os; sys.path.insert(0, os.environ['MANUAL_LANE_REMOTE_REPO']); from src.autoslice.base.mai_gate_runtime import resolve_mai_gate_dir; print(resolve_mai_gate_dir())"
    body = adapters.root_script(
        adapters.remote_python(f"-c \"{py_code}\" > {out_file}", python=sys.executable).replace("'", "'\\''"),
        env=(),
    )
    res = remote.run_script(name="mai-gate-remote-py", body=body, timeout=20)
    assert res.rc == 0, res.stderr
    assert out_file.read_text(encoding="utf-8").strip() == expected_ctrl

    # Explicit MANUAL_LANE_MAI_GATE_DIR is still honored (never overwritten by remote_python)
    explicit_dir = tmp_path / "explicit_gate"
    monkeypatch.setenv("MANUAL_LANE_MAI_GATE_DIR", str(explicit_dir))
    body_exp = adapters.root_script(
        adapters.remote_python(f"-c \"{py_code}\" > {out_file}", python=sys.executable).replace("'", "'\\''"),
        env=(),
    )
    res_exp = remote.run_script(name="mai-gate-explicit", body=body_exp, timeout=20)
    assert res_exp.rc == 0, res_exp.stderr
    assert out_file.read_text(encoding="utf-8").strip() == str(explicit_dir)

    # mirror_quota_snapshot_from_record also ensures parent gate_dir has shared 0o777 permissions (no sticky bit)
    mirror_gate = tmp_path / "mirror_gate_root"
    mgr.mirror_quota_snapshot_from_record(
        {"reason_code": "MAI_QUOTA_EXHAUSTED", "cooldown_until_utc": 9_999_999_999.0, "http_status": 429},
        endpoint_host="mai.example.test",
        environ={"MANUAL_LANE_MAI_GATE_DIR": str(mirror_gate)},
    )
    gmode = stat.S_IMODE(mirror_gate.stat().st_mode)
    assert (gmode & stat.S_ISVTX) == 0 and (gmode & 0o777) == 0o777


# ---------------------------------------------------------------------------
# Role-Swap Round 2 (A2 -> B2) confirmed counterexamples (RS2-CE-1..RS2-CE-3)
# ---------------------------------------------------------------------------


def test_rs2_ce1_authoritative_quantity_spans_preserve_nicks_at_vetoed_left_right_boundaries(tmp_path: Path) -> None:
    """RS2-CE-1: Non-convertible boundaries (L2/L3/L4/L5, R1 compound, UNITS_COUNT val<2) keep viewer nicks intact."""
    clip = tmp_path / "rs2_ce1_reg"
    senders = [
        "三岁小猫四",
        "三岁小猫第二",
        "三岁小猫这一",
        "三岁小猫半",
        "小时三岁猫",
        "月三岁猫",
        "天三岁猫",
        "周年三岁猫",
    ]
    _write_json(
        clip / "danmaku/lines.json",
        [{"t_s": 8.0, "type": "gift", "sender": s, "gift_name": "小花花", "count": 1, "text": ""} for s in senders],
    )
    cues: list[dict[str, Any]] = [
        {"start_s": 10.0, "end_s": 13.0, "text": "三岁小猫四周都是粉丝"},
        {"start_s": 14.0, "end_s": 17.0, "text": "三岁小猫第二天来了"},
        {"start_s": 18.0, "end_s": 21.0, "text": "三岁小猫这一分钟没说话"},
        {"start_s": 22.0, "end_s": 25.0, "text": "三岁小猫半小时就到了"},
        {"start_s": 26.0, "end_s": 29.0, "text": "第一个小时三岁猫来了"},
        {"start_s": 30.0, "end_s": 33.0, "text": "过了一个月三岁猫来了"},
        {"start_s": 34.0, "end_s": 37.0, "text": "聊了一天三岁猫来了"},
        {"start_s": 38.0, "end_s": 41.0, "text": "今天三周年三岁猫送了礼物"},
    ]
    shaped, _ = normalize.release_shape(cues, one_speaker=True, clip_dir=clip)
    assert [c["text"] for c in shaped] == [c["text"] for c in cues]
    shaped2, _ = normalize.release_shape(shaped, one_speaker=True, clip_dir=clip)
    assert [c["text"] for c in shaped2] == [c["text"] for c in cues]


def test_rs2_ce2_legacy_multi_piece_callin_never_leaks_other_piece_nick_on_srt_mismatch(tmp_path: Path) -> None:
    """RS2-CE-2: Multi-piece legacy cue_pill_labels with mismatched SRT never flatten across LIVE_CALLIN pieces."""
    ev_kind = sv.EVIDENCE_KINDS[0]
    clip = tmp_path / "rs2_ce2_reg"
    _write_json(
        clip / presence.PATH,
        {
            "verdict": presence.OTHERS_PRESENT,
            "segments": [
                {"start_s": 0.0, "end_s": 15.0, "regime": "LIVE_CALLIN"},
                {"start_s": 15.0, "end_s": 30.0, "regime": "LIVE_CALLIN"},
            ],
        },
    )
    _write_json(
        clip / "burn/speaker.persons.json",
        {
            "host_name": HOST,
            "default_guest_name": "连线",
            "names": {"LDS": HOST, "GUEST": "连线"},
            "piece_spans": [
                {"start_ms": 0, "end_ms": 15000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"},
                {"start_ms": 15000, "end_ms": 30000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"},
            ],
            "cue_pill_labels": [HOST, "连线", HOST, "星河"],
        },
    )
    (clip / "speaker/speaker.srt").write_text(
        f"1\n00:00:01,000 --> 00:00:03,000\n[{HOST}] 第一段开场\n\n"
        f"2\n00:00:04,000 --> 00:00:07,000\n[{GUEST}] 喂主播你好我是匿名观众\n\n"
        f"3\n00:00:08,000 --> 00:00:10,000\n[{HOST}] 拆出来的新句\n\n"
        f"4\n00:00:16,000 --> 00:00:18,000\n[{HOST}] 欢迎星河上麦\n\n"
        f"5\n00:00:19,000 --> 00:00:22,000\n[{GUEST}] 我是星河\n",
        encoding="utf-8",
    )
    assert presence.callin_guest_aliases(clip, 4.0, 7.0) == {"连线"}
    edited: dict[int, Any] = {}
    skipped: list[str] = []
    changed = sp._speaker_edits(
        [{"cue_id": 1, "speaker": "星河", "evidence": ev_kind, "quote": "主播你好我今天第一次连麦"}],
        [{"start_s": 4.0, "end_s": 7.0, "speaker": HOST, "text": "主播你好我今天第一次连麦"}],
        edited, skipped, [None], [], clip, linked=False,
    )
    assert changed == 0 and 1 not in edited

    # Single LIVE_CALLIN piece legacy fallback remains supported even after SRT length change
    single = tmp_path / "rs2_ce2_single"
    _write_json(
        single / presence.PATH,
        {"verdict": presence.OTHERS_PRESENT, "segments": [{"start_s": 0.0, "end_s": 15.0, "regime": "LIVE_CALLIN"}]},
    )
    _write_json(
        single / "burn/speaker.persons.json",
        {
            "host_name": HOST, "default_guest_name": "连线", "names": {"LDS": HOST, "GUEST": "连线"},
            "piece_spans": [{"start_ms": 0, "end_ms": 15000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"}],
            "cue_pill_labels": [HOST, "青柠"],
        },
    )
    (single / "speaker/speaker.srt").write_text(
        f"1\n00:00:01,000 --> 00:00:03,000\n[{HOST}] a\n\n"
        f"2\n00:00:04,000 --> 00:00:06,000\n[{HOST}] b\n\n"
        f"3\n00:00:07,000 --> 00:00:09,000\n[{GUEST}] c\n",
        encoding="utf-8",
    )
    assert presence.callin_guest_aliases(single, 4.0, 6.0) == {"连线", "青柠"}


def test_rs2_ce3_remote_python_default_expansion_respects_command_export_and_mai_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RS2-CE-3: remote_python uses ${MANUAL_LANE_MAI_GATE_DIR:-...} so command export & mai.env win while blocking AUTOSLICE_BASE split-brain."""
    from src.autoslice.manual_lane import layout as layout_mod

    base = tmp_path / "opt_bilive_autoslice"
    base.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    fake_lay = dataclasses.replace(layout_mod.load_layout(), autoslice_base=str(base), work_root=str(work))
    monkeypatch.setattr(layout_mod, "load_layout", lambda _env=None, **_kw: fake_lay)
    layout_mod.layout.cache_clear()
    for env_key in ("MANUAL_LANE_MAI_GATE_DIR", "MANUAL_LANE_HOST_SHARED_ROOT", "MANUAL_LANE_WORK_ROOT", "AUTOSLICE_BASE", "PROVIDER_FAILURE_WINDOW_DIR"):
        monkeypatch.delenv(env_key, raising=False)

    shims = tmp_path / "shims"
    shims.mkdir()
    sudo_shim = shims / "sudo"
    sudo_shim.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "if args[:1] == ['-n']: args = args[1:]\n"
        "env = {'PATH': os.environ['PATH'], 'HOME': os.environ.get('HOME', '/')}\n"
        "os.execvpe(args[0], args, env)\n",
        encoding="utf-8",
    )
    sudo_shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(shims) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(adapters, "_LAYOUT", fake_lay)
    monkeypatch.setattr(adapters, "layout", lambda: adapters._LAYOUT)
    monkeypatch.setattr(adapters, "PROFILE_ENV", f"AUTOSLICE_PROFILE=lidousha AUTOSLICE_BASE={base}")
    monkeypatch.setattr(adapters, "REMOTE_REPO", str(REPO_ROOT))
    monkeypatch.setattr(adapters, "REMOTE_PY", sys.executable)
    monkeypatch.setattr(adapters, "REMOTE_SYSTEM_PY", sys.executable)
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    monkeypatch.setattr(remote, "uses_sudo", lambda: True)

    py_probe = "import sys, os; sys.path.insert(0, os.environ['MANUAL_LANE_REMOTE_REPO']); from src.autoslice.base.mai_gate_runtime import resolve_mai_gate_dir; print(resolve_mai_gate_dir())"

    # (a) Command-level export wins (even with space in custom path)
    cmd_gate = tmp_path / "cmd gate custom"
    cmd_a = f'export MANUAL_LANE_MAI_GATE_DIR="{cmd_gate}"; ' + adapters.remote_python(f'-c "{py_probe}"', python=sys.executable)
    res_a = remote.run_script(name="rs2-ce3-a", body=adapters.root_script(cmd_a.replace("'", "'\\''"), env=()), timeout=15)
    assert res_a.rc == 0 and res_a.stdout.strip() == str(cmd_gate)

    # (b) Sourced mai.env wins
    env_gate = tmp_path / "mai_env_custom"
    mai_env = base / "mai.env"
    mai_env.write_text(f"MANUAL_LANE_MAI_GATE_DIR={env_gate}\n", encoding="utf-8")
    mai_env.chmod(0o600)
    cmd_b = adapters.remote_python(f'-c "{py_probe}"', python=sys.executable)
    res_b = subprocess.run(["bash", "-c", f"set -a; . {mai_env}; set +a; {cmd_b}"], capture_output=True, text=True, env=os.environ, check=False)
    assert res_b.returncode == 0 and res_b.stdout.strip() == str(env_gate)

    # (c) Neither set -> falls back to controller's resolved gate dir (NOT base/state/mai-gate!)
    res_c = remote.run_script(name="rs2-ce3-c", body=adapters.root_script(cmd_b.replace("'", "'\\''"), env=()), timeout=15)
    assert res_c.rc == 0 and res_c.stdout.strip() == str(mgr.resolve_mai_gate_dir())


def test_oci3_live_default_env_unifies_controller_and_root_script_mai_gate_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live OCI3 finding 1: with empty env (no MANUAL_LANE_MAI_GATE_DIR / AUTOSLICE_BASE) and existing host_shared_root,
    controller effective_mai_gate_dir() and root_script(remote_python(...)) resolve to byte-identical <host_shared_root>/.mai-gate."""
    from src.autoslice.manual_lane import layout as layout_mod

    for env_key in ("MANUAL_LANE_MAI_GATE_DIR", "MANUAL_LANE_HOST_SHARED_ROOT", "MANUAL_LANE_WORK_ROOT", "AUTOSLICE_BASE", "PROVIDER_FAILURE_WINDOW_DIR"):
        monkeypatch.delenv(env_key, raising=False)

    shared_root = tmp_path / "manual-work"
    shared_root.mkdir()
    oci_base = tmp_path / "opt_bilive_autoslice"
    oci_base.mkdir()
    real_lay = layout_mod.load_layout()
    fake_lay = dataclasses.replace(real_lay, host_shared_root=str(shared_root), work_root=str(shared_root), autoslice_base=str(oci_base))
    layout_mod.layout.cache_clear()
    monkeypatch.setattr(layout_mod, "_production_root", lambda _doc: shared_root)
    monkeypatch.setattr(layout_mod, "load_layout", lambda _env=None, **_kw: fake_lay)
    monkeypatch.setattr(adapters, "_LAYOUT", fake_lay)
    monkeypatch.setattr(adapters, "layout", lambda: fake_lay)
    monkeypatch.setattr(adapters, "PROFILE_ENV", f"AUTOSLICE_PROFILE=lidousha AUTOSLICE_BASE={oci_base}")
    monkeypatch.setattr(adapters, "REMOTE_REPO", str(REPO_ROOT))
    monkeypatch.setattr(adapters, "REMOTE_PY", sys.executable)
    monkeypatch.setattr(adapters, "REMOTE_SYSTEM_PY", sys.executable)

    shims = tmp_path / "shims"
    shims.mkdir()
    sudo_shim = shims / "sudo"
    sudo_shim.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "if args[:1] == ['-n']: args = args[1:]\n"
        "env = {'PATH': os.environ['PATH'], 'HOME': os.environ.get('HOME', '/')}\n"
        "os.execvpe(args[0], args, env)\n",
        encoding="utf-8",
    )
    sudo_shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(shims) + os.pathsep + os.environ["PATH"])
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    monkeypatch.setattr(remote, "uses_sudo", lambda: True)

    expected = shared_root / ".mai-gate"
    assert layout_mod.effective_mai_gate_dir() == expected

    py_probe = "import sys, os; sys.path.insert(0, os.environ.get('MANUAL_LANE_REMOTE_REPO', '.')); from src.autoslice.base.mai_gate_runtime import resolve_mai_gate_dir; print(resolve_mai_gate_dir())"
    # 1) root_script(remote_python(...))
    cmd_rp = adapters.remote_python(f'-c "{py_probe}"', python=sys.executable)
    res_rp = remote.run_script(name="oci3-default-rp", body=adapters.root_script(cmd_rp.replace("'", "'\\''"), env=()), timeout=20)
    assert res_rp.rc == 0, res_rp.stderr
    assert res_rp.stdout.strip() == str(expected)

    # 2) root_script(...) without remote_python
    cmd_plain = f'cd {REPO_ROOT} && {sys.executable} -B -c "{py_probe}"'
    res_plain = remote.run_script(name="oci3-default-plain", body=adapters.root_script(cmd_plain.replace("'", "'\\''"), env=()), timeout=20)
    assert res_plain.rc == 0, res_plain.stderr
    assert res_plain.stdout.strip() == str(expected)

    # 3) Fallback to <autoslice_base>/state/mai-gate when _production_root is None and MANUAL_LANE_AUTOSLICE_BASE exists
    monkeypatch.setattr(layout_mod, "_production_root", lambda _doc: None)
    monkeypatch.setenv("MANUAL_LANE_AUTOSLICE_BASE", str(oci_base))
    assert layout_mod.effective_mai_gate_dir() == oci_base / "state" / "mai-gate"

    # 4) Fallback to resolve_mai_gate_dir() when neither exists (Mac offline tests)
    monkeypatch.setenv("MANUAL_LANE_AUTOSLICE_BASE", str(tmp_path / "no-such-base"))
    assert layout_mod.effective_mai_gate_dir() == mgr.resolve_mai_gate_dir({})


def test_p0_1_root_script_mai_env_wins_over_implicit_derived_mai_gate_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0-1 regression: implicit derived MANUAL_LANE_MAI_GATE_DIR must not clobber mai.env, while still applying when unset."""
    from src.autoslice.manual_lane import layout as layout_mod

    for env_key in (
        "MANUAL_LANE_MAI_GATE_DIR",
        "MANUAL_LANE_HOST_SHARED_ROOT",
        "MANUAL_LANE_WORK_ROOT",
        "AUTOSLICE_BASE",
        "PROVIDER_FAILURE_WINDOW_DIR",
    ):
        monkeypatch.delenv(env_key, raising=False)

    shared_root = tmp_path / "manual-work"
    shared_root.mkdir()
    oci_base = tmp_path / "opt_bilive_autoslice"
    oci_base.mkdir()
    real_lay = layout_mod.load_layout()
    fake_lay = dataclasses.replace(
        real_lay,
        host_shared_root=str(shared_root),
        work_root=str(shared_root),
        autoslice_base=str(oci_base),
    )
    layout_mod.layout.cache_clear()
    monkeypatch.setattr(layout_mod, "_production_root", lambda _doc: shared_root)
    monkeypatch.setattr(layout_mod, "load_layout", lambda _env=None, **_kw: fake_lay)
    monkeypatch.setattr(adapters, "_LAYOUT", fake_lay)
    monkeypatch.setattr(adapters, "layout", lambda: fake_lay)
    monkeypatch.setattr(adapters, "PROFILE_ENV", f"AUTOSLICE_PROFILE=lidousha AUTOSLICE_BASE={oci_base}")
    monkeypatch.setattr(adapters, "REMOTE_REPO", str(REPO_ROOT))
    monkeypatch.setattr(adapters, "REMOTE_PY", sys.executable)
    monkeypatch.setattr(adapters, "REMOTE_SYSTEM_PY", sys.executable)

    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    monkeypatch.setattr(remote, "uses_sudo", lambda: False)

    py_probe = (
        "import sys, os; sys.path.insert(0, os.environ['MANUAL_LANE_REMOTE_REPO']); "
        "from src.autoslice.base.mai_gate_runtime import resolve_mai_gate_dir; print(resolve_mai_gate_dir())"
    )
    mai_env = oci_base / "mai.env"

    # 1) mai.env configures MANUAL_LANE_MAI_GATE_DIR -> mai.env MUST win over implicit <shared_root>/.mai-gate
    custom_gate = tmp_path / "mai_env_custom_gate"
    mai_env.write_text(f"MANUAL_LANE_MAI_GATE_DIR={custom_gate}\n", encoding="utf-8")
    mai_env.chmod(0o600)
    cmd_rp = adapters.remote_python(f'-c "{py_probe}"', python=sys.executable)
    res_custom = remote.run_script(
        name="p0-1-mai-env-override",
        body=adapters.root_script(cmd_rp.replace("'", "'\\''"), env=("mai",)),
        timeout=20,
    )
    assert res_custom.rc == 0, res_custom.stderr
    assert res_custom.stdout.strip() == str(custom_gate)

    # 2) mai.env does NOT configure MANUAL_LANE_MAI_GATE_DIR -> falls back to <shared_root>/.mai-gate
    mai_env.write_text("MAI_API_KEY=dummy\n", encoding="utf-8")
    mai_env.chmod(0o600)
    res_default = remote.run_script(
        name="p0-1-mai-env-default",
        body=adapters.root_script(cmd_rp.replace("'", "'\\''"), env=("mai",)),
        timeout=20,
    )
    assert res_default.rc == 0, res_default.stderr
    assert res_default.stdout.strip() == str(shared_root / ".mai-gate")

    # 3) Explicit controller os.environ['MANUAL_LANE_MAI_GATE_DIR'] overrides mai.env
    mai_env.write_text(f"MANUAL_LANE_MAI_GATE_DIR={custom_gate}\n", encoding="utf-8")
    mai_env.chmod(0o600)
    env_override = tmp_path / "controller_env_gate"
    monkeypatch.setenv("MANUAL_LANE_MAI_GATE_DIR", str(env_override))
    cmd_rp_exp = adapters.remote_python(f'-c "{py_probe}"', python=sys.executable)
    res_env = remote.run_script(
        name="p0-1-controller-env-override",
        body=adapters.root_script(cmd_rp_exp.replace("'", "'\\''"), env=("mai",)),
        timeout=20,
    )
    assert res_env.rc == 0, res_env.stderr
    assert res_env.stdout.strip() == str(env_override)


def test_p0_2_effective_mai_gate_dir_hermetic_when_oci3_production_dirs_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0-2 regression: simulating existing /home/user/manual-work & /opt/bilive/autoslice under conftest _production_root->None never leaks production paths."""
    from src.autoslice.manual_lane import layout as layout_mod

    base_lay = layout_mod.load_layout()
    monkeypatch.setattr(layout_mod, "load_layout", lambda _env=None, **_kw: base_lay)
    for env_key in (
        "MANUAL_LANE_MAI_GATE_DIR",
        "MANUAL_LANE_HOST_SHARED_ROOT",
        "MANUAL_LANE_WORK_ROOT",
        "AUTOSLICE_BASE",
        "PROVIDER_FAILURE_WINDOW_DIR",
    ):
        monkeypatch.delenv(env_key, raising=False)

    real_is_dir = Path.is_dir
    prod_dirs = {"/home/user/manual-work", "/opt/bilive/autoslice"}

    def fake_is_dir(self: Path) -> bool:
        if str(self) in prod_dirs:
            return True
        return real_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", fake_is_dir)
    layout_mod.layout.cache_clear()

    got = layout_mod.effective_mai_gate_dir()
    assert not str(got).startswith("/home/user/manual-work")
    assert not str(got).startswith("/opt/bilive/autoslice")
    assert got == mgr.resolve_mai_gate_dir({})

    exports = adapters._root_env_exports()
    assert "/home/user/manual-work" not in exports
    assert "/opt/bilive/autoslice" not in exports
    rp = adapters.remote_python("-c 'pass'", python=sys.executable)
    assert "/home/user/manual-work" not in rp
    assert "/opt/bilive/autoslice" not in rp
