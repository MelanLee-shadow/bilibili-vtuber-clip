"""Shared fakes for the manual-lane tests: remote (ssh), CPA judge, danmaku source, and a clip context.

No test using these reaches ssh, ffmpeg, CPA or the network.

TASK-31: the lane calls independent providers from several threads at once, so every fake here is thread-safe: the
call/prompt logs are appended under one lock (the two lists stay aligned), and `FakeCpa` answers the title judge's
runs by their run number, not by whichever thread arrives first — otherwise two concurrent runs would take each
other's scripted answer and a test would flake.
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import shlex
import threading
import time
from pathlib import Path

from cover_u608_fakes import fake_cover as fake_cover, fake_layout_mend

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import Adapters, LocalRemote, RemoteResult
from src.autoslice.manual_lane.runner import Ctx
from src.autoslice.manual_lane.state import ClipState
from src.autoslice.manual_lane.step_io import vision_models

SESSION = {"recording_date": "2026-10-24", "speaker_mode": "uniform_host", "enablement_evidence": None,
           "participants": [["李豆沙"], ["雾深Girimi"]], "own_uploader_mids": [1]}


def fmr_check_wrote(args) -> None:
    """What the real `check` leaves in the package (step 8 reads it: a crashed check exits 1 too)."""
    if args[0] == "check":
        evidence = Path(args[args.index("--package") + 1]) / "evidence"
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence / "auto-checks.json").write_text("{}", encoding="utf-8")
        (evidence.parent / f"{evidence.parent.name}.record.json").write_text("{}", encoding="utf-8")


def srt(n: int = 40, step: float = 2.0) -> str:
    blocks = []
    for i in range(1, n + 1):
        s = (i - 1) * step
        blocks.append(f"{i}\n{si.fmt_ts(s)} --> {si.fmt_ts(s + step)}\n句子{i}")
    return "\n\n".join(blocks) + "\n"


# The JSON line of lidousha's writing-judge template (what quality_shape reads: the endings and the banned styles).
QUALITY_JSON_LINE = ('{"named":{"ok":true,"why":""},"mishap":{"ok":true,"words":"","why":""},"last_clause":{"text":"",'
                     '"whose":"host|to_host|material|others|editor","evidence":""},"banned":{"editor_comment":"",'
                     '"editor_question":"","person_switch":"","trailing_other_quote":"","flow_list":"","catalog":"","missing_carrier":""},'
                     '"pronouns":[],"setup":{"ok":true,"why":""},"open":{"ok":true,"why":""},'
                     '"swap":{"holds_with_other_host":false,"why":""},"overall":"PASS|FAIL","fail_reasons":[]}')


def fake_title_skill(tmp_path: Path, monkeypatch) -> Path:
    """Synthetic files for tests of title/history/review plumbing, not editorial quality.

    Supplies SKILL.md sections 四 (标题), 五 (封面文案), 六 (end marker), 八.3 (意思 through 判官守则),
    references/examples.md and the references/judge-prompt.md template, builds the deployed projection from them
    (scripts/build_title_editorial_method.py's own functions) and points the loader at it.  The real authority
    readers, prompt builders, hard gates and judge calls still run.
    """
    from src.autoslice import title_editorial_method

    root = tmp_path / "title-cover-skill"
    (root / "references").mkdir(parents=True)
    (root / "SKILL.md").write_text(
        "# Synthetic title-cover skill for tests\n"
        "## 四、标题\n标题依据本片事实。\n"
        "## 五、封面文案\n封面字依据本片事实。\n"
        "## 六、画面\n"
        "## 八、验收\n"
        "3. **意思**：核对事实核与修辞。\n"
        "**判官守则**：不编造事实。\n", encoding="utf-8",
    )
    (root / "references/examples.md").write_text("# 测试示范\n- 测试标题只作风格占位。\n", encoding="utf-8")
    (root / "references/judge-prompt.md").write_text(
        "# Synthetic judge template\n\n---\n"
        "@@RULES@@\n@@SUBTITLE@@\n@@PREFIX@@@@TITLE@@\n@@COVER1@@\n@@COVER2@@\n", encoding="utf-8",
    )
    (root / "references/quality-judge-prompt.md").write_text(
        "# Synthetic writing-judge template\n\n---\n写法判官\n@@RULES@@\n@@SUBTITLE@@\n@@PREFIX@@@@TITLE@@\n"
        + QUALITY_JSON_LINE + "\n", encoding="utf-8",
    )
    projection = tmp_path / "title_editorial_method.json"
    projection.write_text(json.dumps(title_editorial_method.projection_data(
        title_editorial_method.extract_title_editorial_method(root)), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(title_editorial_method, "TITLE_EDITORIAL_METHOD", projection)
    return root


class InFlight:
    """Thread-safe count of the calls a fake has open at once, with a random delay inside each (TASK-31 tests)."""

    def __init__(self, delay: tuple[float, float] = (0.0, 0.0)):
        self._lock = threading.Lock()
        self.now = 0
        self.peak = 0
        self.calls = 0
        self.delay = delay

    def __enter__(self) -> "InFlight":
        with self._lock:
            self.now += 1
            self.calls += 1
            self.peak = max(self.peak, self.now)
        if self.delay[1] > 0:
            time.sleep(random.uniform(*self.delay))
        return self

    def __exit__(self, *_exc) -> None:
        with self._lock:
            self.now -= 1


def root_commands(body: str) -> list[str]:
    """Commands generated by root_script, without its shell setup."""
    commands = re.findall(r'(?ms)^_lane_command=(.*?)\nif \[ "\$\{_lane_local_user:-0\}"', body)
    return [shlex.split(command)[0] for command in commands]


class FakeRemote:
    def __init__(self, on_script=None):
        self.scripts: list[tuple[str, str]] = []
        self.files: dict[str, bytes] = {}
        self.on_script = on_script
        self.rc = 0
        self.final_size = (1920, 1080)           # the size of burn/final.mp4 the landscape check of step 8 reads back
        self.silences: list[list[float]] = []    # what the audio-silence check of step 8 finds in the finished clip (none: sound everywhere)
        self._lock = threading.Lock()
        self._running = threading.local()      # the script this thread is running (several cover jobs run at once)

    def run_script(self, *, name, body, timeout):
        with self._lock:
            self.scripts.append((name, body))
        self._running.body = body
        if name.startswith('cpa-recover-'):
            out_path, prompt_path = shlex.split(body)[-2:]
            with self._lock:
                out, prompt = self.files.get(out_path), self.files.get(prompt_path)
            if out is None:
                return RemoteResult(44, '', '')
            if prompt is None:
                return RemoteResult(45, '', '')
            payload = {'out': base64.b64encode(out).decode('ascii'), 'prompt': base64.b64encode(prompt).decode('ascii')}
            return RemoteResult(0, json.dumps(payload), '')
        if name == "s8-final-frame":
            width, height = self.final_size
            return RemoteResult(4 if width * 9 < height * 16 else 0, f"{width}x{height}\n", "")
        if name == "s8-audio-silences":
            return RemoteResult(0, json.dumps({"duration": 60.0, "silences": self.silences}) + "\n", "")
        if self.on_script:
            return self.on_script(name, body, self)
        if name.endswith("recordings-leftovers"):      # the round's look at the direct recordings directory (auto_run.reclaim_recordings): nothing there
            return RemoteResult(0, "SWEEP_OK\n", "")
        return RemoteResult(self.rc, "", "")

    def sha256(self, remote_path):
        return None

    def put(self, local, remote_path):
        data = Path(local).read_bytes()
        with self._lock:
            self.files[remote_path] = data

    def get(self, remote_path, local):
        with self._lock:
            data = self.files.get(remote_path)
        if data is None:
            raise RuntimeError(f"get {remote_path} failed: missing (fake)")
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        Path(local).write_bytes(data)


COVER_EMOTE = json.dumps({"choices": [], "reason": "测试：说明里没有一张对得上"}, ensure_ascii=False)   # the cover-emote call: none fits
COVER_BRIEF = json.dumps({"quotes": [], "expression": "surprised", "action": "talking", "scene_needed": False,
                          "scene_reason": "", "setting": "", "on_fans": False}, ensure_ascii=False)
# The skill fact judge v2's 6-field answer (references/judge-prompt.md output shape), PASS unless a test scripts its own.
JUDGE_PASS = json.dumps({"title_overall": "PASS", "title_hit_rule": "none", "title_fail_reasons": [],
                         "cover_overall": "PASS", "cover_hit_rule": "none", "cover_fail_reasons": []},
                        ensure_ascii=False)


# The writing judge's answer (references/quality-judge-prompt.md output shape), PASS unless a test scripts its own.
QUALITY_PASS = json.dumps({"named": {"ok": True, "why": ""}, "mishap": {"ok": True, "words": "嘴硬", "why": ""},
                           "last_clause": {"text": "x", "whose": "host", "evidence": "3 [李豆沙]"},
                           "banned": {"editor_comment": "", "editor_question": "", "person_switch": "",
                                      "trailing_other_quote": "", "flow_list": "", "catalog": "", "missing_carrier": ""},
                           "pronouns": [], "setup": {"ok": True, "why": ""}, "open": {"ok": True, "why": ""},
                           "swap": {"holds_with_other_host": False, "why": ""},
                           "pair": {"division_holds": True, "order_ok": True, "why": ""}, "overall": "PASS", "fail_reasons": []},
                          ensure_ascii=False)


def quality_fail(*reasons, flow_list: str = "问完……接出……"):
    """A writing judge's FAIL: the answer says PASS-shaped items except a 流水账 hit, and the reasons given."""
    answer = json.loads(QUALITY_PASS)
    answer["banned"]["flow_list"] = flow_list
    answer.update(overall="FAIL", fail_reasons=list(reasons) or ["流水账"])
    return json.dumps(answer, ensure_ascii=False)


# The clip-understanding answers (title_understand.md / title_understand_merge.md output shape).
LANDINGS = [{"quote": "我才不买呢，顶多买一点", "who": "李豆沙", "cues": [3], "why": "她先嘴硬，接着自己拆台", "picked": True},
            {"quote": "那你知道我在直播还给我打电话", "who": "李豆沙", "cues": [5], "why": "她反过来问对方", "picked": False}]
PAIRED = {"pairing": "互相解释", "topic_cues": [3], "answer_cues": [5]}     # the reading's pairing and its two halves' lines
READING = json.dumps({"main_line": "李豆沙讲了她的主线", "landings": LANDINGS, "who_is_who": [], "side_topics": [],
                      "host_role": "主角", **PAIRED}, ensure_ascii=False)
MERGE = json.dumps({"agree": True, "main_line": "李豆沙讲了她的主线", "landings": LANDINGS,
                    "who_is_who": [{"term": "它", "means": "她的小号", "cues": [2]}],
                    "side_topics": ["顺带聊了晚饭"], "hook_holds": True, "conflicts": [], "host_role": "主角", **PAIRED},
                   ensure_ascii=False)


UNDERSTANDING_CALLS = ["title-read-1", "title-read-2", "title-merge"]   # what step 6 asks before the first title


def understanding_answer(call_id: str) -> str | None:
    """The scripted answer of a clip-understanding call (title-read-N, title-merge), None for any other call."""
    if call_id.startswith("title-read-"):
        return READING
    return MERGE if call_id == "title-merge" else None


def context_answer(prompt_text: str, found=None) -> str:
    """The circle-context answer (prompts/title_context.md output shape) for every term the prompt lists: found false
    unless `found` maps the term to (note, sources)."""
    items = json.loads(prompt_text.split("检索结果）：\n", 1)[1])
    rows = []
    for item in items:
        note, sources = (found or {}).get(item["term"], ("", []))
        rows.append({"term": item["term"], "found": bool(note), "note": note, "sources": list(sources),
                     "why_not": "" if note else "结果没有说到它"})
    return json.dumps(rows, ensure_ascii=False)


class FakeSearch:
    """The lookup adapter's web search (work_lookup.WebLookup.web), never configured unless a test says so.
    `rows` maps a query to its results; any other query gets `default`; `raises` makes every query raise.
    `bilibili` (work_lookup.WebLookup.bilibili) answers from `bilibili_rows` (a query to its rows; nothing otherwise) or
    raises `bilibili_raises`; it needs no configuration, as in production."""

    def __init__(self, *, configured: bool = False, rows=None, default=(), raises: Exception | None = None,
                 bilibili_rows=None, bilibili_raises: Exception | None = None):
        self.web_configured = configured
        self.rows = dict(rows or {})
        self.default = list(default)
        self.raises = raises
        self.bilibili_rows = dict(bilibili_rows or {})
        self.bilibili_raises = bilibili_raises
        self.bilibili_calls: list[str] = []
        self.calls: list[tuple[str, int]] = []
        self._lock = threading.Lock()

    def bilibili(self, query, *, limit=8):
        with self._lock:
            self.bilibili_calls.append(query)
        if self.bilibili_raises is not None:
            raise self.bilibili_raises
        return list(self.bilibili_rows.get(query, []))[:limit]

    def web(self, query, *, limit=5):
        with self._lock:
            self.calls.append((query, limit))
        if self.raises is not None:
            raise self.raises
        return list(self.rows.get(query, self.default))[:limit]

    @property
    def queries(self) -> list[str]:
        return [query for query, _limit in self.calls]


def pick_answer(order, grades=None, *, whys=None):
    """A title-pick answer (prompts/title_pick.md output shape): `order` as given, `grades[i]` the grade predicted for
    candidate i (every one 还可以 by default)."""
    n = len(order)
    return json.dumps({"order": list(order), "predicted": [
        {"index": i, "grade": (grades or {}).get(i, "还可以"), "why": (whys or {}).get(i, "x")} for i in range(n)]},
        ensure_ascii=False)


def default_pick_answer(prompt_text: str) -> str:
    """The ranking a test that does not care about it gets: the candidates in their original order, all 还可以."""
    block = re.search(r"候选（序号从 0 起[^\n]*：\n(.*?)(?:\n\n|\Z)", prompt_text, re.S).group(1)
    return pick_answer(range(len(re.findall(r"(?m)^\d+ ", block))))


def is_pick(call_id: str) -> bool:
    return call_id.startswith("title-pick")


def is_polish(call_id: str) -> bool:
    return call_id.startswith("title-polish")


def is_blind_read(call_id: str) -> bool:
    return call_id.startswith("title-blind-read")


def default_polish_answer(prompt_text: str) -> str:
    """Identity polish for tests that do not script Step 6B: returns every candidate body unchanged."""
    block = prompt_text.split("待润色候选（序号从 0 起；若原句已经干净有力可直接原样保留）：\n", 1)[1].split("\n\n全片字幕", 1)[0]
    rows = []
    for line in block.splitlines():
        m = re.match(r"^(\d+)\s+(.+)$", line.strip())
        if not m:
            continue
        idx = int(m.group(1))
        body = re.sub(r"（母型：[^）]+）$", "", m.group(2)).strip()
        rows.append({"index": idx, "title_body": body, "changed": False, "notes": "保留原句"})
    return json.dumps({"polished": rows}, ensure_ascii=False)


def default_blind_read_answer(prompt_text: str) -> str:
    """All-PASS blind read for tests that do not script Step 6C."""
    block = prompt_text.split("## 候选标题（序号从 0 起）\n", 1)[1].split("\n\n## 输出", 1)[0]
    rows = []
    for line in block.splitlines():
        m = re.match(r"^(\d+)\s+(.+)$", line.strip())
        if m:
            rows.append({"index": int(m.group(1)), "understandable": True, "spoiled": False,
                         "verdict": "PASS", "why": "路人看得懂且有悬念"})
    return json.dumps({"readings": rows}, ensure_ascii=False)


def is_cover_blind_read(call_id: str) -> bool:
    return call_id.startswith("cover-blind-read")


def default_cover_blind_read_answer(prompt_text: str) -> str:
    """All-PASS cover blind read for tests that do not script it (prompts/cover_blind_read.md)."""
    block = prompt_text.split("## 候选封面文案（序号从 0 起）\n", 1)[1].split("\n\n## 输出", 1)[0]
    rows = [{"index": int(m.group(1)), "understandable": True, "verdict": "PASS", "why": "路人看得懂"}
            for line in block.splitlines() if (m := re.match(r"^(\d+)\s+(.+)$", line.strip()))]
    return json.dumps({"readings": rows}, ensure_ascii=False)


SPOILER_NONE = json.dumps({"spoiled": False, "reveals": "", "why": "fake: 没有说穿结尾"}, ensure_ascii=False)


def spoiler_answer(reveals: str = "答案", why: str = "fake: 结尾才揭晓的被封面字说了") -> str:
    """A cover-spoiler reading (prompts/cover_spoiler_read.md) that finds the cover text gives the ending away."""
    return json.dumps({"spoiled": True, "reveals": reveals, "why": why}, ensure_ascii=False)


def is_semantic_challenge(call_id: str) -> bool:
    return call_id.startswith("semantic-challenge")


def semantic_challenge_hold_answer(prompt_text: str) -> str:
    cids = list(dict.fromkeys(re.findall(r'"challenge_id":\s*"(ch\d+|rvh\d+)"', prompt_text)))
    return json.dumps({"answers": [{"challenge_id": c, "action": "hold", "rewritten_text": "",
                                    "harmless_category": "", "explanation": "fake hold", "evidence": []}
                                   for c in cids]}, ensure_ascii=False)


def is_writing_canon(call_id: str) -> bool:
    return call_id.startswith("writing-canon")


def writing_canon_answer(prompt_text: str, same_word=()) -> str:
    """The writing-canon answer (prompts/writing_canon.md output shape) for every hit the prompt lists: not the same word
    (kept) unless its writing is in `same_word`.  What a test that does not care about it gets: all false."""
    rows = json.loads(prompt_text.split("待判的处：\n", 1)[1])
    return json.dumps([{"id": r["id"], "same_word": r["写法"] in same_word, "why": "fake"} for r in rows],
                      ensure_ascii=False)


def is_entity_settle(call_id: str) -> bool:
    return call_id.startswith("entity-settle")


def entity_settle_answer(call_id: str, prompt_text: str) -> str:
    """What a test that does not care about pronouns or nouns gets: every pronoun mark is no pronoun (nothing is rewritten),
    every noun mark is unknown (the words stay, the place is open: noun_settle), and a lookup finds nothing.  Tests of the
    settlement itself (test_entity_settle.py, test_noun_settle.py) script their own answers."""
    if call_id.startswith("entity-settle-noun-lookup-"):
        return json.dumps({"same": False, "why": "fake"})
    if call_id.startswith("entity-settle-noun"):
        marks = re.findall(r"^- (n\d{3,})（", prompt_text.split("## 要答的编号", 1)[1].split("## 知识图", 1)[0], re.M)
        return json.dumps({"bindings": [{"id": m, "answer": "unknown", "why": "fake"} for m in marks]})
    if "-lookup-" in call_id:
        return json.dumps({"about": False, "gender": "U", "why": "fake"})
    marks = re.findall(r"p\d{3,}", prompt_text.split("## 要答的编号", 1)[1].split("## 整片字幕", 1)[0])
    return json.dumps({"objects": [], "bindings": [{"id": m, "object": "NOT_PRONOUN", "why": "fake"} for m in marks]})


def judge_fail(*reasons, hit_rule: str = "invented_fact"):
    """The fact judge v2 refuses the title (its cover verdict passes)."""
    return json.dumps({"title_overall": "FAIL", "title_hit_rule": hit_rule, "title_fail_reasons": list(reasons) or ["x"],
                       "cover_overall": "PASS", "cover_hit_rule": "none", "cover_fail_reasons": []}, ensure_ascii=False)


def cover_fail(*reasons, hit_rule: str = "cover_wrong_speaker"):
    """The fact judge v2 passes the title and refuses the cover lines."""
    return json.dumps({"title_overall": "PASS", "title_hit_rule": "none", "title_fail_reasons": [],
                       "cover_overall": "FAIL", "cover_hit_rule": hit_rule,
                       "cover_fail_reasons": list(reasons) or ["封面字 x"]}, ensure_ascii=False)


def is_judge(call_id: str) -> bool:
    return "title-judge" in call_id


_QUALITY_RUN = re.compile(r"-q\d+$")
_PAIR_RUN = re.compile(r"-pair\d+$")      # title_pair_judge: the writing judge asked for its pair item alone


def is_pair(call_id: str) -> bool:
    return bool(_PAIR_RUN.search(call_id))


ACCEPTED_JUDGE = {"overall": "PASS", "fail_reasons": [], "runs": [{"overall": "PASS", "fail_reasons": []}],
                  "quality": [{"overall": "PASS", "fail_reasons": []}], "cover": {"overall": "PASS", "fail_reasons": []},
                  "authorities": []}


def accept_title(clip_dir, title: str, by: str = "step6") -> None:
    """Record title/accepted.json for a fixture that writes title/title.txt itself (as step 6 does once both judges pass,
    judged by the skill as it is now); step 8 refuses a title without it (title_acceptance) and judges again one judged
    by another version of the skill (step6_title.title_current)."""
    from src.autoslice.manual_lane import title_acceptance, title_authority
    judge = {**ACCEPTED_JUDGE, "authorities": title_authority.judge_authorities()}
    title_acceptance.write(clip_dir, title, by, None if by == "owner" else judge, pair=pair_pass(title))


def pair_pass(title: str, cover_lines=()) -> dict:
    """The pair verdict a receipt carries for words judged as one pair (title_pair_judge): PASS, naming those words."""
    return {"title": title.strip(), "cover_lines": [str(x).strip() for x in cover_lines], "pairing": "", "overall": "PASS",
            "fail_reasons": [], "runs": []}


def write_title(clip_dir, title: str, by: str = "step6") -> None:
    """title/title.txt and its acceptance receipt, for a fixture that stands in for step 6 (or a later title writer)."""
    path = clip_dir / "title/title.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(title + "\n", encoding="utf-8")
    accept_title(clip_dir, title, by)


def is_quality(call_id: str) -> bool:
    """A run of the writing judge (title_judge asks `<call>-q1`, `-q2` beside the fact judge's `<call>-1`, `-2`)."""
    return is_judge(call_id) and bool(_QUALITY_RUN.search(call_id))


def judge_pass(call_id: str) -> str:
    """The passing answer of whichever judge `call_id` is a run of (the fact judge's or the writing judge's shape)."""
    return QUALITY_PASS if is_quality(call_id) else JUDGE_PASS


def cover_verdict(people=("李豆沙", "雾深Girimi"), *, hook=2, face=(1300, 300, 1600, 650), clean=True):
    """A CPA vision answer for one candidate, in the shape cover_judge.md asks for."""
    ok = {"pass": True, "reason": "看图"}
    return {"people": {"expected": ["李豆沙", "雾深Girimi"], "present": list(people), "reason": "看图"},
            "hook_fit": {"score": hook, "reason": "看图"}, "clean_layers": dict(ok, **{"pass": clean}),
            "identity": ok, "source_faithful": ok, "no_fabrication": ok, "face": list(face), "keep": []}



def _jpeg() -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (32, 18), "white").save(buf, format="JPEG")
    return buf.getvalue()


_JPEG = _jpeg()

_POSITION_TAIL = re.compile(r"-([dq])?(\d+)$")
_QUALITY_AFTER = 1000      # title_judge asks the fact runs, then the writing runs (`-q1`, `-q2`), in one pass


def _family(call_id: str) -> str:
    """The family of one call id: its text without the trailing position (`title-judge-r0-2` -> `title-judge-r0`,
    `title-judge-r0-q1` -> `title-judge-r0`, `concat-d005` -> `concat`, `adjudicate-p1-3` -> `adjudicate-p1`)."""
    return _POSITION_TAIL.sub("", call_id)


def _position(call_id: str) -> int:
    match = _POSITION_TAIL.search(call_id)
    if not match:
        return 0
    return int(match.group(2)) + (_QUALITY_AFTER if match.group(1) == "q" else 0)


def serial_order(call_ids: list[str]) -> list[str]:
    """A fake's call log in the order a serial run produced it (TASK-31).

    A fake records a call when its thread reaches it, so a log is in completion order.  Every assertion about a
    parallel pass wants the order the pass was given its work in, so the log is read back through this: a family's
    first appearance fixes where that family sits (families of one step that do not overlap keep their order), and the
    numbered calls of one family (`adjudicate-p1-1`, `-2`; `title-judge-r0-1`, `-2`; `concat-d005`) follow by their
    number, which is their input position (TASK-37)."""
    rows = [(call_id, "") for call_id in call_ids]
    return [call_id for call_id, _prompt in _parallel_key(rows)]


def _parallel_key(rows: list[tuple[str, str]]) -> list[tuple[str, str]]:
    first: dict[str, int] = {}
    for index, (call_id, _prompt) in enumerate(rows):
        first.setdefault(_family(call_id), index)

    def key(row: tuple[str, str]) -> tuple[int, int]:
        return (first[_family(row[0])], _position(row[0]))
    return sorted(rows, key=key)


class FakeCpa:
    """Answers each ask() with the next scripted completion text (or a failure record).  The step-6 cover brief is
    answered with COVER_BRIEF and the title judge with `judge` (then JUDGE_PASS), without taking a scripted answer.

    Thread-safe (TASK-31): the calls are logged under one lock and read back in serial order (`_parallel_key`).  The
    title judge's runs of ONE judge call (`title-judge-r0-1`, `-2`) are asked concurrently; they share that call's
    scripted verdict, and the next judge call in the round takes the next one."""

    def __init__(self, responses, *, judge=(), delay: tuple[float, float] = (0.0, 0.0), readings=None, merges=None,
                 pick=(), polish=(), blind_read=(), cover_blind_read=(), writing_canon=None, context=None, quality=(), spoiler=()):
        self.responses = list(responses)
        self.writing_canon = writing_canon   # a callable(prompt) -> answer text; every hit "not the same word" if None
        self.pick = list(pick)            # one ranking answer per title-pick call; the original order after they run out
        self.polish = list(polish)        # one polish answer per title-polish call; identity polish after they run out
        self.blind_read = list(blind_read)  # one blind-read answer per title-blind-read call; all-PASS after they run out
        self.cover_blind_read = list(cover_blind_read)  # one answer per cover-blind-read call; all-PASS after they run out
        self.spoiler = list(spoiler)      # one answer per cover-spoiler-read call; "not spoiled" after they run out
        self.readings = readings if readings is not None else READING   # a text, or {run: text}
        self.merges = list(merges) if merges is not None else [MERGE]   # one per ask; the last repeats
        self.context = context            # the title-context answer: a text or a callable(prompt) -> text (None text = a failed call); all found false if unset
        self.judge = list(judge)          # one verdict per judge call (its runs share it); JUDGE_PASS after they run out
        self.quality = list(quality)      # the same for the writing judge's runs (-q1, -q2); QUALITY_PASS after
        self._quality_taken: dict[str, str] = {}
        self._rows: list[tuple[str, str]] = []
        self.meter = InFlight(delay)
        self._lock = threading.Lock()
        self._judge_taken: dict[str, str] = {}

    @property
    def calls(self) -> list[str]:
        return [call_id for call_id, _prompt in _parallel_key(self._rows)]

    @property
    def prompts(self) -> list[str]:
        return [prompt for _call_id, prompt in _parallel_key(self._rows)]

    @property
    def title_prompts(self) -> list[str]:
        """The prompts of the title rounds (title, title-regen-N), without the clip-understanding calls before them."""
        return [prompt for call_id, prompt in _parallel_key(self._rows)
                if call_id == "title" or call_id.startswith("title-regen-")]

    def _quality_answer(self, call_id: str) -> str:
        group = _QUALITY_RUN.sub("", call_id)          # title-judge-r0-q1 and -q2 are one writing-judge call
        with self._lock:
            if group not in self._quality_taken:
                index = len(self._quality_taken)
                self._quality_taken[group] = self.quality[index] if index < len(self.quality) else QUALITY_PASS
            return self._quality_taken[group]

    def _judge_answer(self, call_id: str) -> str:
        if is_pair(call_id):
            return QUALITY_PASS              # the pair item passes unless a test scripts the writing judge's pair runs itself
        if is_quality(call_id):
            return self._quality_answer(call_id)
        group = _family(call_id)          # title-judge-r0-1 and -2 are one judge call
        with self._lock:
            if group not in self._judge_taken:
                index = len(self._judge_taken)
                self._judge_taken[group] = self.judge[index] if index < len(self.judge) else JUDGE_PASS
            return self._judge_taken[group]

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None, json_object=False, source=None):
        down = "--fallback" in call_id      # the fallback model's route is down too unless an answer was scripted for it
        with self.meter:
            if is_judge(call_id):
                text = self._judge_answer(call_id)
            elif is_polish(call_id):
                with self._lock:
                    text = self.polish.pop(0) if self.polish else None if down else default_polish_answer(prompt_text)
            elif is_blind_read(call_id):
                with self._lock:
                    text = (self.blind_read.pop(0) if self.blind_read else None if down
                            else default_blind_read_answer(prompt_text))
            elif is_cover_blind_read(call_id):
                with self._lock:
                    text = (self.cover_blind_read.pop(0) if self.cover_blind_read else None if down
                            else default_cover_blind_read_answer(prompt_text))
            elif is_pick(call_id):
                with self._lock:
                    text = self.pick.pop(0) if self.pick else None if down else default_pick_answer(prompt_text)
            elif call_id.startswith("cover-spoiler-read"):
                with self._lock:
                    text = self.spoiler.pop(0) if self.spoiler else None if down else SPOILER_NONE
            elif is_entity_settle(call_id):
                text = entity_settle_answer(call_id, prompt_text)
            elif is_writing_canon(call_id):
                text = self.writing_canon(prompt_text) if callable(self.writing_canon) else writing_canon_answer(prompt_text)
            elif call_id.startswith("title-read-"):
                run = int(re.match(r"title-read-(\d+)", call_id).group(1))
                text = self.readings[run] if isinstance(self.readings, dict) else self.readings
            elif call_id.startswith("title-context"):
                text = context_answer(prompt_text) if self.context is None else (
                    self.context(prompt_text) if callable(self.context) else self.context)
            elif call_id.startswith("title-merge"):
                with self._lock:
                    text = self.merges.pop(0) if len(self.merges) > 1 else self.merges[0]
            elif call_id.startswith("cover-layout-mend") and (not self.responses or '"candidates"' in str(self.responses[0])):
                text = fake_layout_mend(prompt_text)
            elif call_id.startswith("cover-column-rows-") and (not self.responses or '"cover_lines"' not in str(self.responses[0])):
                raw = prompt_text.split("现行封面文字：", 1)[1].split("\n", 1)[0]
                lines = [p.strip() for p in raw.split(" / ") if p.strip()]
                rows = [{"text": s[k:k + 4], "punch": i == len(lines) - 1}
                        for i, line in enumerate(lines) for s in [line.replace(" ", "")] for k in range(0, len(s), 4)]
                if len(rows) == 1 and len(rows[0]["text"]) > 1:
                    t = rows[0]["text"]
                    rows = [{"text": t[:1], "punch": True}, {"text": t[1:], "punch": True}]
                text = json.dumps({"cover_lines": lines, "column_rows": rows}, ensure_ascii=False)
            elif call_id.startswith("name-consistency") and not self.responses:
                text = json.dumps([{"group": g, "is_name": False, "spelling": "", "places": [], "reason": "fake"}
                                   for g in re.findall(r'"group":\s*"(g\d+)"', prompt_text)], ensure_ascii=False)
            elif is_semantic_challenge(call_id) and not self.responses:
                text = semantic_challenge_hold_answer(prompt_text)
            else:
                with self._lock:
                    text = (COVER_BRIEF if call_id == "cover-brief" else COVER_EMOTE if call_id == "cover-emote"
                            else None if down and not self.responses else self.responses.pop(0))
        with self._lock:
            self._rows.append((call_id, prompt_text))
        if text is None:
            return {"call_id": call_id, "model": model, "effort": effort, "rc": 1, "elapsed_s": 0.1,
                    "response_text": "", "stderr_tail": "CPA_HTTP_ERROR (fake)"}
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                "response_text": text, "stderr_tail": ""}


def keep_all_agent_reply(call_id: str, prompt_text: str, overrides: dict | None = None) -> str:
    """What the step-3 playbook agent (call ids `agent{tag}-NNN`) is told when a test only needs step 3 to get through: plan
    nothing to look up, then draft and finalise every cue of the prompt's `bcut` as it stands.  `overrides` (doubt id -> row
    fields) changes single rows.  The turn is the call's number, as playbook_step3 counts them."""
    turn = int(call_id.rsplit("-", 1)[1])
    if turn == 1:
        return json.dumps({"action": "plan", "doubts": [], "tools": []}, ensure_ascii=False)
    cues = json.JSONDecoder().raw_decode(prompt_text.split("初始转写与片长：", 1)[1])[0]["bcut"]
    rows = []
    for index, cue in enumerate(cues, 1):
        row = {"id": f"d{index:03d}", "state": "KEEP", "final_text": cue["text"], "confidence": "高",
               "affects_meaning": False, "drop": False, "reason": "synthetic evidence"}
        rows.append({**row, **(overrides or {}).get(row["id"], {})})
    if turn == 2:
        return json.dumps({"action": "draft", "rows": rows}, ensure_ascii=False)
    return json.dumps({"action": "final", "self_check": "checked evidence and all cues", "rows": rows}, ensure_ascii=False)


def is_agent_call(call_id: str) -> bool:
    return re.fullmatch(r"agent[bc]?-\d{3,}", call_id) is not None


class IdCpa:
    """Answers each adjudication prompt by the doubt ids it contains: `rows` overrides a row by id, `omit` drops
    an id from the answer, and every other id gets KEEP (TASK-5: every cue is a doubt).  Thread-safe (TASK-31)."""

    def __init__(self, rows=None, omit=(), delay: tuple[float, float] = (0.0, 0.0)):
        self.rows = {r["id"]: r for r in (rows or [])}
        self.omit = set(omit)
        self._rows: list[tuple[str, str]] = []
        self.meter = InFlight(delay)
        self._lock = threading.Lock()

    @property
    def calls(self) -> list[str]:
        return [call_id for call_id, _prompt in _parallel_key(self._rows)]

    @property
    def prompts(self) -> list[str]:
        return [prompt for _call_id, prompt in _parallel_key(self._rows)]

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None, json_object=False, source=None):
        del json_object
        if is_agent_call(call_id):       # the playbook path (single-speaker and linked clips): rows override by id
            with self._lock:
                self._rows.append((call_id, prompt_text))
            return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1, "complete": True,
                    "usage": {"total_tokens": 10}, "attempts": 1, "stderr_tail": "",
                    "response_text": keep_all_agent_reply(call_id, prompt_text, self.rows)}
        ids = list(dict.fromkeys(re.findall(r'"id": "(d\d+|维护者\d+|k\d+)"', prompt_text)))
        if is_semantic_challenge(call_id):
            with self.meter, self._lock:
                self._rows.append((call_id, prompt_text))
            return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                    "response_text": semantic_challenge_hold_answer(prompt_text), "stderr_tail": ""}
        if is_writing_canon(call_id):
            with self.meter, self._lock:
                self._rows.append((call_id, prompt_text))
            return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                    "response_text": writing_canon_answer(prompt_text), "stderr_tail": ""}
        with self.meter:
            out = []
            for doubt_id in ids:
                if doubt_id in self.omit:
                    continue
                out.append(self.rows.get(doubt_id, {"id": doubt_id, "state": "KEEP", "final_text": "",
                                                    "confidence": "高", "affects_meaning": False,
                                                    "reason_key": "同音", "basis": "默认保留"}))
        with self._lock:
            self._rows.append((call_id, prompt_text))
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                "response_text": json.dumps(out, ensure_ascii=False), "stderr_tail": ""}


class FakeDanmaku:
    def __init__(self, xml: bytes = b"<i></i>", segments: dict | None = None):
        self.xml = xml
        self.calls: list[str] = []
        self.segments = segments or {}   # other segment file name -> bytes, or an exception to raise

    def fetch(self, remote_path):
        self.calls.append(remote_path)
        other = self.segments.get(remote_path.rsplit("/", 1)[-1])
        if isinstance(other, Exception):
            raise other
        return self.xml if other is None else other

    def names(self, remote_dir):
        return list(self.segments)


def pin_fake_host(monkeypatch, root: str = "/r") -> None:
    """A test that runs a command (cli.main binds the task) over a fake media host whose directories lie outside the task:
    the fake host's root is the run's work root.  A run writes only under its task root (task_root.confine)."""
    monkeypatch.setenv("MANUAL_LANE_WORK_ROOT", root)


def make_ctx(tmp_path: Path, *, remote, cpa, session=None, released=(), reviewer_labels=None,
             danmaku_xml: bytes = b"<i></i>", bcut_text: str | None = None, boundary=None,
             remote_dir: str = "/r/clip") -> Ctx:
    """A clip context on disk: BCUT transcript, clip window of cues 6..40, empty state."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    srt_path = tmp_path / "bcut.srt"
    srt_path.write_text(bcut_text if bcut_text is not None else srt(), encoding="utf-8")
    clip = {"cid": "clip", "recording_date": "2026-10-24", "source_name": "src.flv", "start_ms": 10_000,
            "end_ms": 80_000, "start_cue": 6, "end_cue": 40, "hook": "测试钩子",
            "mac_bcut_srt": str(srt_path), "remote_dir": remote_dir}
    state = ClipState.create(tmp_path / "state" / "clip.json", clip=clip, session=session or SESSION)
    state.data["released"] = [{"reason": r} for r in released]
    if reviewer_labels is not None:
        state.data["reviewer_labels"] = reviewer_labels
    state.save()
    adapters = Adapters(remote=remote, cpa=cpa, danmaku=FakeDanmaku(danmaku_xml))
    return Ctx(state=state, session=state.data["session"], clip_dir=tmp_path / "clips" / "clip",
               remote_dir=remote_dir, adapters=adapters)


def _push_srt(rows):
    return "\n".join(f"{i}\n{si.fmt_ts(a)} --> {si.fmt_ts(b)}\n{t}\n" for i, (a, b, t) in enumerate(rows, 1))


def with_cut_probe(ctx: Ctx) -> Ctx:
    """The clip's cut record step 2 writes (ffprobe of cut.mp4): the clip's audio identity the listening table's keys carry."""
    probe = ctx.clip_dir / "cut" / "probe.json"
    probe.parent.mkdir(parents=True, exist_ok=True)
    probe.write_text(json.dumps({"format": {"duration": "70.000000", "size": "1234567"}}), encoding="utf-8")
    return ctx


def push_dir(tmp_path, clip, rows):
    """A hand push on disk (subs/final.srt, speaker/speaker.srt, subs/review.tsv, boundary/decision.json) for rows
    (start, end, speaker, text), every row high confidence."""
    src = tmp_path / "push"
    for d in ("subs", "speaker", "boundary"):
        (src / d).mkdir(parents=True, exist_ok=True)
    (src / "subs/final.srt").write_text(_push_srt([(a, b, t) for a, b, _s, t in rows]), encoding="utf-8")
    (src / "speaker/speaker.srt").write_text(_push_srt([(a, b, f"[{s}] {t}") for a, b, s, t in rows]), encoding="utf-8")
    head = "no\ttid\tstart\tend\tspeaker\ttext\ttext_conf\tspeaker_conf\talt\tbasis\tbcut_text\n"
    body = "".join(f"{i}\tB{i}\t{a}\t{b}\t{s}\t{t}\t高\t高\t\t依据\t{t}\n" for i, (a, b, s, t) in enumerate(rows, 1))
    (src / "subs/review.tsv").write_text(head + body, encoding="utf-8")
    (src / "boundary/decision.json").write_text(json.dumps({"adopted": {"start_ms": clip["start_ms"],
                                                                        "end_ms": clip["end_ms"]}}), encoding="utf-8")
    return src


def rules_with(tmp_path: Path, monkeypatch, **sections) -> None:
    """Point MANUAL_LANE_RULES at a copy of assets/manual_lane/lane_rules.json with some fields changed
    (sections: {section: {key: value}}), for a test that needs a switch off or another number."""
    from src.autoslice.manual_lane.lane_rules import RULES_FILE

    doc = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    for name, fields in sections.items():
        doc[name].update(fields)
    path = tmp_path / "lane_rules.test.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("MANUAL_LANE_RULES", str(path))


def screen_remote(*, playing=True, subtitles=None, broken=(), no_output=(), on_other=None) -> FakeRemote:
    """A media host for step 4's picture reading (read_screen_subtitles.py): the script `s4-screen-<mode>` answers every
    requested frame.  `playing` is whether a watched video is on screen; `subtitles` maps a cue index to the screen
    subtitle read in that cue's frames (screen frames read none); `broken` is the passes (screen/cue) whose frames
    all fail to read; `no_output` the passes whose script leaves no result file.  Other scripts go to `on_other`."""
    subtitles = subtitles or {}

    def script(name, body, remote):
        if not name.startswith("s4-screen-"):
            return on_other(name, body, remote) if on_other else RemoteResult(0, "", "")
        mode = name.removeprefix("s4-screen-")
        if mode in no_output:
            return RemoteResult(1, "", "tool failed")
        frames = json.loads(remote.files[f"/r/clip/speaker/{mode}-frames.json"])["frames"]
        model, _, _ = vision_models()
        rows, calls = [], []
        for f in frames:
            if mode in broken:
                rows.append({"id": f["id"], "t": f["t"], "ok": False, "error": "URLError"})
            else:
                text = subtitles.get(int(f["id"][1:].split("-")[0]), "") if mode == "cue" else ""
                rows.append({"id": f["id"], "t": f["t"], "ok": True, "video_playing": playing,
                             "video_subtitle": text if playing else "", "subtitle_language": "中文" if text else "无"})
            calls.append({"kind": "subtitle", "t": f["t"], "model": model, "effort": "low", "rc": 0,
                          "elapsed_s": 0.1, "usage": {"input_tokens": 1000, "output_tokens": 50}})
        doc = {"question": "q", "model": model, "frames": rows, "calls": calls}
        remote.files[f"/r/clip/speaker/{mode}-out.json"] = json.dumps(doc, ensure_ascii=False).encode()
        return RemoteResult(0, "", "")

    return FakeRemote(on_script=script)


# ----- the media host's own conditions (the controller runs on the media host) -------------------------------------------
class HostFiles:
    """`FakeRemote.files` for a host whose paths are real: a remote path is a file on this machine."""

    def __getitem__(self, path: str) -> bytes:
        if not Path(path).is_file():
            raise KeyError(path)
        return Path(path).read_bytes()

    def __setitem__(self, path: str, data: bytes) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(data)

    def __contains__(self, path: object) -> bool:
        return Path(str(path)).is_file()

    def get(self, path: str, default=None):
        return self[path] if path in self else default


class SameDirRemote(LocalRemote):
    """The remote of `run --on-media-host`: the lane's own LocalRemote (put/get/sha256 on the real file system, a file
    copied onto itself left alone), so a clip's local directory and its remote directory are one directory.  What a script
    does is scripted as with FakeRemote (`on_script(name, body, remote)`; `remote.files[path] = data` writes the file where
    the script would have), and nothing is executed: no ffmpeg, no ssh."""

    REAL_SCRIPTS = ("revise-copy-cut", "redo-replace-source", "redo-discard-source", "redo-clean-remote", "compile-clean")      # plain mkdir/cp/mv/rm

    def __init__(self, scripts_dir: str, on_script=None):
        super().__init__(scripts_dir=scripts_dir)
        self._scripted = FakeRemote(on_script=on_script)
        self._scripted.files = HostFiles()      # type: ignore[assignment]

    files = property(lambda self: self._scripted.files)
    scripts = property(lambda self: self._scripted.scripts)

    @property
    def on_script(self):
        return self._scripted.on_script

    @on_script.setter
    def on_script(self, fn) -> None:
        self._scripted.on_script = fn

    def run_script(self, *, name, body, timeout):
        """A script that only moves files (REAL_SCRIPTS) is run, because the host's file system is the real one here and the
        lane's own copy and replace must meet it; any other (ffmpeg, ssh, models) is scripted."""
        if name in self.REAL_SCRIPTS:
            with self._scripted._lock:
                self._scripted.scripts.append((name, body))
            return super().run_script(name=name, body=body, timeout=timeout)
        return self._scripted.run_script(name=name, body=body, timeout=timeout)


ROOT_ONLY_CALLS = ("s10-registry-row", "s8-published-status", "s8-first-publication", "s8-first-digests", "s6-published-titles", "s7-online-tags", "s8-title-receipt", "s8-used-packages", "s5-online-intro")


class RootOnlyRegistry:
    """The media host's registry conditions: the publication registry, the first-publication receipt and the first manifest
    are root-only, so this process reading them directly fails and only the root boundary (the script `history_reader.py`
    run under `sudo -n`, which `answer` plays by running `title_history.serve` as root) gets them back.  Installed over
    whatever registry loader the test has put in place, so install it after the registry fixture.

    Two ways to make this process unable to read:
    - `unreadable=[paths]`: every file under these paths really is unreadable (permission bits 000, restored only while
      `answer` plays root), so the code under test raises what it raises on the host (the registry loader's
      PermissionError, `evidence_identity.file_sha256`'s plain OSError, ...), not an exception we picked.  The test must
      run as an ordinary user (it is skipped as root, who reads everything).
    - without it, the registry and builder readers are replaced by ones that raise PermissionError.  Kept only for tests whose
      registry is a stub (rows in a lambda, no files) so there is nothing to make unreadable."""

    def __init__(self, monkeypatch, *, root_fails: str | None = None, unreadable=None):
        from src.autoslice import publication_registry
        from src.autoslice.lane_publish import authority as same_bv_authority
        from src.autoslice.manual_lane import title_history

        self.calls: list[tuple[str, dict]] = []
        self.as_root = False
        self.root_fails = root_fails
        self._locked: dict[Path, int] = {}
        if unreadable is not None:
            self.lock(unreadable)
            return

        def guarded(real, what):
            def read(*args, **kwargs):
                if not self.as_root:
                    raise PermissionError(f"[Errno 13] Permission denied: {what}")
                return real(*args, **kwargs)
            return read

        monkeypatch.setattr(publication_registry, "load_publication_registry",
                            guarded(publication_registry.load_publication_registry, "publication_registry.runtime.v1.json"))
        monkeypatch.setattr(title_history, "load_publication_registry",
                            guarded(title_history.load_publication_registry, "publication_registry.runtime.v1.json"))
        for name in ("build", "replay_first"):
            monkeypatch.setattr(same_bv_authority, name, guarded(getattr(same_bv_authority, name), "the first-publication receipt"))

    def lock(self, roots) -> None:
        import pytest

        if os.geteuid() == 0:
            pytest.skip("root reads every file: files cannot be made unreadable to this process")
        for root in map(Path, roots):
            for path in ([root] if root.is_file() else sorted(root.rglob("*"))):
                if path.is_file() and not path.is_symlink() and path not in self._locked:
                    self._locked[path] = path.stat().st_mode & 0o777
                    path.chmod(0)

    def _set_modes(self, readable: bool) -> None:
        for path, mode in self._locked.items():
            path.chmod(mode if readable else 0)

    def answer(self, name: str, body: str, read_file) -> RemoteResult | None:
        """The boundary's answer to the script `name`, or None when it is not a boundary script."""
        from src.autoslice.manual_lane import title_history

        if name not in ROOT_ONLY_CALLS:
            return None
        assert "sudo -n" in body and "history_reader.py" in body            # run through the root wrapper, as the titles are
        request = json.loads(read_file(shlex.split(root_commands(body)[0])[-2]))
        self.calls.append((name, request))
        if self.root_fails:
            return RemoteResult(1, "", self.root_fails)
        self.as_root = True
        self._set_modes(True)
        try:
            return RemoteResult(0, json.dumps(title_history.serve(request), ensure_ascii=False), "")
        finally:
            self.as_root = False
            self._set_modes(False)


class RealMediaHost:
    """The conditions a hand push meets on the media host, as one object for the tests of any command that writes a clip's
    directory or a remote directory: (1) the local clip directory IS the remote one (`remote_dir(cid)` is `clip_dir(cid)`,
    SameDirRemote), (2) the registry and the receipt are root-only (`root_only_registry`).  `script(inner)` is the host's
    script table: the root-boundary scripts are answered as root, any other goes to `inner`."""

    def __init__(self, tmp_path: Path, monkeypatch):
        self.monkeypatch = monkeypatch
        self.task = tmp_path / "task"
        self.registry: RootOnlyRegistry | None = None
        self.inner = None
        self.remote = SameDirRemote(str(tmp_path / "host-scripts"), on_script=self._on_script)

    def clip_dir(self, cid: str) -> Path:
        return self.task / "clips" / cid

    def remote_dir(self, cid: str) -> str:
        return str(self.clip_dir(cid))

    def root_only_registry(self, *, root_fails: str | None = None, unreadable=None) -> RootOnlyRegistry:
        self.registry = RootOnlyRegistry(self.monkeypatch, root_fails=root_fails, unreadable=unreadable)
        return self.registry

    def script(self, inner) -> None:
        self.inner = inner

    def _on_script(self, name, body, remote):
        if self.registry is not None and (answer := self.registry.answer(name, body, lambda p: Path(p).read_bytes())) is not None:
            return answer
        return self.inner(name, body, remote) if self.inner else RemoteResult(0, "", "")

    def adapters_for(self, cpa=None):
        return lambda _remote_dir: Adapters(remote=self.remote, cpa=cpa, danmaku=FakeDanmaku())
