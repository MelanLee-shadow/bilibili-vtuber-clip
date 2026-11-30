"""Detect short, source-grounded exchanges for manual-lane recall (frozen v3)."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from . import core_draws
from .channel import PROMPTS
from .discover_media import BEIJING, DiscoverError, Prepared, started_at, write_json
from .lane_rules import rules

PROMPT = PROMPTS / "discover_beats.md"
SCHEMA = "manual-lane.discover-beats.v1"
FAILED = "BEAT_DETECTION_FAILED"
REACTION_MS = 15_000
BIN_MS = 5_000
FENCED_JSON = re.compile(r"\A```(?:json)?\s*(.*?)\s*```\Z", re.IGNORECASE | re.DOTALL)

EXPRESSIVE = re.compile(r'哈{2,}|笑死|绷不住|笑喷|笑不活|笑疯|磕到了|嗑到了|^草{2,}$')
LAUGH_NOTE = re.compile(r'[\[（(【](?:众人|全场|大|轻)?笑(?:声)?[\]）)】]')
FILLER = re.compile(r'^(?:啊|哦|嗯|呃|欸|诶|哎|唉|是的|对对|对啊|好的|好吧|好啊|就是|然后|行吧)+$')
RESPONSIVE_CHAT = re.compile(r'原来|这不是|刚才不是|居然|竟然|难道|你还|你又|可不可以|不可以')
GENERIC = frozenset({
    '她和同事聊天', '她们在一起聊天', '和同事的互动', '同事之间的互动', '联动互动',
    '联动里的互动', '直播里的互动', '直播中的互动', '和朋友聊天', '一起玩游戏',
    '弹幕刷屏', '引发弹幕起哄', '笑死我了', '哈哈哈哈哈',
})


def source_text(value):
    return value.strip().replace('\r\n', '\n')


def compact(value):
    return ''.join(char for char in unicodedata.normalize('NFKC', value).casefold()
                   if char.isalnum())


def text_list(value):
    return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)


def cue_key(cue):
    return cue['start_ms'], cue['end_ms'], source_text(cue['text'])


def overlap(start, end, other_start, other_end):
    return max(0, min(end, other_end) - max(start, other_start))


def phrase_match(left, right, size):
    """A shared literal run, with punctuation stripped for evidence matching."""
    return any(left[i:i + size] in right for i in range(len(left) - size + 1))


def reaction_evidence(raw, window, start, end, quoted):
    threshold = end + REACTION_MS
    coverage_end = window.get('reaction_end_ms', window['end_ms'] + REACTION_MS)
    known_cues = {cue['id']: cue for cue in window['cues'] + window['reaction_cues']}
    cue_evidence = []
    rejected_claims = []
    quote_normal = [compact(cue['text']) for cue in quoted]
    flags = set()
    for cue_id in dict.fromkeys(raw['reply_cues']):
        cue = known_cues.get(cue_id)
        if cue is None or not end <= cue['start_ms'] < threshold:
            rejected_claims.append({'reply_cue': cue_id, 'reason': 'unseen_or_outside_15s'})
            continue
        text = compact(cue['text'])
        support = None
        if LAUGH_NOTE.search(cue['text']):
            support = 'transcript_laugh_annotation'
        elif EXPRESSIVE.search(text):
            support = 'expressive_transcript_text'
        elif len(text) >= 3 and not FILLER.fullmatch(text):
            support = 'model_selected_substantive_transcript_reply'
        if support:
            flags.add(support)
        cue_evidence.append({'cue': cue, 'support': support, 'delay_ms': cue['start_ms'] - end})

    events = window['events']
    after = [event for event in events if end <= event['ms'] < threshold]
    bins = {bin_['start_ms']: bin_ for bin_ in window['bins'] + window['reaction_bins']}
    chat_claims = sorted({source_text(claim) for claim in raw['chat']})
    chat_evidence = []
    for claim in chat_claims:
        exact = [event for event in after if source_text(event['text']) == claim]
        matching_bins = [bin_ for ms, bin_ in sorted(bins.items())
                         if end <= ms and ms + BIN_MS <= min(coverage_end, threshold)
                         and any(source_text(item) == claim for item in bin_['top'])]
        if not exact and not matching_bins:
            rejected_claims.append({'chat': claim, 'reason': 'unseen_or_outside_15s'})
            continue
        text = compact(claim)
        expressive = bool(EXPRESSIVE.search(text))
        echo = len(text) >= 6 and any(text in quote or (len(quote) >= 6 and quote in text)
                                     for quote in quote_normal)
        supports = []
        if expressive:
            supports.append('model_selected_expressive_chat')
        if (RESPONSIVE_CHAT.search(text) or any(phrase_match(text, quote, 6) for quote in quote_normal)) and not echo:
            supports.append('model_selected_substantive_chat_reply')
        if echo and (len(exact) >= 2 or len(matching_bins) >= 2):
            supports.append('repeated_literal_echo')
        flags.update(supports)
        chat_evidence.append({'text': claim, 'events': exact, 'bins': matching_bins,
                              'supports': supports,
                              'delay_ms': [event['ms'] - end for event in exact]})

    # Count complete non-overlapping bins. A partial bin can include messages
    # before the punchline or after the reaction period, so it cannot add weight.
    before_bins = [bin_ for ms, bin_ in sorted(bins.items())
                   if start - REACTION_MS <= ms and ms + BIN_MS <= min(start, window['end_ms'])]
    after_bins = [bin_ for ms, bin_ in sorted(bins.items())
                  if end <= ms and ms + BIN_MS <= min(coverage_end, threshold)
                  and not ms < window['end_ms'] < ms + BIN_MS]
    # With a 5-second grid an off-grid interval contains two complete bins.
    # Compare the nearest equal-sized slices for an immediately local baseline.
    bin_count = min(len(before_bins), len(after_bins))
    before_count = after_count = None
    burst = False
    if bin_count >= 2:
        before_count = sum(bin_['count'] for bin_ in before_bins[-bin_count:])
        after_count = sum(bin_['count'] for bin_ in after_bins[:bin_count])
        burst = (after_count >= 5 and after_count >= 2 * before_count
                 and after_count - before_count >= 3)
    return {
        'start_ms': end, 'end_ms': threshold, 'bonus': int(bool(flags)),
        'supports': sorted(flags), 'relatedness': 'model_selected_source_verified',
        'reply_cues': cue_evidence, 'chat': chat_evidence,
        'rejected_claims': rejected_claims,
        'density': {'before_bins': before_bins, 'after_bins': after_bins,
                    'compared_bins_per_side': bin_count if bin_count >= 2 else 0,
                    'before_count': before_count, 'after_count': after_count,
                    'burst': burst, 'post_raw_event_count': len(after),
                    'raw_top_after': [{'text': text, 'count': count} for text, count in
                                      Counter(event['text'] for event in after).most_common(5)]},
    }


def ground(raw, window, raw_id, categories):
    """Return a grounded candidate and any dropped claims or a rejection reason."""
    if not isinstance(raw, dict):
        return None, ['spot_not_object']
    first, last = raw.get('first'), raw.get('last')
    cues = window['cues']
    index = {cue['id']: i for i, cue in enumerate(cues)}
    if type(first) is not int or type(last) is not int or first not in index or last not in index:
        return None, ['invalid_cue_bounds']
    if index[last] < index[first]:
        return None, ['reversed_cue_bounds']
    source = cues[index[first]:index[last] + 1]
    start, end = source[0]['start_ms'], max(cue['end_ms'] for cue in source)
    if end <= start or any(cue['start_ms'] >= window['end_ms'] or cue['end_ms'] < window['start_ms']
                           for cue in source):
        return None, ['cue_bounds_outside_window']
    category = raw.get('category')
    strength = raw.get('strength')
    if not isinstance(category, str) or category not in categories:
        return None, ['invalid_category']
    if type(strength) is not int or not 1 <= strength <= 3:
        return None, ['invalid_strength']
    if not isinstance(raw.get('retell'), str) or not raw['retell'].strip():
        return None, ['missing_retell']
    quotes = raw.get('quotes')
    if not text_list(quotes) or not quotes:
        return None, ['missing_quotes']
    claimed = {source_text(quote) for quote in quotes}
    quoted = [cue for cue in source if source_text(cue['text']) in claimed]
    if not quoted:
        return None, ['no_verbatim_quote_in_cue_bounds']

    dropped = []
    quoted_text = {source_text(cue['text']) for cue in quoted}
    if claimed - quoted_text:
        dropped.append({'unmatched_verbatim_quotes': sorted(claimed - quoted_text)})
        # Only the full source cues we can still verify can define the interval
        # of a partly hallucinated time claim.
        source = cues[index[quoted[0]['id']]:index[quoted[-1]['id']] + 1]
        start, end = source[0]['start_ms'], max(cue['end_ms'] for cue in source)
        if end <= start:
            return None, ['no_positive_length_verbatim_quote']
    maximum = categories[category].get('max_strength', 3)
    if strength > maximum:
        dropped.append({'strength_capped': strength})
        strength = maximum

    # Invalid optional claims cannot erase a sound source interval.
    claims = dict(raw)
    for field in ('chat', 'anchors'):
        if not text_list(claims.get(field)):
            dropped.append({'invalid_field': field})
            claims[field] = []
    if not isinstance(claims.get('reply_cues'), list) or any(type(i) is not int for i in claims['reply_cues']):
        dropped.append({'invalid_field': 'reply_cues'})
        claims['reply_cues'] = []
    if not isinstance(claims.get('topic'), str) or not claims['topic'].strip():
        dropped.append({'invalid_field': 'topic'})
        claims['topic'] = ''

    source_surface = [compact(cue['text']) for cue in source]
    anchors = sorted({compact(anchor) for anchor in claims['anchors'] if len(compact(anchor)) >= 2})
    grounded_anchors = [anchor for anchor in anchors if any(anchor in text for text in source_surface)]
    reaction = reaction_evidence(claims, window, start, end, quoted)
    if reaction['rejected_claims']:
        dropped.append({'reaction_claims': reaction['rejected_claims']})
    return {
        'raw_id': raw_id, 'window_id': window['id'],
        'start_ms': start, 'end_ms': end, 'category': category, 'quotes': [cue['text'] for cue in quoted],
        'quote_cues': quoted, 'retell': raw['retell'].strip(), 'strength': strength,
        'reaction': reaction, 'score': strength + reaction['bonus'],
        'event_id': (claims['event_id'] if type(claims.get('event_id')) is int
                     and claims['event_id'] > 0 else None),
        'topic': claims['topic'].strip(), 'grounded_anchors': grounded_anchors,
    }, dropped


def rank_key(spot, categories):
    return (-spot['score'], not categories[spot['category']]['core'], -len(spot['reaction']['supports']),
            -len(spot['quote_cues']), -spot['strength'], spot['start_ms'], spot['end_ms'], spot['raw_id'])


def same_exchange(a, b):
    cross = overlap(a['start_ms'], a['end_ms'], b['start_ms'], b['end_ms'])
    if not cross:
        return None
    shared = set(map(cue_key, a['quote_cues'])) & set(map(cue_key, b['quote_cues']))
    if not shared or (not any(len(compact(text)) >= 4 for _, _, text in shared)
                      and (a['start_ms'], a['end_ms']) != (b['start_ms'], b['end_ms'])):
        return None
    shortest = min(a['end_ms'] - a['start_ms'], b['end_ms'] - b['start_ms'])
    if 3 * cross < 2 * shortest:
        return None
    return True


def same_incident(a, b, merge_gap_ms):
    gap = max(0, max(a['start_ms'], b['start_ms']) - min(a['end_ms'], b['end_ms']))
    if gap >= merge_gap_ms:
        return None
    left, right = compact(a['topic']), compact(b['topic'])
    if min(len(left), len(right)) < 4 or left in GENERIC or right in GENERIC:
        return None
    if (a['window_id'] == b['window_id'] and a.get('event_id') is not None
            and a['event_id'] == b.get('event_id') and left == right):
        return True
    shared = (set(a['grounded_anchors']) & set(b['grounded_anchors'])) - GENERIC
    # Different models may quote a longer piece around the same literal anchor.
    # Accept containment when the shorter form is itself a specific phrase.
    for x in a['grounded_anchors']:
        for y in b['grounded_anchors']:
            shorter, longer = sorted((x, y), key=len)
            if len(shorter) >= 4 and shorter in longer and shorter not in GENERIC:
                shared.add(shorter)
    distinct = {term for term in shared if not any(other != term and term in other for other in shared)}
    has_anchors = any(len(term) >= 5 for term in distinct) or (len(distinct) >= 2 and
                                                             any(len(term) >= 3 for term in distinct))
    # Within one response the detector repeats a specific event name.
    if left == right and (has_anchors or (len(left) >= 6 and a['window_id'] == b['window_id'])):
        return True
    if min(len(left), len(right)) < 7:
        return False
    left_pairs = {left[i:i + 2] for i in range(len(left) - 1)}
    right_pairs = {right[i:i + 2] for i in range(len(right) - 1)}
    close_topics = 2 * len(left_pairs & right_pairs) >= min(len(left_pairs), len(right_pairs))
    related_anchor = any(len(term) >= 4 and phrase_match(term, left, 3) and phrase_match(term, right, 3)
                         for term in distinct)
    return close_topics and (related_anchor or has_anchors)


def group_complete_link(items, related):
    """Every pair must agree, so a shared middle report cannot bridge two events."""
    groups = []
    for item in items:
        for group in groups:
            if all(related(previous, item) for previous in group):
                group.append(item)
                break
        else:
            groups.append([item])
    return groups


def merge_candidates(candidates, categories, merge_gap_ms):
    """Merge repeated reports, then nearby exchanges of the same specific incident."""
    by_time = sorted(candidates, key=lambda spot: (spot['start_ms'], spot['end_ms'], spot['raw_id']))
    duplicates = group_complete_link(by_time, same_exchange)
    incidents = group_complete_link(
        duplicates, lambda left, right: any(same_incident(a, b, merge_gap_ms) for a in left for b in right))
    groups = [sorted((item for group in incident for item in group), key=lambda spot: rank_key(spot, categories))
              for incident in incidents]
    groups.sort(key=lambda group: rank_key(group[0], categories))
    return [
        {
            'rank': rank,
            'start_ms': min(item['start_ms'] for item in members),
            'end_ms': max(item['end_ms'] for item in members),
            'categories': [category for category in categories if any(item['category'] == category for item in members)],
            **{key: members[0][key] for key in ('category', 'quotes', 'retell', 'strength', 'reaction', 'score')},
            'source_ids': [item['raw_id'] for item in members],
        }
        for rank, members in enumerate(groups, start=1)
    ]


@dataclass(frozen=True)
class Recording:
    segment: str
    start_ms: int
    end_ms: int
    cues: Sequence[dict[str, Any]]
    events: Sequence[dict[str, Any]]


def _chat_bins(events, start, end):
    bins = [Counter() for _ in range((end - start + BIN_MS - 1) // BIN_MS)]
    for event in events:
        if start <= event['ms'] < end:
            bins[(event['ms'] - start) // BIN_MS][event['text']] += 1
    return [{'start_ms': start + i * BIN_MS, 'count': counts.total(),
             'top': [message for message, _ in counts.most_common(3)]} for i, counts in enumerate(bins)]


def _overlapping_cues(cues, start, end):
    return [cue for cue in cues if cue['start_ms'] < end and (cue['end_ms'] > start or cue['start_ms'] == start)]


def _can_follow(end_ms: int, next_start_ms: int) -> bool:
    return -REACTION_MS <= next_start_ms - end_ms < REACTION_MS


def windows(session: str, source: Recording, following: Recording | None = None):
    """Emit v3 windows. An adjacent recording can supply tail reactions only."""
    cfg = rules("discover")
    length, overlap_ms = cfg["beat_window_ms"], cfg["beat_overlap_ms"]
    if not 0 <= overlap_ms < length:
        raise ValueError("beat_overlap_ms must be nonnegative and shorter than beat_window_ms")
    origin, end = source.start_ms, source.end_ms
    if following is not None and not _can_follow(end, following.start_ms):
        following = None
    coverage_end = following.end_ms if following is not None else end
    start = origin
    while start < end:
        stop = min(start + length, end)
        reaction_end = min(stop + REACTION_MS, coverage_end)
        core_events = [row for row in source.events if start <= row['ms'] < stop]
        tail_events = [row for row in source.events if stop <= row['ms'] < reaction_end]
        tail_cues = _overlapping_cues(source.cues, stop, reaction_end)
        if following is not None and reaction_end > end:
            tail_cues.extend(_overlapping_cues(following.cues, max(stop, following.start_ms), reaction_end))
            tail_events.extend(row for row in following.events
                               if max(stop, end, following.start_ms) <= row['ms'] < reaction_end)
        tail_events.sort(key=lambda row: row['ms'])
        yield {
            'id': f'{session}__{source.segment}__{start - origin:07d}',
            'session': session, 'segment': source.segment, 'segment_start_ms': origin,
            'start_ms': start, 'end_ms': stop, 'reaction_end_ms': reaction_end,
            'cues': _overlapping_cues(source.cues, start, stop),
            'reaction_cues': sorted(tail_cues, key=lambda cue: (cue['start_ms'], cue['id'])),
            'bins': _chat_bins(core_events, start, stop),
            'reaction_bins': _chat_bins(tail_events, stop, reaction_end),
            'events': core_events + tail_events,
        }
        if stop == end:
            break
        start += length - overlap_ms


def instructions(template: str, asset: Mapping[str, Any]) -> str:
    categories = asset["categories"]
    return (template.replace("{{host}}", asset["host"])
            .replace("{{category_count}}", "七" if len(categories) == 7 else str(len(categories)))
            .replace("{{categories}}", "\n".join(f"「{row['name']}」{row['definition']}" for row in categories)))


def prompt(text: str, window: Mapping[str, Any], fingerprint: str) -> str:
    origin = window["start_ms"]

    def cues(key: str) -> str:
        return "\n".join(_json([c["id"], c["start_ms"] - origin, c["end_ms"] - origin, c["text"]]) for c in window[key])

    def bins(key: str) -> str:
        return "\n".join(_json([b["start_ms"] - origin, b["count"], b["top"]]) for b in window[key])

    rendered = (
        f"{text.rstrip()}\n\n"
        f"【输入指纹 {fingerprint}】\n"
        f"【素材 {window['id']}，窗长 {window['end_ms'] - origin} 毫秒】下列时间为相对本窗开头的毫秒。\n"
        f"【窗内字幕】每行 [字幕ID,起点,终点,原文]\n{cues('cues')}\n"
        f"【窗内弹幕】每行 [五秒格起点,条数,常见弹幕原文]\n{bins('bins')}\n"
        f"【窗后反应字幕】只用于核对反应，列格式同上\n{cues('reaction_cues')}\n"
        f"【窗后反应弹幕】只用于核对反应，列格式同上\n{bins('reaction_bins')}"
    )
    if "MANUAL_LANE_PROMPT_EOF" in rendered.splitlines():
        raise ValueError("prompt contains the CPA adapter's line delimiter")
    return rendered


def parse_json(text: str) -> Any:
    """Read the entire frozen v3 answer, optionally fenced."""
    text = text.strip()
    fenced = FENCED_JSON.fullmatch(text)
    return json.loads(fenced[1] if fenced else text)


def parse_window(value: Any, window: Mapping[str, Any], categories: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(value, dict) or not isinstance(value.get("spots"), list):
        raise ValueError("model output needs a spots array")
    found = []
    for number, raw in enumerate(value["spots"], start=1):
        raw_id = f"{window['id']}:{number}"
        spot, notes = ground(raw, window, raw_id, categories)
        if spot is None:
            raise ValueError(f"{raw_id}: {notes[0]}")
        found.append(spot)
    return found


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _recording(prepared: Prepared, offset_ms: int, first_id: int) -> Recording:
    directory = Path(prepared["directory"])
    utterances = json.loads((directory / "bcut.json").read_text(encoding="utf-8-sig"))["utterances"]
    cues = []
    for index, row in enumerate(utterances, start=first_id):
        start, end, text = row["start_time"], row["end_time"], row["transcript"]
        if type(start) is not int or type(end) is not int or not 0 <= start <= end or not isinstance(text, str):
            raise ValueError(f"invalid BCUT utterance {index} in {prepared['segment']}")
        if text.strip():
            cues.append({"id": index, "start_ms": offset_ms + start, "end_ms": offset_ms + end, "text": text})
    cues.sort(key=lambda cue: (cue["start_ms"], cue["id"]))
    duration = prepared["beat_duration_ms"]
    cue_end = max(cue["end_ms"] - offset_ms for cue in cues)
    if cue_end > duration + 250:
        raise ValueError(f"BCUT extends {cue_end - duration}ms past the source audio")
    events = []
    if prepared["xml"]["exists"]:
        tree = ElementTree.parse(directory / "source.xml")
        info = tree.find("BililiveRecorderRecordInfo")
        if info is not None and (clock := info.get("start_time")):
            timestamp = datetime.fromisoformat(clock)
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=BEIJING)
            if abs(round(timestamp.timestamp() * 1000) - round(started_at(prepared["segment"]) * 1000)) > 10_000:
                raise ValueError(f"XML recording clock disagrees with {prepared['segment']}: {clock}")
        for node in tree.iter("d"):
            if node.text and node.text.strip():
                seconds = Decimal(node.attrib["p"].split(",", 1)[0])
                ms = int((seconds * 1000).to_integral_value(rounding=ROUND_HALF_UP))
                events.append({"ms": offset_ms + ms, "text": node.text})
        events.sort(key=lambda row: row["ms"])
    return Recording(prepared["segment"], offset_ms, offset_ms + max(duration, cue_end), cues, events)


def _tail_offset(prepared: Prepared, following: Prepared | None) -> int | None:
    if following is None:
        return None
    offset = round((started_at(following["segment"]) - started_at(prepared["segment"])) * 1000)
    # The frozen window may extend to the final utterance, up to 250ms past the probe.
    if _can_follow(prepared["beat_duration_ms"], offset) or _can_follow(prepared["beat_duration_ms"] + 250, offset):
        return offset
    return None


@dataclass(frozen=True)
class Scan:
    text: str
    categories: dict[str, Any]
    fingerprint: str
    merge_gap_ms: int
    recall_limit: int
    tail_offset_ms: int | None


def scan_for(prepared: Prepared, following: Prepared | None) -> Scan | None:
    """Resolve the channel configuration and all inputs that can invalidate selection."""
    asset = core_draws.beat_asset()
    if asset is None:
        return None
    template = PROMPT.read_text(encoding="utf-8")
    cfg = rules("discover")
    settings = [cfg[key] for key in ("beat_window_ms", "beat_overlap_ms", "beat_merge_gap_ms")]
    tail_offset = _tail_offset(prepared, following)

    def inputs(source: Prepared) -> list[Any]:
        return [source["source_fp"], source["bcut_sha256"], source["xml"]["sha256"], source["beat_duration_ms"]]

    key = [SCHEMA, asset, template, settings, inputs(prepared), tail_offset,
           inputs(following) if tail_offset is not None and following is not None else None]
    return Scan(instructions(template, asset), {row["name"]: row for row in asset["categories"]},
                hashlib.sha256(_json(key).encode()).hexdigest(), cfg["beat_merge_gap_ms"], cfg["beat_recall_limit"],
                tail_offset)


def detect(prepared: Prepared, directory: Path, scan: Scan, ask: core_draws.Ask,
           following: Prepared | None) -> list[dict[str, Any]]:
    """Return the ranked recording's beats, or fail the recording at the first unusable window."""
    from .discover_select import RecallCallError

    path = directory / "beats.json"
    if path.exists():
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc["schema"] == SCHEMA and doc["fingerprint"] == scan.fingerprint:
            return doc["beats"]
    try:
        source = _recording(prepared, 0, 1)
        tail = (_recording(following, scan.tail_offset_ms, max(cue["id"] for cue in source.cues) + 1)
                if following is not None and scan.tail_offset_ms is not None else None)
    except (OSError, ValueError, KeyError, ArithmeticError, ElementTree.ParseError) as exc:
        raise DiscoverError(FAILED, f"unusable source: {exc}") from exc
    found = []
    for window in windows(prepared["date"], source, tail):
        def accepts(value: Any) -> str:
            try:
                parse_window(value, window, scan.categories)
            except ValueError as exc:
                return f"{FAILED} ({exc})"
            return ""

        try:
            answer = ask(prompt(scan.text, window, scan.fingerprint), accepts=accepts)
            found.extend(parse_window(parse_json(answer), window, scan.categories))
        except (RecallCallError, ValueError) as exc:
            raise DiscoverError(FAILED, f"{window['id']}: {exc}") from exc
    beats = merge_candidates(found, scan.categories, scan.merge_gap_ms)
    write_json(path, {"schema": SCHEMA, "fingerprint": scan.fingerprint, "beats": beats})
    return beats


def hints(beats: Sequence[dict[str, Any]], prefix: str = "K") -> list[dict[str, Any]]:
    """Number `beats` in recording order (`prefix`1, `prefix`2, ...) and give each the line the model is shown."""
    def clock(ms: int) -> str:
        return f"{ms // 60_000:02d}:{ms // 1000 % 60:02d}"

    rows = []
    ordered = sorted(beats, key=lambda beat: (beat["start_ms"], beat["end_ms"], beat["rank"]))
    for number, beat in enumerate(ordered, start=1):
        clue_id = f"{prefix}{number}"
        start, end = clock(beat["start_ms"]), clock(beat["end_ms"])
        quotes = []
        for quote in beat["quotes"]:
            quotes.extend(re.split(r"(?<=[。！？!?])(?=[^。！？!?])", " ".join(quote.split())))
        categories = "、".join(beat["categories"])
        retell = " ".join(beat["retell"].split())
        line = f"{clue_id} [{start}-{end}] {categories}；{' ／ '.join(quotes[:3])}；{retell}"
        rows.append(dict(beat, id=clue_id, hint=line))
    return rows
