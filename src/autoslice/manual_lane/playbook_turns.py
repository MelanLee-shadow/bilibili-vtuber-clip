"""One subtitle line, one speaker, in step 3 of a linked clip.

A subtitle line of a linked clip is labelled as a whole in step 4, so a line that holds two people's words burns one of
them in the other's colour.  Step 3 has no speaker labels, only weak evidence of turns: the recognisers give no word
times for a sentence they heard as one, and their diarization and the listener's line breaks miss most hand-overs of a
short interjection (「OK。」「嗯，好。」, 「怎么办？」「可以暂停吗？」).  Two things put two voices into a line: the agent's rows
take a neighbouring sentence into their line (step3_text_classes.merged_timing carries each source sentence as
`segments`), and a recogniser's own cue that already ran the next speaker's words on.  The prompt says not to
(step3_materials.COLLAB_TURN_RULE); this is the check that does not depend on it being obeyed, and it asks for evidence
of ONE speaker, not of a change:

a line is cut at every sentence end inside it and at every boundary between its source sentences, unless the voiceprint
says the same person spoke on both sides: the frozen classifier's ~1.2 s chunks (speaker/chunks-pred.json, step 3's own
pass, the one step 4 and guest_identity read) are weighed over each side, and both sides must last at least lane_rules
`step3_turns.min_side_s`, have the same top class with at least `same_share` of the mass, over `min_heard` of their time.
The voiceprint tells short sides apart badly, and the union of two sides is dominated by the longer one: on 维护者's 11-23
labels it joins 15 of 49 neighbouring pairs wrongly taken as a union, none taken side by side.  No chunk file, a
participant that is no class of the classifier, or a short side is no evidence: the line is cut.  A cut costs nothing
downstream (the batch path never joined across the recogniser's own boundary, and step 4's arrival split cuts at the same
punctuation); a joined line puts one person's words in another's mouth.  A piece keeps its place in time: the time of a
source sentence is shared out over its visible characters (the whole cue's, where the line has no `segments`).
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import evidence_attach, lane_lines
from .input_guard import optional_json
from .lane_rules import rules
from .step_io import linked_session

UNITS, PREDS = 'speaker/chunks-units.json', 'speaker/chunks-pred.json'
END, CLOSERS = '。！？!?…', '」』）)”’"\''


def _chunks(ctx):
    """(units, probabilities by unit id, classes) of the clip's voiceprint chunks, or None when there is no evidence:
    no chunk run, or a participant of the session that the classifier has no class for."""
    from .speaker_v8 import known_participants

    units = optional_json(ctx.clip_dir / UNITS, f'声纹分块 {UNITS}')
    pred = optional_json(ctx.clip_dir / PREDS, f'声纹分块预测 {PREDS}')
    if units is None or pred is None:
        return None
    classes = [str(c) for c in pred.get('classes') or []]
    if not known_participants(ctx.session, classes):
        return None
    probs = {str(r['id']): r['probs'] for r in pred.get('predictions') or [] if r.get('ok') and r.get('probs')}
    return units['units'], probs, classes


def speaker_of(chunks, start_s: float, end_s: float, cfg: Mapping[str, float]) -> str | None:
    """The one class the chunks over start_s..end_s agree on (weighted by overlap), None when they do not: a stretch
    shorter than step3_turns.min_side_s, too little of it heard (step3_turns.min_heard), or a top class holding less
    than step3_turns.same_share."""
    units, probs, classes = chunks
    a, b = start_s * 1000, end_s * 1000
    if end_s - start_s < float(cfg['min_side_s']):
        return None
    heard, mass = 0.0, dict.fromkeys(classes, 0.0)
    for unit in units:
        p = probs.get(str(unit['id']))
        overlap = min(b, float(unit['e'])) - max(a, float(unit['s']))
        if p is None or overlap <= 0:
            continue
        heard += overlap
        for name in classes:
            mass[name] += overlap * float(p.get(name, 0.0))
    total = sum(mass.values())
    if heard < float(cfg['min_heard']) * (b - a) or total <= 0:
        return None
    top = max(classes, key=mass.__getitem__)
    return top if mass[top] / total >= float(cfg['same_share']) else None


def _atoms(cue: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The cue's text in pieces that end at a sentence end or at the boundary of a source sentence: [{lo, hi (indexes in
    the text), start_s, end_s, segments}].  The time of a source sentence (`segments`, the whole cue when it has none) is
    shared out over its visible (non-space) characters, `chars` scaled to them where a number spelt after they were made
    changed the text's length."""
    text = str(cue['text'])
    seen = [i for i, ch in enumerate(text) if not ch.isspace()]
    if not seen:
        return []
    segs = [dict(s) for s in cue.get('segments') or []] or [{'start_s': cue['start_s'], 'end_s': cue['end_s'], 'chars': len(seen)}]
    total = sum(int(s['chars']) for s in segs) or 1
    owner: list[int] = []                                    # the source sentence of each visible character
    for k in range(len(segs)):
        owner += [k] * (round(sum(int(s['chars']) for s in segs[:k + 1]) * len(seen) / total) - len(owner))
    first = {k: owner.index(k) for k in set(owner)}
    size = {k: owner.count(k) for k in first}

    def clock(n: int, k: int) -> float:                      # the time before visible character n, inside source sentence k
        seg = segs[k]
        return float(seg['start_s']) + (float(seg['end_s']) - float(seg['start_s'])) * (n - first[k]) / size[k]

    cuts, ended = {0, len(seen)} | {n for n in range(1, len(seen)) if owner[n] != owner[n - 1]}, False
    for n in range(1, len(seen)):                            # a sentence end, with the closers that follow it
        ended = (ended or text[seen[n - 1]] in END) and text[seen[n - 1]] in END + CLOSERS
        if ended and text[seen[n]] not in END + CLOSERS:
            cuts.add(n)
    out = []
    for lo, hi in zip(sorted(cuts), sorted(cuts)[1:]):
        parts = [{'start_s': clock(max(lo, first[k]), k), 'end_s': clock(min(hi, first[k] + size[k]), k),
                  'chars': min(hi, first[k] + size[k]) - max(lo, first[k])} for k in sorted(set(owner[lo:hi]))]
        out.append({'lo': seen[lo], 'hi': seen[hi] if hi < len(seen) else len(text), 'start_s': parts[0]['start_s'],
                    'end_s': parts[-1]['end_s'], 'segments': parts})
    return out


def _visible_len(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _join_text(a: str, b: str) -> str:
    sep = ' ' if a and b and a[-1].isascii() and a[-1].isalnum() and b[0].isascii() and b[0].isalnum() else ''
    return f'{a}{sep}{b}'


def _own_segments(cue: Mapping[str, Any]) -> list[dict[str, Any]]:
    segs = [dict(s) for s in cue.get('segments') or []]
    return segs or [{'start_s': float(cue['start_s']), 'end_s': float(cue['end_s']), 'chars': _visible_len(str(cue['text']))}]


def _group_same(pieces: Sequence[dict[str, Any]], who: Callable[[float, float], str | None]) -> list[dict[str, Any]]:
    if len(pieces) < 2:
        return [dict(p) for p in pieces]
    groups: list[list[dict[str, Any]]] = [[dict(pieces[0])]]
    for piece in pieces[1:]:
        mine = who(float(piece['start_s']), float(piece['end_s']))
        if mine is not None and mine == who(float(groups[-1][-1]['start_s']), float(groups[-1][-1]['end_s'])):
            groups[-1].append(dict(piece))
        else:
            groups.append([dict(piece)])
    out: list[dict[str, Any]] = []
    for g in groups:
        if len(g) == 1:
            out.append(g[0])
            continue
        text = g[0]['text']
        for nxt in g[1:]:
            text = _join_text(str(text), str(nxt['text']))
        segs = [s for p in g for s in _own_segments(p)]
        out.append(dict(g[0], text=text.strip(), end_s=float(g[-1]['end_s']), segments=segs))
    return out


def _source_pieces(cue: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Split a merged line at its source-sentence (`segments`) boundaries before Jianying acoustic splitting."""
    segs = [dict(s) for s in cue.get('segments') or []]
    if len(segs) < 2:
        return [dict(cue)]
    text = str(cue['text'])
    seen = [i for i, ch in enumerate(text) if not ch.isspace()]
    if not seen:
        return []
    total = sum(int(s['chars']) for s in segs) or 1
    owner: list[int] = []
    for k in range(len(segs)):
        owner += [k] * (round(sum(int(s['chars']) for s in segs[:k + 1]) * len(seen) / total) - len(owner))
    cuts = sorted({0, len(seen)} | {n for n in range(1, len(seen)) if owner[n] != owner[n - 1]})
    out: list[dict[str, Any]] = []
    for lo, hi in zip(cuts, cuts[1:]):
        seg = segs[owner[lo]]
        slice_text = text[seen[lo]:(seen[hi] if hi < len(seen) else len(text))].strip()
        if slice_text:
            out.append(dict(cue, text=slice_text, start_s=float(seg['start_s']), end_s=float(seg['end_s']),
                            segments=[dict(seg, chars=hi - lo)]))
    return out or [dict(cue)]


def _jy_specs(bcut: Sequence[Mapping[str, Any]] | None, jianying: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    if not bcut or not jianying:
        return []
    bcut_list: list[Any] = [dict(c) for c in bcut]
    att = evidence_attach.attach_asr(bcut_list, evidence_attach.segments_from_srt_cues(list(jianying)), source='jianying')
    lp = lane_lines.plan(bcut_list, att)
    return sorted((dict(p) for sp in lp.splits.values() for p in sp), key=lambda p: (float(p['start_s']), float(p['end_s'])))


def _jianying_pieces(cue: Mapping[str, Any], jy_specs: Sequence[Mapping[str, Any]],
                     who: Callable[[float, float], str | None]) -> list[dict[str, Any]]:
    """Split an unmerged source cue at Jianying multi-segment acoustic boundaries unless voiceprint confirms one speaker."""
    if not jy_specs or len(cue.get('segments') or []) >= 2:
        return [dict(cue)]
    a, b = float(cue['start_s']), float(cue['end_s'])
    specs: list[Any] = [p for p in jy_specs if min(b, float(p['end_s'])) - max(a, float(p['start_s'])) >= 0.15]
    if len(specs) < 2:
        return [dict(cue)]
    parts = lane_lines.apply_split(dict(cue), str(cue['text']), specs)
    if not parts or len(parts) < 2:
        return [dict(cue)]
    pieces = [dict(p, segments=[{'start_s': float(p['start_s']), 'end_s': float(p['end_s']), 'chars': _visible_len(str(p['text']))}])
              for p in parts]
    grouped = _group_same(pieces, who)
    return [dict(cue)] if len(grouped) == 1 else grouped


def splitter(ctx, bcut: Sequence[Mapping[str, Any]] | None = None,
             jianying: Sequence[Mapping[str, Any]] | None = None) -> Callable[[Sequence[Mapping[str, Any]]], list[dict[str, Any]]]:
    """Cut a linked clip's lines at source-sentence boundaries, Jianying acoustic splits, and sentence ends unless
    the voiceprint holds both sides to one speaker (see module doc); the identity for a clip with one voice."""
    if not linked_session(ctx.session):
        return lambda cues: [dict(c) for c in cues]
    cfg = rules('step3_turns')
    chunks = _chunks(ctx)
    jy_specs = _jy_specs(bcut, jianying)

    def who(start_s: float, end_s: float) -> str | None:
        return None if chunks is None else speaker_of(chunks, start_s, end_s, cfg)

    def cut_punct(cue: Mapping[str, Any]) -> list[dict[str, Any]]:
        atoms = _atoms(cue)
        if len(atoms) < 2:
            return [dict(cue)]
        groups: list[list[dict[str, Any]]] = [[atoms[0]]]
        for atom in atoms[1:]:
            mine = who(float(atom['start_s']), float(atom['end_s']))
            if mine is not None and mine == who(float(groups[-1][-1]['start_s']), float(groups[-1][-1]['end_s'])):
                groups[-1].append(atom)
            else:
                groups.append([atom])
        if len(groups) == 1:
            return [dict(cue)]
        return [dict(cue, text=str(cue['text'])[g[0]['lo']:g[-1]['hi']].strip(), start_s=g[0]['start_s'], end_s=g[-1]['end_s'],
                     segments=[s for a in g for s in a['segments']]) for g in groups]

    return lambda cues: [p3 for cue in cues for p1 in _group_same(_source_pieces(cue), who)
                         for p2 in _jianying_pieces(p1, jy_specs, who) for p3 in cut_punct(p2)]
