"""The review (step 9) answers one JSON object, so its requests ask for the provider's JSON mode and an answer that is not
JSON is asked again, not cached (Neon wrote a half-width quote inside a string in 7 of 48 reviews, Sol in 0; each
one stopped step 9 at CPA_RESPONSE_UNPARSEABLE and the cached answer made every later run stop the same way)."""
from __future__ import annotations

import hashlib
import json
import re
import shlex

import pytest
from test_review_once import _package, _review, _srt

from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane.adapters import CPA_TEXT_TRIES, RemoteResult, SshCpaJudge
from src.autoslice.manual_lane.step_io import _ask_cpa

# a quote left unescaped inside a string: the braces close, the JSON does not
SAID = '她说"好"了'
BROKEN = _review(verdict="PASS").replace('"review_md": "复审"', f'"review_md": "{SAID}"')
GOOD = _review(verdict="PASS")
FINAL = _srt([(0.0, 2.0, "甲"), (3.0, 5.0, "乙")])


class _Seen:
    """A CPA adapter that keeps the json_object keyword each ask carried (None: the keyword was not passed at all)."""

    def __init__(self, inner):
        self.inner, self.seen = inner, []

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, json_object=None, **extra):
        self.seen.append((call_id, json_object))
        answer = self.inner.ask(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort, remote_dir=remote_dir)
        return dict(answer, complete=answer["rc"] == 0)       # the provider's terminal receipt, as the focused call wants it


def _records(ctx):
    """The files the clip keeps of what CPA said: its cpa/ directory (each answer, and each rejected one apart)."""
    return [p.read_text(encoding="utf-8") for p in (ctx.clip_dir / "cpa").glob("**/*") if p.is_file()]


def _cached_answers(ctx):
    """The answers the cache (<task>/cache/cpa) would give back to the next run."""
    return [json.loads(p.read_text(encoding="utf-8"))["response_text"]
            for p in (ctx.clip_dir.parent.parent / "cache" / "cpa").glob("*.json")]


def test_the_review_asks_for_json_mode_and_asks_again_when_the_answer_is_not_json(tmp_path, monkeypatch):
    ctx, cpa, _ = _package(tmp_path, monkeypatch, "unused", final=FINAL, doubts=[])
    cpa.responses[:] = [BROKEN, GOOD]
    ctx.adapters.cpa = seen = _Seen(cpa)
    out = sp.step9_review(ctx)
    assert out.ok, (out.reason, out.note)
    assert seen.seen == [("review", True), ("review--reply-2", True)]       # both requests carry the mode; the second is the re-ask
    assert len(cpa.prompts) == 2 and cpa.prompts[0] == cpa.prompts[1]        # the same question
    assert [t for t in _records(ctx) if SAID in t] == [BROKEN]               # only the rejected-answer record holds it
    assert _cached_answers(ctx) == [GOOD]                                    # the cache holds the good answer alone


def test_a_review_that_is_never_json_stops_as_a_failed_call_after_its_tries(tmp_path, monkeypatch):
    ctx, cpa, _ = _package(tmp_path, monkeypatch, "unused", final=FINAL, doubts=[])
    cpa.responses[:] = [BROKEN] * (CPA_TEXT_TRIES + 1)
    ctx.adapters.cpa = seen = _Seen(cpa)
    out = sp.step9_review(ctx)
    assert not out.ok and out.reason == "CPA_CALL_FAILED"
    assert len(seen.seen) == CPA_TEXT_TRIES and len(cpa.responses) == 1      # the tries, not an endless loop
    assert _cached_answers(ctx) == []                                        # and nothing for the next run to read back


def test_the_focused_review_asks_for_json_mode_and_asks_again_too(tmp_path, monkeypatch):
    ctx, cpa, _ = _package(tmp_path, monkeypatch, "unused", final=FINAL, doubts=[])
    cpa.responses[:] = [BROKEN, GOOD]
    ctx.adapters.cpa = seen = _Seen(cpa)
    record = {"cpa": []}
    got = sp._focused_terminal(ctx, record, ["d001"])
    assert not isinstance(got, sp.StepOutcome) and got["response_text"] == GOOD
    assert seen.seen == [("review-held", True), ("review-held--reply-2", True)]


@pytest.mark.parametrize("text", ["{", '{"a": "b"', "没有 JSON", "[1, 2]", '"x"'])
def test_an_answer_the_review_reader_would_not_take_is_the_answer_the_parser_rejects(text):
    from src.autoslice.manual_lane.srt_text import _json_object_from_text
    with pytest.raises(ValueError):
        _json_object_from_text(text)
    assert sp._review_answer({"response_text": text}, saved=True).reason == "CPA_RESPONSE_UNPARSEABLE"


def test_a_call_that_does_not_ask_for_the_mode_is_asked_and_kept_as_before(tmp_path, monkeypatch):
    ctx, cpa, _ = _package(tmp_path, monkeypatch, "unused", final=FINAL, doubts=[])
    cpa.responses[:] = [BROKEN, GOOD]
    ctx.adapters.cpa = seen = _Seen(cpa)
    record = _ask_cpa(ctx, "other", "只输出 JSON", purpose="boundary")
    assert seen.seen == [("other", None)] and record["response_text"] == BROKEN      # one ask, no mode, the answer is kept
    assert _cached_answers(ctx) == [BROKEN]


class _WireRemote:
    """The media host, as far as SshCpaJudge.ask sees it: keeps the command each request runs and answers it from `texts`."""

    def __init__(self, texts):
        self.texts, self.commands, self.out = list(texts), [], ""

    def put(self, *_args):
        pass

    def run_script(self, *, name, body, timeout):
        if name.startswith("cpa-read-"):
            return RemoteResult(0, self.out, "")
        prompt = body.split("<<'MANUAL_LANE_PROMPT_EOF'\n", 1)[1].split("MANUAL_LANE_PROMPT_EOF", 1)[0]
        model, effort = (re.search(rf"--{k} (\S+)", body).group(1) for k in ("model", "effort"))
        self.commands.append(body)
        self.out = json.dumps({"text": self.texts.pop(0), "complete": True, "model": model, "effort": effort, "stream": True,
                               "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()})
        return RemoteResult(0, "", "")


def test_the_review_request_on_the_wire_carries_the_json_format_and_the_reask_is_a_new_request(tmp_path, monkeypatch):
    ctx, _, _ = _package(tmp_path, monkeypatch, "unused", final=FINAL, doubts=[])
    ctx.adapters.cpa = SshCpaJudge(wire := _WireRemote([BROKEN, GOOD]))
    assert sp.step9_review(ctx).ok
    asked = [c.replace("'\\''", "'") for c in wire.commands]                  # root_script quotes the command once more
    assert len(asked) == 2 and all(f"--response-format {shlex.quote(json.dumps({'type': 'json_object'}))}" in c for c in asked)
    ids = [re.search(r"--logical-id (\w+)", c).group(1) for c in asked]
    assert ids[0] != ids[1]                                                  # the host's finished-answer journal must not serve the broken one again


def test_a_cut_answer_is_still_a_cut_answer_with_the_json_parser_so_the_fallback_model_is_still_tried():
    from src.autoslice.manual_lane.srt_text import _json_object_from_text
    from src.autoslice.manual_lane.step_io import _answer_problem, _outside_contract

    assert _answer_problem(GOOD[:60], None, _json_object_from_text).startswith("CPA_ANSWER_INCOMPLETE")
    assert _answer_problem(BROKEN, None, _json_object_from_text).startswith("CPA_ANSWER_UNPARSEABLE")
    cut = {"rejected_answers": [{"reason": "CPA_ANSWER_INCOMPLETE (x)"}], "reason": "CPA_ANSWER_INCOMPLETE",
           "stderr_tail": "CPA_ANSWER_INCOMPLETE: 10 answers in a row were not whole"}
    assert not _outside_contract(cut) and _outside_contract(dict(cut, reason="CPA_ANSWER_UNPARSEABLE"))


def test_the_review_prompts_say_json_so_the_guard_that_refuses_a_prompt_without_it_never_stops_step_9(tmp_path, monkeypatch):
    from src.autoslice.response_format import JSON_OBJECT, guard_json_object

    ctx, _, _ = _package(tmp_path, monkeypatch, "unused", final=FINAL, doubts=[])
    for prompt in (sp.review_prompt(ctx), sp.review_held_prompt(ctx, ["d001"])):
        assert guard_json_object(dict(JSON_OBJECT), prompt) == JSON_OBJECT
