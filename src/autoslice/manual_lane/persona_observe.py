"""After a clip is sealed: what it shows of the host that stays true in other clips.

Owner (人设资料应当随切片更新) and ("流水线做片时顺带补全人物性格，写进人设").  The accepted persona (persona.md, rendered from the fact
ledger) changes only by a commit; what the clips show in between is kept here, with the lane's task:

- `after_run` (every run of a clip ends in cli._finish_run): once the review is done, one model call reads the final
  subtitles and names at most `observe_max` stable traits the persona does not have yet, each with her own words.
  A trait is kept only when its quotes stand, letter for letter, in lines the host speaks.  A trait already observed
  gets this clip as another witness.
- `lines`: the traits witnessed in at least `observed_min_sessions` live sessions, for every reader of the channel's
  facts (channel_facts), marked as observed and not yet accepted.

Nothing here stops or changes a clip: a failed call is written down and the next clip tries again.
"""
from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from . import text_overlap
from . import channel_facts, speaker_v8
from .lane_rules import rules
from .runner import Ctx
from .srt_text import _json_from_text, parse_srt
from .step_io import _ask_cpa, _cpa_ok, _render

FILE = "persona/observations.json"      # under the lane's task directory: every clip of the task adds to it
MARK = "persona/observed.json"          # under the clip: this clip was read
CALL = "persona-observe"


def _same(a: str, b: str) -> bool:
    x, y = text_overlap.letters(a), text_overlap.letters(b)
    return bool(x and y) and SequenceMatcher(None, x, y, autojunk=False).ratio() >= float(rules("persona")["same_statement_ratio"])


def task_of(ctx: Ctx) -> Path:
    return ctx.clip_dir.parent.parent


def load(task: Path) -> list[dict[str, Any]]:
    try:
        rows = json.loads((task / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return rows if isinstance(rows, list) else []


def _session_count(row: dict[str, Any]) -> int:
    self_name = row.get("kind") == "自称"
    names = _names(row["statement"]) if self_name else []
    return len({w["recording_date"] for w in row.get("witnesses", []) if w.get("recording_date")
                and (not self_name or (w.get("checked_self_quote") is True
                                       and any(_names_in_quote(names, q) for q in w.get("quotes", ()))))})


def lines(task: Path) -> list[str]:
    """The observed traits several sessions bear out, one line each, for a prompt."""
    least = int(rules("persona")["observed_min_sessions"])
    out = []
    for row in load(task):
        sessions = _session_count(row)
        if sessions >= least:
            out.append(f"- {row['statement']}（{sessions} 场直播的切片里出现过，尚未审定）")
    return out


def filter_snapshot(task: Path, seen: str) -> str:
    """Drop unchecked self-names from a resumed run without adding later observations to its snapshot."""
    least = int(rules("persona")["observed_min_sessions"])
    unchecked = tuple(f"- {row['statement']}（" for row in load(task)
                      if row.get("kind") == "自称" and _session_count(row) < least)
    if not unchecked:
        return seen
    return "\n".join(line for line in seen.splitlines() if not line.startswith(unchecked))


def _self_quotes(ctx: Ctx) -> list[str]:
    """A self-name needs a single host utterance, without a disputed reading or somebody else's quote."""
    from . import chat_window, sentence_history, stage_package, subtitle_track

    clip_dir = ctx.clip_dir
    speaker = clip_dir / "speaker/speaker.srt"
    track = subtitle_track.parse_blocks((speaker if speaker.is_file() else clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    path = clip_dir / "subs/doubts.json"
    doubts = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    numbers = stage_package.doubt_numbers(ctx, doubts) if doubts and (clip_dir / "subs/final.srt").is_file() else {}
    by_number = {n: d for d in doubts for n in numbers.get(d.get("id"), ())}
    readouts = chat_window.read_aloud_records(clip_dir, track)
    own = []
    for n, cue in enumerate(track, 1):
        if n in readouts or cue.get("speaker") not in (None, speaker_v8.HOST):
            continue
        d = by_number.get(n) or sentence_history.doubt_of(cue["text"], doubts)
        if d.get("confidence") == "低" or d.get("state") == "UNRESOLVED" or d.get("read_aloud"):
            continue
        if any(isinstance(q, dict) and q.get("kind") == "person" and q.get("text") and q["text"] in subtitle_track.plain_text(cue["text"])
               for q in d.get("noun_questions") or []):
            continue
        for part in channel_facts.outside_quotes(cue["text"]):
            if text := text_overlap.letters(part):
                own.append(text)
    return own


def _names(statement: str) -> list[str]:
    # Older observations also used an explicit unquoted "她把自己叫作…" sentence.
    legacy = re.fullmatch(r"她把自己叫[作做]([^\W_]+)[。.]?", statement)
    if legacy:
        return [legacy[1]]
    return [name for name in re.findall(r"「([^」]+)」", statement) if text_overlap.letters(name)]


def _names_in_quote(names: list[str], quote: str) -> bool:
    return bool(names) and all(name in quote for name in names)


def _matches(row: dict[str, Any], trait: dict[str, Any]) -> bool:
    if (row.get("kind") == "自称") != (trait["kind"] == "自称"):
        return False
    if trait["kind"] == "自称":
        # Similar wording alone must not turn two different names into witnesses for one another.
        if _names(row["statement"]) != _names(trait["statement"]) or not _session_count(row):
            return False
    return _same(row["statement"], trait["statement"])


def host_text(ctx: Ctx) -> tuple[str, str]:
    """(the final subtitles with speakers, the letters of the host's own lines)."""
    speaker = ctx.clip_dir / "speaker/speaker.srt"
    cues = parse_srt((speaker if speaker.is_file() else ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    guest = f"[{speaker_v8.GUEST_LABEL}]"
    own = [c for c in cues if not str(c["text"]).startswith(guest)]
    return ("\n".join(f"{c['id']} {' '.join(str(c['text']).split())}" for c in cues),
            text_overlap.letters("".join(re.sub(r"^\[[^\]]+\]\s*", "", str(c["text"])) for c in own)))


def _kept(answer: object, own: str, known: str) -> list[dict[str, Any]]:
    """The answer's traits that pass: a statement, quotes that are her own words, not something the persona says."""
    rows = []
    for item in (answer.get("traits") if isinstance(answer, dict) else None) or []:
        if not (isinstance(item, dict) and isinstance(item.get("statement"), str) and isinstance(item.get("quotes"), list)):
            continue
        quotes = [str(q).strip() for q in item["quotes"] if text_overlap.letters(q) and text_overlap.letters(q) in own]
        statement = item["statement"].strip()
        if statement and quotes and not any(_same(statement, line) for line in known.splitlines()):
            rows.append({"statement": statement, "kind": str(item.get("kind") or "").strip(), "quotes": quotes})
    return rows[:int(rules("persona")["observe_max"])]


def after_run(ctx: Ctx) -> str:
    """Read the sealed clip once.  Returns a line for the run's output ("" when there was nothing to do)."""
    from collections.abc import Mapping

    from . import compilation_coherence_gate as ccg
    from . import wide_held

    mark = ctx.clip_dir / MARK
    if ctx.state.step("review").get("status") != "DONE" or mark.is_file():
        return ""
    if not wide_held._is_clip_sealed(ctx.clip_dir, ctx.state):
        return ""
    rev = ctx.state.data.get("review")
    if isinstance(rev, Mapping) and not ccg.structural_seal_gate(rev).ok:
        return ""
    try:
        text, own = host_text(ctx)
        # A pending self-name must not prompt the next observer to corroborate its own earlier guess.
        known = "\n".join([channel_facts.spoken(), *(row["statement"] for row in load(task_of(ctx)) if row.get("kind") != "自称")])
        record = _ask_cpa(ctx, CALL, _render("persona_observe.md", persona=known, lines=text,
                                             most=str(rules("persona")["observe_max"])), purpose=CALL,
                             json_object=True)
        found = _kept(_json_from_text(record["response_text"]), own, channel_facts.spoken()) if _cpa_ok(record) else None
        if found and any(t["kind"] == "自称" for t in found):
            sources = _self_quotes(ctx)
            for trait in found:
                if trait["kind"] == "自称":
                    names = _names(trait["statement"])
                    trait["quotes"] = [q for q in trait["quotes"] if _names_in_quote(names, q)
                                       and any(text_overlap.letters(q) in s for s in sources)]
            found = [t for t in found if t["quotes"]]
    except Exception as exc:  # noqa: BLE001 - an observation is never a reason to fail a clip that is done
        return f"人设观察：未完成（{type(exc).__name__}: {str(exc)[:120]}），下次运行再读"
    if found is None:
        return "人设观察：模型没有回答，下次运行再读"
    task = task_of(ctx)
    rows = load(task)
    witness = {"cid": ctx.state.data["clip"]["cid"], "recording_date": ctx.session.get("recording_date")}
    for trait in found:
        self_name = trait["kind"] == "自称"
        row = next((r for r in rows if _matches(r, trait)), None)
        if row is None:
            row = {"statement": trait["statement"], "kind": trait["kind"], "witnesses": []}
            rows.append(row)
        if all(w.get("cid") != witness["cid"] for w in row["witnesses"]):
            row["witnesses"].append({**witness, "quotes": trait["quotes"], **({"checked_self_quote": True} if self_name else {})})
    for path, doc in ((task / FILE, rows), (mark, {"found": found, "model": record.get("model"), "effort": record.get("effort")})):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return "人设观察：" + ("；".join(t["statement"] for t in found) if found else "这条片没有人设里还没有的稳定特点")
