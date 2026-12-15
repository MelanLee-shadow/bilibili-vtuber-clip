"""A subtitle text the lane accepted but no layout can show (a run of punctuation or a bracketed title longer than a
line) never crashes the clip run in the shaping step.  The relation: every text reaching a shaper is laid out, or the
step that produced it refuses it with a recorded reason.  1275280's control arm  stopped with
STEP_EXCEPTION when a whole-pack review edit reached normalize.split_cue."""

from __future__ import annotations

import ast
from functools import lru_cache
import itertools
from pathlib import Path

import pytest
from fakes import make_ctx
from fakes import push_dir as _push

from src.autoslice.manual_lane import normalize, speaker_v8, writing_canon
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane import subtitle_track as st

HOST, GUEST = speaker_v8.HOST, speaker_v8.GUEST_LABEL
ZH = "我觉得这件事真的很有意思"


def _runs(kind: str) -> list[str]:
    """Generated variants of the failing shapes (and a few that fit, as controls)."""
    out: list[str] = []
    for n, lead, tail in itertools.product((19, 25, 40), ("", "好", ZH), ("", "对", "然后呢")):
        if not (lead or tail):      # punctuation alone is no content: normalize_cues leaves such a cue out, as it always did
            continue
        out += [lead + "。" * n + tail, lead + "…" * n + tail, lead + "，。！？" * (n // 3) + tail] if kind == "punct" else []
    for n, lead, tail in itertools.product((19, 22, 40), ("", "他说", ZH), ("", "然后走了")):
        out.append(f"{lead}《{'我' * n}》{tail}")
        out.append(f"{lead}「{'我' * n}」{tail}")
    return out


FAILING = _runs("punct") + _runs("title") + ["嗯" + "…" * 40, "好" + "。" * 25 + "对"]
FITTING = [ZH, "我觉得" + "。" * 3 + "对", "《" + "我" * 16 + "》", "a" * 40, "好" + "。" * 5 + "对" * 20]


@pytest.mark.parametrize("text", FAILING[:: max(1, len(FAILING) // 40)])   # about 40 spread over the generated set
def test_a_text_with_no_layout_raises_only_the_typed_error_from_every_shaper(text, monkeypatch):
    # All six entry points exhaust the same split positions. Compute each set
    # once for this text and relaxation level, keeping every layout attempt.
    breaks = lru_cache(maxsize=512)(normalize.legal_breaks)
    monkeypatch.setattr(normalize, "legal_breaks", lambda text, level=0: breaks(text, level).copy())
    audit = normalize._audit()
    for shaper in (lambda: normalize.split_cue(text, 0.0, 4.0, audit),
                   lambda: normalize.shape_decided_cues([{"start_s": 0.0, "end_s": 4.0, "text": text}]),
                   lambda: normalize.shape_cues([{"start_s": 0.0, "end_s": 4.0, "text": text}]),
                   lambda: normalize.normalize_cues([{"start_s": 0.0, "end_s": 4.0, "text": text}]),
                   lambda: writing_canon.shape_review_edit({"start_s": 0.0, "end_s": 4.0, "text": text}, preserve_words=False),
                   lambda: writing_canon.shape_review_edit({"start_s": 0.0, "end_s": 4.0, "text": text}, preserve_words=True)):
        with pytest.raises(normalize.UnshapeableText):
            shaper()
    assert normalize.unshapeable_why(text)       # and the one reason-giver says why, in words


@pytest.mark.parametrize("text", FITTING)
def test_a_text_with_a_layout_has_no_refusal(text):
    assert normalize.unshapeable_why(text) is None
    assert normalize.split_cue(text, 0.0, 4.0, normalize._audit())


def test_the_reasons_name_the_cause():
    assert "标题《" in normalize.unshapeable_why("他说《" + "我" * 22 + "》")
    assert "连续 25 个标点" in normalize.unshapeable_why("好" + "。" * 25 + "对")


# ----- the producing step refuses: a review edit -------------------------------------------------------------------
def _clip_with_track(tmp_path, texts):
    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    track = [{"start_s": 3.0 * i, "end_s": 3.0 * i + 2.5, "text": t, "speaker": HOST} for i, t in enumerate(texts)]
    st.write_track(ctx.clip_dir, track, speakers=True)
    (ctx.clip_dir / "subs/doubts.json").write_text("[]", encoding="utf-8")
    (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "title/title.txt").write_text("【李豆沙】标题\n", encoding="utf-8")
    return ctx


@pytest.mark.parametrize("bad", ["我哪里应" + "。" * 30 + "好的", "他说《" + "我" * 22 + "》然后走了"])
def test_a_review_edit_that_cannot_be_laid_out_is_refused_with_its_reason_and_the_rest_applies(tmp_path, bad):
    ctx = _clip_with_track(tmp_path, ["我哪里应该去", "今天天气不错呀", "那我们开始吧"])
    changed = sp.apply_fixes(ctx, {"fixes": {"subtitles": [{"cue_id": 1, "text": bad},
                                                           {"cue_id": 2, "text": "今天天气很不错呀"}]}})
    assert changed["subtitles"] == 1
    assert [c["text"] for c in st.read_track(ctx.clip_dir)] == ["我哪里应该去", "今天天气很不错呀", "那我们开始吧"]
    refusal = [s for s in changed["skipped"] if "review edit not applied" in s]
    assert len(refusal) == 1 and "第 1 句" in refusal[0] and ("标点" in refusal[0] or "标题" in refusal[0])


def test_a_refused_review_edit_keeps_the_speaker_change_of_the_same_fix(tmp_path):
    ctx = _clip_with_track(tmp_path, ["我哪里应该去", "今天天气不错呀"])
    ctx.clip_dir.joinpath("speaker").mkdir(exist_ok=True)
    edited = {1: {"start_s": 0.0, "end_s": 2.5, "text": "好" + "。" * 30 + "对", "speaker": GUEST}}
    track = st.read_track(ctx.clip_dir)
    skipped: list[str] = []
    out = writing_canon.refuse_unshapeable_edits(edited, track, frozenset(), skipped)
    assert out[1]["text"] == "我哪里应该去" and out[1]["speaker"] == GUEST and len(skipped) == 1


# ----- the producing step refuses: an import ---------------------------------------------------------------------
def test_an_import_with_an_unshapeable_line_is_refused_naming_the_line(tmp_path):
    rows = [(0.0, 2.0, "李豆沙", "我是侄女"), (2.0, 5.0, "李豆沙", "好" + "。" * 30 + "对")]
    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    si.record_import(ctx.state, ctx.clip_dir, _push(tmp_path, ctx.state.data["clip"], rows), source="push-test", authority="U130")
    out = si.step3_subtitles(ctx)
    assert not out.ok and out.reason == "IMPORT_UNSHAPEABLE" and "2.00s" in out.note and "连续 30 个标点" in out.note


# ----- a lone character whose neighbour cannot take it stays as it is ----------------------------------------------
TITLE_LONG = "他说《" + "我" * 22 + "》"


def test_a_lone_character_beside_a_line_that_cannot_take_it_is_left_and_named():
    cues = [{"start_s": 0.0, "end_s": 1.0, "text": "对", "speaker": HOST},
            {"start_s": 1.0, "end_s": 4.0, "text": TITLE_LONG, "speaker": HOST}]
    out, rows = normalize.join_lone_chars(cues)
    assert [c["text"] for c in out] == ["对", TITLE_LONG]
    assert [r["action"] for r in rows] == ["unjoined"] and "排不下" in rows[0]["why"]
    from src.autoslice.manual_lane.step3_adjudicate import lone_char_line
    assert "保持原样 1 处" in lone_char_line(rows)


def test_a_lone_character_joins_the_other_neighbour_when_the_nearer_one_cannot_take_it():
    cues = [{"start_s": 0.0, "end_s": 2.0, "text": "我是侄女", "speaker": HOST},
            {"start_s": 2.1, "end_s": 2.6, "text": "对", "speaker": HOST},
            {"start_s": 2.6, "end_s": 5.0, "text": TITLE_LONG, "speaker": HOST}]
    out, rows = normalize.join_lone_chars(cues)
    assert [c["text"] for c in out] == ["我是侄女，对", TITLE_LONG]
    assert [r["action"] for r in rows] == ["joined_prev"]


# ----- the guard for members that do not exist yet ------------------------------------------------------------------
RAISING = {"split_cue", "shape_cues", "shape_decided_cues", "normalize_cues", "shape_review_edit"}
# (file, enclosing function): why a call outside a try is still safe, or whose open member it is
ALLOWED = {
    ("manual_lane/writing_canon.py", "shape_review_edit"): "the definition: itself a raising shaper, caught by refuse_unshapeable_edits",
    ("manual_lane/stage_package.py", "_write_edits"):
        "every changed text was shaped once already by settle_review (writing_canon.refuse_unshapeable_edits, same call), which refuses it with a reason",
    ("manual_lane/step3_doubts.py", "write_subtitles"):
        "decided lines passed playbook_step3.unreleasable (final_stands sends an unshapeable line back to the agent)",
    ("manual_lane/step3_adjudicate.py", "_final_cues"):
        "OPEN: legacy adjudication path (ASR + CPA final_text); the runner's crash boundary records STEP_EXCEPTION:UnshapeableText with the text",
    ("manual_lane/step4_speaker.py", "_speaker_from_preds"):
        "OPEN: step 4 re-shapes pieces of lines step 3 already laid out; the runner records STEP_EXCEPTION:UnshapeableText with the text",
}


def _calls_outside_try():
    root = Path(__file__).resolve().parents[2] / "src/autoslice"
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel in {"manual_lane/normalize.py", "manual_lane/unshapeable.py"}:   # the definitions
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in RAISING):
                continue
            safe, fn, cur = False, None, node
            while cur in parents:
                par = parents[cur]
                if isinstance(par, ast.Try) and cur in par.body and any(
                        h.type is None or {getattr(n, "id", None) or n.attr for n in ast.walk(h.type) if isinstance(n, (ast.Name, ast.Attribute))}
                        & {"ValueError", "UnshapeableText", "Exception"}
                        for h in par.handlers):
                    safe = True
                if fn is None and isinstance(par, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    fn = par.name
                cur = par
            if not safe:
                found.append((rel, fn, node.func.attr))
    return found


def test_every_caller_of_a_raising_shaper_handles_it_or_is_listed_with_its_reason():
    calls = _calls_outside_try()
    unlisted = [(f, fn, call) for f, fn, call in calls if (f, fn) not in ALLOWED]
    assert not unlisted, (f"{unlisted}: a shaper raises UnshapeableText for a text with no layout; catch it where the text "
                          "is produced and refuse it with normalize.unshapeable_why, or list it in ALLOWED with the reason")
    stale = sorted(set(ALLOWED) - {(f, fn) for f, fn, _c in calls})
    assert not stale, f"ALLOWED entries no longer call a raising shaper: {stale}"
