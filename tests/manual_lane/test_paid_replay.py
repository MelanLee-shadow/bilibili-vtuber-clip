"""A public XML feed may contain ordinary rows and omit every paid message."""
import json
from types import SimpleNamespace

import pytest

from src.autoslice.manual_lane import chat_window, paid_replay, reply_cards

BODY = '今天讲哪一本书呢'


def setup_case(path):
    (path / 'danmaku').mkdir()
    (path / 'danmaku/recording.xml').write_text('<i><source>k-v</source></i>')
    (path / 'danmaku/lines.json').write_text('[{"t_s":0,"text":"普通留言"}]')
    (path / 'subs').mkdir()
    (path / 'subs/screen_layout.json').write_text(json.dumps(dict(available=True, zones={
        'chat_roi': [0, .1, .37, .6], 'popup_rois': [[0, .1, .37, .6]], 'person_rois': [[.45, .1, .65, .7]]})))
    cues = [dict(id=1, start_s=1., end_s=3., text='读一下醒目留言'), dict(id=2, start_s=3., end_s=6., text=BODY)]
    rows = [dict(id=f"d{c['id']:03d}", final_text=c['text'], drop=False, confidence='高', state='KEEP') for c in cues]
    frame = dict(t=2., attached_to_agent=True, ocr_hint=f'[左上] 观众甲 / [左上] CN¥8 / [左上] {BODY}')
    trace = dict(events=[dict(event='tool_result', request=dict(tool='frame'), result=dict(frames=[frame]))])
    agent = SimpleNamespace(ctx=SimpleNamespace(clip_dir=path), bcut=cues, trace=trace)
    return agent, rows, frame


def test_request_picture_then_merge_and_reuse(tmp_path):
    agent, rows, frame = setup_case(tmp_path)
    assert 'frame' in paid_replay.problem(agent, rows)
    rows[1]['paid_card'] = dict(t_s=2., status='readable', text=BODY, sender='观众甲')
    assert not paid_replay.problem(agent, rows)
    for _ in range(2):
        reply_cards.save_agreed(agent, rows, [])
        original, sc = chat_window.rows(tmp_path)
        assert original['text'] == '普通留言' and sc['clock'] == 'screen' and sc['frame_times'] == [2.]
        card, = reply_cards.plan(tmp_path, agent.bcut)
        assert (card['type'], card['start_ms'], card['text']) == ('sc', 3000, BODY)
        assert '观众甲' not in str(card)


@pytest.mark.parametrize('status', ['absent', 'unclear'])
def test_no_guessing_or_invalid_frame(tmp_path, status):
    agent, rows, frame = setup_case(tmp_path)
    frame.pop('ocr_hint')
    rows[0]['paid_card'] = dict(t_s=2., status=status)
    assert not paid_replay.problem(agent, rows)
    assert not paid_replay.merge(tmp_path, rows, [(agent, rows)], agent.bcut)
    rows[0]['paid_card']['t_s'] = 2.3
    assert paid_replay.problem(agent, rows)
    rows[0]['paid_card'] = dict(t_s=2., status='readable', text='¥2 ' + BODY)
    assert paid_replay.problem(agent, rows)


def test_recover_literal_from_trace_and_keep_native(tmp_path):
    agent, rows, frame = setup_case(tmp_path)
    assert paid_replay.merge(tmp_path, rows, [(agent, rows)], agent.bcut)
    native = dict(type='sc', t_s=0., text=BODY, sender='观众甲')
    (tmp_path / 'danmaku/lines.json').write_text(json.dumps([native]))
    reply_cards.save_agreed(agent, rows, [])
    assert chat_window.rows(tmp_path) == [native]


def test_unconfirmed_reading_never_becomes_a_card(tmp_path):
    agent, rows, frame = setup_case(tmp_path)
    frame['ocr_hint'] = '[左上] ¥8 / [右上] ' + BODY
    rows[1]['paid_card'] = dict(t_s=2., status='readable', text=BODY)
    assert not paid_replay.merge(tmp_path, rows, [(agent, rows)], agent.bcut)
    assert len(chat_window.rows(tmp_path)) == 1


def test_merged_thank_you_prefix_and_wrapped_ocr_body_still_recover_sc(tmp_path):
    agent, rows, frame = setup_case(tmp_path)
    # Multi-box wrapped SC body in same zone + thank-you prefix in the spoken cue
    part1, part2 = "乡下枝小堇会梦到", "精致螈哥吗"
    full = part1 + part2
    frame["ocr_hint"] = f"[右上] 观众甲 / [右上] CN¥2 / [右上] {part1} / [右上] {part2}"
    rows[1]["final_text"] = f"谢谢观众甲的钢镚！{full}？"
    rows[1]["paid_card"] = dict(t_s=2.0, status="readable", text=full, sender="观众甲")
    links = paid_replay.merge(tmp_path, rows, [(agent, rows)], agent.bcut)
    assert len(links) == 1 and links[0]["text"] == full
