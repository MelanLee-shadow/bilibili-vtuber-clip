"""The verdict that a title and its cover words were judged as one pair, and the gate that holds a receipt to it.

The pair rules (title_pair_rules.md, the one text every prompt that writes or lays out the pair carries after the pairing
line) are judged by the writing judge's `pair` item (skill 八.4: the division holds, and neither side gives away what the
other leaves open).  `judge` asks the writing judge for the exact words a title verdict is about and reads nothing but the
pair item: step6_title.title_judge asks it on every chain once the fact judge passes, used whenever standalone pair re-verification (`writing=False` or `sealed`) runs; when the full writing judge runs (`writing=True`, including `lean`), `attach` folds its `pair` item directly.

The verdict is the receipt's own field `pair` (title/accepted.json), beside `judge` and not inside it: a verdict inside
`judge` could be carried by a later write to words it never saw.  `{"title", "cover_lines", "pairing", "overall",
"fail_reasons", "runs"}`: it names the words it judged.

`gate` is title_acceptance.write's check: a receipt that a writer seals (`PAIR_JUDGED_BY`) with a judge, and whose title or
cover lines differ from the receipt it replaces, must carry a PASS `pair` naming exactly those words; else `PairNotJudged`
(no receipt is written).  Only step 6 writes the words (review and layout send the clip back to it, cover_rewind), so the
gate is an invariant that should never fire.  A write of unchanged words (a re-judge under a newer skill, a migration) is
not held to it, and neither is the owner's own title or a published title kept as it is (not the writer's words)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from . import title_authority, title_understanding
from .step_io import _fail

if TYPE_CHECKING:
    from .runner import Ctx, StepOutcome

PAIR_JUDGED_BY = ("step6",)     # the one writer of the pair; owner, a human reviewer, online, online_kept are not


class PairNotJudged(ValueError):
    """A receipt that changes the title or the cover words, with no PASS pair verdict judged on those exact words."""


def _cover(lines: Sequence[str] | None) -> list[str]:
    return [str(x).strip() for x in (lines or ()) if isinstance(x, str) and x.strip()]


def _item(parsed: object) -> dict[str, bool]:
    """The pair item of one writing-judge answer, or UnreadableVerdict: an answer with none is no verdict, never a pass."""
    item = title_authority.pair_item(parsed)
    if item is None:
        raise title_authority.UnreadableVerdict("写法判官回包没有 pair 项（题封分工和顺序）")
    return item


def judge(ctx: Ctx, call_id: str, track_lines: str, title: str, cover_lines: Sequence[str], cpa_calls: list[Any], *,
          pairing: str | None = None) -> dict[str, Any] | StepOutcome:
    """The pair verdict on `title` with `cover_lines`, asked of the writing judge (QUALITY_RUNS runs, a third when they differ; the
    full chain's writing-judge prompt, but calls of its own: the chain's votes are not the pair's, and the CPA answer cache still
    spares a repeat) and read for its pair item alone.  PASS when more than half of the runs answered both pair questions yes.
    The failed outcome when CPA cannot be reached or an answer has no pair item (no verdict is never a pass)."""
    from . import parallel
    from .step_io import _ask_cpa, _cpa_ok, _json_from_text, _log

    from . import chat_window as _cw, subtitle_track as _st

    title_authority.check_quality_template()
    pairing = title_understanding.clip_pairing(ctx) if pairing is None else pairing
    cdir = getattr(ctx, "clip_dir", None)
    if isinstance(cdir, Path) and (cdir / "subs/final.srt").is_file() and _cw.READ_ALOUD_HEAD not in track_lines:
        if _ra := _cw.read_aloud_block(cdir, _st.read_track(cdir)):
            track_lines = f"{track_lines}\n\n{_ra}"
    prompt, _sources = title_authority.quality_prompt(track_lines, title, cover_lines, pairing)
    runs: list[dict[str, bool]] = []
    for batch in (range(1, title_authority.QUALITY_RUNS + 1), None):
        if batch is None:      # the runs differ: a third decides
            if len({r["division_holds"] and r["order_ok"] for r in runs}) < 2:
                break
            batch = range(title_authority.QUALITY_RUNS + 1, title_authority.QUALITY_RUNS + 2)
        asks = [(f"{call_id}-pair{n}", prompt, n) for n in batch]
        observed: dict[str, Any] = {}

        def dispatch(a: Any, observed: dict[str, Any] = observed) -> Any:
            observed[a[0]] = record = _ask_cpa(ctx, a[0], a[1], run=a[2], purpose="title-judge", json_object=True)
            return record

        try:
            records = parallel.run(asks, dispatch, provider="cpa")
        finally:
            cpa_calls.extend(_log(observed[a[0]]) for a in asks if a[0] in observed)
        for a, record in zip(asks, records, strict=True):
            if not _cpa_ok(record):
                return _fail("CPA_CALL_FAILED", f"{a[0]}: {record.get('stderr_tail', '')}", cpa=cpa_calls)
            try:
                runs.append(_item(_json_from_text(record["response_text"])))
            except ValueError as exc:
                return _fail("PAIR_NOT_JUDGED", f"{a[0]}: {exc}：题封没有成对判，不封存", cpa=cpa_calls)
    passed = sum(1 for r in runs if r["division_holds"] and r["order_ok"]) * 2 > len(runs)
    why = [] if passed else list(dict.fromkeys(title_authority.PAIR_REASONS[k] for r in runs for k in title_authority.PAIR_REASONS if not r[k]))
    return {"title": title.strip(), "cover_lines": _cover(cover_lines), "pairing": pairing,
            "overall": "PASS" if passed else "FAIL", "fail_reasons": why, "runs": runs}


def from_quality(title: str, cover_lines: Sequence[str], pairing: str, quality: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The pair verdict carried by the full writing judge's runs on these words (title_authority.quality_verdict names a
    failed pair item by its PAIR_REASONS line): PASS when more than half of the runs failed neither pair question."""
    runs = [{k: title_authority.PAIR_REASONS[k] not in (r.get("fail_reasons") or ()) for k in title_authority.PAIR_REASONS}
            for r in quality]
    passed = sum(1 for r in runs if all(r.values())) * 2 > len(runs)
    why = [] if passed else list(dict.fromkeys(title_authority.PAIR_REASONS[k] for r in runs for k in r if not r[k]))
    return {"title": title.strip(), "cover_lines": _cover(cover_lines), "pairing": pairing,
            "overall": "PASS" if passed else "FAIL", "fail_reasons": why, "runs": runs}


def settle(ctx: Ctx, call_id: str, track_lines: str, title: str, cover_lines: Sequence[str], names: Sequence[str],
           cpa_calls: list[Any], *, pairing: str | None = None) -> dict[str, Any] | StepOutcome:
    """The pair verdict for words about to go out: a cover that is the title cut down fails without a call (title_pair, the
    deterministic half of the pair rules), else `judge`."""
    from . import title_pair

    if title_pair.cover_is_subset(title, cover_lines, names):
        return {"title": title.strip(), "cover_lines": _cover(cover_lines),
                "pairing": title_understanding.clip_pairing(ctx) if pairing is None else pairing,
                "overall": "FAIL", "fail_reasons": [title_pair.REASON], "runs": []}
    return judge(ctx, call_id, track_lines, title, cover_lines, cpa_calls, pairing=pairing)


def matches(pair: object, title: str, cover_lines: Sequence[str] | None) -> bool:
    """Whether `pair` is a PASS verdict judged on exactly this title and, when the receipt keeps cover lines, those lines."""
    if not isinstance(pair, Mapping) or pair.get("overall") != "PASS" or pair.get("title") != title.strip():
        return False
    return not _cover(cover_lines) or pair.get("cover_lines") == _cover(cover_lines)


def _prior_words(receipt_path: Path) -> tuple[str, list[str]] | None:
    try:
        raw = json.loads(receipt_path.read_text(encoding="utf-8"))
        return str(raw["title"]).strip(), _cover(raw.get("cover_lines"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def carried(receipt_path: Path, title: str, cover_lines: Sequence[str] | None) -> dict[str, Any] | None:
    """The `pair` of the receipt being replaced when it was judged on exactly these words: a rewrite of unchanged words (a
    re-judge under a newer skill) keeps the verdict its words already had."""
    try:
        prior = json.loads(receipt_path.read_text(encoding="utf-8")).get("pair")
    except (OSError, ValueError, AttributeError):
        return None
    return dict(prior) if matches(prior, title, cover_lines) else None


def needs_pair(receipt_path: Path, title: str, cover_lines: Sequence[str] | None, by: str, judge_: Mapping[str, object] | None) -> bool:
    """Whether a write of these words by `by` is held to a pair verdict (module docstring)."""
    if by not in PAIR_JUDGED_BY or judge_ is None or not _cover(cover_lines):    # no cover words: nothing to judge as a pair
        return False
    prior, words = _prior_words(receipt_path), (title.strip(), _cover(cover_lines))
    # a receipt that kept no cover lines (sealed before they were recorded) that now records them has not changed its words
    return prior is None or prior[0] != words[0] or (bool(prior[1]) and prior[1] != words[1])


def attach(ctx: Ctx, judged: dict[str, Any], call_id: str, track_lines: str, title: str, cover_lines: Sequence[str],
           cpa_calls: list[Any], *, pairing: str, quality: Sequence[Mapping[str, Any]], facts: bool) -> StepOutcome | None:
    """Put the pair verdict on a title judge's verdict (`judged["pair"]`, folded into its overall): from the full writing
    judge's runs when it ran (`quality`), else asked here once the fact judge passed; the failed outcome when it cannot be
    asked.  No cover lines, nothing to judge as a pair."""
    from .config import participant_names

    if not title_authority.has_pair_judge():
        return None
    if quality and cover_lines and facts:
        pair = from_quality(title, cover_lines, pairing, quality)
        judged["pair"] = pair
        if pair["overall"] != "PASS":
            judged["overall"] = "FAIL"
            judged["fail_reasons"] = list(dict.fromkeys([*judged["fail_reasons"], *("题封成对：" + x for x in pair["fail_reasons"])]))
        return None
    if not (facts and cover_lines and judged["overall"] == "PASS"):
        return None
    pair = settle(ctx, call_id, track_lines, title, cover_lines, participant_names(ctx.session), cpa_calls, pairing=pairing)
    if not isinstance(pair, dict):
        return pair
    judged["pair"] = pair
    if pair["overall"] != "PASS":
        judged["overall"] = "FAIL"
        judged["fail_reasons"] = list(dict.fromkeys([*judged["fail_reasons"], *("题封成对：" + x for x in pair["fail_reasons"])]))
    return None


def sealed(ctx: Ctx, names: Sequence[str], title: str, cover_lines: Sequence[str], judge: object,
           cpa_calls: list[Any], process: list[str]) -> tuple[dict[str, Any] | None, Any] | StepOutcome:
    """(pair, judge without it) for the words step 6 seals: the verdict its judge gave when it was judged on exactly these
    words, else (the canonical writing changed a character after the judge) one asked now; the stop when it fails or cannot
    be judged (the way a cover that is the title cut down is not sealed, title_pair.STOP).  No judge: no pair."""
    from .step6_title import title_inputs

    if not isinstance(judge, Mapping) or not _cover(cover_lines) or not title_authority.has_pair_judge():
        return None, judge
    judge = dict(judge)
    judged = judge.pop("pair", None)
    if matches(judged, title, cover_lines):
        return dict(cast(Mapping[str, Any], judged)), judge
    pair = settle(ctx, "title-judge-final", title_inputs(ctx, names)[1], title, cover_lines, names, cpa_calls)
    if isinstance(pair, dict) and pair["overall"] != "PASS":
        why = "；".join(pair["fail_reasons"])
        return _fail("PAIR_JUDGE_FAILED", f"题封成对判没过，不封存：{why}", cpa=cpa_calls, process=[*process, "题封成对判没过：" + why])
    return (pair, judge) if isinstance(pair, dict) else pair


def gate(receipt_path: Path, title: str, cover_lines: Sequence[str] | None, by: str, judge_: Mapping[str, object] | None,
         pair: object) -> None:
    """Raise PairNotJudged unless this receipt write may go ahead (module docstring)."""
    if not title_authority.has_pair_judge():
        return
    if needs_pair(receipt_path, title, cover_lines, by, judge_) and not matches(pair, title, cover_lines):
        raise PairNotJudged(f"标题「{title.strip()}」和封面字 {_cover(cover_lines)} 没有一份判在这两样上的题封成对判（pair）：不封存，"
                            "按题封成对规则判过再写 title/accepted.json")
