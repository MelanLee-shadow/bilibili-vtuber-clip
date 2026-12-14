"""The deterministic half of the title/cover pair contract (60-title, 70-cover; SKILL.md section 5 `题封成对`).

One candidate is one `(title, cover)` pair written by step 6's writer (`cover_mode` in `{"giant", "blocks"}` and
`cover_lines` of 1-3 lines, inherited verbatim by polished variants `polish_of`).  Downstream steps only lay out the
accepted `cover_lines` and send the whole pair back (`cover_rewind`) on any failure; nothing rewrites `cover_lines`
behind the writer's back."""

from __future__ import annotations

from collections.abc import Callable, Mapping, MutableMapping, Sequence
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any
import unicodedata

from src.autoslice.profile.channel_envelope import ENVELOPE_OPENER, parse_talk_title

from . import channel, normalize, writing_canon

if TYPE_CHECKING:
    from .runner import Ctx

RULE = "cover_subset"
STOP = "PAIR_COVER_SUBSET"
CHAT_QUOTE_RULE = "cover_chat_quote"
COVER_MODES = ("giant", "blocks")
REASON = "封面字与标题按字序高度重合（纯删字、只换一两个同义字或两拍倒序照搬）"
NEAR_COPY_MIN_CHARS = 6
NEAR_COPY_NUM = 4          # 4 / 5 = 0.80 ordered-character LCS threshold
NEAR_COPY_DEN = 5
_ATTRIBUTION = re.compile(r"^\s*([^：:]{1,24})[：:]")
_BRACKET_ATTRIBUTION = re.compile(r"^\s*\[([^\[\]]{1,24})\]\s*")
_PREFIX_LIKE = (ENVELOPE_OPENER, "[", "［", "〔", "(", "（")


def _norm_prefix(tag: str) -> str:
    return unicodedata.normalize("NFKC", tag).strip().casefold()


def _chat_attr() -> set[str]:
    fans = _norm_prefix(str(channel.text().get("fans_name") or ""))
    return {"sc", "弹幕", "观众"} | ({fans} if fans else set())


def _known_prefix(tag: str, names: Sequence[str]) -> bool:
    folded = _norm_prefix(tag)
    return tag.strip() in names or folded in {_norm_prefix(n) for n in names if n} or folded in _chat_attr()


def _bare(text: str) -> str:
    """The characters that carry words: NFKC + canonical writings, no punctuation, symbols or space, case folded."""
    normed = unicodedata.normalize("NFKC", writing_canon.canonical_form(text)).casefold()
    return "".join(ch for ch in normed if unicodedata.category(ch)[0] not in "PSZC")


def _without_attribution(line: str, names: Sequence[str]) -> str:
    if (bracket := _BRACKET_ATTRIBUTION.match(line)) and _known_prefix(bracket.group(1), names):
        return line[bracket.end():]
    found = _ATTRIBUTION.match(line)
    return line[found.end():] if found and _known_prefix(found.group(1), names) else line


def _inside(line: str, title: str) -> bool:
    rest = iter(title)
    return all(ch in rest for ch in line)


def _lcs_len(a: str, b: str) -> int:
    dp = [0] * (len(b) + 1)
    for ca in a:
        prev = 0
        for j, cb in enumerate(b, 1):
            cur = dp[j]
            dp[j] = prev + 1 if ca == cb else (dp[j - 1] if dp[j - 1] > dp[j] else dp[j])
            prev = cur
    return dp[-1]


def cover_is_subset(title: str, cover_lines: Sequence[str], names: Sequence[str]) -> bool:
    """Whether every cover line (after attribution, punctuation and canonical proper-name spelling) is a deletion
    subsequence of the title body, OR the whole cover (>=6 word chars) shares >=80% ordered characters with the title
    body, OR every line individually shares >=80% ordered characters with the title body (catching reordered near-copies)."""
    envelope = parse_talk_title(title)
    body = _bare(envelope.body if envelope is not None else title)
    lines = [bare for line in cover_lines if (bare := _bare(_without_attribution(line, names)))]
    if not lines or not body:
        return False
    if all(_inside(line, body) for line in lines):
        return True
    joined = "".join(lines)
    if len(joined) < NEAR_COPY_MIN_CHARS:
        return False
    if _lcs_len(joined, body) * NEAR_COPY_DEN >= len(joined) * NEAR_COPY_NUM:
        return True
    return all(_lcs_len(line, body) * NEAR_COPY_DEN >= len(line) * NEAR_COPY_NUM for line in lines)


def _chat_clauses(text: str) -> str:
    normed = unicodedata.normalize("NFKC", writing_canon.canonical_form(text)).casefold()
    return "".join(" " if unicodedata.category(ch)[0] in "PSZC" else ch for ch in normed)


def _subseq_keeps_negation(raw_needle: str, raw_hay: str) -> bool:
    """Reuse `title_quote_check._take` (single definition of ordered subsequence + clause negation check)."""
    from src.autoslice import title_quote_check as tqc

    needle = _bare(raw_needle)
    clauses = _chat_clauses(raw_hay).strip()
    if not needle or not clauses:
        return False
    _used, at, flipped = tqc._take([{"cue": "1", "text": clauses}], needle)
    return at == len(needle) and not flipped


def cover_chat_quote_problem(
    cover_lines: Sequence[str],
    chat_rows: Sequence[Mapping[str, Any]] | None,
    *,
    cues: Sequence[Mapping[str, Any]] | None = None,
    clip_dir: Path | None = None,
    max_t_s: float | None = None,
) -> str:
    """Deterministic verification for `SC：台词` / `弹幕：台词` cover lines:
    - Fail-closed when `chat_rows` is None or empty and any line uses `SC：` / `弹幕：`;
    - When `cues` is given, only records causally aligned as read-aloud (`row['t_s'] <= cue['start_s']` via
      `chat_window.read_aloud_records`, or sent before a matching cue that reads >=4 equal chars of the record) qualify,
      blocking viewer echo repeats sent after the host spoke;
    - Prefix `SC` (including `ＳＣ`) requires `type == 'sc'`; `弹幕` requires non-SC comment;
    - An unprefixed line immediately following an `SC：`/`弹幕：` line must either continue that same record's words or
      be grounded in the host's own spoken cues (when `cues` is provided)."""
    prefixed_indices: list[tuple[int, str, str, str]] = []
    for i, raw_line in enumerate(cover_lines):
        m = _ATTRIBUTION.match(str(raw_line))
        if not m:
            continue
        tag = _norm_prefix(m.group(1))
        if tag in {"sc", "弹幕"}:
            prefixed_indices.append((i, m.group(1).strip(), tag, str(raw_line)[m.end():]))
    if not prefixed_indices:
        return ""
    if not chat_rows:
        return "本片缺少弹幕/SC原记录，封面不得使用 SC：/弹幕：署名"

    eligible_rows: list[Mapping[str, Any]]
    own_cues_text = ""
    if cues:
        from . import chat_window, read_aloud_copy

        aligned = chat_window.read_aloud_records(clip_dir or Path("."), cues, chat_rows=chat_rows)
        aligned_ids = {id(rec) for rec in aligned.values()}
        eligible_rows = [r for r in chat_rows if id(r) in aligned_ids]
        # Also allow a prior SC/comment (`t_s <= cue.start_s`) that `read_aloud_copy.reading` directly matches on a cue
        for cue in cues:
            c_start = float(str(cue["start_s"]))
            c_txt = str(cue["text"])
            for r in chat_rows:
                if id(r) not in aligned_ids and r.get("type") not in {"gift", "guard"}:
                    from ..text.chat_read_aloud_match import in_chat_time_window, is_screen_clock
                    causal = (in_chat_time_window(r, c_start, float(str(cue["end_s"])), lookback_s=1e9)
                              if is_screen_clock(r) else float(str(r.get("t_s") or 0.0)) <= c_start)
                    if causal and read_aloud_copy.reading(c_txt, str(r.get("text") or "")):
                        aligned_ids.add(id(r))
                        eligible_rows.append(r)
        own_cues_text = " ".join(
            str(c["text"]) for idx, c in enumerate(cues, 1) if idx not in aligned
        )
    else:
        eligible_rows = [
            r for r in chat_rows
            if r.get("type") not in {"gift", "guard"}
            and (max_t_s is None or float(str(r.get("t_s") or 0.0)) <= max_t_s)
        ]

    for i, raw_tag, tag, raw_body in prefixed_indices:
        if not _bare(raw_body):
            return f"封面「{cover_lines[i]}」冒号后没有台词内容"
        want_sc = tag == "sc"
        matched_recs = [
            row for row in eligible_rows
            if (str(row.get("type") or "") == "sc") == want_sc
            and _subseq_keeps_negation(raw_body, str(row.get("text") or ""))
        ]
        if not matched_recs:
            kind_label = "SC（醒目留言）" if want_sc else "普通弹幕"
            return f"封面「{cover_lines[i]}」署为 {raw_tag}，但在本片早于念读句的 {kind_label} 原记录里找不到这句原话子序列"
        # Check any immediately following unprefixed continuation line(s)
        combined = raw_body
        for j in range(i + 1, len(cover_lines)):
            nxt = str(cover_lines[j])
            if _ATTRIBUTION.match(nxt) or _BRACKET_ATTRIBUTION.match(nxt):
                break
            if not _bare(nxt):
                continue
            cand_combined = f"{combined} {nxt}"
            cont_recs = [r for r in matched_recs if _subseq_keeps_negation(cand_combined, str(r.get("text") or ""))]
            if cont_recs:
                matched_recs = cont_recs
                combined = cand_combined
                continue
            if own_cues_text and _subseq_keeps_negation(nxt, own_cues_text):
                continue
            return f"封面续行「{nxt}」既不在同一条 {raw_tag} 原记录里，也不是主播回应原话的子序列"
    return ""


def _clean_str_list(raw: object) -> list[str]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    return [s for x in raw if isinstance(x, str) and (s := x.strip())]


def has_inline_cover(cand: Mapping[str, Any]) -> bool:
    """Whether a generated candidate carries its own non-empty inline `cover_lines`."""
    return not cand.get("prior_accepted") and bool(_clean_str_list(cand.get("cover_lines")))


def cover_unreadable(cand: Mapping[str, Any]) -> bool:
    return (cand.get("cover_blind_read") or {}).get("verdict") == "REJECT"


def cover_blind_why(cand: Mapping[str, Any]) -> str:
    return str((cand.get("cover_blind_read") or {}).get("why") or "")


def every_cover_unreadable(candidates: Sequence[Mapping[str, Any]]) -> bool:
    own = [c for c in candidates if not c.get("prior_accepted") and c["checks"]["ok"]]
    return bool(own) and all(cover_unreadable(c) for c in own)


def blind_rejected(cand: Mapping[str, Any]) -> bool:
    return (cand.get("blind_read") or {}).get("verdict") == "REJECT" or cover_unreadable(cand)


def other_landing(chosen: Mapping[str, Any], round_: Mapping[str, Any]) -> list[str]:
    if has_inline_cover(chosen):
        return []
    recommended = (round_.get("parsed") or {}).get("recommended")
    candidates = round_.get("candidates") or ()
    if not isinstance(recommended, int) or isinstance(recommended, bool) or not 0 <= recommended < len(candidates):
        return []
    written_for, mine = candidates[recommended].get("landing"), chosen.get("landing")
    if not isinstance(written_for, int) or not isinstance(mine, int) or written_for == mine:
        return []
    return [f"封面字是按第 {written_for} 处落点写的，采用的标题落在第 {mine} 处：按标题这一下重写，让封面字和标题说同一件事"]


def cand_cover_mode(cand: Mapping[str, Any]) -> str | None:
    raw = cand.get("cover_mode")
    if isinstance(raw, str) and (mode := raw.strip()) in COVER_MODES:
        return mode
    return None


def cand_cover_lines(cand: Mapping[str, Any], fallback_cover: Sequence[str] = ()) -> list[str]:
    if cand.get("prior_accepted"):
        prior = _clean_str_list(cand.get("prior_cover"))
        return prior if prior else list(fallback_cover)
    inline = _clean_str_list(cand.get("cover_lines"))
    return inline if inline else list(fallback_cover)


def prepare_candidates_cover(
    candidates: Sequence[MutableMapping[str, Any]],
    normalize_lines: Callable[[Sequence[str]], list[str]],
) -> None:
    """Normalize inline `cover_mode` and `cover_lines` on raw candidates before evaluation."""
    for cand in candidates:
        if cand.get("prior_accepted"):
            continue
        mode = cand_cover_mode(cand)
        if mode is not None:
            cand["cover_mode"] = mode
        else:
            cand.pop("cover_mode", None)
        normed: list[str] = []
        if raw_lines := _clean_str_list(cand.get("cover_lines")):
            normed = [s for s in normalize_lines(raw_lines) if s]
            if normed:
                cand["cover_lines"] = normed
            else:
                cand.pop("cover_lines", None)
        else:
            cand.pop("cover_lines", None)
        if len(normed) >= 3 and mode != "blocks":
            cand["cover_mode"] = "blocks"
        elif len(normed) == 1 and mode == "blocks":
            cand["cover_mode"] = "giant"


def detach_inline_cover(cand: MutableMapping[str, Any]) -> None:
    if isinstance(cand.get("cover_lines"), list):
        cand["cover_lines"] = list(cand["cover_lines"])


def inherit_polish_covers(candidates: Sequence[MutableMapping[str, Any]]) -> None:
    """Guarantee every `polish_of` candidate inherits its draft's inline `cover_mode` and `cover_lines`."""
    for cand in candidates:
        src_idx = cand.get("polish_of")
        if isinstance(src_idx, int) and not isinstance(src_idx, bool) and 0 <= src_idx < len(candidates):
            draft = candidates[src_idx]
            for key in ("cover_mode", "cover_lines"):
                if key in draft and key not in cand:
                    val = draft[key]
                    cand[key] = list(val) if isinstance(val, list) else val


def sync_chosen_cover(parsed_answer: MutableMapping[str, Any], chosen: Mapping[str, Any]) -> list[str]:
    """Sync the chosen candidate's inline `cover_lines` and `cover_mode` back to `parsed_answer`."""
    fb = _clean_str_list(parsed_answer.get("cover_lines"))
    lines = cand_cover_lines(chosen, fb)
    mode = cand_cover_mode(chosen)
    if len(lines) >= 3:
        mode = "blocks"
    elif len(lines) == 1 and mode == "blocks":
        mode = "giant"
    parsed_answer["cover_lines"] = list(lines)
    if mode is not None:
        parsed_answer["cover_mode"] = mode
    else:
        parsed_answer.pop("cover_mode", None)
    return list(lines)


def chosen_cover_fields(parsed_answer: Mapping[str, Any], cover_lines: Sequence[str]) -> dict[str, Any]:
    """Top-level cover fields written to `title/candidates.json`."""
    mode = parsed_answer.get("cover_mode")
    out: dict[str, Any] = {"cover_lines": list(cover_lines)}
    if isinstance(mode, str) and mode in COVER_MODES:
        out["cover_mode"] = mode
    return out


def apply(
    cand: dict,
    cover_lines: Sequence[str],
    names: Sequence[str],
    *,
    owned: bool = False,
    chat_rows: Sequence[Mapping[str, Any]] | None = None,
    cues: Sequence[Mapping[str, Any]] | None = None,
    clip_dir: Path | None = None,
    check_chat_quotes: bool = False,
    max_chat_t_s: float | None = None,
) -> None:
    """Fail the candidate's checks when its cover lines are a deletion/near-copy subset of its title, or when
    `check_chat_quotes` (or `chat_rows is not None`) is active and an `SC：台词` / `弹幕：台词` line is unverified."""
    if owned or cand.get("prior_accepted"):
        return
    detach_inline_cover(cand)
    title = str(cand["title"])
    lines = cand_cover_lines(cand, cover_lines)
    if cover_is_subset(title, lines, names):
        checks = cand["checks"]
        if RULE not in checks["failed"]:
            checks["ok"] = False
            checks["failed"].append(RULE)
            checks["reasons"].append(REASON)
            checks["score"] -= 1
    if check_chat_quotes or chat_rows is not None:
        if chat_err := cover_chat_quote_problem(lines, chat_rows, cues=cues, clip_dir=clip_dir, max_t_s=max_chat_t_s):
            checks = cand["checks"]
            if CHAT_QUOTE_RULE not in checks["failed"]:
                checks["ok"] = False
                checks["failed"].append(CHAT_QUOTE_RULE)
                checks["reasons"].append(chat_err)
                checks["score"] -= 1


def apply_for_ctx(cand: dict, cover_lines: Sequence[str], names: Sequence[str], ctx: Any, track: Sequence[Any], *, owned: bool = False) -> None:
    """Production wrapper around `apply`: enforces fail-closed causal `SC：/弹幕：` verification against `danmaku/lines.json`."""
    from . import chat_window

    cdir = getattr(ctx, "clip_dir", None)
    has_chat = isinstance(cdir, Path) and (cdir / "danmaku/lines.json").is_file()
    rows = chat_window.rows(cdir) if has_chat else None
    apply(cand, cover_lines, names, owned=owned, chat_rows=rows, cues=track, clip_dir=cdir, check_chat_quotes=True)


def clip_merged_pairing(ctx: Ctx) -> str:
    path = ctx.clip_dir / "title/candidates.json"
    if not path.is_file():
        return ""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    merged = ((doc.get("understanding") or {}).get("merged") or {}) if isinstance(doc, Mapping) else {}
    return str(merged.get("pairing") or "").strip() if isinstance(merged, Mapping) else ""


def pair_only_failure(judged: object) -> bool:
    if not isinstance(judged, Mapping) or judged.get("overall") != "FAIL":
        return False
    runs = judged.get("runs") or ()
    if runs and sum(1 for r in runs if isinstance(r, Mapping) and r.get("overall") == "PASS") * 2 <= len(runs):
        return False
    pair = judged.get("pair")
    if not (isinstance(pair, Mapping) and pair.get("overall") == "FAIL"):
        return False
    from . import title_authority

    non_pair = (title_authority.QUALITY_ITEM["open"], "最后一个分句「",
                *(f"{v}：" for v in title_authority.QUALITY_BANNED.values()),
                "看不出指谁", "换成别的主播照样成立", "写法判官没有")
    quality = [r for r in (judged.get("quality") or ()) if isinstance(r, Mapping)]
    title_clean = sum(1 for r in quality if not any(m in str(x) for x in (r.get("fail_reasons") or ()) for m in non_pair))
    return not quality or title_clean * 2 > len(quality)


def pair_fail_note(judged: object) -> str:
    return "（标题正文已过关，仅配对封面未过可读性/新意分工：可保留该标题正文，重配围绕同一事件、带具体原话或看点的封面字）" if pair_only_failure(judged) else ""


def iter_round_tries(candidates: Sequence[Any], order: Sequence[int], *, skip: bool, approved: bool,
                     any_blind_ok: bool, predicted_bad_fn: Callable[[Any], bool], limit: int,
                     fallback_cover: Sequence[str]) -> Any:
    """Yield `(k, cand, mark_failed)` up to `limit` generated judge dispatches, skipping twins sharing a pair-failed cover."""
    bad_covers: set[tuple[int, tuple[str, ...]]] = set()
    priors = [(-1, c) for c in candidates if c.get("prior_accepted") and c["checks"]["ok"]]
    gens = [] if skip else [
        (i, candidates[i]) for i in order
        if not candidates[i].get("prior_accepted") and candidates[i]["checks"]["ok"]
        and (not approved or candidates[i].get("owner_approved"))
        and (not any_blind_ok or (candidates[i].get("blind_read") or {}).get("verdict") != "REJECT")
        and not predicted_bad_fn(candidates[i].get("pick"))
    ]
    k = gen_n = 0
    for idx, cand in [*priors, *gens]:
        fam = cand.get("polish_of")
        key = (fam if isinstance(fam, int) and not isinstance(fam, bool) else idx, tuple(cand_cover_lines(cand, fallback_cover)))
        if idx >= 0 and (gen_n >= limit or key in bad_covers):
            continue

        def mark(judged: object, _idx: int = idx, _cand: Any = cand, _key: tuple[int, tuple[str, ...]] = key) -> None:
            if _idx >= 0 and (pair_only_failure(judged) or cover_unreadable(_cand)):
                bad_covers.add(_key)

        yield k, cand, mark
        k += 1
        gen_n += idx >= 0
