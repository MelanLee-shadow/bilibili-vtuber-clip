"""Step 6 cover: text blocks on the chosen cover (70-cover; the skill's cover_blocks.py lays them out, the media host runs it).

A cover whose words are one strip beside the face looks like every other cover of the stream.  维护者, after
10 samples: seven of ten covers read better with two or three blocks of text on the one picture, each next to the person
who says it, in its own colour and tilt, with no black strip and no big mask turning the background into dots.  So the
cover step, once it has chosen a cover, tries the same picture again with blocks:

1. what each zone of the picture holds is measured (cover_blocks_run.py capacity: the skill renderer, the real font);
2. one model call (purpose `cover-blocks`, the model and tier of `cover-text-fix`) writes the blocks: the words of each
   row, who says them, which zone, which block is the punchline; every row must be found in the final subtitles, the
   current cover lines or the title (`grounded`), shaped for the renderer, and clean by the checks the cover lines pass;
3. the renderer lays them out (cover_blocks_run.py render).  A refusal the words can fix (no room in the zone at the floor
   size, or no layout with every block at its floor and the punchline the largest: BLOCKS_NONE_QUALIFIED) goes back to the
   writer once with its reason and the measured capacity (the usual "write it again shorter" of 70-cover), at most
   `cover.blocks_writes` calls in all, the second one recorded in `Outcome.rewrote_for`;
4. the pixel replay, the face rule of the skill's face_zones.py (nothing is checked twice here: the render's own audit
   reads the glyph mask) and the thumbnail check (cover_thumb.post_render, the one check every drawn cover passes) must pass.
   When the judge's only complaint is a character it reads as another (「“狗”被写成了“拘”」), the one glyph definition measured it
   there (cover_thumb.post_render): a Chinese character measured alike, the same blocks are drawn once more with it in the second
   font (spec glyph_fonts) and read again; measured distinct, or a Latin letter or digit measured alike (COVER_GLYPH_AMBIGUOUS for
   the review, admin 12-12), the doubt is not a veto.

Any other end keeps the chosen cover as it is: the current layout stays, nothing stops, the reason is a PROCESS line."""
from __future__ import annotations

import hashlib
import itertools
import json
import re
import unicodedata
from pathlib import Path
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .. import provider_failure_class as pfc
from .adapters import remote_python, root_script
from .lane_rules import rules
from . import channel, title_understanding
from .step_io import REMOTE_TOOLS, _local, _render, _run_remote, ask_json

if TYPE_CHECKING:
    HOST: str
    from .cover_thumb import ThumbVerdict
    from .state import CpaEvent
    from .runner import Ctx

pfc.install_dynamic_aliases({"HOST": (channel, "HOST")})

BLOCKS_TOOL = REMOTE_TOOLS / "cover_blocks_run.py"
SKILL_MODULES = ("face_zones.py", "cover_blocks.py", "glyph_twins.py")      # the skill's modules render_cover.py loads from beside itself


def skill_modules(renderer: Path) -> dict[str, Path]:
    """The skill's sibling modules of `renderer` that exist: they travel with it to the media host (an older skill has none)."""
    return {name: path for name in SKILL_MODULES if (path := renderer.parent / name).is_file()}
FIXABLE = ("BLOCKS_NO_ROOM", "BLOCKS_INVALID", "BLOCKS_NONE_QUALIFIED")      # refusals different words can answer, unless the picture holds none (holds_punch)
MAX_BLOCKS, MAX_ROWS, MAX_CHARS, MAX_TOTAL_ROWS = 4, 3, 12, 5    # the skill's own caps (cover_blocks.py)
_PUNCTUATION = re.compile(r"[\s，。、；：！？…「」“”\"'·\-—~～,.!?:;]")


def norm(text: str) -> str:
    return _PUNCTUATION.sub("", text)


@dataclass
class Outcome:
    applied: bool = False
    image: str = ""                 # local path of the blocks cover (png), when applied
    reason: str = ""                # why the current layout stays, when not applied
    result: dict[str, Any] = field(default_factory=dict)
    writes: int = 0
    rewrote_for: str = ""           # the refusal code the second write answered ("" when the first write was enough)
    switched: list[str] = field(default_factory=list)   # characters redrawn in the second font after the glyph measure said alike
    verdict: dict[str, Any] = field(default_factory=dict)   # the post-render check's verdict of `image` (its sha256 is the picture's identity)
    process: list[str] = field(default_factory=list)
    frame_refused: bool = False     # the refusal is the picture's: no zone of it holds a punch line, so other words are no answer


def holds_punch(capacity: Mapping[str, Any]) -> bool:
    """Whether any zone of the picture holds a punch line at the punchline floor (cover_blocks_run.py capacity: the skill lists only
    stacks of at least 3 characters, `layout_min_punch_chars`).  None does: the words are not what the layout is refused for."""
    return any(entry for zone in capacity.values() for key, entry in zone.items() if key.startswith("punch_"))


def _iou(a: Sequence[float], b: Sequence[float]) -> float:
    ox, oy = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    if ox <= 0 or oy <= 0:
        return 0.0
    inter = ox * oy
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def faces_of(row: Mapping[str, Any]) -> tuple[list[int], list[list[int]], list[list[int]]] | str:
    """(host face, the other people's faces left to right, boxes kept whole) of a rendered candidate, in its own picture's
    pixels; or why the picture cannot take blocks.  The spec's `face` of a group cover spans everybody: the host's face is the
    measured one."""
    spec = row.get("spec")
    if not spec:
        return "候选没有记 spec"
    if spec.get("live_face_masks") or spec.get("unverified_face_masks"):
        return "底图带逐像素的脸蒙版，多块字不处理"
    host = row.get("face_measured") or spec.get("main_face")
    if not host:
        return "没有量到主播的脸"
    guests = [g for g in (row.get("guest_faces_measured") or [row.get("guest_face_measured")]) if g]    # a record may hold [None]: no guest measured
    guests.sort(key=lambda box: box[0])
    keep = [box for box in [*(spec.get("keep") or []), *(spec.get("unverified_face_regions") or [])]
            if _iou(box, host) < 0.5 and not any(_iou(box, g) >= 0.5 for g in guests)]
    return list(host), [list(g) for g in guests], [list(k) for k in keep]


def _clamp_canvas(box: object) -> list[int] | None:
    if not isinstance(box, Sequence) or isinstance(box, (str, bytes)) or len(box) != 4:
        return None
    x0, y0, x1, y1 = (max(0, min(1920, int(round(float(box[0]))))), max(0, min(1080, int(round(float(box[1]))))),
                      max(0, min(1920, int(round(float(box[2]))))), max(0, min(1080, int(round(float(box[3]))))))
    return [x0, y0, x1, y1] if x1 > x0 and y1 > y0 else None


def host_body_boxes(row: Mapping[str, Any], host_face: Sequence[int]) -> tuple[list[int] | None, list[int] | None]:
    """(host_person, host_head) in cover pixels from already-measured frame data (live_host_blur.region and crop_plan.head_top)."""
    raw_spec = row.get("spec")
    spec: Mapping[str, Any] = raw_spec if isinstance(raw_spec, Mapping) else {}
    raw_blur = spec.get("live_host_blur")
    blur: Mapping[str, Any] = raw_blur if isinstance(raw_blur, Mapping) else {}
    person = _clamp_canvas(spec.get("host_person")) or _clamp_canvas(blur.get("region"))
    if person is not None and _iou(person, host_face) <= 0:
        person = None
    head = _clamp_canvas(spec.get("host_head"))
    head_top = spec.get("host_head_top")
    raw_cp = row.get("crop_plan")
    crop_plan: Mapping[str, Any] = raw_cp if isinstance(raw_cp, Mapping) else {}
    crop = spec.get("crop")
    if head_top is None and isinstance(crop_plan.get("head_top"), (int, float)) and isinstance(crop, Sequence) and len(crop) == 3 and float(crop[2]) > 0:
        head_top = max(0, round((float(crop_plan["head_top"]) - float(crop[1])) * 1920 / float(crop[2])))
    if head is None:
        if person is not None and person[1] < host_face[1]:
            top = min(person[1], int(round(head_top))) if isinstance(head_top, (int, float)) else person[1]
            head = [person[0], max(0, top), person[2], int(host_face[1])]
        elif isinstance(head_top, (int, float)) and int(round(head_top)) < host_face[1]:
            head = [int(host_face[0]), max(0, int(round(head_top))), int(host_face[2]), int(host_face[1])]
    return person, head


def block_spec(row: Mapping[str, Any]) -> dict[str, Any] | str:
    """The chosen candidate's spec as the picture the blocks go on, or why it cannot be."""
    found = faces_of(row)
    if isinstance(found, str):
        return found
    host, guests, keep = found
    person, head = host_body_boxes(row, host)
    spec = {k: v for k, v in row["spec"].items() if k not in ("lines", "layout", "column_rows", "rows", "at", "blur", "blur_src")}
    body = {**({"host_person": person} if person is not None else {}), **({"host_head": head} if head is not None else {})}
    return {**spec, **body, "face": host, "main_face": host, "keep": keep, "block_guests": [{"name": None, "face": g} for g in guests]}


def _is_bracket_note(row: str) -> bool:
    s = row.strip()
    return (s.startswith("（") and s.endswith("）")) or (s.startswith("(") and s.endswith(")"))


def shape_problem(value: Any) -> str:
    """What is wrong with the writer's answer as blocks (the skill's caps), else ''.  `blocks: []` opts out cleanly."""
    blocks = value.get("blocks") if isinstance(value, dict) else None
    if isinstance(blocks, list) and len(blocks) == 0:
        return ""
    if not isinstance(blocks, list) or not 2 <= len(blocks) <= MAX_BLOCKS:
        return f"blocks 要 2 到 {MAX_BLOCKS} 块（或为空数组保留单块大字）"
    zones = [b.get("zone") if isinstance(b, dict) else None for b in blocks]
    if len(set(zones)) != len(zones):
        return "每块要用不同的位置"
    if sum(bool(b.get("punch")) for b in blocks if isinstance(b, dict)) != 1:
        return "要且只要一块 punch=true"
    total_rows = 0
    for block in blocks:
        rows = block.get("rows") if isinstance(block, dict) else None
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS or any(
                not isinstance(r, str) or not r.strip() or len(r) > MAX_CHARS for r in rows):
            return f"每块 1 到 {MAX_ROWS} 行，每行 1 到 {MAX_CHARS} 个字：{json.dumps(rows, ensure_ascii=False)}"
        total_rows += len(rows)
        for r in rows:
            if r.count("（") < r.count("）") or r.count("(") < r.count(")"):
                return f"括号未成对闭合：{r}"
        if block.get("punch") and all(_is_bracket_note(r) for r in rows):
            return "括号客观状态注记不能单独充当 punch=true 主块"
    if total_rows > MAX_TOTAL_ROWS:
        return f"全图总行数 {total_rows} 超过上限 {MAX_TOTAL_ROWS} 行"
    return ""


def verbatim_problem(blocks: Sequence[Mapping[str, Any]], lines: Sequence[str]) -> str:
    """Layout-only invariant for step 6 multi-beat covers: the blocks may group 3 lines into 2 blocks (e.g. 2 rows
    above + 1 punchline row below) or 3 blocks, or wrap a beat across rows, as long as the characters in reading order
    match `lines` verbatim (zero characters added, deleted, reworded or reordered)."""
    flat_shown = "".join(re.sub(r"\s+", "", str(r).strip()) for b in blocks for r in b["rows"])
    flat_want = "".join(re.sub(r"\s+", "", str(x).strip()) for x in lines)
    if flat_shown == flat_want:
        return ""
    shown = [" / ".join(str(r).strip() for r in b["rows"]) for b in blocks]
    return (f"这一步只负责把已过审的封面字排进画面不同位置（允许 2+1 上下分块或逐行分块），不许增删改字或调换顺序；"
            f"定下的封面字：{json.dumps(list(lines), ensure_ascii=False)}；你写的是：{json.dumps(shown, ensure_ascii=False)}")


def adopted_problem(blocks: Sequence[Mapping[str, Any]], lines: Sequence[str]) -> str:
    """What differs between the blocks' words and the lines a later step adopted, else ''.  A long adopted line without spaces
    may wrap across rows inside its single block without failing on the synthetic row-join space."""
    compact_shown = [re.sub(r"\s+", "", "".join(str(r).strip() for r in b["rows"])) for b in blocks]
    compact_want = [re.sub(r"\s+", "", str(x).strip()) for x in lines]
    if len(blocks) == len(lines) and compact_shown == compact_want:
        return ""
    shown = [" ".join(str(r).strip() for r in b["rows"]) for b in blocks]
    return f"块文字必须正是复审定下的封面字 {json.dumps(list(lines), ensure_ascii=False)}，一行一块、顺序不变、不增不删不改字；你写的是 {json.dumps(shown, ensure_ascii=False)}"


def ungrounded(blocks: Sequence[Mapping[str, Any]], pool: str, names: Sequence[str]) -> list[str]:
    """The rows whose words are in neither the final subtitles, the current cover lines nor the title.  A 「名字：原话」 row
    may begin with a participant's name, which the subtitles carry as a speaker, not as words."""
    fans_n = norm(str(channel.text().get("fans_name") or "")).casefold()
    known = {norm(n).casefold() for n in names if n} | {"sc", "观众", "弹幕", "水友", "网友"} | ({fans_n} if fans_n else set())
    out = []
    for block in blocks:
        for row in block["rows"]:
            text = norm(row)
            if text and text not in pool and not (text.casefold() in known or any(text.casefold().startswith(n) and text[len(n):] in pool for n in known if n)):
                out.append(row)
    return out


def said_order(blocks: Sequence[dict[str, Any]], cues: Sequence[str], names: Sequence[str]) -> list[dict[str, Any]]:
    """The blocks in the order their words were SAID (the renderer reads its list that way: first said on top, same height left
    first).  Every place a block's first row (a 「名字：原话」 row without the name) stands in the final cues' text, read across
    cue edges, is a moment it may have been said at.  The writer's own order stays when the cues can have been said in it (a
    phrase said twice is no proof of the order); else the nearest order the cues allow; when a block is in no cue (a cover line or
    the title) or no order fits, the writer's order stands: the prompt asks for it."""
    flat = "".join(norm(cue) for cue in cues)
    known = [n for n in (norm(x) for x in names) if n]

    def moments(block: Mapping[str, Any]) -> list[int]:
        if str(block.get("who") or "").strip().lower() in {"sc", "观众", "弹幕", "水友", "网友"} or any(_is_bracket_note(str(r)) for r in block["rows"]):
            return []
        for row in block["rows"]:
            text = norm(row)
            for want in [text, *(text[len(n):] for n in known if text.startswith(n) and len(text) > len(n))]:
                found = [m.start() for m in re.finditer(f"(?={re.escape(want)})", flat)] if want else []
                if found:
                    return found
        return []

    where = [moments(b) for b in blocks]
    if not all(where):
        return list(blocks)
    for order in itertools.permutations(range(len(blocks))):        # the writer's own order first, then the nearest others
        at = -1
        for i in order:
            later = [m for m in where[i] if m > at]
            if not later:
                break
            at = later[0]
        else:
            return [blocks[i] for i in order]
    return list(blocks)


def capacity_text(result: Mapping[str, Any]) -> str:
    cap = result["capacity"]
    out = []
    for zone, entry in cap.items():
        label = zone if not zone.startswith("guest:") else f"{zone}（画面里从左到右的第 {int(zone[6:]) + 1} 位嘉宾旁）"
        out.append(f"- {label}: " + "；".join(f"{key}={json.dumps(value, ensure_ascii=False)}" for key, value in entry.items()))
    def _clear_chars(z: str) -> int:
        e = cap.get(z) if isinstance(cap, Mapping) else None
        return next((int(v.get("chars") or 0) for k, v in (e.items() if isinstance(e, Mapping) else ()) if k.endswith("_clear") and isinstance(v, Mapping)), 0)
    def _any_chars(z: str) -> int:
        e = cap.get(z) if isinstance(cap, Mapping) else None
        return max((int(v.get("chars") or 0) for v in (e.values() if isinstance(e, Mapping) else ()) if isinstance(v, Mapping)), default=0)
    if "left" in cap and "right" in cap and _clear_chars("left") <= 3 and _clear_chars("right") <= 3 and _any_chars("head") >= 6 and _any_chars("chest") >= 6:
        out.append("（当前底帧人物居中占满两侧，左右无宽裕空白：优先采用 head 单行顶空横幅 + chest 下胸横幅的上下两块布局，不要往左右窄边塞块）")
    return "\n".join(out)


def _remote_run(ctx: Ctx, cid: str, payload: dict[str, Any]) -> dict[str, Any]:
    """One run of cover_blocks_run.py on the media host: its result (the tool's answer, a refusal included).  `cid` names the
    call (its job file and step); the tool names its result and pictures by the job's own `id`, so those are fetched by it."""
    rd, ident = ctx.remote_dir, payload["id"]
    local_job = _local(ctx, f"cover/job-{cid}.json")
    local_job.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    ctx.adapters.remote.put(BLOCKS_TOOL, f"{rd}/cover/cover_blocks_run.py")
    ctx.adapters.remote.put(local_job, f"{rd}/cover/job-{cid}.json")
    res = _run_remote(ctx, f"s6-cover-{cid}", root_script(remote_python(f"{rd}/cover/cover_blocks_run.py {rd}/cover/job-{cid}.json"),
                                                        env=(), owned=f"{rd}/cover", recursive=True), timeout=1800)
    local = _local(ctx, f"cover/cand/{ident}.result.json")
    try:
        ctx.adapters.remote.get(f"{rd}/cover/cand/{ident}.result.json", local)
        result = json.loads(local.read_text(encoding="utf-8"))
    except (RuntimeError, OSError, ValueError):
        return {"status": "TOOL_FAILED", "code": f"BLOCKS_TOOL_RC{res.rc}", "message": (res.stdout + res.stderr)[-300:]}
    if result.get("status") == "RENDERED":
        for ext in ("png", "jpg"):
            ctx.adapters.remote.get(f"{rd}/cover/cand/{ident}.{ext}", ctx.clip_dir / f"cover/cand/{ident}.{ext}")
    return result


def glyph_doubts(ctx: Ctx, job: Mapping[str, Any], pairs: Sequence[Sequence[str]], lines: Sequence[str]) -> list[dict[str, Any]] | None:
    """The skill's glyph_twins.doubt for each [shown, read_as] pair, measured on the media host where the fonts are (cover_blocks_run.py
    glyph): the answers, or None when the tool gave none."""
    ident = "glyph-" + "".join(f"{ord(c):x}" for pair in pairs for c in pair)[:40]
    result = _remote_run(ctx, ident, {"op": "glyph", "renderer": job["renderer"], "styles": job["styles"], "font": job["font"],
                                      "out": f"{ctx.remote_dir}/cover/cand", "id": ident, "pairs": [list(p) for p in pairs], "lines": list(lines)})
    return result.get("doubts") if result.get("status") == "GLYPH" else None


def candidate_check(ctx: Ctx, cid: str, width: int, lines: Sequence[str], identity: str, job: Mapping[str, Any] | None,
                    expect_sha: str | None, *, punch_line: str | None = None) -> tuple[ThumbVerdict, list[CpaEvent]]:
    """cover_thumb.post_render of step 6's candidate `cid`: the picture on this machine is the file that becomes the cover, the glyph
    doubts (when the job is known) are measured on the media host."""
    from .cover_thumb import post_render
    return post_render(ctx, cid, image=ctx.clip_dir / f"cover/cand/{cid}.png", lines=list(lines), identity=identity, width=width, expect_sha=expect_sha,
                       punch_line=punch_line,
                       measure=(lambda pairs: glyph_doubts(ctx, job, pairs, lines)) if job is not None else None)


def is_written_cover(choice: Mapping[str, Any], cover: bytes, candidate: bytes | None = None) -> bool:
    """Whether `cover` is the picture step 6 (or the review) wrote as cover.png: what choose.json recorded at the write (`cover`), the blocks
    picture step 6 recorded (`cover_blocks`, older records), or, for a record that says neither, the chosen candidate's own file (the review
    writes both)."""
    digest = hashlib.sha256(cover).hexdigest()
    blocks = ((choice.get("cover_blocks") or {}).get("result") or {}) if (choice.get("cover_blocks") or {}).get("applied") else {}
    return digest in {(choice.get("cover") or {}).get("image_sha256"), blocks.get("image_sha256")} or (candidate is not None and cover == candidate)


def switched_of(verdict: Mapping[str, Any]) -> list[str]:
    """The characters the post-render check measured alike to the one the judge read them as: they go to the second font."""
    return sorted({str(d["shown"]) for d in verdict.get("glyph_doubts") or [] if d.get("status") == "COLLISION_SWITCH"})


def try_blocks(cv: Any, winner: Mapping[str, Any], cover_lines: Sequence[str], *, title: str, identity: str, names: Sequence[str],
               subtitles: str, plain: str, cues: Sequence[str] = (), text_problems: Callable[[list[str]], list[str]], tag: str = "",
               run: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
               ask: Callable[..., tuple[Any, str]] | None = None,
               thumb: Callable[..., Mapping[str, Any]] | None = None,
               fact_check: Callable[[list[str]], tuple[bool, str]] | None = None,
               adopted: bool = False) -> Outcome:
    """Blocks on the chosen candidate `winner`, or the reason it stays as it is.  `subtitles`: the numbered final subtitles
    for the prompt; `plain`: their words, the pool every row is looked up in; `cues`: the cues' texts in time order (the order the blocks were said in); `text_problems`: the checks the cover lines pass.
    `adopted`: `cover_lines` are words a later step (the review) already adopted: the writer only lays them out, one block per line, in
    that order, each block's rows joined by a space being the line itself (`adopted_problem`); it may not add, drop, reword or reorder."""
    ctx: Ctx = cv.ctx
    out = Outcome()
    cfg = rules("cover")
    if not cfg.get("blocks_enabled"):
        out.reason = "多块字在 lane_rules.cover.blocks_enabled 里关着"
        return out
    from .step6_cover import COVER_RENDERER
    if "BLOCKS_SCHEMA" not in COVER_RENDERER.read_text(encoding="utf-8"):
        out.reason = f"装的封面技能（{COVER_RENDERER}）没有多块字：该装本仓库钉的版本"
        return out
    cands_doc: dict[str, Any] = {}
    if not adopted and getattr(ctx, "clip_dir", None) is not None:
        cands_p = Path(ctx.clip_dir) / "title/candidates.json"
        if cands_p.is_file():
            try:
                loaded = json.loads(cands_p.read_text(encoding="utf-8"))
                cands_doc = loaded if isinstance(loaded, dict) else {}
            except (OSError, ValueError):
                cands_doc = {}
        if cands_doc.get("cover_mode") == "giant":
            out.reason = "成对构思指定极简巨字模态，不拆多块"
            return out
    spec = block_spec(winner)
    if isinstance(spec, str):
        out.reason = spec
        return out
    rd = ctx.remote_dir
    cid = f"{winner['id']}-blocks{tag}"           # a redraw after the cover's words changed (step 9) has a tag: step 6's picture stays
    job = {"renderer": cv.job["renderer"], "styles": cv.job["styles"], "font": cv.job["font"],
           "out": f"{rd}/cover/cand", "id": cid, "spec": spec,
           "font_routing": cv.job.get("font_routing", False),
           "recent_font_ids": cv.job.get("recent_font_ids") or [],
           "recent_style_ids": cv.job.get("recent_style_ids") or [], "content_sha256": cv.job.get("content_sha256")}
    run = run or (lambda kind, payload: _remote_run(ctx, f"{cid}-{kind}", payload))
    ask = ask or ask_json
    capacity = run("capacity", {**job, "op": "capacity"})
    if capacity.get("status") != "CAPACITY":
        out.reason = f"量放字容量没有结果（{capacity.get('code')}）"
        return out
    pool = norm(plain + "".join(cover_lines) + title)
    host_name = channel.HOST
    speakers = cv.job.get("line_speakers") or []
    lines = " / ".join(f"{t}（{speakers[i] if i < len(speakers) and speakers[i] else host_name}）" for i, t in enumerate(cover_lines))
    guests = (f"画面里除了{host_name}还有 {len(capacity['guests'])} 位嘉宾（guest:0 起，按脸从左到右排序）。" if capacity["guests"]
              else f"画面里只有{host_name}，没有嘉宾，不要用 guest 位置。")
    verbatim_beats = [] if adopted else (list(cover_lines) if cands_doc.get("cover_mode") == "blocks" else [])
    reasons = ("\n复审已经定下封面字，只能照这些字排版：每行字各成一块，块的顺序和字都不许动（块里分行的话，各行用空格连起来就是原来那一行）。"
               f"定下的封面字：{json.dumps(list(cover_lines), ensure_ascii=False)}\n" if adopted
               else (f"\n题封写手已定下封面字 {json.dumps(verbatim_beats, ensure_ascii=False)}：这一步只排版（可排成 2 块如上方 2 行+下方 1 行笑点，或排成 3 块散在各区），字一个不改、不增不删、不换顺序，绝不返回空数组。\n"
                     if verbatim_beats else ""))
    for attempt in range(1, int(cfg.get("blocks_writes", 2)) + 1):
        prompt = _render("cover_blocks_write.md", title=title, lines=lines, guests=guests, capacity=capacity_text(capacity),
                         reasons=reasons, context=subtitles, pairing_line=title_understanding.clip_pairing_line(ctx))

        from .normalize import canon_text
        allowed_who = {norm(n).casefold() for n in names if n} | {norm(host_name).casefold(), norm(channel.text()["fans_name"]).casefold(),
                                                       "sc", "观众", "弹幕", "水友", "网友", "队友", ""}

        def _canon_blocks(raw_blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
            cleaned = []
            for b in raw_blocks:
                c_rows = [canon_text(str(r).strip())[0].strip() for r in b["rows"]]
                cleaned.append({**b, "rows": c_rows})
            return cleaned

        def problem(value: Any) -> str:
            if found := shape_problem(value):
                return found
            blocks = _canon_blocks(value["blocks"])
            if not blocks:
                return "多位置封面必须排成 2–3 块，不能返回空数组" if verbatim_beats else ""
            if adopted and (found := adopted_problem(blocks, cover_lines)):
                return found
            if verbatim_beats and (found := verbatim_problem(blocks, verbatim_beats)):
                return found
            for b in blocks:
                if all(_is_bracket_note(r) and norm(r.strip()[1:-1]).casefold() == norm(host_name).casefold() for r in b["rows"]):
                    return f"禁止用括号主播名「{b['rows'][0]}」单独凑块；若单句无需拆多块请返回 blocks: []"
                who_n = norm(unicodedata.normalize("NFKC", str(b.get("who") or ""))).casefold()
                if who_n and not any(who_n == k or (k and (who_n in k or k in who_n)) for k in allowed_who):
                    return f"未知说话人「{b.get('who')}」（只填本场已知人物、{host_name}、观众/弹幕或留空）"
                joined = "".join(b["rows"])
                if "：" in joined or ":" in joined:
                    prefix = norm(unicodedata.normalize("NFKC", re.split(r"[：:]", joined, maxsplit=1)[0])).casefold()
                    if prefix and not any(prefix == k or (k and (prefix in k or k in prefix)) for k in allowed_who):
                        return f"封面署名「{prefix}」不在本场已知人物或观众名单中"
            rows = [r for b in blocks for r in b["rows"]]
            return "；".join(text_problems(rows))
        answer, why = ask(ctx, f"cover-blocks-{attempt}", prompt, purpose="cover-blocks", cpa_calls=cv.calls, problem=problem,
                          shape="COVER_BLOCKS_SHAPE", goes_on=True, json_object=True)
        out.writes = attempt
        if answer is None:
            out.reason = f"块文字第 {attempt} 次没有可用的回答：{why[:200]}"
            reasons = f"\n上一次的回答不能用：{why[:300]}\n请改正后重写。\n"
            continue
        raw_ans_blocks = _canon_blocks(answer["blocks"])
        if not raw_ans_blocks:
            out.reason = "写手保留单句/双行极简大字版式，不拆多块"
            break
        blocks = raw_ans_blocks if adopted else said_order(raw_ans_blocks, cues, names)
        shown_lines = [" ".join(b["rows"]) for b in blocks]
        if lost := ungrounded(blocks, pool, names):
            if fact_check is not None:
                f_ok, f_why = fact_check(shown_lines)
            elif ask is ask_json:
                from .runner import StepOutcome
                from . import title_acceptance
                from .step6_title import title_judge
                support = title_acceptance.support_of_receipt(title_acceptance.load_receipt(ctx.clip_dir).receipt, title)
                f_verdict = title_judge(ctx, f"{cid}-fact-{attempt}", subtitles, title, shown_lines, cv.calls,
                                        exaggeration_support=support)
                f_ok = not isinstance(f_verdict, StepOutcome) and (f_verdict.get("cover") or {}).get("overall") != "FAIL"
                f_why = f_verdict.note if isinstance(f_verdict, StepOutcome) else "；".join((f_verdict.get("cover") or {}).get("fail_reasons") or ["事实核验未过"])
            else:
                f_ok, f_why = False, "未经事实判官核验的新增字句：" + "、".join(lost)
            if not f_ok:
                out.reason = f"多块文案事实核验未过：{f_why[:200]}"
                reasons = f"\n上一版分块未通过事实红线核对：{f_why[:260]}\n请严格依据字幕事实重写，不编造、不张冠李戴。\n"
                continue
        punch_str = next((" ".join(b["rows"]) for b in blocks if b.get("punch")), shown_lines[-1] if shown_lines else "")

        def _call_thumb(target_cid: str) -> Mapping[str, Any]:
            return thumb(target_cid, shown_lines, punch_line=punch_str) if thumb else {}
        result = run(f"render{attempt}", {**job, "op": "render", "blocks": blocks})
        out.result = result
        if result.get("status") == "RENDERED":
            out.image = str(ctx.clip_dir / f"cover/cand/{cid}.png")
            verdict = _call_thumb(cid)
            if verdict.get("status") == "FAIL" and (switch := switched_of(verdict)):
                again = run(f"render{attempt}-glyph", {**job, "op": "render", "blocks": blocks, "glyph_fonts": switch, "id": f"{cid}-glyph"})
                out.process.append(f"多块字：判官把 {'、'.join(switch)} 读成了别的字，实测画成同一个样子（{verdict.get('reason', '')[:120]}）："
                                   f"这些字改用第二字体重画（{'画好了' if again.get('status') == 'RENDERED' else again.get('code')}）")
                if again.get("status") != "RENDERED":
                    out.image, out.reason, out.result = "", f"{again.get('code')}：{str(again.get('message'))[:240]}", again
                    break
                out.image, out.result, out.switched = str(ctx.clip_dir / f"cover/cand/{cid}-glyph.png"), again, switch
                verdict = _call_thumb(f"{cid}-glyph")
            out.verdict = dict(verdict)
            if verdict.get("status") == "FAIL":
                out.image, out.reason = "", f"缩略图过不了：{verdict.get('reason', '')[:160]}"
                break
            out.applied, out.reason = True, ""
            break
        out.reason = f"{result.get('code')}：{str(result.get('message'))[:240]}"
        if result.get("code") not in FIXABLE:
            break
        if not holds_punch(capacity["capacity"]):
            out.frame_refused = True
            out.reason += "；这张图的各块位置都放不下笑点，是画面的拒绝，不再回写"
            break
        out.rewrote_for = str(result.get("code"))
        shorter = ("没有一种排法能让每块都放到下限字号以上、又让笑点块是最大的一块：把超出位置容量的那块适当写短，"
                   if out.rewrote_for == "BLOCKS_NONE_QUALIFIED" else "把放不下的那块写短，")
        reasons = (f"\n上一版分块 {json.dumps(blocks, ensure_ascii=False)} 排不进这张图：{out.reason}\n"
                   f"请换一版：{shorter}或改放到容量够的位置，必要时合并成 2 块；仍然只用字幕里有的话。\n")
    out.process.append(
        f"多块字：{winner['id']} 的这张图上试了 {out.writes} 次块文字{'（第 2 次回写：' + out.rewrote_for + '）' if out.rewrote_for and out.writes > 1 else ''}（{'采用' if out.applied else '留现行版式：' + out.reason}）"
        + (f"；{'；'.join(' / '.join(b['rows']) + '@' + b['zone'] for b in out.result['blocks'])}；笑点字 {out.result['punch_font_size']}px；脸：{'嘴和下巴放开（不压会让字变小）' if out.result['face_audit']['lower_ok'] else '整张脸都没压'}"
           if out.applied else ""))
    return out


def shown_cover_lines(clip_dir: Path, fallback: Sequence[str]) -> list[str]:
    """The lines of the picture that is the cover: the blocks' rows when the blocks picture is the one written as the cover (the record's
    `cover` image is the blocks' image), else `fallback` (the candidate's lines).  A blocks record of an earlier picture (step 6's, after a
    review drew the words again) says nothing about this cover."""
    try:
        choose = json.loads((clip_dir / 'cover/cand/choose.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        choose = {}
    cb_doc = choose.get('cover_blocks') if isinstance(choose, dict) else None
    if isinstance(cb_doc, dict) and cb_doc.get('applied') is True:
        result = cb_doc.get('result') if isinstance(cb_doc.get('result'), dict) else {}
        written = (choose.get('cover') or {}).get('image_sha256')
        blks = result.get('blocks')
        if isinstance(blks, list) and blks and (written is None or written == result.get('image_sha256')):
            rows = [' '.join(str(r) for r in (b.get('rows') or []) if str(r).strip()) for b in blks if isinstance(b, dict)]
            if rows := [r for r in rows if r]:
                return rows
    return [str(x) for x in fallback]
