"""Confirm on-screen dialogue from the cut and its two independent rough transcripts."""

from __future__ import annotations

import hashlib
import json
import math
import shlex
import subprocess
import unicodedata
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from . import channel, speaker_v8, text_overlap
from .adapters import remote_python, root_script
from .config import participant_names
from .runner import Ctx
from .srt_text import SrtCue
from .state import ClipInfo
from .step_io import REMOTE_TOOLS, _local, _run_remote, vision_models

RECEIPT = "subs/prelisten-screen/receipt.json"
TOOL = "prelisten_screen_frames.py"
TOOLS = (TOOL, "read_screen_subtitles.py", "screen_ocr.py", "spatial_reading.py", "frame_batch.py",
         "ocr_frames.py", "pick_frame.py", "agy_cli.py", "requirements-ocr.txt")
ALIGN_S = .32
JOIN_S = .16
REMOTE_TIMEOUT_S = 900


class Evidence(TypedDict):
    start: float
    end: float
    text: str
    cue_ids: list[int]
    scope: NotRequired[str]


class Candidate(Evidence):
    times: list[float]


class Word(TypedDict):
    start: float
    end: float
    text: str


def _text(text: str) -> str:
    return text_overlap.key(unicodedata.normalize("NFKC", text))


def _intersects(cue: SrtCue, start: float, end: float) -> bool:
    return cue["start_s"] < end and start < cue["end_s"]


def _window(start: float, end: float, text: str, cue_id: int, *, short_word: bool = False) -> Candidate | None:
    word = _text(text)
    width = end-start
    if len(word) < 2 or not (.24 if short_word else .68) <= width <= 4.2:
        return None
    count = max(5 if len(word) <= 3 and width >= .68 else 3, math.ceil(width / .72))
    times = [round(start + width * (k + .5) / count, 3) for k in range(count)]
    return {"start": start, "end": end, "text": text, "cue_ids": [cue_id], "times": times}


def _windows(bcut: Sequence[SrtCue], jianying: Sequence[SrtCue], cut_len: float) -> list[Candidate]:
    windows: list[Candidate] = []
    for cue in bcut:
        start, end = cue["start_s"], cue["end_s"]
        if not 0 <= start < end <= cut_len or any(
                row is not cue and _intersects(row, start + .05, end - .05) for row in bcut):
            continue
        parts = sorted((row for row in jianying if _intersects(row, start + .05, end - .05)),
                       key=lambda row: row["start_s"])
        if (not parts or abs(parts[0]["start_s"] - start) > ALIGN_S or abs(parts[-1]["end_s"] - end) > ALIGN_S
                or any(abs(a["end_s"] - b["start_s"]) > JOIN_S or a["end_s"] - b["start_s"] > .05
                       for a, b in zip(parts, parts[1:], strict=False))
                or _text(cue["text"]) != "".join(_text(p["text"]) for p in parts)):
            continue
        for part in parts:
            word = _text(part["text"])
            lo, hi = max(start, part["start_s"]), min(end, part["end_s"])
            if ((len(parts) > 1 and (len(word) < 5 or _text(cue["text"]).count(word) != 1))
                    or any(row is not part and _intersects(row, lo + .05, hi - .05) for row in jianying)):
                continue
            if candidate := _window(lo, hi, part["text"], cue["id"]):
                windows.append(candidate)
    windows.sort(key=lambda w: w["start"])
    return windows


def _word_groups(doc: dict[str, Any], cues: Sequence[SrtCue]) -> list[list[Word]]:
    utterances = doc["utterances"]
    expected = [(round(c["start_s"]*1000), round(c["end_s"]*1000), _text(c["text"])) for c in cues]
    if [(u["start_time"], u["end_time"], _text(u["transcript"])) for u in utterances] != expected:
        raise ValueError("word clocks do not belong to the supplied rough transcript")
    out: list[list[Word]] = []
    for u in utterances:
        words: list[Word] = [{"start": w["start_time"]/1000, "end": w["end_time"]/1000, "text": w["label"]}
                             for w in u.get("words", []) if _text(w["label"])]
        valid = ("".join(_text(w["text"]) for w in words) == _text(u["transcript"])
                 and all(u["start_time"]/1000-.03 <= w["start"] < w["end"] <= u["end_time"]/1000+.03 for w in words)
                 and all(a["end"] <= b["start"]+.02 for a, b in zip(words, words[1:], strict=False)))
        out.append(words if valid else [])
    return out


def _timed_words(ctx: Ctx, name: str, cues: Sequence[SrtCue], path: Path) -> list[list[Word]]:
    local = ctx.clip_dir / f"asr/{name}.json"
    remote = f"{ctx.remote_dir}/asr/{name}.json"
    for original in (local, path):
        try:
            if original == path:
                ctx.adapters.remote.get(remote, path)
            return _word_groups(json.loads(original.read_bytes()), cues)
        except (OSError, RuntimeError, KeyError, ValueError, TypeError):
            continue
        finally:
            if original == path:
                path.unlink(missing_ok=True)
    return []


def _word_spans(groups: Sequence[Sequence[Word]]) -> dict[str, list[tuple[float, float, bool, bool]]]:
    spans: dict[str, list[tuple[float, float, bool, bool]]] = {}
    for words in groups:
        for i, word in enumerate(words):
            key = ""
            for j in range(i, len(words)):
                end = words[j]["end"]
                if end-word["start"] > 4.5 or (i < j and words[j]["start"] - words[j-1]["end"] > .36):
                    break
                key += _text(words[j]["text"])
                if len(key) > 34:
                    break
                separated_left = i == 0 or word["start"] - words[i-1]["end"] >= .13
                separated_right = j+1 == len(words) or words[j+1]["start"] - end >= .13
                if len(key) >= 2:
                    spans.setdefault(key, []).append((word["start"], end, separated_left, separated_right))
    return spans


def _partial_windows(bcut: Sequence[SrtCue], bwords: Sequence[Sequence[Word]], jwords: Sequence[Sequence[Word]],
                     cut_len: float) -> list[Candidate]:
    jy = _word_spans(jwords)
    out: list[Candidate] = []
    for cue, words in zip(bcut, bwords, strict=True):
        start, end = cue["start_s"], cue["end_s"]
        if not 0 <= start < end <= cut_len or not words or any(
                row is not cue and _intersects(row, start+.05, end-.05) for row in bcut):
            continue
        key = _text(cue["text"])
        segments = _word_spans([words])
        for word, variants in segments.items():
            if not (key.startswith(word) or key.endswith(word)) or key.count(word) != 1:
                continue
            matches = [(heard, peer) for heard in variants for peer in jy.get(word, [])
                       if abs(heard[0]-peer[0]) <= ALIGN_S and abs(heard[1]-peer[1]) <= ALIGN_S]
            if len(matches) != 1:
                continue
            (a, b, left, right), (c, d, first, last) = matches[0]
            word_is_short = len(word) <= 3
            if (not ((left and first) or (right and last)) or
                    (word_is_short and (not (left and right and first and last) or max(abs(a-c), abs(b-d)) > .12))):
                continue
            # An unbroken run in either recogniser can attest to words, but cannot split an adjacent mixed cue.
            if word != key and not (left and right and first and last):
                continue
            lo, hi = max(start, a, c), min(end, b, d)
            if sum(any(w["start"] < hi-.025 and lo+.025 < w["end"] for w in group) for group in jwords) != 1:
                continue
            if candidate := _window(lo, hi, word, cue["id"], short_word=word_is_short):
                out.append(candidate)
    return out


def _save(path: Path, result: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _chat(ctx: Ctx) -> list[dict[str, Any]]:
    path = ctx.clip_dir / "danmaku/lines.json"
    if not path.is_file():
        return []
    return [{"t_s": row["t_s"], "text": row["text"]} for row in json.loads(path.read_bytes())
            if isinstance(row.get("text"), str) and type(row.get("t_s")) in (int, float)]


def _validated(result: dict[str, Any], windows: list[Candidate], stamp: str) -> list[Evidence]:
    if result.get("stamp") != stamp or not result.get("cut_sha256"):
        raise ValueError("prelisten response is not bound to this request and cut")
    allowed = {(w["times"][0], w["times"][-1], tuple(w["cue_ids"])): _text(w["text"]) for w in windows}
    evidence: list[Evidence] = []
    for row in result["evidence"]:
        key = (row["start"], row["end"], tuple(row["cue_ids"]))
        if allowed.get(key) != _text(row["text"]) or not isinstance(row["text"], str) or key[0] >= key[1]:
            raise ValueError("unsupported prelisten transcript evidence")
        item: Evidence = {"start": row["start"], "end": row["end"], "text": row["text"], "cue_ids": row["cue_ids"]}
        if "scope" in row:
            if row["scope"] != "column":
                raise ValueError("unknown prelisten evidence scope")
            item["scope"] = "column"
        evidence.append(item)
    return evidence


def _recover_cost(ctx: Ctx, remote: str, local: Path, result: dict[str, Any], stamp: str, run_id: str) -> None:
    try:
        ctx.adapters.remote.get(f"{remote}/effects-{run_id}.json", local)
        doc = json.loads(local.read_bytes())
        if doc.get("stamp") != stamp or doc.get("run") != run_id:
            raise ValueError("prelisten charges are for a different invocation")
        result.update(calls=doc["calls"], cost_unknown=doc["cost_unknown"], visual_attempts=doc["visual_attempts"])
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        # A transport failure can happen after a dispatch. A final response
        # already accounts for this invocation; without one keep costs unknown.
        result.setdefault("cost_unknown", True)
    finally:
        local.unlink(missing_ok=True)


def prepare(ctx: Ctx, bcut: Sequence[SrtCue], jianying: Sequence[SrtCue], clip: ClipInfo,
            cut_len: float) -> list[Evidence]:
    """Run once for the clip before agents listen. A missing witness never narrows listening."""
    path = _local(ctx, RECEIPT)
    ge = ctx.session.get("guest_evidence")
    multi_state = bool(ctx.session.get("collab_multi_state")) or (
        isinstance(ge, dict) and bool(ge.get("is_multi_state") or ge.get("collab_multi_state"))
    )
    solo = (
        speaker_v8.people(ctx.session) == 1
        and participant_names(ctx.session, visual=True) == [channel.HOST]
        and not multi_state
    )
    windows = _windows(bcut, jianying, cut_len) if solo else []
    if solo:
        from .lane_rules import asr_roles

        p1, p2 = asr_roles(ctx.clip_dir)
        bwords = _timed_words(ctx, p1, bcut, path.with_name(f".{p1}-{uuid.uuid4().hex}.json"))
        jwords = _timed_words(ctx, p2, jianying, path.with_name(f".{p2}-{uuid.uuid4().hex}.json"))
        if bwords and jwords:
            timed = _partial_windows(bcut, bwords, jwords, cut_len)
            timed_keys = {(tuple(w["cue_ids"]), _text(w["text"])) for w in timed}
            windows = [w for w in windows if (tuple(w["cue_ids"]), _text(w["text"])) not in timed_keys] + timed
            windows.sort(key=lambda w: (w["start"], w["end"]))
    if not windows:
        _save(path, {"status": "no_aligned_rough_windows" if solo else "not_confirmed_single_participant", "evidence": [], "calls": []})
        return []
    result: dict[str, Any] = {"status": "unavailable", "candidates": len(windows), "evidence": [], "calls": []}
    try:
        model = next((m for m in vision_models()[:2] if "gemini" in m.lower()), "")
        hashes = {name: hashlib.sha256((REMOTE_TOOLS / name).read_bytes()).hexdigest() for name in TOOLS}
        context = {"schema": 1, "clip": {k: clip.get(k) for k in ("cid", "source_dir", "source_name", "start_ms", "end_ms")},
                   "cut_len": cut_len, "windows": windows, "danmaku": _chat(ctx), "model": model}
        scope = hashlib.sha256(json.dumps(context, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        context["tools"] = hashes
        stamp = hashlib.sha256(json.dumps(context, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        run_id = uuid.uuid4().hex
        request = path.with_name(f"request-{run_id}.json")
        incoming = path.with_name(f"response-{run_id}.json")
        remote = f"{ctx.remote_dir}/prelisten-screen/{scope}"
        upload = f"{remote}/{stamp}"
        target = f"{remote}/response-{run_id}.json"
        dispatched = False
        try:
            _save(request, {**context, "stamp": stamp, "run": run_id})
            for name in TOOLS:
                ctx.adapters.remote.put(REMOTE_TOOLS / name, f"{upload}/{name}")
            ctx.adapters.remote.put(request, f"{remote}/request-{run_id}.json")
            args = shlex.join((f"{upload}/{TOOL}", f"{ctx.remote_dir}/cut/cut.mp4", remote,
                               f"{remote}/request-{run_id}.json", target))
            command = f"export MANUAL_LANE_VISION_MODEL={shlex.quote(model)}; {remote_python(args)}"
            from .step3_materials import hybrid_vision_command

            command = hybrid_vision_command(command, ctx.remote_dir)
            dispatched = True
            res = _run_remote(ctx, "s3-prelisten-screen",
                              root_script(command.replace("'", "'\"'\"'"), env=["cpa"], owned=shlex.quote(remote), recursive=True),
                              timeout=REMOTE_TIMEOUT_S)
            result["remote_rc"] = res.rc
            ctx.adapters.remote.get(target, incoming)
            got = json.loads(incoming.read_bytes())
            result.update(got)
            if res.rc != 0:
                raise RuntimeError("prelisten remote worker returned a failure")
            result["evidence"] = _validated(got, windows, stamp)
        finally:
            if dispatched:
                _recover_cost(ctx, remote, path.with_name(f".effects-{run_id}.json"), result, stamp, run_id)
            request.unlink(missing_ok=True)
            incoming.unlink(missing_ok=True)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        result.update(status="unavailable", diagnostic=type(exc).__name__, evidence=[])
    _save(path, result)
    return result["evidence"]
