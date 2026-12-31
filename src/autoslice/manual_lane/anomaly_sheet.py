"""The anomaly sheet: how this clip differs from a normal one, computed from the finished subtitles alone (no model).

Why (owner, on 426670: the whole clip had one line in a non-host colour, a single 「嗯」, and neither the step-9
review nor the admin's own read noticed): a reviewer who reads a per-line list of suspect points and a checklist of
requirements only finds what was listed.  A person reading the clip also notices what nobody asked about.  The sheet is
that second reading, made mechanical and put first.

One rule, over every attribute (`ATTRIBUTES`, one row each; a new attribute is a new row, never a new rule):
  * an attribute gives each cue a label (a category, or `高`/`低`/`常` against the clip's own robust fences for a number);
  * the label is an *isolated minority* when it is on at most MAX_ISOLATED cues while one other label holds at least
    BULK_SHARE of a clip of MIN_CUES cues or more.  Things that are normally absent or present in bulk, shown once or
    twice, are the sheet's marks: a second subtitle colour, a second speaker, another script, another style, a line far
    longer or shorter than the rest, an outlier density, a line said twice.  The rule never looks at what a line says.
  * "normal" is the clips that went online and that nobody changed afterwards (assets/manual_lane/anomaly_norms.v1.json,
    built by `build_norms` from the publication evidence minus review_findings.jsonl), by clip kind.  The norm only
    adds how common the same mark is among them (a mark most normal clips also have is listed, not headlined) and the
    usual range of a number.  A kind with fewer than MIN_NORM_CLIPS clips in the norm says so and compares the clip with
    itself only: the rule above needs no norm.

Speaker composition is shown beside it (lines, seconds and longest run of non-host speech; `speaker/presence.json` of the
speaker step, when there is one, is quoted line by line: whether someone else is there is that step's to say, not this
module's).  The sheet blocks nothing and decides no text: it is material for a reader (step 9's review, the admin's page).

  python -m src.autoslice.manual_lane.anomaly_sheet CLIP_DIR [--kind talk|collab|watching|song] [--state STATE.json] [--json]
  python -m src.autoslice.manual_lane.anomaly_sheet --build-norms [EVIDENCE_ROOT]   (rewrites the norm asset)
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import answer_context, subtitle_track
from .layout import REPO_ROOT

NORMS = REPO_ROOT / "assets/manual_lane/anomaly_norms.v1.json"
NORMS_SCHEMA = "manual-lane-anomaly-norms.v1"
MAX_ISOLATED = 2        # "once or twice"
MIN_CUES = 12           # below this nothing is bulk
BULK_SHARE = 0.75       # the one label that is the bulk of the clip
FENCE_K = 3.0           # a number is high/low beyond this many (floored) IQRs of the clip's own log values
MIN_IQR = 0.4
MIN_NORM_CLIPS = 8      # a kind with fewer clips in the norm is not compared with it
COMMON = 0.3            # a mark that this share of the normal clips also has is listed, not headlined
NONHOST_THIN = 0.05     # non-host share of the lines below this is "few" (U710)
KINDS = {"talk": "单人谈话", "collab": "联动", "watching": "看视频", "song": "歌切"}
SPEAKER_KEPT = {"collab", "watching"}   # kinds that normally carry other voices
PRESENCE = "speaker/presence.json"
OUT_NAME = "ANOMALY.md"


@dataclass(frozen=True)
class Cue:
    n: int                      # final.srt number
    start: float
    end: float
    text: str
    speaker: str | None
    style: str | None = None    # the ASS style (and override tags) the cue is burned in; None without an ASS


@dataclass(frozen=True)
class Attribute:
    name: str
    label: str                                   # what it is, for the reader
    value: Callable[[Cue, Sequence[Cue]], Any]   # a category (str), a number (float) or None (not defined for this cue)
    numeric: bool = False
    sides: tuple[str, ...] = ("高", "低")        # which tails of a number can be a minority


_SCRIPT_RANGES = (("han", 0x3400, 0x9FFF), ("kana", 0x3040, 0x30FF), ("kana", 0x31F0, 0x31FF), ("hangul", 0xAC00, 0xD7AF),
                  ("cyrillic", 0x0400, 0x04FF), ("latin", 0x41, 0x24F))
_SCRIPT_NAME = {"han": "汉字", "kana": "假名", "hangul": "谚文", "cyrillic": "西里尔", "latin": "拉丁字母", "other": "其他文字"}
_KEY_DROP = re.compile(r"[\W_]+", re.UNICODE)



def _script_of(ch: str) -> str | None:
    if not ch.isalpha():
        return None
    o = ord(ch)
    return next((name for name, lo, hi in _SCRIPT_RANGES if lo <= o <= hi), "other")


def script_signature(text: str) -> str:
    """The script(s) a line is written in: those holding at least half of its letters (`汉字`, `假名`, `拉丁字母`), or the
    two largest when none does (`汉字+拉丁字母`)."""
    count = Counter(s for ch in text if (s := _script_of(ch)))
    total = sum(count.values())
    if not total:
        return "无字母"
    main = [s for s, k in count.most_common() if k / total >= 0.5] or [s for s, _ in count.most_common(2)]
    return "+".join(_SCRIPT_NAME[s] for s in sorted(main))


def _flat(text: str) -> str:
    return _KEY_DROP.sub("", text)


def _repeat(cue: Cue, cues: Sequence[Cue]) -> str | None:
    key = _flat(cue.text)
    return None if not key else ("重复" if sum(_flat(c.text) == key for c in cues) > 1 else "唯一")


def _chars(cue: Cue) -> int:
    return len(_flat(cue.text))


def _gap(cue: Cue, cues: Sequence[Cue]) -> float | None:
    return None if cue.n == 1 else max(0.0, cue.start - cues[cue.n - 2].end)


ATTRIBUTES: tuple[Attribute, ...] = (
    Attribute("speaker", "说话人标签（成片里的字幕颜色按它分）",
              lambda c, a: (c.speaker or "（无标签）") if any(x.speaker for x in a) else None),
    Attribute("style", "烧录样式（ASS 样式与句内覆盖标签）", lambda c, _a: c.style),
    Attribute("script", "文字种类（汉字、假名、拉丁字母…）", lambda c, _a: script_signature(c.text)),
    Attribute("repeat", "整句在片里出现不止一次", _repeat),
    Attribute("duration", "字幕时长（秒）", lambda c, _a: max(c.end - c.start, 0.01), numeric=True),
    Attribute("chars", "字数", lambda c, _a: _chars(c) or None, numeric=True),
    Attribute("density", "字数密度（字/秒）", lambda c, _a: _chars(c) / max(c.end - c.start, 0.05) if _chars(c) else None, numeric=True),
    Attribute("gap", "与上一句的间隔（秒）", lambda c, a: (g + 0.05) if (g := _gap(c, a)) is not None else None, numeric=True, sides=("高",)),
)
BY_NAME = {a.name: a for a in ATTRIBUTES}


def _fences(values: Sequence[float]) -> tuple[float, float]:
    logs = sorted(math.log(v) for v in values)
    q1, _, q3 = statistics.quantiles(logs, n=4, method="inclusive")
    iqr = max(q3 - q1, MIN_IQR)
    return math.exp(q1 - FENCE_K * iqr), math.exp(q3 + FENCE_K * iqr)


def labels_of(attr: Attribute, cues: Sequence[Cue]) -> list[str | None]:
    """The label of every cue under one attribute (None: not defined for the cue)."""
    raw = [attr.value(c, cues) for c in cues]
    if not attr.numeric:
        return [None if v is None else str(v) for v in raw]
    nums = [float(v) for v in raw if v is not None and v > 0]
    if len(nums) < MIN_CUES:
        return [None if v is None else "常" for v in raw]
    lo, hi = _fences(nums)
    return [None if v is None else ("高" if v > hi and "高" in attr.sides else "低" if v < lo and "低" in attr.sides else "常") for v in raw]


@dataclass
class Mark:
    attr: str
    label: str
    cues: list[int]
    bulk: str
    bulk_share: float
    norm_rate: float | None = None      # share of the normal clips of this kind that have an isolated minority on this attribute
    norm_clips: int = 0
    norm_range: tuple[float, float] | None = None


def isolated(attr: Attribute, cues: Sequence[Cue]) -> list[Mark]:
    """THE rule: labels of this attribute that sit on at most MAX_ISOLATED cues while another label is the bulk."""
    labels = labels_of(attr, cues)
    defined = [(c.n, v) for c, v in zip(cues, labels, strict=True) if v is not None]
    if len(defined) < MIN_CUES:
        return []
    count = Counter(v for _, v in defined)
    bulk, bulk_n = count.most_common(1)[0]
    if bulk_n / len(defined) < BULK_SHARE:
        return []
    return [Mark(attr.name, v, [n for n, x in defined if x == v], bulk, bulk_n / len(defined))
            for v, k in sorted(count.items()) if v != bulk and k <= MAX_ISOLATED]


def all_marks(cues: Sequence[Cue]) -> list[Mark]:
    defined = [a for a in ATTRIBUTES if any(a.value(c, cues) is not None for c in cues)]
    return [m for a in defined for m in isolated(a, cues)]


# ----------------------------------------------------------------------------------------------------------------- cues

def _overlap(a: tuple[float, float], b: tuple[float, float]) -> float:
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0]))


_ASS_TIME = re.compile(r"(\d+):(\d\d):(\d\d)[.:](\d\d)")


def _ass_seconds(text: str) -> float:
    h, m, s, cs = (int(x) for x in _ASS_TIME.fullmatch(text.strip()).groups())    # type: ignore[union-attr]
    return h * 3600 + m * 60 + s + cs / 100


def ass_styles(path: Path) -> list[tuple[float, float, str]]:
    """(start, end, style) of every Dialogue of an ASS file; override tags other than line breaks are part of the style."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("Dialogue:"):
            continue
        f = line[len("Dialogue:"):].split(",", 9)
        tags = "+覆盖标签" if re.search(r"\{\\(?!N)", f[9]) else ""
        out.append((_ass_seconds(f[1]), _ass_seconds(f[2]), f[3].strip() + tags))
    return out


def clip_ass(clip_dir: Path) -> Path | None:
    return next((p for p in (clip_dir / "pkg/final.ass", clip_dir / "burn/final.ass") if p.is_file()), None)


def read_cues(clip_dir: Path, *, ass: Path | None = None) -> list[Cue]:
    """The finished cue list with the speaker of speaker.srt and, when an ASS is there, each cue's burned style (the
    Dialogue that overlaps it most; none overlapping: no style for that cue)."""
    track = subtitle_track.read_track(clip_dir)
    styles = ass_styles(ass) if ass is not None else []
    cues = []
    for n, t in enumerate(track, 1):
        span = (float(t["start_s"]), float(t["end_s"]))
        best = max(styles, key=lambda s: _overlap(span, (s[0], s[1])), default=None)
        style = best[2] if best is not None and _overlap(span, (best[0], best[1])) > 0 else None
        cues.append(Cue(n, span[0], span[1], str(t["text"]), t.get("speaker"), style))
    return cues


# ------------------------------------------------------------------------------------------------------------- norms

def load_norms(path: Path = NORMS) -> dict[str, Any]:
    """The norm asset, or {} (the public export has none: the sheet then compares every clip with itself and says so)."""
    if not path.is_file():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("schema") != NORMS_SCHEMA:
        raise ValueError(f"{path}: schema must be {NORMS_SCHEMA}")
    return doc


def _norm_of(norms: Mapping[str, Any], kind: str) -> Mapping[str, Any]:
    return (norms.get("kinds") or {}).get(kind) or {}


def attach_norm(marks: list[Mark], norm: Mapping[str, Any]) -> None:
    for m in marks:
        row = (norm.get("attrs") or {}).get(m.attr) or {}
        m.norm_clips = row.get("clips", 0)
        if m.norm_clips >= MIN_NORM_CLIPS:
            m.norm_rate = row["rate"]
            m.norm_range = tuple(row["range"]) if row.get("range") else None     # type: ignore[assignment]


def norm_row(cues: Sequence[Cue]) -> dict[str, dict[str, Any]]:
    """What one normal clip adds to the norm: per defined attribute, whether it has an isolated minority and its numbers."""
    row: dict[str, dict[str, Any]] = {}
    for a in ATTRIBUTES:
        if all(a.value(c, cues) is None for c in cues):
            continue
        nums = [float(v) for c in cues if (v := a.value(c, cues)) is not None] if a.numeric else []
        row[a.name] = {"isolated": bool(isolated(a, cues)), "values": nums}
    return row


def build_norm(rows: Sequence[Mapping[str, Mapping[str, Any]]]) -> dict[str, Any]:
    """The norm of one kind from its clips' `norm_row`s."""
    attrs: dict[str, Any] = {}
    for a in ATTRIBUTES:
        have = [r[a.name] for r in rows if a.name in r]
        if not have:
            continue
        item: dict[str, Any] = {"clips": len(have), "rate": round(sum(h["isolated"] for h in have) / len(have), 3)}
        pooled = sorted(v for h in have for v in h["values"] if v > 0)
        if len(pooled) >= 20:
            item["range"] = [round(pooled[int(0.05 * (len(pooled) - 1))], 2), round(pooled[int(0.95 * (len(pooled) - 1))], 2)]
        attrs[a.name] = item
    return {"clips": len(rows), "attrs": attrs}


# --------------------------------------------------------------------------------------------------------- composition

@dataclass
class Composition:
    host: str
    lines: int
    host_lines: int
    nonhost_lines: int
    nonhost_seconds: float
    longest_run_lines: int
    longest_run_seconds: float
    first_nonhost: list[int] = field(default_factory=list)


def composition(cues: Sequence[Cue], host: str) -> Composition:
    other = [c for c in cues if c.speaker and c.speaker != host]
    best_n, best_s, run = 0, 0.0, []
    for c in [*cues, None]:
        if c is not None and c.speaker and c.speaker != host:
            run.append(c)
            continue
        if run and (len(run), run[-1].end - run[0].start) > (best_n, best_s):
            best_n, best_s = len(run), run[-1].end - run[0].start
        run = []
    return Composition(host, len(cues), sum(c.speaker == host for c in cues), len(other), sum(c.end - c.start for c in other), best_n, best_s, [c.n for c in other][:12])


def composition_marks(comp: Composition, kind: str) -> list[str]:
    """What the counts say for this kind of clip (the speaker step's own judgement is `presence.json`, not this)."""
    if comp.nonhost_lines and comp.host_lines / comp.lines < NONHOST_THIN:
        return [f"{comp.host}自己的话只有 {comp.host_lines} 句（占 {comp.host_lines / comp.lines:.1%}），其余都是别人：这是{comp.host}的片，"
                f"核对她的话是不是被成批标给了别人"]
    if comp.host_lines and not comp.nonhost_lines and kind in SPEAKER_KEPT:
        return [f"{KINDS[kind]}片，{comp.lines} 句里没有一句非主播的话：这类片通常有他人的声音，整片一个人说话要核对是不是他声都被并给了主播"]
    if 0 < comp.nonhost_lines and comp.nonhost_lines / max(comp.lines, 1) < NONHOST_THIN and kind in SPEAKER_KEPT | {"talk"}:
        return [f"非主播的话只有 {comp.nonhost_lines} 句（占 {comp.nonhost_lines / comp.lines:.1%}）：他声偏少，核对这些句是真有他人，"
                f"以及片里别处有没有他人的话被并给了主播"]
    return []


def read_presence(clip_dir: Path) -> tuple[dict[str, Any] | None, str]:
    """(speaker/presence.json, "") or (None, why not).  An unreadable file is said in the sheet, never skipped."""
    path = clip_dir / PRESENCE
    if not path.is_file():
        return None, ""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or not isinstance(doc.get("reverted", []), list):
            raise ValueError("not an object with a reverted list")
        return doc, ""
    except (OSError, ValueError) as exc:
        return None, f"{PRESENCE} 存在但读不了（{type(exc).__name__}：{exc}），说话人步骤的存在性结论没有进这张表"


# ------------------------------------------------------------------------------------------------------------ the sheet

def _t(sec: float) -> str:
    return f"{int(sec // 60):02d}:{sec % 60:04.1f}"


def _cue_line(cues: Sequence[Cue], n: int, *, speaker: bool) -> str:
    c = cues[n - 1]
    who = f"[{c.speaker}] " if speaker and c.speaker else ""
    return f"第 {c.n} 句 {_t(c.start)}–{_t(c.end)} {who}「{c.text.replace(chr(10), ' ')}」"


def kind_of(clip_dir: Path, *, linked: bool, song: bool = False) -> str:
    """The clip's kind for the norms: song, watching a video (step 4 took the other voices for a video), collab, or talk."""
    from .collab_guests import _watched_video

    return "song" if song else "watching" if _watched_video(clip_dir) else "collab" if linked else "talk"


def _read_persons_piece_spans(clip_dir: Path) -> list[Mapping[str, Any]]:
    path = clip_dir / "burn/speaker.persons.json"
    if not path.is_file():
        return []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    spans = doc.get("piece_spans") if isinstance(doc, Mapping) else None
    return [s for s in spans if isinstance(s, Mapping)] if isinstance(spans, list) else []


def _kind_label(
    kind: str,
    presence: Mapping[str, Any] | None,
    *,
    persons_piece_spans: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    if kind != "talk":
        return KINDS.get(kind, kind)
    regimes: list[str] = []
    if isinstance(presence, Mapping):
        segs = presence.get("segments")
        if isinstance(segs, list) and segs:
            regimes = [str(s.get("regime") or "") for s in segs if isinstance(s, Mapping) and s.get("regime")]
        elif presence.get("regime"):
            regimes = [str(presence["regime"])]
    if not regimes and persons_piece_spans:
        regimes = [str(s.get("regime") or "") for s in persons_piece_spans if isinstance(s, Mapping) and s.get("regime")]
    if "LIVE_CALLIN" in regimes:
        return "观众连麦" if all(r == "LIVE_CALLIN" for r in regimes) else "单人谈话 / 观众连麦"
    return KINDS.get(kind, kind)


def compute(clip_dir: Path, kind: str, *, host: str | None = None, norms: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The whole sheet as data: one definition for the review materials, pkg/ANOMALY.md and the admin's command."""
    from .speaker_v8 import HOST

    host = host or HOST
    cues = read_cues(clip_dir, ass=clip_ass(clip_dir))
    norm = _norm_of(load_norms() if norms is None else norms, kind)
    marks = all_marks(cues)
    enough = norm.get("clips", 0) >= MIN_NORM_CLIPS
    attach_norm(marks, norm)
    comp = composition(cues, host)
    presence, presence_problem = read_presence(clip_dir)
    kind_label = _kind_label(kind, presence, persons_piece_spans=_read_persons_piece_spans(clip_dir))
    return {"kind": kind, "kind_label": kind_label, "cues": cues, "marks": marks, "composition": comp, "norm_clips": norm.get("clips", 0), "norm_enough": enough,
            "presence": presence, "presence_problem": presence_problem, "composition_marks": composition_marks(comp, kind),
            "styles": any(c.style for c in cues)}


def headline(marks: Sequence[Mark]) -> list[Mark]:
    """The marks that normal clips of the kind rarely have (or whose commonness is unknown), rarest first."""
    return sorted((m for m in marks if m.norm_rate is None or m.norm_rate < COMMON), key=lambda m: (m.norm_rate or 0.0, len(m.cues)))


def _mark_text(m: Mark, cues: Sequence[Cue], *, speaker: bool) -> str:
    a = BY_NAME[m.attr]
    where = "；".join(_cue_line(cues, n, speaker=speaker and m.attr != "speaker") for n in m.cues)
    what = (f"只有 {len(m.cues)} 句是「{m.label}」" if not a.numeric else f"只有 {len(m.cues)} 句{a.label}{m.label}于本片其余句")
    rest = f"（其余几乎都是「{m.bulk}」，占 {m.bulk_share:.0%}）" if not a.numeric else f"（本片 {m.bulk_share:.0%} 的句子在常态范围）"
    norm = (f"；同类常态里这一项只有 {m.norm_clips} 片有数据（少于 {MIN_NORM_CLIPS}），只和本片自身比" if m.norm_rate is None
            else f"；同类常态 {m.norm_clips} 片里 {m.norm_rate:.0%} 也有这种孤例"
            + (f"，常态范围 {m.norm_range[0]}–{m.norm_range[1]}" if m.norm_range else ""))
    return f"- 【{a.label}】{what}{rest}{norm}\n    {where}"


def render(sheet: Mapping[str, Any]) -> str:
    """The sheet as the reader sees it (Markdown, no heading: the consumers add their own)."""
    cues: Sequence[Cue] = sheet["cues"]
    kind, comp = sheet["kind"], sheet["composition"]
    kind_label = sheet.get("kind_label") or _kind_label(kind, sheet.get("presence"))
    labelled = any(c.speaker for c in cues)
    out = [f"片型：{kind_label}；{len(cues)} 句。"
           + (f"常态样本：同型 {sheet['norm_clips']} 片。" if sheet["norm_enough"] else
              f"常态样本：同型只有 {sheet['norm_clips']} 片（少于 {MIN_NORM_CLIPS}），下面只和本片自己比，不和同类常态比。")]
    if not sheet["styles"]:
        out.append("没有烧录的 ASS，样式一项没有算。")
    if len(cues) < MIN_CUES:
        out.append(f"本片只有 {len(cues)} 句，少于 {MIN_CUES}，孤例一项没有算（太短，谈不上多数）。")
    out.append("\n### 说话人构成")
    out.append(f"非{comp.host}的话：{comp.nonhost_lines} 句，共 {comp.nonhost_seconds:.1f} 秒，最长连续一段 {comp.longest_run_lines} 句"
               f"（{comp.longest_run_seconds:.1f} 秒）。" if labelled else "字幕没有说话人标签（没有 speaker.srt），说话人构成没有算。")
    out.extend(f"- 注意：{t}" for t in sheet["composition_marks"])
    presence = sheet["presence"]
    if sheet["presence_problem"]:
        out.append(f"- 注意：{sheet['presence_problem']}")
    if presence is not None:
        out.append(f"说话人步骤的存在性结论（{PRESENCE}）：{presence.get('verdict')}；依据：{presence.get('evidence')}；"
                   f"非主播共 {presence.get('nonhost_total_s')} 秒，最长连续 {presence.get('nonhost_longest_run_s')} 秒。")
        reverted = presence["reverted"]
        if reverted:
            out.append(f"该步骤把下面 {len(reverted)} 句改回了主播，**请专门听这几句**，确认它们真是主播而不是被并掉的他声：")
            for r in reverted:
                r = r if isinstance(r, dict) else {"text": r}
                out.append(f"  - 第 {r.get('index')} 句 {r.get('time')}「{r.get('text')}」原标签 {r.get('original_label')}；理由：{r.get('reason')}")
    out.append("\n### 孤例（一种在片里本该没有、或本该成片出现，这里只出现一两次的东西）")
    head = headline(sheet["marks"])
    out.extend(_mark_text(m, cues, speaker=labelled) for m in head)
    if not head:
        out.append("没有。")
    common = [m for m in sheet["marks"] if m not in head]
    if common:
        out.append("\n同类常态片里也常出现的孤例（仅列出）：")
        out.extend(f"- {BY_NAME[m.attr].label}「{m.label}」：{'、'.join(f'第 {n} 句' for n in m.cues)}（常态 {m.norm_rate:.0%} 的片也有）" for m in common)
    return "\n".join(out)


HEADING = ("## 全片异常面（机械算出，先读这一节再对下面的逐项材料）\n"
           "这是这条片和同类常态片相比哪里反常，算法不看句子写了什么，不是要求清单，也不拦任何东西、不替你决定留哪段字。"
           "每一处请回到字幕和上下文判断：是真错，还是本来如此。\n\n")


def review_section(clip_dir: Path, *, linked: bool, host: str | None = None) -> str:
    """The section that opens step 9's materials, and `pkg/ANOMALY.md` beside the package for the admin.  The sheet is
    material and blocks nothing, so a failure to compute it is written into the section, never swallowed."""
    try:
        text = render(compute(clip_dir, kind_of(clip_dir, linked=linked), host=host))
    except Exception as exc:        # noqa: BLE001 - shown to the reader; the review goes on
        return HEADING + f"没有算出来：{type(exc).__name__}：{exc}"
    try:                            # answering sentences whose sources disagree, echo mismatches, title/cover FLAG (answer_context)
        text += "".join("\n" + line for line in answer_context.anomaly_lines(clip_dir, linked=linked))
    except Exception as exc:        # noqa: BLE001 - shown to the reader like the rest of the sheet
        text += f"\n回应位置一项没有算出来：{type(exc).__name__}：{exc}"
    from . import compliance_gate, curse_rule

    curse = curse_rule.anomaly_text(clip_dir)
    comp = compliance_gate.anomaly_compliance_section(clip_dir)
    body = HEADING + text + ("\n" + curse if curse else "") + ("\n" + comp if comp else "")
    pkg = clip_dir / "pkg"
    if pkg.is_dir():
        tmp = pkg / (OUT_NAME + ".tmp")
        tmp.write_text("# " + body.removeprefix("## ") + "\n", encoding="utf-8")
        tmp.replace(pkg / OUT_NAME)
    return body


# ---------------------------------------------------------------------------------------------------- command line

def _state_linked(path: Path | None) -> bool:
    if path is None:
        return False
    session = json.loads(path.read_text(encoding="utf-8")).get("session") or {}
    return len(session.get("participants") or []) >= 2


def _find_state(clip_dir: Path) -> Path | None:
    own = clip_dir / "state.json"
    sibling = clip_dir.parent.parent / "state" / f"{clip_dir.name}.json"
    return next((p for p in (own, sibling) if p.is_file()), None)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("clip_dir", nargs="?", type=Path)
    ap.add_argument("--kind", choices=sorted(KINDS))
    ap.add_argument("--state", type=Path, help="the clip's state json (default: next to the clip dir) for the session's participants")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--build-norms", nargs="?", const=str(REPO_ROOT), metavar="ROOT")
    args = ap.parse_args(argv)
    if args.build_norms:
        from .anomaly_norms import write_norms

        write_norms(Path(args.build_norms))
        return 0
    if args.clip_dir is None:
        ap.error("a clip dir is required")
    clip_dir = args.clip_dir.resolve()
    kind = args.kind or kind_of(clip_dir, linked=_state_linked(args.state or _find_state(clip_dir)))
    sheet = compute(clip_dir, kind)
    if args.json:
        json.dump({"kind": kind, "marks": [m.__dict__ for m in sheet["marks"]], "composition": sheet["composition"].__dict__,
                   "composition_marks": sheet["composition_marks"]}, sys.stdout, ensure_ascii=False, indent=1, default=list)
    else:
        sys.stdout.write(HEADING + render(sheet) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
