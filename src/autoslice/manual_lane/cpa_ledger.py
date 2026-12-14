"""What a CPA call has spent, kept per question (h1212-v3-finish-2).

A call's budget of requests (CPA_TEXT_TRIES, 44-models §3–4) belongs to the question it was asked: the exact prompt
text, the key the answer cache (step_io._cpa_cache_path) and the media host's reuse (cpa_text.previous_output) are kept
by.  Every answer a call turns down stays as `cpa/<call>.rejected-N.completion.txt` (the original text), and beside it
`cpa/<call>.rejected-N.asked.json` names the question it answered and why it was turned down.

- The same question asked again — a new process, a send-back to step 6, a redo — finds what was spent on it and asks
  no more than is left (the limit is not reset by a process or a rerun).  An answer it already accepted is read from
  the cache first and costs nothing.
- A different question (the subtitles changed, the writer was told why the pair went back) has its own budget.  Prompts
  are rendered from the clip's inputs with nothing random in them, so the same inputs are the same question.
- When the last answer that spent a question's budget was not whole (CPA_ANSWER_INCOMPLETE: cut, a value left out), the
  first run moved on to the fallback model; a rerun of that question moves on the same way and finds what the fallback
  answered (12-12 replay: title-read-1 stopped five reruns in 0 s after the fallback had answered the first pass).  When
  that answer is cached, the rerun asks the first model nothing more, even with requests left on it (D6).
- A model that answered a question twice in a row with a key and no value (LEFT_OUT) is not asked a third time, in this run or
  a rerun: the fallback is (h1212-neon-incomplete-fast; the 10 asks of 12-12 title-read-1 on gemini-4-neon were 6-11 minutes).
- A refusal kept before this record existed names no question: it counts against every question, as it did.

The numbering of the files goes on across questions, so a request id is never asked for two questions."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

NOT_WHOLE = "CPA_ANSWER_INCOMPLETE"
LEFT_OUT = f"{NOT_WHOLE} (a value left out"      # the reason of a whole answer with a key and no value (cpa_ask_support._answer_problem)
LEFT_OUT_STREAK = 2      # this many such answers in a row and the model is not asked again: the fallback is (h1212-neon-incomplete-fast)


def question(prompt_text: str) -> str:
    return hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()


def _asked(completion: Path) -> Path:
    return completion.with_name(completion.name.removesuffix(".completion.txt") + ".asked.json")


def _mine(cpa_dir: Path, base: str, prompt_text: str) -> tuple[int, list[str]]:
    """(answers `base` has turned down for any question, the reasons of those that count against this question, in the
    order they were made — "" for one kept before this record existed, which counts against every question)."""
    numbered = sorted((int(m.group(1)), path) for path in cpa_dir.glob(f"{base}.rejected-*.completion.txt")
                      if (m := re.search(r"\.rejected-(\d+)\.completion\.txt$", path.name)))
    mine: list[str] = []
    wanted = question(prompt_text)
    for _, path in numbered:
        try:
            note = json.loads(_asked(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            note = None
        if not isinstance(note, dict):
            mine.append("")
        elif note.get("question") == wanted:
            mine.append(str(note.get("reason") or ""))
    return len(numbered), mine


def spent(cpa_dir: Path, base: str, prompt_text: str) -> tuple[int, int, bool]:
    """(answers `base` has turned down for any question, those that count against this one, whether the last of this
    question's was not whole — the first run then moved on to the fallback (step_io._outside_contract reads the last
    refusal), so this one does too)."""
    total, mine = _mine(cpa_dir, base, prompt_text)
    return total, len(mine), bool(mine) and mine[-1].startswith(NOT_WHOLE)


def left_out_streak(cpa_dir: Path, base: str, prompt_text: str) -> int:
    """How many of this question's latest refusals, in a row, were an answer with a value left out: a rerun counts them too,
    so a model that has already answered that way twice is not asked a third time by a new process."""
    streak = 0
    for reason in reversed(_mine(cpa_dir, base, prompt_text)[1]):
        if not reason.startswith(LEFT_OUT):
            break
        streak += 1
    return streak


def keep(completion: Path, prompt_text: str, reason: str) -> None:
    """Name the question a turned-down answer (already written at `completion`) answered, and why it was turned down;
    written beside the target and renamed into place, so a killed run leaves the whole record or none."""
    path = _asked(completion)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"question": question(prompt_text), "reason": reason}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
