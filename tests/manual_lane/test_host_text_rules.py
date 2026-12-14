"""Subtitle rules preserve decided pronouns while retaining laughter and spelling rules."""

from __future__ import annotations

import json
import re

from src.autoslice.manual_lane import normalize
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import subtitle_track as st
from src.autoslice.manual_lane.step3_adjudicate import _final_cues
from src.autoslice.manual_lane.step_io import _render

from fakes import make_ctx, push_dir


def test_laughter_tokens_are_removed_and_whitespace_tidied():
    assert normalize.strip_laughter("有1吗？ 嗯？有！（笑）") == "有1吗？ 嗯？有！"
    assert normalize.strip_laughter("（笑） 我没有") == "我没有"
    assert normalize.strip_laughter("（笑）") == ""


class BindAllToHost:
    """The entity-settle call: every mark is the host (a 她 by the channel's class default)."""

    def __init__(self):
        self.prompts = []

    def ask(self, *, call_id, prompt_text, **_kw):
        self.prompts.append(call_id)
        marks = re.findall(r"p\d{3,}", prompt_text.split("## 要答的编号", 1)[1].split("## 整片字幕", 1)[0])
        text = json.dumps({"objects": [], "bindings": [{"id": m, "object": "o1", "why": "t"} for m in marks]})
        return {"call_id": call_id, "rc": 0, "response_text": text, "stderr_tail": "", "elapsed_s": 0.1}


def _imported_final(tmp_path, texts, **import_kw):
    rows = [(float(i), float(i + 1), "李豆沙", t) for i, t in enumerate(texts)]
    cpa = BindAllToHost()
    ctx = make_ctx(tmp_path, remote=None, cpa=cpa)
    si.record_import(ctx.state, ctx.clip_dir, push_dir(tmp_path, ctx.state.data["clip"], rows), source="push-test",
                     authority="human", **import_kw)
    assert si.step3_subtitles(ctx).ok
    final = st.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    return [cue["text"] for cue in final], cpa


def test_import_keeps_human_decided_pronouns(tmp_path):
    """TASK-107: what the owner decided stays as he wrote it (decided_by == owner)."""
    rows = ["家长们知道吗", "他们不会过来看吗", "她已经离开了"]
    final, cpa = _imported_final(tmp_path, rows, decided_by="owner")
    assert final == rows and cpa.prompts == []


def test_a_machine_made_import_is_settled_but_the_owners_edited_sentences_are_kept(tmp_path):
    """Only the owner's own sentences are exempt: a push nobody decided is settled like a clip made here, and in an
    owner-decided push the sentences he did not edit (owner_edited) are the machine's and settle too."""
    final, cpa = _imported_final(tmp_path / "machine", ["家长们知道吗", "他已经离开了"])
    assert final == ["家长们知道吗", "她已经离开了"] and cpa.prompts == ["entity-settle"]
    final, cpa = _imported_final(tmp_path / "mixed", ["家长们知道吗", "他先走了", "他已经离开了"], decided_by="owner",
                                 owner_edited=[2])
    assert final == ["家长们知道吗", "他先走了", "她已经离开了"] and cpa.prompts == ["entity-settle"]


def test_generated_decisions_keep_cpa_pronouns_and_prompt_asks_for_referents():
    bcut = [{"id": 1, "start_s": 0.0, "end_s": 2.0, "text": "他们都知道"},
            {"id": 2, "start_s": 2.0, "end_s": 4.0, "text": "她已经走了"}]
    doubts = [{"id": "d1", "cue_id": 1, "state": "KEEP"},
              {"id": "d2", "cue_id": 2, "state": "KEEP"}]
    cues, _ = _final_cues(bcut, doubts, one_speaker=True)
    assert [cue["text"] for cue in cues] == ["他们都知道", "她已经走了"]
    prompt = _render("subtitle_adjudicate.md")
    assert si.PRONOUN_RULE in prompt


def test_expected_value_canon_unifies_the_spelling_of_a_name():
    text, hits = normalize.canon_text("kimo熊来了")
    assert text == "kmx来了" and hits
