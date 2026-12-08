"""A subtitle agent's trace of the SAME input that a channel's refusal stopped is gone on from, not archived (2010-06-10 16:10:
production clip semantictalk_026670_503810_12061530, runs a and b archived as `.stale-2`, run c went on).  The settled part of such
a trace held a `words` lookup the attempt had answered with its error record ('invalid requested time range'); `resume` read every
`words` result as a listing of word rows, so the record looked altered and the trace was put aside with what it had paid.  The
archive is only for another input and for a refused call that paid for turned-down answers; a settled part `resume` does not
recognise stays refused and untouched.  Ordinary entry (step3_subtitles._step3_body), fakes only."""
import json
import re
from pathlib import Path

import pytest

from test_playbook_vote import _TaggedCpa, _clip
from test_step3_cpa_agent import context, row
from test_step3_refused_trace_resume import QuotaCpa, asked, refused, stale_files, trace_of
from src.autoslice.manual_lane import agent_frame, playbook_step3 as pb, step3_subtitles as step

# every way a tool request is answered with the attempt's error record (playbook_step3.tools / lookup), one request each
BAD = {
    'words': {'tool': 'words', 'start': 5, 'end': 1},
    'danmaku': {'tool': 'danmaku', 'start': 5, 'end': 1},
    'hints': {'tool': 'hints', 'cue_ids': [99]},
    'compare': {'tool': 'compare', 'cue_ids': [99]},
    'work': {'tool': 'work', 'query': ''},
    'listen': {'tool': 'listen', 'start': 0, 'end': 2, 'cue_ids': [99], 'reason': '核实', 'model': '38m'},
    agent_frame.TOOL: {'tool': agent_frame.TOOL},
    'unknown-tool': {'tool': 'no_such_tool'},
    'not-an-object': 'words 0 2',
}
NO_ERROR_PATH = {'spelling', 'names'}          # tools that take no request field, so cannot be asked wrongly


def errors(trace):
    return [e for e in trace['events'] if e['event'] == 'tool_result' and isinstance(e['result'], dict) and set(e['result']) == {'error'}]


@pytest.mark.parametrize('kind', list(BAD))
def test_a_trace_holding_an_error_record_of_a_tool_is_gone_on_from_not_archived(tmp_path, monkeypatch, kind):
    """The class: every tool_result the attempt records for a request it could not answer.  Round 1 asks the lookup, gets its
    error record, and the next call is refused (a balance); the window passes; the same trace goes on."""
    cpa = QuotaCpa(row('结果'), tools=[BAD[kind]], refuse_after=1)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    first = trace_of(ctx)
    assert first['status'] == 'REFUSED' and len(errors(first)) == 1 and first['tool_calls'] == 1
    sent = cpa.sent
    for _ in range(2):                          # the window is open: nothing is sent, and the trace is not put aside in a loop
        assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    assert cpa.sent == sent and not stale_files(ctx)
    cpa.window_passes()
    out = step._step3_body(ctx)
    assert out.ok, (out.reason, out.note)
    assert asked(cpa) == ['agent-001', 'agent-002', 'agent-003'] and cpa.answered == 3      # the paid plan is not asked again
    trace = trace_of(ctx)
    assert trace['status'] == 'COMPLETE' and trace['tool_calls'] == 1 and trace['input_sha256'] == first['input_sha256']
    assert not stale_files(ctx) and len(errors(trace)) == 1
    assert step._step3_body(ctx).reason == 'CPA_AGENT_EXISTING_TRACE' and not stale_files(ctx)      # finished: left as it is


def test_a_run_of_three_with_an_error_record_goes_on_run_b_only(tmp_path, monkeypatch):
    """The unseen member: run b (production `agent-trace.b.stale-2.json`), through the ordinary entry, the other two finished."""
    class OneRun(_TaggedCpa):
        down = True

        def ask(self, *, call_id, **kwargs):
            if call_id.startswith('agentb-') and self.down and call_id != 'agentb-001':
                return refused(call_id, kwargs['model'], kwargs['effort'])
            return super().ask(call_id=call_id, **kwargs)

    cpa = OneRun({'': '多数写法', 'b': '多数写法', 'c': '多数写法'}, tools=[BAD['words']])
    ctx = _clip(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).ok                                   # b was refused after its plan; the clip goes on with two runs
    assert trace_of(ctx, 'agent-trace.b.json')['status'] == 'REFUSED' and errors(trace_of(ctx, 'agent-trace.b.json'))
    cpa.down = False
    before = {t: list(c) for t, c in cpa.calls_by_tag.items()}
    assert step._step3_body(ctx).ok
    assert cpa.calls_by_tag[''] == before[''] and cpa.calls_by_tag['c'] == before['c']          # the finished runs asked nothing
    assert trace_of(ctx, 'agent-trace.b.json')['status'] == 'COMPLETE'
    assert [c for c in cpa.calls_by_tag['b'] if c.startswith('agentb-')] == ['agentb-001', 'agentb-002', 'agentb-003']
    assert not list((ctx.clip_dir / 'subs').glob('*.stale-*'))


@pytest.mark.parametrize('what', ['an-answer-changed', 'a-tail-of-a-kind-resume-does-not-know', 'a-listing-that-no-longer-holds'])
def test_a_trace_the_attempt_cannot_recognise_is_refused_and_left_as_it_is_never_archived(tmp_path, monkeypatch, what):
    """The guard for members that do not exist yet: a settled part or tail that `resume` / `_tail` do not read as the lane's
    own record.  The same input is not archived on a guess: it refuses (CPA_AGENT_EXISTING_TRACE), the file keeps its bytes,
    nothing is asked, a person can read what it holds."""
    cpa = QuotaCpa(row('结果'), tools=[{'tool': 'words', 'start': 0, 'end': 2}], refuse_after=2)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    path = ctx.clip_dir / 'subs/agent-trace.json'
    if what == 'an-answer-changed':                       # a paid answer's file is not what the trace says it was
        (ctx.clip_dir / 'cpa/agent-001.completion.txt').write_text('{"action": "plan", "doubts": [], "tools": []}')
    else:
        old = json.loads(path.read_text())
        if what == 'a-tail-of-a-kind-resume-does-not-know':
            old['events'].append({'event': 'a_kind_added_later', 'note': 'x'})
        else:                                             # a words listing whose rows are not the clip's
            result = next(e['result'] for e in old['events'] if e['event'] == 'tool_result')
            result['available'] = not result['available']
        path.write_text(json.dumps(old, ensure_ascii=False))
    kept, sent = path.read_bytes(), cpa.sent
    cpa.window_passes()
    out = step._step3_body(ctx)
    assert out.reason == 'CPA_AGENT_EXISTING_TRACE'
    assert path.read_bytes() == kept and cpa.sent == sent and not stale_files(ctx)


def test_every_kind_of_event_and_tool_the_attempt_records_is_classified_here_so_a_new_one_must_say_how_it_is_taken_up():
    """The guard for events that do not exist yet.  `resume` re-checks the kinds it counts (the first set); the others carry
    no counter or file it has to match.  A new kind of event, or a tool with an error path, fails this until its author has
    said which it is, and written the case that takes the trace up again (above) - not left `resume` to refuse it as altered."""
    source = ''.join((Path(pb.__file__).parent / name).read_text(encoding='utf-8') for name in ('playbook_step3.py', 'playbook_listen.py'))
    kinds = set(re.findall(r"event\('(\w+)'", source)) | set(re.findall(r"'event': '(\w+)'", source))
    checked = {'work_context', 'cpa_dispatch', 'cpa_result', 'tool_request', 'tool_result', 'listen_dispatch', 'listen_result'}
    notes = {'listen_quota_wait', 'listen_failed', 'listen_receipt_missing', 'listen_raw_missing', 'listen_raw_mismatch',
             'listen_pending_settle', 'pending_settled', 'protocol_error', 'resume_final', 'draft_recorded'}
    assert kinds == checked | notes, kinds ^ (checked | notes)
    tools = set(re.findall(r"tool'?\)? == '(\w+)'", source)) | {agent_frame.TOOL}
    assert tools - NO_ERROR_PATH == {BAD_KEY for BAD_KEY in BAD if not BAD_KEY.startswith(('unknown', 'not-an'))}, tools ^ set(BAD)
