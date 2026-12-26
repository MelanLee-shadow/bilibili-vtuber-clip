"""A model call whose answer is one JSON object asks for the provider's JSON mode and asks again when the answer is not JSON
(step_io._ask_cpa `json_object`; the review first, tests/manual_lane/test_review_json_mode.py).  This holds the other members
of the relation: which of the lane's calls are in it, and why the rest are not.

A call that is added without being classified here stops the build: it either asks for the mode or says why it cannot."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx

from src.autoslice.manual_lane import step_io
from src.autoslice.manual_lane.step_io import _ask_cpa, ask_json, json_asker

LANE = Path(__file__).resolve().parents[2] / "src" / "autoslice" / "manual_lane"

# a quote left unescaped inside a string: the braces close, the JSON does not
BROKEN = '{"a": "她说"好"了"}'
GOOD = '{"a": "好"}'

# file -> how many of its `_ask_cpa(...)` / `ask_json(...)` calls do NOT pass json_object=True, and why they cannot
NOT_IN_THE_MODE = {
    "circle_context.py": (1, "the answer is a JSON array (title_context.md); the mode is an object"),
    "step3_adjudicate.py": (2, "the answer is a JSON array (subtitle_adjudicate.md)"),
    "step4_speaker.py": (2, "the answer is a JSON array (speaker_review.md, speaker_video.md)"),
    "step_import.py": (1, "the answer is a JSON array (import_meaning.md)"),
    "writing_canon.py": (1, "the answer is a JSON array (writing_canon.md)"),
    "cover_spoiler.py": (1, "cover-spoiler-read runs on Hydrogen under title_pipeline.pure_gemini, which has not been shown to take json_object"),
    "title_blind_read.py": (1, "title-blind-read runs on Hydrogen under title_pipeline.pure_gemini, which has not been shown to take json_object"),
    "cover_blind_read.py": (1, "cover-blind-read (Hydrogen under title_pipeline.pure_gemini)"),
    "playbook_step3.py": (1, "a conversation (subtitle-agent): an unreadable turn is its own protocol_error and the next turn goes on"),
    "review_cover.py": (1, "cover-text-fix with max_attempts=1: a rejected answer is that call's COVER_TEXT_SHAPE path, not a re-ask"),
    # step_io.py: ask_json passes the caller's `json_object` on (a variable), json_asker passes True
    "step_io.py": (1, "ask_json forwards its callers' json_object"),
    # entity_settle.ask records the call and forwards its callers' keywords; its callers (`es.ask` / `ask`) are checked below
    "entity_settle.py": (1, "ask forwards its callers' json_object"),
}


def _calls():
    found: dict[str, list[bool]] = {}
    for path in sorted(LANE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else node.func.attr if isinstance(node.func, ast.Attribute) else ""
            is_settle_ask = (isinstance(node.func, ast.Name) and name == "ask" and path.name == "entity_settle.py") or (
                isinstance(node.func, ast.Attribute) and name == "ask" and isinstance(node.func.value, ast.Name) and node.func.value.id == "es")
            if name in ("_ask_cpa", "ask_json") or is_settle_ask:
                found.setdefault(path.name, []).append(any(
                    k.arg == "json_object" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords))
    return found


def test_every_model_call_of_the_lane_asks_for_the_json_mode_or_is_listed_with_its_reason():
    outside = {name: sum(1 for asks in flags if not asks) for name, flags in _calls().items()}
    outside = {name: n for name, n in outside.items() if n}
    assert outside == {name: n for name, (n, _why) in NOT_IN_THE_MODE.items()}


def test_every_prompt_of_a_call_in_the_mode_says_json():
    # the provider refuses json_object for a prompt without the word; the adapter stops the call (a silent downgrade
    # would hide a broken prompt), so a template of such a call without it is found here and not in production
    from src.autoslice.manual_lane.step_io import PROMPTS

    for name in ("boundary", "boundary_extend", "cover_brief", "cover_emote", "cover_text_fix", "collab_guests",
                 "compilation_select", "compilation_select_again", "discover_title_blind", "discover_title_pitch",
                 "entity_lookup", "entity_settle", "guest_identity", "knowledge_observe", "persona_observe",
                 "reference_spot", "review", "review_held", "title_understand", "trim"):
        assert "json" in (PROMPTS / f"{name}.md").read_text(encoding="utf-8").lower(), name
    # the writer's prompt ends with the writer body's `## 输出` (each channel's references/writer-prompt.md)
    root = Path(__file__).resolve().parents[2] / "assets"
    for projection in sorted(root.glob("*/title_editorial_method.json")):
        assert "json" in json.loads(projection.read_text(encoding="utf-8"))["writer"].split("## 输出", 1)[1].lower(), projection


class _Seen:
    """A CPA adapter that answers from a list and keeps the json_object keyword each ask carried."""

    def __init__(self, texts):
        self.texts, self.seen = list(texts), []

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, json_object=None, **extra):
        self.seen.append(json_object)
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                "response_text": self.texts.pop(0), "stderr_tail": ""}


def _ctx(tmp_path, texts):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    ctx.adapters.cpa = _Seen(texts)
    return ctx


def _problem(value):
    return "" if isinstance(value, dict) and "a" in value else "no a"


def _ask(ctx, **kw):
    calls = []
    answer = ask_json(ctx, "x", "只输出 JSON", purpose="boundary", problem=_problem, shape="X_SHAPE", cpa_calls=calls, goes_on=True, **kw)
    return answer, calls


def test_ask_json_in_the_mode_asks_again_for_an_unreadable_answer_and_keeps_only_the_good_one(tmp_path):
    # the helper of references and cover-text-fix
    ctx = _ctx(tmp_path, [BROKEN, GOOD])
    (value, why), calls = _ask(ctx, json_object=True)
    assert (value, why) == ({"a": "好"}, "") and ctx.adapters.cpa.seen == [True, True] and len(calls) == 1
    cache = list((ctx.clip_dir.parent.parent / "cache" / "cpa").glob("*.json"))
    assert [json.loads(p.read_text(encoding="utf-8"))["response_text"] for p in cache] == [GOOD]


def test_ask_json_without_the_mode_is_as_it_was_one_ask_and_the_unreadable_answer_is_the_callers(tmp_path):
    ctx = _ctx(tmp_path, [BROKEN, GOOD])
    (value, why), _ = _ask(ctx)
    assert value is None and why.startswith("CPA_RESPONSE_UNPARSEABLE") and ctx.adapters.cpa.seen == [None]


def test_the_helpers_json_asker_gives_the_object_after_asking_again(tmp_path):
    # collab_guests and guest_identity: an unseen member of the relation
    ctx = _ctx(tmp_path, [BROKEN, GOOD])
    calls = []
    assert json_asker(ctx, calls)("x", "只输出 JSON") == {"a": "好"}
    assert ctx.adapters.cpa.seen == [True, True] and len(calls) == 1


@pytest.mark.parametrize("text", ["[1]", "没有 JSON"])
def test_an_answer_that_is_not_an_object_is_asked_again_in_the_mode(tmp_path, text):
    ctx = _ctx(tmp_path, [text, GOOD])
    assert json_asker(ctx, [])("x", "只输出 JSON") == {"a": "好"} and ctx.adapters.cpa.seen == [True, True]


def test_a_call_in_the_mode_with_a_parser_of_its_own_keeps_it(tmp_path):
    ctx = _ctx(tmp_path, ['{"a": 1}', '{"a": 2}'])

    def only_two(text):
        if json.loads(text)["a"] != 2:
            raise ValueError("not two")

    record = _ask_cpa(ctx, "x", "只输出 JSON", purpose="boundary", json_object=True, answer_parser=only_two)
    assert json.loads(record["response_text"]) == {"a": 2} and ctx.adapters.cpa.seen == [True, True]
    assert step_io._json_object_from_text is not only_two


def test_the_lane_reads_the_object_of_an_answer_in_one_place():
    # the selection's readers (core_draws, discover_topics, discover_lead_in) and its re-ask parser used to each take the outermost
    # braces; they read with srt_text._json_object_from_text now, so what is asked again is what the readers cannot read
    for path in sorted(LANE.glob("*.py")):
        assert 'r"\\{.*\\}"' not in path.read_text(encoding="utf-8"), path.name
    from src.autoslice.manual_lane import core_draws, discover_lead_in, discover_topics
    from src.autoslice.manual_lane.srt_text import _json_object_from_text

    fenced = '```json\n{"groups": [], "leads": [], "labels": []}\n```\n以上。'
    assert _json_object_from_text(fenced) == {"groups": [], "leads": [], "labels": []}
    assert discover_topics.parse(fenced, 0) == []
    for parse, args, error in ((core_draws.parse, ([], {"draws": [], "version": 1}), core_draws.DrawsError),
                               (discover_lead_in.parse, ([],), discover_lead_in.LeadInError),
                               (discover_topics.parse, (1,), discover_topics.TopicsError)):
        with pytest.raises(error, match="not JSON"):
            parse(BROKEN, *args)
