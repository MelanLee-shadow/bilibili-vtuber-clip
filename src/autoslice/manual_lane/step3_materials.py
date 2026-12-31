"""What the subtitle agent is given before it starts: the method, the channel's facts, the recognisers' draft and the leads.

One place for the agent's first prompt (playbook_step3 keeps the agent itself).  Everything a step knows about the clip
before the text is decided comes in here as material, never as a decision: the work on the screen (work_context), the
references the draft makes to things outside it (references), the channel's own facts (channel_facts).
"""
from __future__ import annotations

import json
import hashlib
import shlex
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from .. import provider_failure_class as pfc
from . import channel, channel_facts, step_io, subtitle_models, work_context
from . import listen_obs
from .config import participant_description
from .step_io import AGENT_PRINCIPLES, PRONOUN_RULE, PROMPTS, linked_session

if TYPE_CHECKING:
    HOST_LABEL: str

pfc.install_dynamic_aliases({"HOST_LABEL": (step_io, "HOST_LABEL")})


COLLAB_TURN_RULE = (
    '多人连线补充规则：本片为多人连线/联动（在场参与者：{people}），主播与连线嘉宾的全部人声口播均须写成字幕，'
    '不得只保留主播而删去嘉宾的提问、接话或短句（纯笑声、无词哼唱、游戏或软件系统播报仍按常规不出字幕；final_text 不加说话人前缀，分说话人由第 4 步完成）。'
    '禁止跨说话人并句：不同人一问一答、接话或疑似换人开口处必须保持各自独立分句，不得用 parts 把两个人的话并入同一行；'
    '同一原 cue 内若先后出现两人说话，有词时间时用 parts 在换人处拆成独立分句，无词时间时须在两段话之间保留句末或逗号等断句标点（供第 4 步按到达时间与词时间切分）；'
    '不要将孤立单字并入疑似另一说话人的邻句。'
)


def linked_playbook_enabled() -> bool:
    """Whether multi-participant sessions run the three-agent playbook in step 3 (lane_rules subtitle_agent.linked_sessions)."""
    from .lane_rules import rules

    try:
        return bool(rules('subtitle_agent').get('linked_sessions', False))
    except KeyError:
        return False


def _section_text(text: str, people: str) -> str:
    if not people:
        return text
    return text.replace('你为单人直播决定字幕。', f'你为多人连线直播（在场参与者：{people}）决定字幕。', 1)


def base_prompt(bcut, jianying, others, cut_len, clip, work, refs, task=None, seen=None, *, session=None) -> str:
    payload = {'bcut': list(bcut), 'jianying': list(jianying), **others,
               'cut_duration_s': cut_len, 'work_context': work_context.agent_view(work),
               'references': refs['leads'],
               **({'reference_clues': refs['clues']} if refs.get('clues') else {}),
               'hook': clip.get('hook')}
    HOST_LABEL = step_io.HOST_LABEL
    people = (
        (participant_description(session, deduplicate=True) or HOST_LABEL)
        if session is not None and linked_session(session)
        else ''
    )
    collab = (COLLAB_TURN_RULE.format(people=people),) if people else ()
    return '\n'.join((
        *(_section_text(channel.fill((PROMPTS / name).read_text(encoding='utf-8')), people)
          for name in ('subtitle_agent.md', 'subtitle_playbook.md', 'subtitle_playbook_rules.md')),
        PRONOUN_RULE, AGENT_PRINCIPLES, *collab,
        channel_facts.for_subtitles(task, seen),
        '初始转写与片长：' + json.dumps(payload, ensure_ascii=False)))


def hybrid_enabled():
    """Whether the subtitle steps run the hybrid models (lane_rules `subtitle_models` mode, or the one-run override)."""
    return subtitle_models.hybrid()


def hybrid_vision_command(command, remote_dir):
    """Carry the subtitle steps' vision model (and its fallback) through the credentialed remote boundary: the remote
    pick_frame reads lane_rules `cpa` on its own, which is the lane's ordinary model, not the subtitle steps'."""
    if not hybrid_enabled():
        return command
    from .step_io import fallback_model_of

    model = subtitle_models.table()['vision_model']
    if not model.startswith('gemini-'):
        raise ValueError('HYBRID_VISION_MODEL_MISMATCH')
    fallback = fallback_model_of(model)
    return (f'export MANUAL_LANE_VISION_MODEL={shlex.quote(model)} MANUAL_LANE_FALLBACK_MODEL={shlex.quote(fallback)}; '
            f'export MANUAL_LANE_SUBTITLE_HYBRID=1 MANUAL_LANE_ROUTE_SALT={shlex.quote(PurePosixPath(remote_dir).name)}; ' + command)


def hybrid_agent(base):
    """Keep the existing agent protocol, with independent ASR before a requested relisten."""
    from . import prelisten_dispatch

    class HybridAgent(base):
        def listening(self, req):
            relisten = subtitle_models.table()['relisten_model']
            if req.get('model') != relisten:
                raise ValueError(f'hybrid relisten only supports model={relisten} (Hydrogen Low)')
            blocks, _slug = prelisten_dispatch.window_request(req, self.cut_len, self.bcut)
            audio = [block['audio'] for block in blocks]
            seen = any(event.get('event') == 'tool_result'
                       and isinstance(event.get('result'), dict)
                       and event['result'].get('stage') == 'asr_first'
                       and [b.get('window', {}).get('audio') for b in event['result'].get('blocks', [])] == audio
                       for event in self.trace['events'])
            if seen:
                return super().listening(req)
            entries = []
            for i, block in enumerate(blocks):
                window = {'win': f"HY{self.tag.upper()}{self.trace['tool_calls']:04d}{i:02d}",
                          'audio': block['audio'], 'core': block['core'], 'cue_ids': block['cue_ids'], 'tempo': 1.,
                          'triggers': [{'reason': req['reason'], 'cue_ids': block['asked']}]}
                entries.append({'cue_ids': block['cue_ids'], 'asked': block['asked'], 'window': window,
                                'other_recognisers': self.other_recognisers(window)})
            return {'stage': 'asr_first', 'blocks': entries,
                    'note': '先看 MAI、MOSS 的窗口识别；若疑点仍未解决，原样再请求 listen 才复听。'}, ''

    return HybridAgent


def hybrid_draft_prompt(material) -> str:
    """The whole-clip draft writes speech down, so it carries the shared mixed-language rule like every listening prompt."""
    return ('独立听完整段附带音频，写出实际说出的内容；以下识别稿、录制弹幕、专名、知识和已确认说法'
            '都仅作线索，不能代替听音。' + channel.fill('{mixed_language_rule}') + '按音频时间顺序输出 JSON 对象：'
            '{"lines":[{"start_s":0.0,"end_s":1.2,"text":"听到的原话"}]}。'
            '时间均为本片秒数；不要省略实际说的话，不要把听不清的内容编成确定事实。\n参考材料：'
            + json.dumps(material, ensure_ascii=False))


def prepare_hybrid(agents):
    """Hear the whole clip three times, then give every ordinary agent the three drafts as one hearing family.

    The existing listening transport supplies audio and receipts, while the ordinary playbook still owns decisions,
    window listening, voting, and all later mechanical processing. A dispatched-but-unknown draft is not resent.
    """
    from . import evidence_attach, playbook_evidence, playbook_vote, step3_text_classes
    from .step3_evidence import _listen_pass, upload_listen_tools
    from .step_io import _local

    lead = agents[0]
    ctx = lead.ctx
    rows, unknown = playbook_evidence.danmaku_evidence(ctx, lead.cut_len)
    material = {'bcut': list(lead.bcut), 'jianying': list(lead.jianying), **lead.others,
                'danmaku': rows, 'unknown_chat_segments': unknown,
                'spellings': step3_text_classes.spelling_rows(), 'participants': ctx.session.get('participants') or [],
                'channel_facts': channel_facts.for_subtitles(ctx.clip_dir.parent.parent),
                'work_context': work_context.agent_view(lead.work), 'references': lead.refs['leads'],
                'reference_clues': lead.refs.get('clues', []), 'cut_duration_s': lead.cut_len}
    prompt = hybrid_draft_prompt(material)
    prompt_path = _local(ctx, 'listen/hybrid_draft.md')
    prompt_path.write_text(prompt, encoding='utf-8')
    upload_listen_tools(ctx, listen_obs.listen_prompt_name(linked_session(ctx.session)))
    ctx.adapters.remote.put(prompt_path, f'{ctx.remote_dir}/listen/hybrid_draft.md')
    model = {'name': subtitle_models.table()['draft_model'], 'slug': 'hybrid'}
    windows = [{'win': f'HYBRID{i}', 'audio': [0., lead.cut_len], 'core': [0., lead.cut_len],
                'cue_ids': [], 'tempo': 1.} for i in range(1, 4)]
    records = _listen_pass(ctx, 'hybrid-draft', windows, [model], prompt='hybrid_draft.md',
                           prepared=True, one_attempt=True)      # a window the model refused suspends the step (suspend.py)
    if records is None or len(records) != 3:
        return 'HYBRID_DRAFT_TOOL_FAILED_OR_DISPATCH_UNKNOWN'
    by_win = {r.get('win'): r for r in records}
    drafts, receipts = [], []
    suffix = hashlib.sha256(model['name'].encode()).hexdigest()[:12]
    for window in windows:
        record = by_win.get(window['win'])
        if not record or record.get('status') != 'OK' or not record.get('lines'):
            return f"HYBRID_DRAFT_NOT_OK:{window['win']}:{record.get('status') if record else 'MISSING'}"
        lines = record['lines']
        if any(not isinstance(line, dict) or not str(line.get('text') or '').strip()
               or type(line.get('start_s')) not in (int, float)
               or type(line.get('end_s')) not in (int, float)
               or not 0 <= line['start_s'] < line['end_s'] <= lead.cut_len + 1 for line in lines):
            return f"HYBRID_DRAFT_INVALID_TIMING:{window['win']}"
        receipt_path = _local(ctx, f"listen/receipts/{window['win']}.json")
        ctx.adapters.remote.get(f"{ctx.remote_dir}/listen/out/audio/{window['win']}.{suffix}.receipt.json", receipt_path)
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        transport = receipt.get('transport')
        if transport == 'cpa_gemini_native':
            raw_path = _local(ctx, f"listen/raw/{window['win']}.hybrid.txt")
            ctx.adapters.remote.get(f"{ctx.remote_dir}/listen/out/{window['win']}.hybrid.raw.txt", raw_path)
            if (receipt.get('identity_model') != model['name'] or receipt.get('wire_model') != 'gemini-4-hydrogen'
                    or receipt.get('response_model') not in ('gemini-4-hydrogen', 'gemini-4-hydrogen-high')
                    or receipt.get('status') != 'RESPONDED' or receipt.get('http_status') != 200
                    or receipt.get('text_sha256') != hashlib.sha256(raw_path.read_bytes()).hexdigest()):
                return f"HYBRID_DRAFT_RECEIPT_MISMATCH:{window['win']}"
        elif transport != 'agy_cli' or receipt.get('requested_model') != model['name'] or receipt.get('status') != 'RESPONDED':
            return f"HYBRID_DRAFT_RECEIPT_MISMATCH:{window['win']}"
        if not isinstance(receipt.get('usage'), dict):
            return f"HYBRID_DRAFT_USAGE_UNKNOWN:{window['win']}"
        drafts.append(lines)
        receipts.append({'call_id': window['win'], 'purpose': 'hybrid-audio-draft',
                         'model': receipt.get('wire_model') or receipt.get('agy_model') or model['name'],
                         'identity_model': model['name'],
                         'effort': 'high', 'rc': 0, 'requests': 1, 'transport': receipt.get('transport'),
                         'key_tier': receipt.get('key_tier'), 'response_model': receipt.get('response_model'),
                         'elapsed_s': receipt.get('elapsed_seconds'), 'usage': receipt['usage'],
                         'receipt': str(receipt_path)})
    samples = []
    for lines in drafts:
        attached = evidence_attach.attach_asr(lead.bcut, lines, source='audio:gemini')
        samples.append([{'id': f"d{int(cue['id']):03d}", 'final_text': attached.text(cue['id']),
                         'drop': not bool(attached.text(cue['id'])), 'state': 'ADOPT', 'reason': 'Hydrogen 初稿'}
                        for cue in lead.bcut])
    majority, vote = playbook_vote.merge(samples)
    _local(ctx, 'subs/hybrid-draft-vote.json').write_text(
        json.dumps({'rows': majority, 'vote': vote}, ensure_ascii=False, indent=1), encoding='utf-8')
    suffix_text = ('\n三份独立听写初稿（同为 Hydrogen，仅算一家听音来源）：'
                   + json.dumps(drafts, ensure_ascii=False)
                   + '\n按现有逐字取多数方法得到的初稿候选（须结合原始听写和疑点裁决）：'
                   + json.dumps(majority, ensure_ascii=False)
                   + '\n三份初稿彼此或与其他可信来源有影响意思且排除不了的不同，均是疑点。'
                   '保持现稿须由两家以上独立听音来源支持；三份初稿和 Hydrogen 复听合起来只算一家。'
                   '需要复听时先看工具返回的 MAI/MOSS 窗口识别，仍有疑点才原样再次请求 listen；'
                   f"本模式覆盖上文关于 3.8 的工具说明：复听只能请求 model={subtitle_models.table()['relisten_model']}，"
                   '它实际为 Hydrogen Low。取证到能定字即停，再按全片上下文判断与自查。')
    for agent in agents:
        agent.base_prompt += suffix_text
        identity = json.dumps([agent.base_prompt, agent.clip, agent.ctx.session], sort_keys=True, ensure_ascii=False)
        agent.identity = hashlib.sha256(identity.encode()).hexdigest()
        agent.trace['input_sha256'] = agent.identity
    lead.trace['events'][0]['cpa'] = list(lead.trace['events'][0]['cpa'])
    for call in receipts:
        problem = lead.charge(call['usage'])
        if problem:
            return f"HYBRID_DRAFT_ACCOUNTING:{problem}"
        lead.calls.append(call)
        lead.trace['events'][0]['cpa'].append(call)
    return ''
