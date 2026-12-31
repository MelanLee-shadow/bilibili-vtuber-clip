"""The deterministic half of the title/cover pair contract (60-title, 70-cover; SKILL.md section 5 `题封成对`).

One candidate is one `(title, cover)` pair written by step 6's writer (`cover_lines` of 1-3 lines, one beat a line; the
layout's `cover_mode` follows from them: one or two beats `giant`, three `blocks`).  Downstream steps only lay out the
accepted `cover_lines` and send the whole pair back (`cover_rewind`) on any failure; nothing rewrites `cover_lines`
behind the writer's back."""

from __future__ import annotations

from collections.abc import Callable, Mapping, MutableMapping, Sequence
from pathlib import Path
import re
from typing import Any
import unicodedata

from src.autoslice.profile.channel_envelope import ENVELOPE_OPENER, parse_talk_title

from . import channel, title_names, writing_canon

RULE = "cover_repeats_title"
STOP = "PAIR_COVER_REPEATS_TITLE"
CHAT_QUOTE_RULE = "cover_chat_quote"
EDITOR_MOLD_RULE = "editor_narrator_mold"
COVER_MODES = ("giant", "blocks")
REASON = "封面字与标题正文逐字完全相同：两边要尽量分开写（各抓一拍，或同一看点换话各写一遍）；只有一个笑点、实在分不开时可以有重合，但不能完全一样"
_ATTRIBUTION = re.compile(r"^\s*([^：:]{1,24})[：:]")
_BRACKET_ATTRIBUTION = re.compile(r"^\s*\[([^\[\]]{1,24})\]\s*")
_PREFIX_LIKE = (ENVELOPE_OPENER, "[", "［", "〔", "(", "（")
_QUOTED_SPAN_RE = re.compile(r"“[^”]*”|\"[^\"]*\"|「[^」]*」|『[^』]*』")
_FAKE_BAIT_RE = re.compile(
    r"到底[^，,。？！?!]{0,14}(?:了个啥|干了啥|说了啥|做了啥|是个啥|什么关系|啥关系)"
    r"|(?:这个|那个|这种)(?:回馈|回应|操作|举动|做法)(?:一下|一波|可以|不可以|行吗|行不行|算不算|怎么了|有问题|[，,。？！?!]|$)"
)
_EDITOR_CLICHE_RE = re.compile(
    r"(?:最想[^，,。？！?!]{0,10}|最在意[^，,。？！?!]{0,8}|最关心[^，,。？！?!]{0,8})(?:居然是|竟然是)"
    r"|才[^，,。？！?!]{1,10}[，,]\s*第[二三四五六七八九十两\d]+[句次秒天口遍]就(?:开始)?"
    r"|得有多[^，,。？！?!]{1,12}啊[，,]"
)
_THIRD_PERSON_ZENME_TAIL_RE = re.compile(
    r"[，,]\s*怎么(?!是\d|这么)"
    r"(?:"
    r"[^？?！!]{1,28}(?:了[啊呀吗呢]?|成了[^？?！!]{1,10}|混上)"
    r"|(?:还|就|又|连|一问|还没|刚)[^？?！!]{1,28}"
    r")[？?！!]$"
)


def editor_mold_problem(title: str, cover_lines: Sequence[str] = ()) -> str:
    """Reject unambiguous 3rd-person editor commentator clichés and fake-suspense pronoun bait on generated pairs."""
    envelope = parse_talk_title(title)
    body = (envelope.body if envelope is not None else title).strip()
    unquoted = _QUOTED_SPAN_RE.sub("", body)
    cov_unquoted = _QUOTED_SPAN_RE.sub("", " / ".join(str(x).strip() for x in cover_lines if str(x).strip()))
    if hit := (_FAKE_BAIT_RE.search(unquoted) or _FAKE_BAIT_RE.search(cov_unquoted)):
        return (
            f"命中卖假关子模具「{hit.group(0)}」：正面核心动作或梗点必须直球写出来，"
            "禁止用「到底…了个啥／到底什么关系／这个回馈」把关键事实藏成代词让读者猜谜"
        )
    if hit := _EDITOR_CLICHE_RE.search(unquoted):
        return (
            f"命中场外小编解说腔「{hit.group(0)}」：请改用主播第一人称现场口吻直接演出来，"
            "或用直播间老熟人冷面短吐槽，禁用「才…第X句就开始／最想…的居然是／得有多…啊」"
        )
    if "我" not in unquoted and "咱" not in unquoted:
        if hit := _THIRD_PERSON_ZENME_TAIL_RE.search(unquoted):
            return (
                f"命中场外第三人称小编反问模具「{hit.group(0)}」：禁止站在场外替观众发问「…，怎么（还/就/一问）…了？」，"
                "请直接钻进主播第一人称嘴里把嘴硬、暴言或当面质问说出来"
            )
    return ""


def _norm_prefix(tag: str) -> str:
    return unicodedata.normalize("NFKC", tag).strip().casefold()


def _chat_attr() -> set[str]:
    fans = _norm_prefix(str(channel.text().get("fans_name") or ""))
    return {"sc", "弹幕", "观众"} | ({fans} if fans else set())


def _known_prefix(tag: str, names: Sequence[str]) -> bool:
    folded = _norm_prefix(tag)
    return (folded in {_norm_prefix(n) for n in names if n} or folded in _chat_attr()
            or bool(names and title_names.host_label(tag, names[0])))


def _bare(text: str) -> str:
    """The characters that carry words: NFKC + canonical writings, no punctuation, symbols or space, case folded."""
    normed = unicodedata.normalize("NFKC", writing_canon.canonical_form(text)).casefold()
    return "".join(ch for ch in normed if unicodedata.category(ch)[0] not in "PSZC")


def _without_attribution(line: str, names: Sequence[str]) -> str:
    if (bracket := _BRACKET_ATTRIBUTION.match(line)) and _known_prefix(bracket.group(1), names):
        return line[bracket.end():]
    found = _ATTRIBUTION.match(line)
    return line[found.end():] if found and _known_prefix(found.group(1), names) else line


def cover_repeats_title(title: str, cover_lines: Sequence[str], names: Sequence[str]) -> bool:
    """Whether the whole cover, after attribution, punctuation and canonical proper-name spelling are taken off, is the
    title body word for word.  Overlap short of that is allowed (owner the writer separates the two sides
    where it can, and a clip with a single laugh may not be separable); only an identical cover fails."""
    envelope = parse_talk_title(title)
    body = _bare(envelope.body if envelope is not None else title)
    lines = [bare for line in cover_lines if (bare := _bare(_without_attribution(line, names)))]
    return bool(lines and body) and "".join(lines) == body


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
    - Prefix `SC` (including `ＳＣ`) requires `type == 'sc'`; `弹幕` requires non-SC comment.
    Only the prefixed line itself is the record's words: the lines after it are the cover's own ."""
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
        if not any((str(row.get("type") or "") == "sc") == want_sc
                   and _subseq_keeps_negation(raw_body, str(row.get("text") or "")) for row in eligible_rows):
            kind_label = "SC（醒目留言）" if want_sc else "普通弹幕"
            return f"封面「{cover_lines[i]}」署为 {raw_tag}，但在本片早于念读句的 {kind_label} 原记录里找不到这句原话子序列"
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
    order = (round_.get("parsed") or {}).get("order") or ()
    recommended = order[0] if order else None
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


def mode_of(lines: Sequence[str]) -> str:
    """The layout of a cover of these lines, by their count as the cover step has always routed a cover without a mode:
    three lines are blocks, one or two lines one giant band."""
    return "blocks" if len(lines) >= 3 else "giant"


def prepare_candidates_cover(
    candidates: Sequence[MutableMapping[str, Any]],
    normalize_lines: Callable[[Sequence[str]], list[str]],
) -> None:
    """Normalize the inline `cover_lines` of raw candidates before evaluation and set the `cover_mode` they make."""
    for cand in candidates:
        if cand.get("prior_accepted"):
            continue
        normed = [s for s in normalize_lines(raw) if s] if (raw := _clean_str_list(cand.get("cover_lines"))) else []
        if normed:
            cand["cover_lines"], cand["cover_mode"] = normed, mode_of(normed)
        else:
            cand.pop("cover_lines", None)
            cand.pop("cover_mode", None)


def detach_inline_cover(cand: MutableMapping[str, Any]) -> None:
    if isinstance(cand.get("cover_lines"), list):
        cand["cover_lines"] = list(cand["cover_lines"])


def chosen_cover_fields(cover_lines: Sequence[str], mode: str | None = None) -> dict[str, Any]:
    """Top-level cover fields written to `title/candidates.json`: the cover lines that go out and their layout -- the
    chosen candidate's own (`mode`: a kept title's receipt records the layout it went out with) or the one the lines
    make; one line is always one giant band (a single line has no blocks to spread)."""
    if not cover_lines:
        return {"cover_lines": []}
    return {"cover_lines": list(cover_lines), "cover_mode": mode if mode in COVER_MODES and len(cover_lines) > 1 else mode_of(cover_lines)}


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
    """Fail the candidate's checks when its cover lines repeat its title word for word, hit an editor-narrator cliché /
    fake-suspense pronoun mold, or carry an unverified `SC：台词` / `弹幕：台词` line."""
    if owned or cand.get("prior_accepted"):
        return
    detach_inline_cover(cand)
    title = str(cand["title"])
    lines = cand_cover_lines(cand, cover_lines)
    if cover_repeats_title(title, lines, names):
        checks = cand["checks"]
        if RULE not in checks["failed"]:
            checks["ok"] = False
            checks["failed"].append(RULE)
            checks["reasons"].append(REASON)
            checks["score"] -= 1
    if mold_err := editor_mold_problem(title, lines):
        checks = cand["checks"]
        if EDITOR_MOLD_RULE not in checks["failed"]:
            checks["ok"] = False
            checks["failed"].append(EDITOR_MOLD_RULE)
            checks["reasons"].append(mold_err)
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


def forbid_prior_title(want_fresh: bool, fresh_request: str) -> bool:
    """Explicit `redo --fresh-title` and Step-9 review send-backs (`review-sent-back-*`) forbid repeating the prior
    title; cover-only rewinds (`pair-sent-back-*`) bust cache and skip `prior_accepted` without banning a good title."""
    return want_fresh and not fresh_request.startswith("pair-sent-back-")


def stage_lines_for_blocks(lines: Sequence[str], applies: Mapping[str, int | bool | Sequence[str]]) -> list[str]:
    """Bounded framing placeholder lines for `cover_candidates.py` when `must_blocks` is True (`try_blocks` later lays out
    the full verbatim `lines`), satisfying fixed-line templates (`diagonal` requires 2 lines with <=7-char punch)."""
    if len(lines) < 2:
        return list(lines)
    max_l_raw, f_raw, p_raw = applies.get("max_lines", 2), applies.get("max_first_chars", 99), applies.get("max_punch_chars", 99)
    max_l = max_l_raw if isinstance(max_l_raw, int) and not isinstance(max_l_raw, bool) else 2
    f_cap = f_raw if isinstance(f_raw, int) and not isinstance(f_raw, bool) else 99
    p_cap = p_raw if isinstance(p_raw, int) and not isinstance(p_raw, bool) else 99
    can_two = applies.get("lines") == 2 or (applies.get("lines") is None and max_l >= 2)
    if len(lines) == 2 and can_two and len(lines[0]) <= f_cap and len(lines[-1]) <= p_cap:
        return list(lines)
    if applies.get("lines") == 2:
        return [lines[0][:min(f_cap, 9)], lines[-1][:min(p_cap, 7)]]
    return [lines[-1][:min(p_cap, 9)]]


def cover_fact_only_failure(judged: object) -> bool:
    """The title passed fact+pair judges, and only the inline cover lines failed the fact judge."""
    if not isinstance(judged, Mapping) or judged.get("overall") != "PASS":
        return False
    cov = judged.get("cover")
    return isinstance(cov, Mapping) and cov.get("overall") == "FAIL"


def pair_only_failure(judged: object) -> bool:
    """The judges failed this pair on the pair alone: the fact judge passed the title and the pair judge did not."""
    if not isinstance(judged, Mapping) or judged.get("overall") != "FAIL":
        return False
    pair, runs = judged.get("pair"), judged.get("runs") or ()
    return (isinstance(pair, Mapping) and pair.get("overall") == "FAIL"
            and sum(1 for r in runs if isinstance(r, Mapping) and r.get("overall") == "PASS") * 2 > len(runs))


def pair_fail_note(judged: object) -> str:
    if cover_fact_only_failure(judged):
        return "（标题正文已过关，仅配对封面未过事实核对：可保留该标题正文，重配不把假设写成既成事实的封面字）"
    return "（标题正文已过关，仅配对封面未过可读性/新意分工：可保留该标题正文，重配围绕同一事件、带具体原话或看点的封面字）" if pair_only_failure(judged) else ""


def iter_round_tries(candidates: Sequence[Any], order: Sequence[int], *, approved: bool, any_blind_ok: bool, limit: int,
                     fallback_cover: Sequence[str]) -> Any:
    """Yield `(k, cand, mark_failed)` up to `limit` generated judge dispatches, skipping twins sharing a pair-failed cover.
    Zero-context blind-read rejections (`mark(None)`) do not consume a judge dispatch slot, allowing automatic same-round
    fallback to self-contained candidates on later landings."""
    bad_covers: set[tuple[str, ...]] = set()
    priors = [(-1, c) for c in candidates if c.get("prior_accepted") and c["checks"]["ok"]]
    gens = [
        (i, candidates[i]) for i in order
        if not candidates[i].get("prior_accepted") and candidates[i]["checks"]["ok"]
        and (not approved or candidates[i].get("owner_approved"))
        and (not any_blind_ok or (candidates[i].get("blind_read") or {}).get("verdict") != "REJECT")
    ]
    k = gen_n = 0
    for idx, cand in [*priors, *gens]:
        key = tuple(cand_cover_lines(cand, fallback_cover))
        if idx >= 0 and (gen_n >= limit or key in bad_covers):
            continue

        def mark(judged: object, _idx: int = idx, _cand: Any = cand, _key: tuple[str, ...] = key) -> None:
            nonlocal gen_n
            if _idx >= 0:
                if judged is not None:
                    gen_n += 1
                if pair_only_failure(judged) or cover_fact_only_failure(judged) or cover_unreadable(_cand):
                    bad_covers.add(_key)

        yield k, cand, mark
        k += 1
