"""Where a sentence answers someone else's line, and what the deciding stages are shown there (the channel owner;
h1212-context-debate FINAL §1.3).

the channel owner EST (U756): what listening cannot settle is decided by the same clip's context, and the context
includes the SC, the comment or the other speaker's line a sentence answers (a viewer writes 「不要吃<word>」, she answers
「就要吃<word>」). (U762, a garbled word decided by what the clip is about, is not here: the paragraph and the names section
written for it were taken out, 40-step item 22.)

One computation, read by step 3's hint (`possibly_answering`), step 9's review materials (the
「回应语境」 section: every review lists the answering positions; only the focused review, which comes after listening, also
lists the other pending sentences), the
anomaly sheet (the table of answering sentences whose sources disagree, the echo-mismatch highlight, the title/cover FLAG)
and the contract check before a focused review. The chat a doubt's context carries (`Context.chat_lines`) is also what the
listening page, the name check's prompt and the knowledge graph's corroboration read for a row whose producer attached none.

- read-out span: consecutive sentences reading the same record (read_aloud_copy.read_records, the one definition of a
 reading); a sentence right after it that reads the part of the record not yet read (at least `tail_min` letters once
 stickers are gone) joins it - read_records asks a long record for eight letters, a short tail has fewer;
- answering position: at most `positions` sentences after a span, a sentence of at most `short_max` letters taking no place,
 starting no later than `within_s` after the span ends; in a linked session also a sentence whose previous sentence is
 another speaker's;
- disagreement: the sentence's readings (every recogniser, the step's runs, the decided text) differ once split_vote's
 normalisation is applied; an empty reading is one reading;
- an entry: the answered record or line, the neighbours (`before` and `after` sentences), the unread SCs sent before it
 (at most `unread_sc`), the unread comments sent within the read-aloud look-back before it (at most `unread_comments`,
 leads to a spelling only). Nothing sent after the sentence. The answered word is never made a candidate.
- names in the clip: the graph's nodes a spelling of which stands in the clip's own text or in what its viewers wrote (the
 lead-in window the lane loads included), read only by the echo-mismatch check and the title/cover FLAG as words of an
 answered line to look at; no prompt shows them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from ..text.chat_read_aloud_match import is_screen_clock
from . import read_aloud_copy, split_vote, text_overlap
from .evidence_attach import DANMAKU_BEFORE_S
from .lane_rules import rules

if TYPE_CHECKING:
    from src.autoslice.knowledge.knowledge_graph import Graph

    from .runner import Ctx

Cue = Mapping[str, Any]      # start_s, end_s, text; id and speaker when the list has them
Row = Mapping[str, Any]      # a chat row on the cut clock (danmaku/lines.json): t_s, text; type "sc" and sender for an SC
_STICKER = re.compile(r"\[[^\[\]]*\]")
SECTION_HEAD = "## 回应语境"
REASON_FORM = "接第{n}句『{word}』"      # how a reason names the line a word was taken from (a fixed form, not a JSON field)


def _cfg() -> Mapping[str, Any]:
    return rules("answer_context")


def letters(text: object) -> str:
    """The content letters of a text, stickers ([李豆沙_大笑]) and marks left out."""
    return text_overlap.letters(_STICKER.sub("", str(text)))


def _key(row: Row) -> tuple[float, str]:
    return float(row["t_s"]), str(row["text"])


def disagree(readings: Iterable[str]) -> bool:
    """More than one reading once split_vote's normalisation is applied (an empty or tail-less reading is one of them)."""
    return len({split_vote.normalized(str(r)) for r in readings}) > 1


class Answered(TypedDict):
    kind: str            # "sc", "danmaku" or "other" (the other speaker's line)
    text: str
    sender: str
    read_in: list[int]   # indexes (0-based) of the sentences that read it; [] for the other speaker's line
    t_s: float | None


@dataclass
class Context:
    """The read-out spans and answering positions of one cue list (bcut cues at step 3, the final track at step 9)."""

    cues: Sequence[Cue]
    rows: Sequence[Row]
    heard: Sequence[Sequence[str]] = ()
    linked: bool = False
    spans: list[tuple[Row, list[int]]] = field(init=False)
    answered: dict[int, Answered] = field(init=False)

    def __post_init__(self) -> None:
        self.rows = [r for r in self.rows if isinstance(r, Mapping) and r.get("text") is not None and r.get("t_s") is not None]
        self.spans = _spans(self.cues, self.rows, self.heard)
        self.answered = _positions(self.cues, self.spans, linked=self.linked)
        self._read = {_key(row) for row, _cues in self.spans}

    def index_of(self, cue_id: object) -> int | None:
        return next((i for i, c in enumerate(self.cues) if str(c.get("id")) == str(cue_id)), None)

    def unread(self, k: int) -> tuple[list[Row], list[Row]]:
        """(the unread SCs, the unread comments) sent before sentence k, nearest first."""
        cfg, start, end = _cfg(), float(self.cues[k]["start_s"]), float(self.cues[k]["end_s"])
        before = sorted((r for r in self.rows if (float(r["t_s"]) < start or (is_screen_clock(r) and float(r["t_s"]) <= end + 5.0))
                         and _key(r) not in self._read), key=lambda r: -float(r["t_s"]))
        sc = [r for r in before if r.get("type") == "sc"][:int(cfg["unread_sc"])]
        said = [r for r in before if r.get("type") is None
                and (float(r["t_s"]) >= start - DANMAKU_BEFORE_S or (is_screen_clock(r) and float(r["t_s"]) >= start - 30.0))
                and letters(r["text"])][:int(cfg["unread_comments"])]
        return sc, said

    def chat_rows(self, k: int) -> list[Row]:
        """The chat sentence k's context carries: the record it answers, then the unread SCs and comments sent before it."""
        a = self.answered.get(k)
        own = [r for r in self.rows if a and a["kind"] != "other" and _key(r) == (a["t_s"], a["text"])]
        sc, said = self.unread(k)
        return [*own, *sc, *said]

    def chat_lines(self, k: int) -> list[str]:
        start = float(self.cues[k]["start_s"])
        return [chat_line(r, start) for r in self.chat_rows(k)]

    def bodies(self, k: int) -> list[str]:
        """What viewers wrote in that chat, without who sent it (a sender's name is not a viewer naming someone)."""
        return [str(r["text"]) for r in self.chat_rows(k)]

    def hint(self, k: int, readings: Sequence[str]) -> dict[str, Any]:
        """Step 3's `possibly_answering` for sentence k: only at an answering position whose readings disagree."""
        a = self.answered.get(k)
        if a is None or not disagree(readings):
            return {}
        ids = [self.cues[j].get("id", j + 1) for j in a["read_in"]]
        return {"possibly_answering": {"text": a["text"], "type": a["kind"], "sender": a["sender"], "read_in": ids}}


def chat_line(row: Row, start_s: float) -> str:
    dt = float(row["t_s"]) - start_s
    when = f"句前 {-dt:.0f} 秒" if dt < 0 else f"句起点后 {dt:.0f} 秒"
    verb = "画面可见" if is_screen_clock(row) else "发送"
    return f"{'SC' if row.get('type') == 'sc' else '弹幕'}：{row['text']}（{when}{verb}）"


def chat_body(line: str) -> str:
    """The words a viewer wrote in one shown chat line, the sender left out ("[sc] 发送者：…；正文：…" is evidence_view's)."""
    if line.startswith("[") and "发送者：" in line:
        return line.split("；正文：", 1)[1] if "；正文：" in line else ""
    return line


def _tail(text: str, record: str, reach: int) -> bool:
    """`text` reads the part of `record` after `reach` (its content letters), however short."""
    least = int(_cfg()["tail_min"])
    mine, rest = letters(text).lower(), read_aloud_copy._content(record)[0].lower()[reach:]
    if len(mine) < least or not rest:
        return False
    m = SequenceMatcher(None, mine, rest, autojunk=False).find_longest_match(0, len(mine), 0, len(rest))
    return m.size >= max(least, (len(mine) + 1) // 2)


def _spans(cues: Sequence[Cue], rows: Sequence[Row], heard: Sequence[Sequence[str]]) -> list[tuple[Row, list[int]]]:
    reads = read_aloud_copy.read_records(cues, rows, heard)
    out: list[tuple[Row, list[int]]] = []
    for n in sorted(reads):
        if out and _key(out[-1][0]) == _key(reads[n]) and out[-1][1][-1] == n - 2:
            out[-1][1].append(n - 1)
        else:
            out.append((reads[n], [n - 1]))
    taken = {k for _row, ks in out for k in ks}
    for row, ks in out:
        while (k := ks[-1] + 1) < len(cues) and k not in taken:
            reach = max((read_aloud_copy.record_reach(str(cues[j]["text"]), str(row["text"]),
                                                      heard[j] if j < len(heard) else ()) or 0) for j in ks)
            if not _tail(str(cues[k]["text"]), str(row["text"]), reach):
                break
            ks.append(k)
            taken.add(k)
    merged: list[tuple[Row, list[int]]] = []
    for row, ks in out:                  # a tail that closes the gap to the next reading of the same record makes one span
        if merged and _key(merged[-1][0]) == _key(row) and merged[-1][1][-1] + 1 == ks[0]:
            merged[-1][1].extend(ks)
        else:
            merged.append((row, ks))
    return merged


def _positions(cues: Sequence[Cue], spans: Sequence[tuple[Row, list[int]]], *, linked: bool) -> dict[int, Answered]:
    cfg = _cfg()
    quota, short, within = int(cfg["positions"]), int(cfg["short_max"]), float(cfg["within_s"])
    reading = {k for _row, ks in spans for k in ks}
    out: dict[int, Answered] = {}
    for row, ks in spans:
        end, taken = float(cues[ks[-1]]["end_s"]), 0
        for k in range(ks[-1] + 1, len(cues)):
            if k in reading or taken >= quota or float(cues[k]["start_s"]) > end + within:
                break
            out.setdefault(k, {"kind": "sc" if row.get("type") == "sc" else "danmaku", "text": str(row["text"]),
                               "sender": str(row.get("sender") or ""), "read_in": list(ks), "t_s": float(row["t_s"])})
            taken += len(letters(cues[k]["text"])) > short
    if linked:
        for k in range(1, len(cues)):
            was, now = cues[k - 1].get("speaker"), cues[k].get("speaker")
            if was and now and was != now and k not in reading:
                out.setdefault(k, {"kind": "other", "text": str(cues[k - 1]["text"]), "sender": str(was), "read_in": [], "t_s": None})
    return out


# ----- names in the clip -----------------------------------------------------------------------------------------------

def clip_names(graph: Graph | None, texts: Sequence[str], rows: Sequence[Row]) -> list[str]:
    """The names of the graph's nodes that stand in `texts` (the clip's sentences, in order) or in what its viewers wrote:
    reviewed names first, then the one the clip mentions most (its sentences plus its viewers' lines), at most `names_max`.
    Only the echo-mismatch check and the title/cover FLAG read them, as words of an answered line to look at."""
    from .graph_context import named, spelling_in

    if graph is None:
        return []
    said_rows = [r for r in rows if r.get("type") in (None, "sc") and letters(r.get("text") or "")]
    found: list[tuple[bool, int, str]] = []
    for node, _s in named(graph, [*texts, *(str(r["text"]) for r in said_rows)]):
        mentions = (sum(1 for t in texts if spelling_in(node, t))
                    + sum(1 for r in said_rows if spelling_in(node, str(r["text"]))))
        found.append((node.status != "accepted", -mentions, next(iter(node.surfaces()), node.id)))
    found.sort(key=lambda f: f[:2])
    return [name for _c, _m, name in found[:int(_cfg()["names_max"])]]


def repo_graph() -> Graph | None:
    from .graph_context import load_repo

    return load_repo().graph


# ----- step 9 ---------------------------------------------------------------------------------------------------------

def pass_texts(clip_dir: Path) -> dict[str, list[str]]:
    """Each doubt id's decided text in every run the step-3 vote counted (subs/agent-vote.json, agent-trace[.tag].json)."""
    try:
        vote = json.loads((clip_dir / "subs/agent-vote.json").read_text(encoding="utf-8"))
        tags = [str(r.get("tag") or "") for r in vote["runs"] if r.get("status") == "COMPLETE"]
        out: dict[str, list[str]] = {}
        for tag in tags:
            trace = json.loads((clip_dir / f"subs/agent-trace{'.' + tag if tag else ''}.json").read_text(encoding="utf-8"))
            for row in trace.get("final_rows") or ():
                if isinstance(row, dict) and not row.get("drop"):
                    out.setdefault(str(row.get("id")), []).append(str(row.get("final_text") or ""))
        return out
    except (OSError, ValueError, KeyError, TypeError):
        return {}


@dataclass
class Clip:
    """Step 9's view: the final track's spans and positions, each sentence's readings, which disagree, which are held."""

    context: Context
    readings: list[list[str]]
    held: set[int]
    no_majority: set[int]
    owners: dict[int, list[str]]

    @property
    def disagreeing(self) -> set[int]:
        return {k for k, r in enumerate(self.readings) if disagree(r)}


def _covers(reading: str, sentence: str) -> bool:
    """A reading that is far longer than the sentence also holds a neighbour's words (step 3 cut the doubt's cue in two):
    it is not this sentence's reading.  A shorter one is (a source that drops the tail is one of the readings)."""
    return len(letters(reading)) <= 1.5 * len(letters(sentence)) + 2


def clip_view(clip_dir: Path, doubts: Sequence[Mapping[str, Any]], numbers: Mapping[str, Sequence[int]],
              track: Sequence[Mapping[str, Any]], *, linked: bool) -> Clip:
    from . import chat_window, doubt_policy, subtitle_track

    runs = pass_texts(clip_dir)
    heard: list[list[str]] = [[] for _ in track]
    readings: list[list[str]] = [[subtitle_track.plain_text(str(c["text"]))] for c in track]
    owners: dict[int, list[str]] = {}
    held, no_majority = set(), set()
    for d in doubts:
        did, own = str(d.get("id")), [n - 1 for n in numbers.get(str(d.get("id")), []) if 1 <= n <= len(track)]
        texts = [str(v) for v in (d.get("readings") or {}).values() if isinstance(v, str)]
        for k in own:
            owners.setdefault(k, []).append(did)
            heard[k] += [t for t in texts if t]
            if len(own) == 1:
                readings[k] += [r for r in [*texts, *runs.get(did, [])] if _covers(r, readings[k][0])]
            if doubt_policy.is_hold(d) or d.get("vote_pending"):      # type: ignore[arg-type]
                held.add(k)
            if any(isinstance(c, Mapping) and c.get("split_vote") for c in d.get("vote_conflicts") or ()):
                no_majority.add(k)
    cues = [{"id": n, "start_s": float(c["start_s"]), "end_s": float(c["end_s"]),
             "text": subtitle_track.plain_text(str(c["text"])), "speaker": c.get("speaker")} for n, c in enumerate(track, 1)]
    context = Context(cues, chat_window.rows(clip_dir), heard, linked=linked)
    return Clip(context, readings, held, no_majority, owners)


def entries(clip: Clip, *, pending: bool) -> list[dict[str, Any]]:
    """The section's entries: every answering position whose readings disagree, held or not; with `pending`, also every other
    held sentence."""
    cfg, ctx = _cfg(), clip.context
    out = []
    for k in sorted({k for k in ctx.answered if k in clip.disagreeing} | (clip.held if pending else set())):
        a = ctx.answered.get(k) if k in clip.disagreeing else None
        sc, said = ctx.unread(k)
        lo, hi = max(0, k - int(cfg["before"])), min(len(ctx.cues), k + 1 + int(cfg["after"]))
        out.append({"cue": k + 1, "text": str(ctx.cues[k]["text"]), "answered": a, "held": k in clip.held,
                    "before": [(j + 1, str(ctx.cues[j]["text"])) for j in range(lo, k)],
                    "after": [(j + 1, str(ctx.cues[j]["text"])) for j in range(k + 1, hi)],
                    "unread_sc": sc, "unread_comments": said if a else []})
    return out


def _entry_lines(e: Mapping[str, Any], start_s: float) -> list[str]:
    a = e["answered"]
    out = [f"- 第{e['cue']}句「{e['text']}」" + ("（挂起待定）" if e["held"] else "") + "："]
    if a and a["kind"] == "other":
        out.append(f"  可能在接对方的话：第{e['cue'] - 1}句（{a['sender']}）「{a['text']}」")
    elif a:
        where = f"第 {'、'.join(str(j + 1) for j in a['read_in'])} 句在念"
        out.append(f"  可能在回应：{'SC' if a['kind'] == 'sc' else '弹幕'}（{'发送者 ' + a['sender'] + '，' if a['sender'] else ''}{where}）「{a['text']}」")
    out.append("  前后句：" + "／".join(f"{n}「{t}」" for n, t in e["before"]) + " ｜ " + "／".join(f"{n}「{t}」" for n, t in e["after"]))
    if e["unread_sc"]:
        out.append("  句前没念的 SC（只作语境，单独不能定字）：" + "；".join(
            (f"{r.get('sender')}：" if r.get("sender") else "") + chat_line(r, start_s).removeprefix("SC：") for r in e["unread_sc"]))
    if e["unread_comments"]:
        out.append("  句前没念的弹幕（只作写法线索）：" + "；".join(chat_line(r, start_s).removeprefix("弹幕：") for r in e["unread_comments"]))
    return out


def render(clip: Clip, *, pending: bool) -> str:
    """The section.  `pending`: also the other held sentences with their neighbours and unread SCs (the focused review, after
    listening); the whole-package review has not listened yet and would settle them from this material, so it is not shown them."""
    cfg = _cfg()
    found = entries(clip, pending=pending)
    if not found:
        return ""
    lines = [f"{SECTION_HEAD}（代码按位置算出，给回应规则用的材料，不是结论）",
             f"念读段之后 {cfg['positions']} 句内（不超过 {cfg['short_max']} 字的句子不占名额，不晚于段末 {cfg['within_s']:g} 秒）、"
             "各来源或各遍写法不一的句子，列出它可能在回应的那句、前后句和句前没念的 SC／弹幕；联动片里上一句是另一位说话人的句子也列出；"
             + ("其他挂起待定的句子给前后句和句前没念的 SC。" if pending else "")
             + "被回应句里的词不是候选，按回应规则判断；按语境定字时 reason 写「"
             + REASON_FORM.format(n="N", word="词") + "」。"]
    for e in found:
        lines += _entry_lines(e, float(clip.context.cues[e["cue"] - 1]["start_s"]))
    return "\n".join(lines)


def review_section(ctx: Ctx, doubts: Sequence[Mapping[str, Any]], numbers: Mapping[str, Sequence[int]],
                   track: Sequence[Mapping[str, Any]], *, linked: bool, focused: bool) -> str:
    """Step 9's 「回应语境」 section; the other pending sentences are listed only in the focused review."""
    return render(clip_view(ctx.clip_dir, doubts, numbers, track, linked=linked), pending=focused)


def missing_context(ctx: Ctx, targets: Sequence[str], prompt: str, doubts: Sequence[Mapping[str, Any]],
                    numbers: Mapping[str, Sequence[int]], track: Sequence[Mapping[str, Any]], *, linked: bool) -> list[str]:
    """The contract before a focused review: a no-majority doubt it decides that stands in an answering position must have
    its entry in the prompt's 「回应语境」 section.  Returns the doubt ids that do not (empty: the contract holds)."""
    clip = clip_view(ctx.clip_dir, doubts, numbers, track, linked=linked)
    section = prompt.split(SECTION_HEAD, 1)[1] if SECTION_HEAD in prompt else ""
    bad = []
    for did in targets:
        for n in numbers.get(did, []):
            k = n - 1
            if k in clip.no_majority and k in clip.context.answered and f"- 第{n}句「" not in section:
                bad.append(did)
                break
    return bad


# ----- the anomaly sheet: the table, the echo mismatch, the title/cover FLAG ----------------------------------------

def _syllables(word: str) -> list[str]:
    """A word's syllables as letters: pinyin for Chinese, vowel groups for a Latin word ("dingo" -> din, go)."""
    from .name_match import raw_pinyin

    if word.isascii():
        return re.findall(r"[^aeiouy]*[aeiouy]+(?:(?:ng|n|r)(?![aeiouy]))?", word.lower())
    return [re.sub(r"\d", "", p) for p in raw_pinyin(word) or ()]


def _split(s: str) -> tuple[str, str]:
    m = re.match(r"(zh|ch|sh|[^aeiouyv]*)(.*)", s)
    return (m.group(1), m.group(2)) if m else ("", s)


def near_syllable(a: str, b: str) -> bool:
    """The same initial (z/zh, c/ch, s/sh as one) and the same final once a closing g is dropped (an/ang, in/ing)."""
    (ia, fa), (ib, fb) = _split(a), _split(b)
    return bool(fa and fb) and ia.rstrip("h") == ib.rstrip("h") and fa.removesuffix("g") == fb.removesuffix("g")


def _words(text: str, names: Iterable[str] = ()) -> list[str]:
    least = int(_cfg()["echo_min_letters"])
    latin = [w for w in re.findall(r"[A-Za-z]+", text) if len(w) >= least]
    return list(dict.fromkeys([*latin, *(n for n in names if len(n) >= least and n in text)]))


def _near_in_disagreement(final: str, others: Iterable[str], sw: Sequence[str]) -> bool:
    """`final` writes, where its sources disagree, as many Chinese syllables as `sw` with a near first one."""
    a, n = letters(final), len(sw)
    places = [(i1, i2) for other in others
              for tag, i1, i2, _j1, _j2 in SequenceMatcher(None, a, letters(other), autojunk=False).get_opcodes() if tag != "equal"]
    for i in range(len(a) - n + 1):
        span = a[i:i + n]
        if not all("\u4e00" <= ch <= "\u9fff" for ch in span) or not near_syllable(_syllables(span)[0], sw[0]):
            continue
        if any((i <= lo <= i + n) if lo == hi else (i < hi and lo < i + n) for lo, hi in places):
            return True
    return False


def echo_mismatch(answered: str, final: str, readings: Sequence[str], names: Iterable[str] = ()) -> list[str]:
    """The words of the answered line missing from the reply where the reply's sources look like they heard them: the
    word (a Latin word of at least `echo_min_letters` letters or a name) is not in the reply's text, and where the
    sources disagree the reply writes as many syllables with a near first one, or a source drops the reply's tail."""
    norms = [split_vote.normalized(r) for r in [final, *readings]]
    dropped = any(a != b and b.startswith(a) for a in norms for b in norms if a)
    out = []
    for w in _words(answered, names):
        sw = _syllables(w)
        if w.casefold() not in final.casefold() and sw and (dropped or _near_in_disagreement(final, readings, sw)):
            out.append(w)
    return out


def title_cover_flags(sources: Mapping[str, str], names: Iterable[str] = ()) -> list[str]:
    """FLAG a Latin word or a name in one of `sources` (the title, the cover, the sentences) written elsewhere, as another
    word with the same left neighbour, as many syllables and a near first syllable; one side is the title or the cover."""
    out = []
    names = list(names)
    for here, text in sources.items():
        for w in _words(text, names):
            sw = _syllables(w)
            for m in re.finditer(re.escape(w), text):
                if not sw or m.start() == 0 or not ("一" <= text[m.start() - 1] <= "鿿"):
                    continue
                left = text[m.start() - 1]
                for there, other in sources.items():
                    if there == here or not ({here, there} & {"标题", "封面"}):
                        continue
                    for o in re.finditer(re.escape(left) + "([一-鿿]{%d})" % len(sw), other):
                        got = o.group(1)
                        so = _syllables(got)
                        if got != w and len(so) == len(sw) and near_syllable(so[0], sw[0]):
                            out.append(f"FLAG {here}「{left}{w}」与{there}「{left}{got}」：左邻字同、音节数同、首音节近音，核对是不是同一个词")
    return list(dict.fromkeys(out))


def anomaly_lines(clip_dir: Path, *, linked: bool) -> list[str]:
    """The anomaly sheet's lines: answering sentences whose sources disagree (listed, never stopping anything), the echo
    mismatches among them, and the title/cover FLAGs."""
    from . import subtitle_track

    track = subtitle_track.read_track(clip_dir)
    doubts = json.loads((clip_dir / "subs/doubts.json").read_text(encoding="utf-8")) if (clip_dir / "subs/doubts.json").is_file() else []
    numbers = _numbers(doubts, clip_dir)
    clip = clip_view(clip_dir, doubts, numbers, track, linked=linked)
    graph = repo_graph()
    texts = [subtitle_track.plain_text(str(c["text"])) for c in track]
    names = clip_names(graph, texts, clip.context.rows)
    out = []
    table = [k for k in sorted(clip.context.answered) if k in clip.disagreeing]
    if table:
        out.append("回应位置且各来源写法不一（材料见「回应语境」）：" + "，".join(
            f"第{k + 1}句（接" + (f"第{k}句对方的话" if clip.context.answered[k]["kind"] == "other"
                               else f"第{clip.context.answered[k]['read_in'][-1] + 1}句念的{'SC' if clip.context.answered[k]['kind'] == 'sc' else '弹幕'}") + "）"
            for k in table))
    for k in table:
        missing = echo_mismatch(clip.context.answered[k]["text"], texts[k], clip.readings[k][1:], names)
        if missing:
            out.append(f"高亮 第{k + 1}句：被回应句里的「{'」「'.join(missing)}」不在定稿里，而各来源在这一格近音或丢尾")
    title = clip_dir / "pkg/title.txt"
    sources = {"标题": title.read_text(encoding="utf-8").strip() if title.is_file() else "", "封面": _cover_text(clip_dir),
               **{f"字幕第{n}句": t for n, t in enumerate(texts, 1)}}
    return out + title_cover_flags(sources, names)


def _cover_text(clip_dir: Path) -> str:
    try:
        lines = json.loads((clip_dir / "title/candidates.json").read_text(encoding="utf-8")).get("cover_lines")
    except (OSError, ValueError, AttributeError):
        return ""
    return "／".join(str(x) for x in lines) if isinstance(lines, list) else ""


def _numbers(doubts: Sequence[Mapping[str, Any]], clip_dir: Path) -> dict[str, list[int]]:
    """{doubt id: final sentence numbers} as stage_package.doubt_numbers reads them (subtitle_track.doubt_finals), from the
    clip directory and the clip's state beside the task's clips."""
    from .srt_text import parse_srt
    from . import subtitle_track

    try:
        state = json.loads((clip_dir.parent.parent / "state" / f"{clip_dir.name}.json").read_text(encoding="utf-8"))
        start_ms = int(state["clip"]["start_ms"])
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    from .lane_rules import primary_asr_srt_path
    bcut = primary_asr_srt_path(clip_dir)
    final = subtitle_track.parse_blocks((clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    return subtitle_track.doubt_finals(doubts, final, parse_srt(bcut.read_text(encoding="utf-8")) if bcut.is_file() else [], start_ms)  # type: ignore[arg-type]
