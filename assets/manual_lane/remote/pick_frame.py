#!/usr/bin/env python3
"""pick_frame.py CUT.mp4 FRAME_DIR OUT.json T1,T2,... [AVOID.json [FAR1,FAR2,...]]

Cover frame choice (skill 7, and the 692 review).  For each candidate time, extract one full-resolution frame (the cut
is 1920x1080, so boxes read from it are in that space) and ask the CPA vision route whether the picture shows an
unrelated page or UI.  The first suitable CLEAN frame is read once more for boxes:
every block of viewers' text or room overlay wherever it sits (for camera-window framing avoidance, never local blurring), the host's face, the host's body (the reference of the cover's
generated layers) and the guest's body (the guest's layer of a composed cover).  The host is identified from the
frame and nameplate, allowing the headwear actually shown instead of assuming her ears are visible.
When its measured host face is below the cover size preference, the remaining near times are also checked.

A frame that looks like the base frame of a cover this stream already has (AVOID.json, step6_cover.base_avoid: the
same recording within SAME_TIME_S seconds, or her face's 16x16 dHash within SAME_FACE_BITS of that cover's) is passed
over for the next one; only when every frame is such a repeat is the first of them taken (`repeat_forced`).  Her face
box in each frame is the face reading's own answer (the layout's face does not stay in one place: a box carried from
another frame finds nothing alike, 2026-11-25 calibration).

Before that, the whole cut is looked at for the host's signature move (owner 2026-11-14: a clip that has a classic
action, such as squatting down holding her head when shy, takes its screenshot there): frames every ACTION_STEP_S
seconds are tiled into numbered sheets and each sheet is asked once; when several sheets have one, one more question
picks among them. When AVOID.json includes a mood, these sheets instead nominate matching expressions.
They require a visible face, even for the first choice.

OUT.json = {"chosen": seconds or null, "action": {"t", "what"} or {"t": null, "why"}, "checked": [{t, verdict, text}], "calls": [{kind, t, model, rc, elapsed_s, usage}], "boxes": {"danmaku": [[x0,y0,x1,y1]...],
"person": [[...]...], "face": [[...]...], "guest": [[...]...]} or null}.  A box read that fails leaves boxes null; the caller then uses the fixed layout.

Runs on OCI3 under the root wrapper that loads cpa.env (CPA_BASE_URL / CPA_API_KEY); the key is never printed.
"""
import base64
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import TYPE_CHECKING

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))



# the one definition of a call outcome and of channel windows, shared with cpa_text.py, listen_windows.py and agy_cli.py
sys.path.insert(0, os.environ.get("MANUAL_LANE_REMOTE_REPO") or os.path.abspath(os.path.join(os.path.dirname(__file__), "../../..")))
from src.autoslice import provider_failure_class as pfc


_LANE_RULES_MOD_NAME = "src.autoslice.manual_lane.lane_rules"
_lane_rules_import_failed = False
_orig_rules_fn = None
_models_cache_key = None
_models_cache_val = None
_models_cache_at = 0.0


def _load_lane_rules_module():
    """Return the live `lane_rules` module via O(1) `sys.modules` lookup so monkeypatched `lane_rules.rules`
    and `MANUAL_LANE_RULES` / `MANUAL_LANE_MODELS_FILE` edits are observed immediately without import lock overhead."""
    global _lane_rules_import_failed, _orig_rules_fn
    mod = sys.modules.get(_LANE_RULES_MOD_NAME)
    if mod is not None:
        _lane_rules_import_failed = False
        if _orig_rules_fn is None:
            _orig_rules_fn = getattr(mod, "rules", None)
        return mod
    if _lane_rules_import_failed:
        return None
    try:
        from src.autoslice.manual_lane import lane_rules
        if _orig_rules_fn is None:
            _orig_rules_fn = getattr(lane_rules, "rules", None)
        return lane_rules
    except ImportError:
        _lane_rules_import_failed = True
        return None


def _stat_sig(path_str):
    if not path_str:
        return None
    try:
        st = os.stat(path_str)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _rules_cache_sig(lr_mod):
    load_cached = getattr(lr_mod, "_load_cached", None) if lr_mod is not None else None
    if load_cached is not None and hasattr(load_cached, "cache_info"):
        ci = load_cached.cache_info()
        return (ci.misses, ci.currsize)
    return None


def _lookup_cached_models(env_vision, env_fallback, env_pg, env_rules, env_models, lr_mod, is_patched_rules, now):
    """Return `(hit_value_or_None, cache_key_or_None)` for `_models()` with zero syscalls on default fast path."""
    if is_patched_rules:
        return None, None
    cache_sig = _rules_cache_sig(lr_mod)
    if (
        not env_models
        and not env_rules
        and _models_cache_val is not None
        and _models_cache_key == (env_vision, env_fallback, env_pg, "", None, "", None, cache_sig)
        and (now - _models_cache_at) < 0.05
    ):
        return _models_cache_val, _models_cache_key
    cache_key = (
        env_vision,
        env_fallback,
        env_pg,
        env_rules,
        _stat_sig(env_rules),
        env_models,
        _stat_sig(env_models),
        cache_sig,
    )
    if _models_cache_val is not None and _models_cache_key == cache_key and (
        env_models or env_rules or (now - _models_cache_at) < 0.05
    ):
        return _models_cache_val, cache_key
    return None, cache_key


def _models():
    """(vision_model, fallback_model, fallback_low_effort, fallback_min_tokens) from lane_rules `cpa`."""
    global _models_cache_key, _models_cache_val, _models_cache_at
    env_vision = os.environ.get("MANUAL_LANE_VISION_MODEL")
    env_fallback = os.environ.get("MANUAL_LANE_FALLBACK_MODEL")
    env_pg = os.environ.get("MANUAL_LANE_TITLE_PURE_GEMINI", "").strip().lower()
    env_rules = os.environ.get("MANUAL_LANE_RULES", "")
    env_models = os.environ.get("MANUAL_LANE_MODELS_FILE", "")
    lr_mod = _load_lane_rules_module()
    rules_fn = getattr(lr_mod, "rules", None) if lr_mod is not None else None
    is_patched_rules = rules_fn is not None and _orig_rules_fn is not None and rules_fn is not _orig_rules_fn
    now = time.monotonic()
    hit, cache_key = _lookup_cached_models(
        env_vision, env_fallback, env_pg, env_rules, env_models, lr_mod, is_patched_rules, now
    )
    if hit is not None:
        return hit

    primary = env_vision or "gpt-6.2-sol"
    fallback = env_fallback
    effort, min_tokens = "low", 32768
    try:
        if rules_fn is None:
            raise ImportError("lane_rules unavailable")
        sec = rules_fn("cpa")
        try:
            tp = rules_fn("title_pipeline")
        except KeyError:
            tp = {}
        pg_on = True if env_pg in {"1", "true", "yes", "on"} else (False if env_pg in {"0", "false", "no", "off"} else bool(tp.get("pure_gemini")))
        if env_vision is None:
            primary = str(tp["cover_vision_model"]) if (pg_on and tp.get("cover_vision_model")) else str(sec.get("vision_model") or sec.get("model") or primary)
        if fallback is None:
            fallback = (
                str(tp["cover_vision_fallback_model"])
                if (pg_on and tp.get("cover_vision_fallback_model") and primary == tp.get("cover_vision_model"))
                else pfc.configured_fallback_model(primary, sec)
            )
        efforts = sec.get("fallback_efforts")
        if isinstance(efforts, dict):
            effort = str(efforts.get("low") or "low")
        min_tokens = int(sec.get("fallback_min_output_tokens") or min_tokens)
    except (ImportError, KeyError, ValueError, OSError):
        if fallback is None:     # single source of truth via provider_failure_class reading lane_rules.json
            fallback = pfc.configured_fallback_model(primary)
    result = (primary, (fallback if fallback != primary else ""), effort, min_tokens)
    if not is_patched_rules and cache_key is not None:
        _models_cache_key = (*cache_key[:-1], _rules_cache_sig(lr_mod))
        _models_cache_val = result
        _models_cache_at = now
    return result


if TYPE_CHECKING:
    MODEL: str
    FALLBACK_MODEL: str
    FALLBACK_EFFORT: str
    FALLBACK_MIN_TOKENS: int


_DYN_SLOTS = {}
_DYN_SLOTS.update(
    pfc.install_dynamic_attrs(
        {
            "MODEL": lambda: _models()[0],
            "FALLBACK_MODEL": lambda: _models()[1],
            "FALLBACK_EFFORT": lambda: _models()[2],
            "FALLBACK_MIN_TOKENS": lambda: _models()[3],
        }
    )
)


def _active_models():
    live_m, live_fb, live_eff, live_min = _models()
    return (
        _DYN_SLOTS["MODEL"].override_value if _DYN_SLOTS["MODEL"].has_override else live_m,
        _DYN_SLOTS["FALLBACK_MODEL"].override_value if _DYN_SLOTS["FALLBACK_MODEL"].has_override else live_fb,
        _DYN_SLOTS["FALLBACK_EFFORT"].override_value if _DYN_SLOTS["FALLBACK_EFFORT"].has_override else live_eff,
        _DYN_SLOTS["FALLBACK_MIN_TOKENS"].override_value if _DYN_SLOTS["FALLBACK_MIN_TOKENS"].has_override else live_min,
    )


def failure_kind(http, body=b"", seconds=None, text=""):
    """The kind (provider_failure_class) of one failed vision request: its HTTP status (None: no response), the error body,
    how long it ran, and what the client said."""
    return pfc.classify_failure(http, seconds, False, pfc.error_codes(body), text)


def _definite_quota_error(raw):
    """Return a short quota reason when `raw` (JSON text/bytes or error dict) is a definite quota refusal, else None."""
    return pfc.definite_refusal_code(pfc.error_codes(raw))


def _channel():
    """The host's name and how to tell her in a picture, from the channel profile of the deployed repo (the lane names
    the repo, adapters.remote_python; read in place, the tool's own repo); a nameless host when there is no repo."""
    try:
        from src.autoslice.manual_lane import channel
        doc = channel.text()
        return channel.HOST, str(doc.get("picture_body_hint") or ""), str(doc.get("picture_face_hint") or "")
    except (ImportError, ValueError, OSError):
        return "主播", "", ""


HOST, BODY_HINT, FACE_HINT = _channel()
QUESTION = ("这是直播切片的一帧（1920x1080）。画面里是否出现与本段直播内容无关的页面、测试页或界面（例如和直播无关的网页、"
            "测试用的页面标题、系统界面）？如果有，只回答 DIRTY；如果画面干净，只回答 CLEAN。只回答这一个词。")
LEGACY_BOX_QUESTION = ("这是直播画面（1920x1080 像素）。请给出四类矩形，坐标是整幅画面的像素，格式 [x0,y0,x1,y1]：\n"
                "danmaku：画面上每一块叠在直播画面上的界面文字区域：能读出观众文字的（弹幕框、评论列表、礼物栏、SC、点歌单等），"
                "以及直播间叠加的标题牌、装饰字牌（如 SONG LIST、歌单牌、角落标语）和烧录在画面上的字幕条（哪怕只露出半截字）；"
                "还有叠在直播画面上的图片小窗和贴图：表情包、漫画格、Q 版贴纸、装饰图（如角落的食物、礼物图）、数据卡片、"
                "别的画面小窗，有没有字都算，它们不是直播场景本身；"
                "在哪就框哪，压在人物身上的也框；一块一个框，框住整列文字或整张图，宁大勿小；人物身上原本的图案、衣服上的字、"
                "主播抱着的道具不算）；\n"
                "person：主播" + HOST + "本人的身体范围" + (BODY_HINT or "，依据名牌和画面辨认") + "；\n"
                "face：主播" + HOST + "的脸，只框眉毛到下巴、两颊之间（不含头发、耳朵、发饰）" + ("，" + FACE_HINT.strip("，；。") if FACE_HINT else "") + "；\n"
                "guest：画面里除主播" + HOST + "以外的每一位其他人物/主播（无论前景或背景、是否遮挡别人，须包含头饰、角、帽子、发丝和全部可见身体），"
                "每人一个框，宁大勿小；有几位就给几个框。\n"
                "画面里同时出现多位人物（哪怕同为白发或戴帽子）时，先按当场外貌特征与站位认出主播" + HOST
                + "本人放进 person，其余所有人物全部放进 guest，不要漏人，也不要把别的人物放进 person。\n"
                "只输出一个 JSON 对象：{\"danmaku\": [[x0,y0,x1,y1]], \"person\": [[x0,y0,x1,y1]], \"face\": [[x0,y0,x1,y1]], "
                "\"guest\": [[x0,y0,x1,y1]]}；"
                "找不到的类别写空数组，不要编造。")
ACTION_STEP_S = 2.0
ACTION_CELLS = (5, 4)              # columns, rows of one sheet
ACTION_CELL_PX = (384, 216)
ACTION_QUESTION = ("这是一段直播切片按时间顺序抽出的若干帧，拼成一张图，每格左上角的黄色数字是这一格的编号。看主播" + HOST
                   + (f"（{BODY_HINT.strip('，')}）" if BODY_HINT else "") + "：有没有哪一格里她做出了一眼就能认出、带着情绪的标志性动作——"
                   "例如蹲下抱头、双手捂脸、弯腰捂脸、跳起来、趴下、比心？站着说话、摆手、普通手势都不算。"
                   "只输出一个 JSON 对象：{\"cell\": 编号, \"what\": \"动作的简短描述\"}；没有这样的格就输出 {\"cell\": null}。")
ACTION_PICK = ("这几格是同一段直播切片里不同时刻、主播" + HOST + "做出标志性动作的画面，格子左上角是编号。哪一格的动作最完整、"
               "最能一眼认出、最适合当视频封面？只输出一个 JSON 对象：{\"cell\": 编号, \"what\": \"动作的简短描述\"}。")
LEGACY_FACE_QUESTION = ("这是直播切片的一帧（1920x1080）。画面里能不能看清主播" + HOST + "本人的脸"
                 + (f"（{FACE_HINT.strip('，')}）" if FACE_HINT else "") + "？镜头只拍到腿、脚、身体别的部分，脸在画面外，"
                 "或者只有角落里很小的头像、图标、表情贴图，都算看不清。看得清就给出她的脸的像素框 [x0,y0,x1,y1]"
                 "（只框眉毛到下巴、两颊之间，不含头发、耳朵、发饰），只输出一个 JSON 对象 {\"face\": [x0,y0,x1,y1]}；"
                 "看不清只输出 {\"face\": null}。")
HOST_IDENTITY_RULE = (
    "只认这一刻正在直播的角色模型或镜头中的本人；主播可能在左、右或任意位置。"
    "画中屏幕、视频、截图、静态立绘、头像和贴纸里的人，即使与主播长得相同或更大，也不是当前主播或嘉宾。"
    "本人在场时即使脸很小也量她的脸；脸框仅含眉毛到下巴与两颊。"
)
FACE_QUESTION = (
    f"这是 1920x1080 的直播画面，定位主播 {HOST}。{HOST_IDENTITY_RULE}"
    f"辨认时参考当场名牌和造型（{FACE_HINT.strip('，；。') or '按画面辨认'}）。"
    '只输出 JSON {"face": [x0,y0,x1,y1]}；未能量脸时输出 {"face": null, "host_state": "..."}，'
    "host_state 取 HOST_ABSENT（确认本人不在画面）、FACE_HIDDEN（本人在但脸不可见）、HOST_UNVERIFIED（无法辨认）。"
)
BOX_QUESTION = (
    LEGACY_BOX_QUESTION + "\n同一个 JSON 另加 guest_faces：画面里每位其他参与者可见的脸，"
    "只框眉毛到下巴和两颊；哪怕脸在背景也要列出，看不到脸就给空数组，不要编造。\n" + HOST_IDENTITY_RULE
    + "主播本人不在时 person 和 face 都给空数组，另写 host_state=HOST_ABSENT；"
    "本人在但脸不可见写 FACE_HIDDEN；无法辨认写 HOST_UNVERIFIED；能量出本人脸写 HOST_VISIBLE。"
)
# 2026-11-25 calibration (84 same-stream pairs of the 11-23..11-25 cover frames, labelled by eye: same expression and
# pose or not): the 16x16 dHash of each frame's own face box, in 64ths, at most 13 marked 13 of 18 alike pairs and 4 of
# 21 unlike ones on 11-24/25, and 1 of 12 alike, 0 of 33 unlike on 11-23 (her face small in a corner); the person box's
# 8x8 dHash at 16 (the plan's starting point) marked 11 of 30 alike and 17 of 54 unlike.  Weak: it only orders frames.
SAME_FACE_BITS = 13
SAME_TIME_S = 15      # the same recording within 15 s: the same moment (the plan's starting point; 2 of 3 such pairs alike)
FACE_COVERED_FRAC = 0.1
FAR_FRAMES_MAX = 6
# Ordinary cached choices can still use the old protocol; only the current key claims the stronger identity read.
LEGACY_READING_KEY = "\n".join((LEGACY_BOX_QUESTION, ACTION_QUESTION, ACTION_PICK, LEGACY_FACE_QUESTION))


def duration(cut):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", cut],
                         check=True, capture_output=True, text=True).stdout
    return float(out.strip())


def sheet(cut, times, path):
    """One numbered sheet of the frames at `times` (cell k = times[k-1]), as base64 jpeg."""
    from PIL import Image, ImageDraw, ImageFont

    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 24)
    except OSError:
        font = ImageFont.load_default()

    cols = min(ACTION_CELLS[0], len(times))
    rows = (len(times) + cols - 1) // cols
    w, h = ACTION_CELL_PX
    canvas = Image.new("RGB", (cols * w, rows * h))
    draw = ImageDraw.Draw(canvas)
    for k, t in enumerate(times):
        one = path + f".{k}.jpg"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.3f}", "-i", cut,
                        "-frames:v", "1", "-vf", f"scale={w}:{h}", one], check=True)
        with Image.open(one) as im:
            x, y = (k % cols) * w, (k // cols) * h
            canvas.paste(im.convert("RGB"), (x, y))
        os.remove(one)
        draw.rectangle([x, y, x + 44, y + 30], fill="black")
        draw.text((x + 6, y + 2), str(k + 1), fill="yellow", font=font)
    canvas.save(path, quality=85)
    with open(path, "rb") as fh:
        return base64.b64encode(fh.read()).decode("ascii")


def read_cell(text, count):
    match = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        raw = json.loads(match.group(0)) if match else {}
    except ValueError:
        raw = {}
    cell = raw.get("cell")
    if isinstance(cell, int) and not isinstance(cell, bool) and 1 <= cell <= count:
        return cell, str(raw.get("what") or "").strip()
    return None, ""


def sheet_questions(mood):
    if not mood:
        return ACTION_QUESTION, ACTION_PICK
    question = (f"这段直播切片的封面要让人一眼感受到主播{HOST}的心情或状态：{mood}。每格左上角是编号。"
                f"{HOST_IDENTITY_RULE}哪一格她自己的表情最能表现这种状态？看眼睛、嘴和姿势，普通静止表情也可以。"
                "脸看不清、头顶或下巴出画、只有大动作但表情不对的格子都不要选。"
                '只输出 JSON {"cell": 编号, "what": "能看出的表情和姿势"}；没有合适的格子输出 {"cell": null}。')
    return question, question


def reading_key(mood):
    return "\n".join((BOX_QUESTION, *sheet_questions(mood), FACE_QUESTION))


READING_KEY = reading_key("")


def find_action(cut, frame_dir, base, key, mood=""):
    """{"t": seconds, "what": description} of the matching expression or signature move, or {"t": None, "why": ...}."""
    question, pick = sheet_questions(mood)
    length = duration(cut)
    grid = [round(ACTION_STEP_S / 2 + i * ACTION_STEP_S, 3) for i in range(int(length // ACTION_STEP_S))]
    per = ACTION_CELLS[0] * ACTION_CELLS[1]

    def read_sheet(n):
        times = grid[n:n + per]
        image = sheet(cut, times, os.path.join(frame_dir, f"action-{n // per}.jpg"))
        cell, what = read_cell(ask(base, key, image, question, max_tokens=120, kind="action", t=times[0]), len(times))
        return (times[cell - 1], what) if cell else None
    from prefetch import parallel_map      # every sheet is asked whatever the others show: the first alone, then up to `workers`
    found = [f for f in parallel_map(read_sheet, range(0, len(grid), per), frame_read_workers()) if f]
    if not found:
        return {"t": None, "why": f"{len(grid)} 帧里没有相符表情" if mood else f"{len(grid)} 帧里没有标志性动作"}
    t, what = found[0]
    if len(found) > 1:
        image = sheet(cut, [f[0] for f in found], os.path.join(frame_dir, "action-pick.jpg"))
        cell, _ = read_cell(ask(base, key, image, pick, max_tokens=120, kind="action-pick"), len(found))
        if mood and cell is None:
            return {"t": None, "why": "复选未确认相符表情"}
        t, what = found[(cell or 1) - 1]
    # the frame of the sheet the move was seen in is kept as it is: asked again about frames half a second apart, the
    # model took her standing up from the squat as "the most complete" (1305990, 2026-11-14)
    return {"t": t, "what": what, "seen": [{"t": f[0], "what": f[1]} for f in found]}


# Every box of the cover is read in a 1920x1080 view (`fit_1920x1080` / `FRAME_SIZE_FILTER`) and converted back into the
# source frame's own pixel coordinates before anything uses or stores it (goldfish 4 / 1280x720 streams).
BOX_VIEW_W, BOX_VIEW_H = 1920, 1080
FRAME_SIZE_FILTER = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2"


def video_size(cut):
    """(width, height) of the first video stream of `cut` via ffprobe."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", cut],
        check=True, capture_output=True, text=True,
    ).stdout.strip().splitlines()[0]
    w, h = (int(v) for v in out.split("x", 1))
    if w <= 0 or h <= 0:
        raise ValueError(f"invalid video dimensions: {out}")
    return w, h


def _letterbox_params(src_w, src_h):
    """(scale, ox, oy) mapping source `(src_w, src_h)` into `(BOX_VIEW_W, BOX_VIEW_H)` with aspect-ratio padding."""
    scale = min(BOX_VIEW_W / src_w, BOX_VIEW_H / src_h)
    iw, ih = round(src_w * scale), round(src_h * scale)
    return scale, (BOX_VIEW_W - iw) / 2, (BOX_VIEW_H - ih) / 2


def fit_1920x1080(im):
    """RGB 1920x1080 image matching `FRAME_SIZE_FILTER` (aspect-ratio decrease + centered black padding)."""
    from PIL import Image

    rgb = im.convert("RGB")
    src_w, src_h = rgb.size
    if (src_w, src_h) == (BOX_VIEW_W, BOX_VIEW_H):
        return rgb
    scale, ox, oy = _letterbox_params(src_w, src_h)
    iw, ih = max(1, round(src_w * scale)), max(1, round(src_h * scale))
    canvas = Image.new("RGB", (BOX_VIEW_W, BOX_VIEW_H), (0, 0, 0))
    canvas.paste(rgb.resize((iw, ih), Image.LANCZOS), (round(ox), round(oy)))
    return canvas


def to_source_box(box, src_w=BOX_VIEW_W, src_h=BOX_VIEW_H):
    """Convert one [x0, y0, x1, y1] box from the 1920x1080 view into source pixels, clipped; None if invalid/empty."""
    if not (isinstance(box, (list, tuple)) and len(box) == 4
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in box)):
        return None
    vx0, vy0, vx1, vy1 = (float(v) for v in box)
    if vx0 >= vx1 or vy0 >= vy1:
        return None
    if (src_w, src_h) == (BOX_VIEW_W, BOX_VIEW_H):
        sx0, sy0, sx1, sy1 = vx0, vy0, vx1, vy1
    else:
        scale, ox, oy = _letterbox_params(src_w, src_h)
        sx0, sy0 = (vx0 - ox) / scale, (vy0 - oy) / scale
        sx1, sy1 = (vx1 - ox) / scale, (vy1 - oy) / scale
    x0 = max(0, min(src_w, round(sx0)))
    y0 = max(0, min(src_h, round(sy0)))
    x1 = max(0, min(src_w, round(sx1)))
    y1 = max(0, min(src_h, round(sy1)))
    return [x0, y0, x1, y1] if x0 < x1 and y0 < y1 else None


def extract(cut, t, path):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.3f}", "-i", cut,
                    "-frames:v", "1", "-vf", FRAME_SIZE_FILTER, "-q:v", "3", path], check=True)
    with open(path, "rb") as fh:
        return base64.b64encode(fh.read()).decode("ascii")


CALLS = []   # every paid vision request made, for the step's cost record (OUT.json "calls")


def answered_model():
    return CALLS[-1]["model"] if CALLS else _active_models()[0]


def _load_agy_cli():
    return pfc.load_agy_cli()


def _agy_ask(image_b64, question, model, effort, call):
    """`model` through the official `agy` CLI (U600: each model asks Antigravity before CPA), with the same cooldown
    table and concurrency limit as the other tools; the answer text, None when Antigravity does not apply, and an
    exception when it failed or gave nothing: pfc.agy_first, the one order of the channels, goes on to CPA on both."""
    agy = _load_agy_cli()
    if not pfc.agy_usable(agy, model, effort):
        return None
    import tempfile

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="pick-frame-agy-") as tmp:
        path = os.path.join(tmp, "frame.jpg")
        with open(path, "wb") as fh:
            fh.write(base64.b64decode(image_b64))
        text, receipt = agy.ask_vision(question, [(path, 0)], model, effort=effort)
    if not str(text or "").strip():
        raise ValueError("empty answer")
    call.update(model=model, effort=effort, rc=0, transport="agy_cli", agy_model=receipt.get("agy_model"),
                usage=receipt.get("usage") or {}, agy_elapsed_s=round(time.monotonic() - started, 1))
    return str(text).strip()


def _build_vision_body(ep, model, effort, image_b64, question, max_tokens):
    if ep.protocol == "gemini_native":
        return pfc.build_gemini_generate_body(
            prompt=question,
            max_tokens=max_tokens,
            inline_parts=((image_b64, "image/jpeg"),),
        )
    if ep.protocol == "openai_chat":
        return pfc.build_openai_chat_body(
            model=ep.wire_model,
            prompt=question,
            max_tokens=max_tokens,
            images=(("", image_b64),),
        )
    return {"model": model, "reasoning": {"effort": effort}, "max_output_tokens": max_tokens,
            "input": [{"role": "user", "content": [
                {"type": "input_text", "text": question},
                {"type": "input_image", "image_url": "data:image/jpeg;base64," + image_b64}]}]}


def _normalize_vision_reply(protocol, raw_payload):
    if protocol == "gemini_native":
        text, usage, finish, reported = pfc.extract_gemini_generate_reply(raw_payload)
        ok = not raw_payload.get("error") and finish in ("", "STOP") and bool(text.strip())
    elif protocol == "openai_chat":
        text, usage, finish, reported = pfc.extract_openai_chat_reply(raw_payload)
        ok = not raw_payload.get("error") and finish in ("", "stop") and bool(text.strip())
    else:
        return raw_payload
    return {
        "status": "completed" if ok else "incomplete",
        "output_text": text,
        "usage": usage,
        "model": reported,
        "error": raw_payload.get("error"),
        "incomplete_details": {"reason": finish} if not ok and finish else None,
    }


def _protocol_transport(protocol):
    return pfc.protocol_transport(protocol)


def _send_vision(base, key, model, effort, image_b64, question, max_tokens, *, route_call=None, route_salt=None):
    window = pfc.channel_window("cpa", model)
    if window:       # refused earlier: not asked again until the window ends (2026-12-05: 444 repeats of a 403 in an hour)
        raise RuntimeError(f"CPA_QUOTA_REFUSED: channel window open ({window.get('kind')} {window.get('code') or '-'}), not asked")
    ep = pfc.resolve_slot_endpoint(
        model,
        "vision",
        base_url=base,
        api_key=key,
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
    )
    resp_ep = pfc.should_probe_responses_before_chat(ep, base_url=base)
    attempts = (resp_ep, ep) if resp_ep is not None else (ep,)
    capture = route_call is not None
    status = None
    for idx, cur_ep in enumerate(attempts):
        body = _build_vision_body(cur_ep, model, effort, image_b64, question, max_tokens)
        req = urllib.request.Request(cur_ep.url, data=json.dumps(body).encode(), method="POST", headers=cur_ep.headers)
        try:
            with urllib.request.urlopen(req, timeout=240) as resp:
                status = getattr(resp, 'status', None)
                tag = pfc.route_tag(route_salt, getattr(resp, 'headers', {})) if capture else None
                raw_payload = json.loads(resp.read().decode("utf-8"))
            payload = _normalize_vision_reply(cur_ep.protocol, raw_payload)
            if isinstance(payload, dict):
                payload["_transport"] = _protocol_transport(cur_ep.protocol)
            if capture:
                route_call["transport"] = _protocol_transport(cur_ep.protocol)
                reported = payload.get('model') if isinstance(payload, dict) else None
                if not isinstance(reported, str) or not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,128}', reported):
                    reported = 'UNKNOWN'
                route_call.setdefault('route_attempts', []).append({'model': model, 'route_tag': tag,
                    'http_status': status, 'reported_model': reported})
            return payload
        except urllib.error.HTTPError as exc:
            if exc.code in pfc.RESPONSES_FALLBACK_STATUSES and idx + 1 < len(attempts):
                err_bytes = exc.read()
                if pfc.is_endpoint_unsupported_status(exc.code, err_bytes):
                    continue
                exc = urllib.error.HTTPError(exc.url, exc.code, exc.msg, exc.hdrs, io.BytesIO(err_bytes))
            if capture:
                route_call["transport"] = _protocol_transport(cur_ep.protocol)
                route_call.setdefault('route_attempts', []).append({'model': model, 'route_tag': pfc.route_tag(route_salt, exc.headers or {}),
                    'http_status': exc.code, 'error_type': type(exc).__name__})
            raise exc
        except Exception as exc:
            if capture:
                route_call["transport"] = _protocol_transport(cur_ep.protocol)
                route_call.setdefault('route_attempts', []).append({'model': model, 'route_tag': 'UNKNOWN',
                    'http_status': status, 'error_type': type(exc).__name__})
            raise


def _extract_complete_text(payload, call):
    call["usage"] = payload.get("usage") or {}
    text = payload.get("output_text") or ""
    if not text:
        for item in payload.get("output") or []:
            if item.get("type") == "message":
                text += "".join(c.get("text", "") for c in item.get("content") or [])
    items = [i.get("status") for i in payload.get("output") or [] if i.get("type") == "message"]
    if (payload.get("status") != "completed" or payload.get("incomplete_details") or payload.get("error")
            or any(s != "completed" for s in items) or not text.strip()):
        call["incomplete"] = {"status": payload.get("status"), "incomplete_details": payload.get("incomplete_details")}
        raise ValueError(f"CPA vision answer not complete: status={payload.get('status')}")
    return text.strip()


def primary_failure(exc, *, primary_model=None):
    """(reason, how the primary failed in Chinese, the exception to raise when there is no fallback model) for a vision
    request the primary model did not answer.  Any failure moves the call to the fallback model (lane_rules
    cpa._doc, REQUIREMENTS §8): a definite quota refusal, a non-quota HTTP error, an incomplete or empty answer, a
    timeout."""
    active_model = primary_model or _active_models()[0]
    if isinstance(exc, urllib.error.HTTPError):
        body = exc.read()
        quota = _definite_quota_error(body)
        kind = failure_kind(exc.code, body)
        if quota or kind == pfc.BALANCE:
            pfc.close_channel("cpa", active_model, pfc.BALANCE if kind == pfc.BALANCE else kind, quota or "")
            why = f"CPA_QUOTA_REFUSED: HTTP {exc.code} {quota or kind}"
            return why, "额度不足", RuntimeError(why)
        safe_body = pfc.redact_secrets(body.decode("utf-8", "replace"))
        again = urllib.error.HTTPError(exc.url, exc.code, exc.msg, exc.hdrs, io.BytesIO(safe_body.encode("utf-8")))
        return f"HTTP {exc.code} {safe_body[:120]}", "没答成", again
    if isinstance(exc, RuntimeError) and str(exc).startswith("CPA_QUOTA_REFUSED"):
        if not pfc.channel_window("cpa", active_model):       # a 200 payload that carries a quota refusal: close the channel too
            pfc.close_channel("cpa", active_model, pfc.QUOTA, str(exc).rsplit(" ", 1)[-1])
        safe_why = pfc.redact_secrets(str(exc))
        return safe_why, "额度不足", RuntimeError(safe_why)
    safe_msg = pfc.redact_secrets(str(exc))
    return f"{type(exc).__name__}: {safe_msg[:160]}", "没答成", exc


def fallback_failed(call, first, model, fb_exc):
    """The exception a vision call raises when its fallback model did not answer either (the call's note says so too).  The
    failure keeps the fallback's own kind, as step_io._ask_cpa's `reason` does: a cut or unusable answer (ValueError) stays
    one for the caller, which reads it as before."""
    if isinstance(fb_exc, urllib.error.HTTPError):
        fb_body = fb_exc.read()
        fb_code = pfc.redact_secrets(_definite_quota_error(fb_body) or f"HTTP {fb_exc.code}")
        if failure_kind(fb_exc.code, fb_body) == pfc.BALANCE:
            pfc.close_channel("cpa", model, pfc.BALANCE, _definite_quota_error(fb_body) or "")
        call["fallback_note"] = f"{first}，改用 {model} 仍失败（{fb_code}）"
        return RuntimeError(f"CPA_FALLBACK_FAILED: {first}；回退模型 {model} 也不可用（{fb_code}）")
    fb_why = f"{type(fb_exc).__name__}: {pfc.redact_secrets(str(fb_exc))[:120]}"
    call["fallback_note"] = f"{first}，改用 {model} 仍失败（{fb_why}）"
    kind = ValueError if isinstance(fb_exc, ValueError) else RuntimeError
    return kind(f"CPA_FALLBACK_FAILED: {first}；回退模型 {model} 也不可用（{fb_why}）")


def ask(base, key, image_b64, question, max_tokens=64, kind="clean", t=None):
    cur_model, cur_fallback, cur_fb_effort, cur_fb_min_tokens = _active_models()
    call = {"kind": kind, "t": t, "model": cur_model, "effort": "low", "rc": 1}
    CALLS.append(call)
    salt = os.environ.get('MANUAL_LANE_ROUTE_SALT')      # hybrid_vision_command exports the clip's: as for cpa_text --route-salt, no salt records no route
    route_args = {'route_call': call, 'route_salt': salt} if salt else {}
    started = time.monotonic()

    def ask_model(model, effort, is_fallback):
        """One model's channels in the one order (pfc.agy_first): Antigravity, then CPA with the same model."""
        def cpa_leg():
            payload = _send_vision(base, key, model, effort, image_b64, question,
                                   max(max_tokens, cur_fb_min_tokens) if "gemini" in model.lower() else max_tokens, **route_args)
            if isinstance(payload, dict):
                transport = payload.pop("_transport", None)
                if transport:
                    call["transport"] = transport
            quota = None if is_fallback else _definite_quota_error(payload.get("error")) if isinstance(payload, dict) else None
            if quota:
                raise RuntimeError(f"CPA_QUOTA_REFUSED: 200 {quota}")
            text = _extract_complete_text(payload, call)
            call["rc"] = 0
            return text
        return pfc.agy_first(lambda: _agy_ask(image_b64, question, model, effort, call), cpa_leg, label=model,
                             tag="AGY_VISION_FALLBACK_TO_CPA")

    def before_fallback(reason, first):
        call.update(model=cur_fallback, effort=cur_fb_effort, fallback_from=cur_model, fallback_reason=reason)

    try:
        text, first = pfc.ask_with_fallback(
            cur_model, cur_fallback, lambda model, fb: ask_model(model, cur_fb_effort if fb else "low", fb),
            primary_failure=lambda exc: primary_failure(exc, primary_model=cur_model), before_fallback=before_fallback,
            fallback_failure=lambda first, exc: fallback_failed(call, first, cur_fallback, exc))
        if first:
            call["fallback_note"] = f"{first}，改用 {cur_fallback}"
        return text
    finally:
        call["elapsed_s"] = round(time.monotonic() - started, 1)


def face_hash(path, box):
    """Her face's 16x16 dHash (256 bits, hex) in the frame at `path`."""
    from PIL import Image

    with Image.open(path) as im:
        g = im.convert("L").crop(tuple(box)).resize((17, 16), Image.LANCZOS)
    px, bits = g.tobytes(), 0
    for r in range(16):
        for c in range(16):
            bits = (bits << 1) | (px[r * 17 + c] > px[r * 17 + c + 1])
    return f"{bits:064x}"


def face_bits(a, b):
    """The distance of two face hashes in 64ths (a 16x16 hash has 256 bits)."""
    return bin(int(a, 16) ^ int(b, 16)).count("1") / 4


def repeat_of(t, dhash, avoid):
    """Why the frame at `t` (seconds into the cut) repeats a cover of this stream, or None.  `avoid`: {"source", "offset_s"
    (the cut's start on that recording's clock; null for a cut pieced together), "covers": [{cid, source, t_source, dhash}]}."""
    for cover in avoid.get("covers") or []:
        if (cover.get("t_source") is not None and avoid.get("offset_s") is not None and cover.get("source") == avoid.get("source")
                and abs(avoid["offset_s"] + t - cover["t_source"]) < SAME_TIME_S):
            return f"{cover['cid']} 的封面底帧同一时刻（相差 {abs(avoid['offset_s'] + t - cover['t_source']):.1f}s）"
        if dhash and cover.get("dhash") and face_bits(dhash, cover["dhash"]) <= SAME_FACE_BITS:
            return f"{cover['cid']} 的封面底帧脸一样（dHash 距离 {face_bits(dhash, cover['dhash'])}）"
    return None


def read_face(text):
    box = (read_object(text) or {}).get("face")
    if (isinstance(box, list) and len(box) == 4
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in box)):
        x0, y0, x1, y1 = box
        if 0 <= x0 < x1 <= BOX_VIEW_W and 0 <= y0 < y1 <= BOX_VIEW_H:
            return to_source_box([int(v) for v in box])
    return None


def read_object(text):
    match = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        raw = json.loads(match.group(0)) if match else None
    except ValueError:
        return None
    return raw if isinstance(raw, dict) else None


def read_boxes(text, frame_size=(BOX_VIEW_W, BOX_VIEW_H)):
    """{'danmaku': [...], 'person': [...] | None, 'face': [...], 'guest': [...] | None} in `frame_size` pixels.

    Strict keys (`person`, `guest`): missing key, null, non-list, or any invalid/out-of-frame box yields `None`
    so callers keep unknown distinct from an explicit empty `[]`.
    """
    raw = read_object(text)
    if raw is None:
        return None
    src_w, src_h = frame_size
    out = {}
    for key in ("person", "guest", "guest_faces"):
        if key == "guest_faces" and key not in raw:
            continue                 # old cached readings remain valid but do not prove guest-face coverage
        val = raw.get(key)
        if not isinstance(val, list):
            out[key] = None
            continue
        boxes = []
        valid = True
        for box in val:
            converted = to_source_box(box, src_w, src_h)
            if converted is None:
                valid = False
                break
            boxes.append(converted)
        out[key] = boxes if valid else None
    for key in ("danmaku", "face"):
        val = raw.get(key)
        out[key] = ([c for b in val if (c := to_source_box(b, src_w, src_h)) is not None]
                    if isinstance(val, list) else [])
        if key == "danmaku" and (not isinstance(val, list) or len(out[key]) != len(val)):
            # Keep partial UI readings for ordinary crops, but they cannot prove an empty background.
            out["incomplete_ui"] = None
    return out


def face_covered(boxes):
    """Whether any other person's source-pixel box covers at least a tenth of the host's face; None means unknown."""
    if boxes is None or boxes.get("guest") is None:
        return None
    faces = [b for b in boxes.get("face") or [] if isinstance(b, (list, tuple)) and len(b) == 4
             and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in b)
             and b[0] < b[2] and b[1] < b[3]]
    if len(faces) != 1:
        return None
    x0, y0, x1, y1 = faces[0]
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    others = [*boxes["guest"], *(b for b in boxes.get("person") or [] if not (b[0] <= cx <= b[2] and b[1] <= cy <= b[3]))]
    area = (x1 - x0) * (y1 - y0)
    return any(max(0, min(x1, b[2]) - max(x0, b[0])) * max(0, min(y1, b[3]) - max(y0, b[1]))
               >= FACE_COVERED_FRAC * area for b in others)


def look_at_face(row, path, image, t, base_url, key, avoid):
    """(her face box, its hash) when the frame at `t` shows her face, else None; the row records the answer and whether
    the frame repeats a cover of this stream."""
    try:                     # 1645880 (2026-11-15): the cover line fell where the camera showed only her shoes
        text = ask(base_url, key, image, FACE_QUESTION, max_tokens=80, kind="face", t=t)
        state = missing_host_state(text)
        face = read_face(text) if state == "HOST_UNVERIFIED" else None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        row["face"] = f"ERROR {type(exc).__name__}"
        return None
    row["face"] = "FACE" if face else "NOFACE"
    if not face:
        if state != "HOST_UNVERIFIED":
            row["host_state"] = state
        return None
    try:
        dhash = face_hash(path, face)
    except OSError as exc:       # ranking only: the frame is still judged on its moment, the failure recorded
        dhash, row["dhash_error"] = None, type(exc).__name__
    row.update(face_box=face, repeat=repeat_of(t, dhash, avoid))
    return face, dhash


def missing_host_state(text):
    state = (read_object(text) or {}).get("host_state")
    if state in ("HOST_ABSENT", "FACE_HIDDEN"):
        return state
    return "HOST_UNVERIFIED"


def look_at_clean(cut, path, t, base_url, key):
    try:
        image = extract(cut, t, path)
        text = ask(base_url, key, image, QUESTION, kind="clean", t=t)
    except (subprocess.CalledProcessError, urllib.error.URLError, OSError, ValueError) as exc:
        return {"t": t, "verdict": "ERROR", "text": type(exc).__name__}, None
    verdict = "CLEAN" if "CLEAN" in text.upper() and "DIRTY" not in text.upper() else "NOT_CLEAN"
    return {"t": t, "verdict": verdict, "text": text[:40]}, image


def look_at_boxes(image, t, base_url, key, frame_size):
    try:
        text = ask(base_url, key, image, BOX_QUESTION, max_tokens=400, kind="boxes", t=t)
    except (urllib.error.URLError, OSError, ValueError):
        return None, "HOST_UNVERIFIED"
    boxes = read_boxes(text, frame_size)
    state = missing_host_state(text)
    if boxes is not None and state in ("HOST_ABSENT", "FACE_HIDDEN"):
        boxes["face"] = []
        if state == "HOST_ABSENT":
            boxes["person"] = []
    return boxes, state


def host_face(boxes):
    faces = (boxes or {}).get("face") or []
    return faces[0] if len(faces) == 1 else None

def face_height_frac(face, frame_size):
    return (face[3] - face[1]) / frame_size[1] if face else None

def source_face_floor():
    from src.autoslice.manual_lane.lane_rules import rules

    return rules("cover")["face_floor_frac"]

def frame_read_workers():
    """How many candidate frames are asked at once (lane_rules cover.frame_read_workers; prefetch.py)."""
    from src.autoslice.manual_lane.lane_rules import rules

    return rules("cover")["frame_read_workers"]

def search_host_face(times, checked, chosen, base, boxes, frame_size, base_url, key, avoid, *, has_guests, read):
    from cover_host_frame_search import search_host_face as search

    return search(times, checked, chosen, base, boxes, frame_size, base_url, key, avoid,
                  has_guests=has_guests, read=read, ops=globals())


def fallback(first_repeat, first_clean, image):
    """(chosen, base, its image) when no frame was taken on the way: every frame showing her face repeats a cover, the
    first of them (`repeat_forced`); no clean frame shows her face, the first clean one, as before; else nothing."""
    if first_repeat is not None:
        t, image, face, dhash = first_repeat
        return t, {"t": t, "face": face, "dhash": dhash, "repeat_forced": True}, image
    if first_clean is not None:
        return first_clean[0], {}, first_clean[1]
    return None, {}, image


def main(argv):
    if len(argv) >= 4 and argv[1] == "--boxes-only":
        from PIL import Image

        frame_path, out_json = argv[2], argv[3]
        base_url, key, _ = pfc.resolve_api_credentials()
        if not base_url or not key:
            raise SystemExit("CPA_BASE_URL / CPA_API_KEY (or GEMINI_API_KEY / OPENAI_API_KEY) not set (load cpa.env first)")
        with Image.open(frame_path) as im:
            frame_size = im.size
            rgb = fit_1920x1080(im)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=88)
        image_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        boxes, _ = look_at_boxes(image_b64, None, base_url, key, frame_size)
        with open(out_json, "w", encoding="utf-8") as fh:
            json.dump({"boxes": boxes, "frame_size": list(frame_size), "calls": CALLS,
                       "question": BOX_QUESTION, "model": answered_model()},
                      fh, ensure_ascii=False, indent=1)
        return 0
    from cover_host_frame_search import host_search_receipt      # imported here: the tools that only ask a question do not carry these
    from frame_reads import far, near
    from prefetch import Prefetch

    cut, frame_dir, out_json, times = argv[1], argv[2], argv[3], [float(x) for x in argv[4].split(",") if x]
    try:
        frame_size = video_size(cut)
    except (subprocess.CalledProcessError, OSError, ValueError):
        frame_size = (BOX_VIEW_W, BOX_VIEW_H)
    avoid = {}
    if len(argv) > 5:
        with open(argv[5], encoding="utf-8") as fh:
            avoid = json.load(fh)
    far_times = [float(x) for x in argv[6].split(",") if x] if len(argv) > 6 else None
    asked = list(times)          # the caller's frames: the key a later run reuses this reading by
    base_url, key, _ = pfc.resolve_api_credentials()
    if not base_url or not key:
        raise SystemExit("CPA_BASE_URL / CPA_API_KEY (or GEMINI_API_KEY / OPENAI_API_KEY) not set (load cpa.env first)")
    os.makedirs(frame_dir, exist_ok=True)
    mood = avoid.pop("mood", "")
    try:
        action = find_action(cut, frame_dir, base_url, key, mood) if mood else find_action(cut, frame_dir, base_url, key)
    except (subprocess.CalledProcessError, urllib.error.URLError, OSError, ValueError) as exc:
        action = {"t": None, "why": f"选图失败：{type(exc).__name__}"}
    if action.get("t") is not None:
        # For expressions try the other sheet winners before unrelated near frames. Unlike a signature
        # move, every expression must pass the ordinary face check and same-stream comparison.
        preferred = [action["t"]]
        if mood:
            preferred.extend(r["t"] for r in action["seen"] if r["t"] != action["t"])
        times = [*preferred, *[t for t in times if all(abs(t - p) >= 0.01 for p in preferred)]]
    expression = {"mood": mood, "expression": action} if mood else {}
    if mood:
        action = {"t": None}
    checked, chosen, boxes, image = [], None, None, None     # image: none yet when every frame fails to extract
    first_clean = None           # (t, image) of the first clean frame: taken when no clean frame shows her face
    first_repeat = None          # (t, image, face, dhash) of the first frame showing her face that repeats a cover
    base = {}                    # the chosen frame's face and its hash (the next covers of the stream avoid it)
    workers = frame_read_workers()

    env = {"cut": cut, "frame_dir": frame_dir, "base_url": base_url, "key": key, "avoid": avoid, "action_t": action.get("t")}
    ahead = {}              # frames read ahead of the decision, by time (frame_reads.py)
    read_near = lambda item: near(globals(), env, ahead, item)
    read_far = lambda item: far(globals(), env, item)

    with Prefetch(enumerate(times), read_near, workers) as frames:
        for (index, t), (row, image, on_action, seen) in frames:
            checked.append(row)
            if row["verdict"] != "CLEAN":
                continue
            first_clean = first_clean or (t, image)
            if on_action:
                row["repeat"] = repeat_of(t, None, avoid)     # only the same moment repeats
                if not row["repeat"]:
                    chosen, base = t, {"t": t}
                    break
                continue
            if seen and not row["repeat"]:
                chosen, base = t, {"t": t, "face": seen[0], "dhash": seen[1]}
                break
            if seen:
                first_repeat = first_repeat or (t, image, *seen)
    if chosen is None:
        chosen, base, image = fallback(first_repeat, first_clean, image)
    extra, host_search = {}, None
    if chosen is not None:
        on_action = action.get("t") is not None and abs(chosen - action["t"]) < 0.01
        boxes, state = look_at_boxes(image, chosen, base_url, key, frame_size)
        start_face = host_face(boxes)
        if start_face and face_height_frac(start_face, frame_size) < source_face_floor():
            chosen, base, boxes, host_search = search_host_face(
                times, checked, chosen, base, boxes, frame_size, base_url, key, avoid,
                has_guests=far_times is not None, read=read_near,
            )
            host_search["start_face_box"] = start_face
        elif not on_action and not start_face:      # the box reading confirms no face (1587650: her face read, no box): far frames
            from cover_host_frame_search import search_confirmed_face
            chosen, base, boxes, host_search = search_confirmed_face(cut, times, checked, chosen, base, boxes, state, frame_size,
                                                                     base_url, key, far_times, read_far=read_far, workers=workers, ops=globals())
    if far_times is not None:
        extra["far_times"] = far_times
        if chosen is not None:
            covered = face_covered(boxes)
            for row in checked:
                if abs(row["t"] - chosen) < 0.01:
                    row["face_covered"] = covered
            if covered is True:
                search = {"looked": 0, "found": None}
                extra["far_search"] = search
                far_repeat = None    # the first free far frame whose face repeats a recent cover: taken when no other is free
                with Prefetch(enumerate(far_times[:FAR_FRAMES_MAX]), read_far, workers) as far_frames:
                    for (index, t), (row, far_image, seen) in far_frames:
                        search["looked"] += 1
                        checked.append(row)
                        if not seen or (row["repeat"] and far_repeat is not None):
                            continue
                        far_boxes, _ = look_at_boxes(far_image, t, base_url, key, frame_size)
                        row["face_covered"] = face_covered(far_boxes)
                        if row["face_covered"] is False and row["repeat"]:
                            far_repeat = (t, seen, far_boxes)     # as the near frames' repeat_forced: better than a covered face
                        elif row["face_covered"] is False:
                            chosen, base, boxes = t, {"t": t, "face": seen[0], "dhash": seen[1]}, far_boxes
                            search["found"] = t
                            break
                if search["found"] is None and far_repeat is not None:
                    t, seen, boxes = far_repeat
                    chosen, base = t, {"t": t, "face": seen[0], "dhash": seen[1], "repeat_forced": True}
                    search["found"], search["repeat_forced"] = t, True
    used = {row["t"] for row in checked} | {chosen}
    for call in CALLS:       # frames asked ahead of the decision (prefetch.py) are paid for: they stay in `calls`, marked
        if call.get("kind") in ("clean", "face", "boxes") and call["t"] not in used:
            call["unused"] = True
    if host_search is not None:
        extra["host_face_search"] = host_search_receipt(host_search, chosen, boxes, checked, frame_size, ops=globals())
    with open(out_json, "w", encoding="utf-8") as fh:
        json.dump({"chosen": chosen, "checked": checked, "boxes": boxes, "frame_size": list(frame_size),
                   "calls": CALLS, "times": asked, "question": reading_key(mood),
                   "model": answered_model(),
                   "action": action, **expression, "looked_at": times, "avoid": avoid, "base": base, **extra},
                  fh, ensure_ascii=False, indent=1)
    print(f"{out_json}: chosen={chosen} action={action.get('t')} checked={len(checked)} boxes={'yes' if boxes else 'no'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
