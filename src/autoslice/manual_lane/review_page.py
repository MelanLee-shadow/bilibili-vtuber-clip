"""Unified lightweight-list HTML review page renderer (Mechanism 1).

Serves all three list-review modes from a single authoritative frontend template
(``assets/manual_lane/unified_review_page.html``):

- ``speaker``: speaker-label review (2–5 speakers, single_vod / pred.json scores, dual/non-voice/split shortcuts)
- ``doubts``: stage-3 word-doubt listening queue (muted ``preload="none"``, zero auto-playback, ``listen-queue-v1``)
- ``combined``: speaker rows enriched with inline word-doubt candidates, readings, and danmaku clues

Optionally lights up a top multi-track switcher whenever ``tracks`` contains more than one audio track.
Pure Python standard library only.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "assets" / "manual_lane" / "unified_review_page.html"

CUES_PLACEHOLDER = "__CUES_JSON__"
MODE_PLACEHOLDER = "__PAGE_MODE__"
VERSION_PLACEHOLDER = "__DATA_VERSION__"
TITLE_PLACEHOLDER = "__PAGE_TITLE__"
STATIC_CONTENT_PLACEHOLDER = "__STATIC_CONTENT__"
AUDIO_SLOT_PLACEHOLDER = "__AUDIO_SLOT__"

ReviewMode = Literal["speaker", "doubts", "combined"]
VALID_MODES: tuple[ReviewMode, ...] = ("speaker", "doubts", "combined")

_AUDIO_TAG_RE = re.compile(r"<audio\b[^>]*>", re.IGNORECASE)
_BAD_PRELOAD_RE = re.compile(r"""preload\s*=\s*["'](?:auto|metadata)["']""", re.IGNORECASE)


class TrackSpec(TypedDict):
    """One selectable audio track in the top switcher bar."""

    id: str
    label: str
    dir: NotRequired[str]
    src: NotRequired[str]
    files: NotRequired[dict[str, str]]


class ReviewCandidate(TypedDict):
    text: str
    sources: list[str]
    label: NotRequired[str]


class ReviewContextLine(TypedDict):
    cue_id: int
    start_s: float
    text: str
    target: bool


class ReviewDoubtItem(TypedDict):
    key: str
    cid: str
    doubt_id: str
    cue_id: int
    start_s: float
    end_s: float
    current: str
    abs_start_ms: int
    abs_end_ms: int
    reason_key: str
    cpa_state: str
    cpa_text: str | None
    readings: dict[str, str]
    burned: str
    candidates: list[ReviewCandidate]
    context: list[ReviewContextLine]
    danmaku: list[str]
    audio_file: str
    audio_start_s: float
    audio_dur_s: float


class ReviewQuestion(TypedDict):
    q: int
    title: str
    start_ms: int
    end_ms: int


class ReviewCue(TypedDict):
    id: str
    q: int
    seg: str
    seg_start_ms: int
    seg_end_ms: int
    start_ms: int
    end_ms: int
    text: str
    speaker: str
    conf: str
    in_cut: bool
    role: str
    basis: str
    vp: dict[str, float]
    todo: bool
    维护者: NotRequired[bool]
    v1_label: NotRequired[str]
    doubt_id: NotRequired[str]
    reason_key: NotRequired[str]
    cpa_state: NotRequired[str]
    candidates: NotRequired[list[ReviewCandidate]]
    readings: NotRequired[dict[str, str]]
    danmaku: NotRequired[list[str]]


class ReviewPayload(TypedDict):
    version: str
    mode: NotRequired[ReviewMode]
    replaced_qs: NotRequired[list[int]]
    audio_dir: NotRequired[str]
    built_at: NotRequired[str]
    generated_at: NotRequired[str]
    source: NotRequired[str]
    title: NotRequired[str]
    people: NotRequired[list[str]]
    short: NotRequired[dict[str, str]]
    storage_key: NotRequired[str]
    owner_badge: NotRequired[str]
    tracks: NotRequired[list[TrackSpec]]
    questions: NotRequired[list[ReviewQuestion]]
    cues: NotRequired[list[ReviewCue]]


def _esc(value: str | int | float) -> str:
    return html.escape(str(value), quote=True)


def _fmt_ts(seconds: float) -> str:
    total_ms = max(0, round(seconds * 1000))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    sec = total_s % 60
    total_m = total_s // 60
    minute = total_m % 60
    hour = total_m // 60
    return f"{hour:02d}:{minute:02d}:{sec:02d}.{ms:03d}" if hour else f"{minute:02d}:{sec:02d}.{ms:03d}"


def json_for_script(payload: ReviewPayload) -> str:
    """Serialize JSON safely for embedding inside a ``<script type="application/json">`` element."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("</", "<\\/")
        .replace("<!--", "<\\!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def detect_mode(payload: ReviewPayload) -> ReviewMode:
    """Resolve the active mode from explicit ``mode`` or payload shape."""
    explicit = payload.get("mode")
    if explicit is not None:
        if explicit not in VALID_MODES:
            raise ValueError(f"Unsupported review page mode: {explicit!r}")
        return explicit
    cues = payload.get("cues") or []
    if any(c.get("candidates") or c.get("readings") or c.get("danmaku") for c in cues):
        return "combined"
    return "speaker"


def render_doubt_card(index: int, item: ReviewDoubtItem, *, audio_dir: str = "audio") -> str:
    """Render one static word-doubt card (muted ``preload="none"`` audio + candidate radios)."""
    ctx_lines = "".join(
        f'<div class="{"t" if c["target"] else ""}">{_fmt_ts(c["start_s"])} {_esc(c["text"])}</div>'
        for c in item["context"]
    )
    reads = "".join(
        f"<li>{_esc(src)}：{_esc(txt)}</li>" for src, txt in item["readings"].items()
    )
    radios: list[str] = []
    for n, cand in enumerate(item["candidates"]):
        tag = f"<b>{_esc(cand['label'])}</b> " if cand.get("label") else ""
        srcs = _esc("、".join(cand["sources"]))
        radios.append(
            f'<label><input type="radio" name="c{index}" value="{n}" data-text="{_esc(cand["text"])}"> '
            f'{tag}{_esc(cand["text"])} <span class="muted">（{srcs}）</span></label>'
        )
    radios.append(
        f'<label><input type="radio" name="c{index}" value="custom"> 手填：'
        '<input type="text" class="custom"></label>'
    )
    burned = item.get("burned", item["current"])
    cur_html = f'<div class="cur">现稿：<b>{_esc(burned)}</b>'
    if burned != item["current"]:
        cur_html += f' <span class="muted">（判定前：{_esc(item["current"])}）</span>'
    cur_html += "</div>\n"
    danmaku = ""
    if item["danmaku"]:
        danmaku = f'<div class="muted">弹幕线索：{_esc(" / ".join(item["danmaku"]))}</div>'
    clean_dir = audio_dir.rstrip("/")
    audio_src = f"{clean_dir}/{item['audio_file']}" if clean_dir else item["audio_file"]
    return (
        f'<article class="q" data-cid="{_esc(item["cid"])}" data-doubt="{_esc(item["doubt_id"])}" '
        f'data-cue="{item["cue_id"]}" data-abs-start="{item["abs_start_ms"]}" '
        f'data-abs-end="{item["abs_end_ms"]}" data-current="{_esc(item["current"])}" '
        f'data-audio-file="{_esc(item["audio_file"])}">\n'
        f'<h2>{index}. {_esc(item["cid"])} · {_esc(item["doubt_id"])} · 识别稿第 {item["cue_id"]} 句 '
        f'<span class="muted">{_fmt_ts(item["start_s"])}–{_fmt_ts(item["end_s"])} · '
        f'{_esc(item["reason_key"])} · CPA：{_esc(item["cpa_state"])}</span></h2>\n'
        f"{cur_html}"
        f'<audio controls muted preload="none" src="{_esc(audio_src)}"></audio>\n'
        f'<div class="ctx">{ctx_lines}</div>\n'
        f'<div class="muted">各来源读法</div><ul class="rd">{reads}</ul>\n'
        f"{danmaku}\n"
        f'<fieldset><legend>候选写法（选一个，或手填）</legend>{"".join(radios)}</fieldset>\n'
        '<label>备注 <input type="text" class="note"></label>\n'
        "</article>\n"
    )


def assert_page_invariants(page_html: str, *, mode: ReviewMode) -> int:
    """Mechanically enforce preload="none", zero auto-playback, and muted audio in doubts mode."""
    if _BAD_PRELOAD_RE.search(page_html):
        raise AssertionError("Rendered review page contains forbidden preload=auto/metadata")
    if "autoplay" in page_html.lower():
        raise AssertionError("Rendered review page contains forbidden autoplay keyword")
    if ".play(" in page_html or "new Audio" in page_html:
        raise AssertionError("Rendered review page contains forbidden direct playback call")
    audio_tags = _AUDIO_TAG_RE.findall(page_html)
    for tag in audio_tags:
        if 'preload="none"' not in tag:
            raise AssertionError(f"Audio tag missing preload='none': {tag}")
        if mode == "doubts" and "muted" not in tag:
            raise AssertionError(f"Doubts-mode audio tag missing muted: {tag}")
    return len(audio_tags)


def _render_template(
    *,
    mode: ReviewMode,
    version: str,
    title: str,
    payload: ReviewPayload,
    static_content: str,
    audio_slot: str,
    template_path: Path = TEMPLATE,
) -> str:
    tpl = template_path.read_text(encoding="utf-8")
    for placeholder in (
        MODE_PLACEHOLDER,
        VERSION_PLACEHOLDER,
        CUES_PLACEHOLDER,
        STATIC_CONTENT_PLACEHOLDER,
        AUDIO_SLOT_PLACEHOLDER,
    ):
        if tpl.count(placeholder) != 1:
            raise AssertionError(f"Template {template_path} must contain exactly one {placeholder}")
    page_html = (
        tpl.replace(MODE_PLACEHOLDER, _esc(mode))
        .replace(VERSION_PLACEHOLDER, _esc(version))
        .replace(TITLE_PLACEHOLDER, _esc(title))
        .replace(STATIC_CONTENT_PLACEHOLDER, static_content)
        .replace(AUDIO_SLOT_PLACEHOLDER, audio_slot)
        .replace(CUES_PLACEHOLDER, json_for_script(payload))
    )
    assert_page_invariants(page_html, mode=mode)
    return page_html


def render_review_page(payload: ReviewPayload, *, template_path: Path = TEMPLATE) -> str:
    """Render a speaker-label or combined review page using the unified template."""
    mode = detect_mode(payload)
    if mode == "doubts":
        raise ValueError("Use render_doubts_page() to render standalone doubts-queue pages")
    enriched: ReviewPayload = payload.copy()
    enriched["mode"] = mode
    title = str(enriched.get("title") or ("联合听音审校" if mode == "combined" else "说话人听音标注"))
    version = str(enriched.get("version") or "")
    return _render_template(
        mode=mode,
        version=version,
        title=title,
        payload=enriched,
        static_content="",
        audio_slot='<audio id="aud" preload="none"></audio>',
        template_path=template_path,
    )


def render_doubts_page(
    items: Sequence[ReviewDoubtItem],
    *,
    generated_at: str,
    version: str = "listen-queue-v1",
    title: str = "亲听疑点队列（UNRESOLVED 且影响意思；另加显式指定的句）",
    audio_dir: str = "audio",
    tracks: Sequence[TrackSpec] = (),
    template_path: Path = TEMPLATE,
) -> str:
    """Render a stage-3 word-doubt listening queue using the unified template."""
    cards = "".join(render_doubt_card(i, it, audio_dir=audio_dir) for i, it in enumerate(items, 1))
    payload: ReviewPayload = {
        "mode": "doubts",
        "version": version,
        "title": title,
        "generated_at": generated_at,
        "audio_dir": audio_dir,
        "storage_key": "manual-lane-listen-queue-v1",
    }
    if tracks:
        payload["tracks"] = list(tracks)
    return _render_template(
        mode="doubts",
        version=version,
        title=title,
        payload=payload,
        static_content=cards,
        audio_slot="",
        template_path=template_path,
    )


def attach_cue_doubts(
    cues: Sequence[ReviewCue],
    doubts_by_cue_id: Mapping[int, ReviewDoubtItem],
) -> list[ReviewCue]:
    """Return a copy of speaker cues enriched with inline word-doubt candidates for combined mode."""
    out: list[ReviewCue] = []
    for cue in cues:
        row: ReviewCue = cue.copy()
        tail = cue["id"].rpartition(":")[2]
        if tail.isdigit():
            item = doubts_by_cue_id.get(int(tail))
            if item is not None:
                row["doubt_id"] = item["doubt_id"]
                row["reason_key"] = item["reason_key"]
                row["cpa_state"] = item["cpa_state"]
                row["candidates"] = list(item["candidates"])
                row["readings"] = dict(item["readings"])
                row["danmaku"] = list(item["danmaku"])
                row["todo"] = True
        out.append(row)
    return out
