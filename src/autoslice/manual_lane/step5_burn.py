"""Step 5: ASS, burn, intro (片头 fail-closed, 维护者).

Split out of stage_impl.py (TASK-13); stage_impl re-exports every name, so callers and tests keep
`stage_impl.<name>`.
"""

from __future__ import annotations

import json
import re
import shlex
from hashlib import sha256
from pathlib import Path
from typing import Any

from src.autoslice.base.contract_rejection import ContractRejection
from src.autoslice.burned_subtitles import burn_rule, burned_selection, uses_burned_cues
from src.autoslice.text.audience_text import assert_subtitle_cues

from . import (
    burn_look,
    channel,
    gates,
    normalize,
    publication_id,
    reply_cards,
    speaker_v8,
    spoken_time,
)
from .adapters import RemoteResult, remote_python
from .intro_attestation import IntroNotAttested
from .lane_rules import rules
from .layout import layout
from .package_frame import FINAL_NOT_LANDSCAPE, STAGE_FAILED, check_video_command
from .runner import Ctx, StepOutcome
from .srt_text import format_srt, parse_srt
from .step_io import REMOTE_FONTS, REMOTE_LANE_FONTS, REMOTE_TOOLS, _fail, _local, _run_remote, _write_atomic
from .watch_speaker_display import confirmed_solo


def _burned_intro_of(ctx: Ctx, manuscript: str) -> str | None:
    """The intro an UNPUBLISHED manuscript's own clip was burned with (its burn/intro_result.json): nothing is online yet, so that
    receipt is all there is.  None when it has no readable receipt (the one-shot intro is then asked for under the manuscript's id)."""
    try:
        intro_id = json.loads((ctx.clip_dir.parent / manuscript / "burn/intro_result.json").read_text(encoding="utf-8")).get("intro_id")
    except (OSError, ValueError):
        return None
    return intro_id if isinstance(intro_id, str) and intro_id else None


def _manuscript_intro(ctx: Ctx, manuscript: str) -> tuple[str | None, bool]:
    """The intro the manuscript's version online carries, as that version's upload manifest attests it: asked of the receipt chain
    where the registry and the receipts are readable (title_history.through_boundary, intro_attestation.online_intro), never the
    working directory of the original clip, which may be gone.  IntroNotAttested when it cannot be read, or says none was attested
    (None: it attests the version has no intro).  A manuscript that is not published has no version online: `_burned_intro_of`.
    Returns (intro id or None, whether a version is online)."""
    from . import title_history

    try:
        if not title_history.published_status(ctx, manuscript):
            return _burned_intro_of(ctx, manuscript), False
        data = title_history.through_boundary(ctx, {"candidate_id": manuscript, "online_intro": True}, "s5-online-intro")
    except IntroNotAttested:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise IntroNotAttested(f"读不到「{manuscript}」线上那版的片头记录：{type(exc).__name__}: {str(exc)[-600:]}") from exc
    intro_id = data.get("intro_id", 0) if isinstance(data, dict) else 0
    if intro_id != 0 and (intro_id is None or (isinstance(intro_id, str) and intro_id)):
        return intro_id, True
    raise IntroNotAttested(f"「{manuscript}」线上那版的片头记录读回来的形状不对：{str(data)[:200]}")



BURN_RULE_RECEIPT = "burn/subtitle_rule.json"


def _burn_rule(ctx: Ctx, *, fresh: bool = True) -> dict[str, Any]:
    decision = ctx.clip_dir / "speaker/decision.json"
    session = getattr(ctx, "session", None)
    return burn_rule(json.loads(decision.read_text(encoding="utf-8")) if decision.exists() else {},
                     project_legacy_watch=fresh and (session is None or confirmed_solo(session)))


def _subtitle_inputs(ctx: Ctx, burned: Path) -> dict[str, str]:
    paths = {"speaker_srt_sha256": ctx.clip_dir / "speaker/speaker.srt", "burned_srt_sha256": burned}
    return {key: sha256(path.read_bytes()).hexdigest() for key, path in paths.items()}


def burned_member(ctx: Ctx) -> dict[str, Any]:
    """The package's account of the burn (member `burn`, finished-media check A3): the rule the lines were chosen by,
    and, when it left lines out, the burned lines themselves on the clock they were burned at."""
    burned = ctx.clip_dir / "burn/speaker.burned.srt"
    try:
        receipt = json.loads((ctx.clip_dir / BURN_RULE_RECEIPT).read_text(encoding="utf-8"))
    except FileNotFoundError:
        # A package-only rebuild describes the existing media, not what a fresh burn would do today.
        rule = _burn_rule(ctx, fresh=False)
    else:
        if receipt.get("version") != 1 or receipt.get("inputs") != _subtitle_inputs(ctx, burned):
            raise ValueError(f"{BURN_RULE_RECEIPT} does not match the subtitle files used for the burn")
        rule = receipt["rule"]
    if uses_burned_cues(rule):
        rule["cues"] = [{"start_ms": round(float(c["start_s"]) * 1000), "end_ms": round(float(c["end_s"]) * 1000),
                         "text": c["text"]} for c in parse_srt(burned.read_text(encoding="utf-8"))]
    return rule


def _burned_lines(ctx: Ctx, *, rule: dict[str, Any] | None = None) -> Path:
    """The subtitles that are burned: speaker.srt, without the watched video's lines when that video carries its own
    subtitles (step 4 says so in decision.json: `video_subtitled`).  The cue list itself is not changed.  A line that is
    burned then stands where its own words were said (spoken_time: the list placed it after a line of the video that
    is no longer shown; owner, a line of hers came up late), never past the burned lines next to it."""
    speaker = ctx.clip_dir / "speaker/speaker.srt"
    if rule is None:
        rule = _burn_rule(ctx)
    if not uses_burned_cues(rule):
        return speaker
    host = f"[{speaker_v8.HOST}] "
    original = parse_srt(speaker.read_text(encoding="utf-8"))
    original_text = {c["id"]: c["text"] for c in original}
    kept = burned_selection(original, rule, host=speaker_v8.HOST, guest=speaker_v8.GUEST_LABEL)
    from .lane_rules import asr_roles

    tracks = [parse_srt(path.read_text(encoding="utf-8")) for name in asr_roles(ctx.clip_dir)
              if (path := ctx.clip_dir / f"asr/{name}.srt").exists()]
    reach = float(rules("other_voices")["own_time_reach_s"])
    spans = [(float(c["start_s"]), float(c["end_s"])) for c in kept]
    guest = f"[{speaker_v8.GUEST_LABEL}] "
    disputed = {(r["start_ms"], r["end_ms"], guest + r["burned_text"]) for r in rule.get("shortened_cues", ())
                if r["speaker"] == speaker_v8.GUEST_LABEL}
    for i, cue in enumerate(kept):
        lo = max(spans[i][0] - reach, spans[i - 1][1] if i else 0.0)
        hi = min(spans[i][1] + reach, spans[i + 1][0] if i + 1 < len(kept) else spans[i][1] + reach)
        if not cue["text"].startswith(host):
            identity = (round(spans[i][0]*1000), round(spans[i][1]*1000), cue["text"])
            if identity in disputed and len(tracks) == 2:
                # The words can be located even while the voice label remains uncertain.
                text = cue["text"].removeprefix(guest)
                a, b = (spoken_time.spoken_span(text, [track], lo, hi, near=spans[i]) for track in tracks)
                if (a and b and max(a[0], b[0], lo) < min(a[1], b[1], hi)
                        and (chosen := spoken_time.spoken_span(text, tracks, lo, hi, near=spans[i]))):
                    cue["start_s"], cue["end_s"] = max(lo, chosen[0]), min(hi, chosen[1])
            continue
        if not rule["video_subtitled"] and cue["text"] == original_text[cue["id"]]:
            continue
        text = cue["text"].removeprefix(host)
        if i and len(tracks) >= 2:
            previous = kept[i - 1]
            earlier_lo = max(spans[i][0] - reach, float(previous["end_s"]))
            if earlier_lo < lo and previous["text"] != original_text[previous["id"]]:
                # Both recognisers must find earlier text in the released time. A recognition
                # that already straddled the old bound does not corroborate a newly found lead-in.
                heard = [spoken_time.spoken_span(text, [track], earlier_lo, hi, near=spans[i]) for track in tracks]
                bounded = [spoken_time.spoken_span(text, [track], lo, hi, near=spans[i]) for track in tracks]
                if all(span is not None and span[0] < lo and (old is None or span[0] < old[0])
                       for span, old in zip(heard, bounded, strict=True)):
                    lo = earlier_lo
        said = spoken_time.spoken_span(text, tracks, lo, hi, near=spans[i])
        if said is not None:
            cue["start_s"], cue["end_s"] = max(said[0], lo), min(said[1], hi)
    out = _local(ctx, "burn/speaker.burned.srt")
    out.write_text(format_srt(normalize._sequence(kept)), encoding="utf-8")
    return out


def short_pill_name(full_name: str) -> str:
    cleaned = full_name.strip()
    stripped = re.sub(r"[A-Za-z0-9_.\-\s]+$", "", cleaned).strip()
    return stripped or cleaned


def _person_styles(ctx: Ctx, burned: Path) -> tuple[Path | None, str]:
    """burn/speaker.persons.json for render_ass.py: the guests step 4 named (speaker/persons.json) in their own colours
    (person_colours; owner), each burned guest line taking the person of the named line of the same label it
    overlaps most (a line step 9 rewrote keeps the name of the line it was).  (path, PROCESS line); no path when no
    guest line is named or no named guest has a colour."""
    from . import guest_identity, person_colour_auto, person_colours
    from .step4_speaker import PERSONS

    out = _local(ctx, "burn/speaker.persons.json")
    out.unlink(missing_ok=True)
    if not (ctx.clip_dir / PERSONS).exists():
        return None, ""
    rows = guest_identity.named_rows(ctx.clip_dir)
    known, guest = person_colours.people(), person_colours.channel_guest_style()
    missing_guests = list(dict.fromkeys(
        str(r["person"]) for r in rows
        if r.get("person") and str(r.get("speaker")) == speaker_v8.GUEST_LABEL
        and str(r["person"]) != speaker_v8.HOST and str(r["person"]) not in known
    ))
    auto_notes: list[str] = []
    if missing_guests:
        resolved_auto, auto_notes = person_colour_auto.ensure_guest_colours(
            missing_guests,
            known=known,
            lookup=getattr(getattr(ctx, "adapters", None), "lookup", None),
            host_outline=person_colours.outline_hex(person_colours.channel_host_style()),
            guest_outline=person_colours.outline_hex(guest),
            clip_people=sorted({str(r["person"]) for r in rows if r.get("person")}),
        )
        known.update(resolved_auto)
    styles: dict[str, str] = {}
    names: dict[str, str] = {"LDS": short_pill_name(channel.HOST) or channel.HOST}
    cues: list[str | None] = []
    who: dict[str, int] = {}
    unnamed = 0
    unknown_person = 0
    has_guest_cue = False
    for cue in parse_srt(burned.read_text(encoding="utf-8")):
        if not cue["text"].startswith(f"[{speaker_v8.GUEST_LABEL}]"):
            cues.append(None)
            continue
        has_guest_cue = True
        person = guest_identity.person_at(rows, float(cue["start_s"]), float(cue["end_s"]))
        if person is None:
            unknown_person += 1
        style = person_colours.guest_style(person, guest, known) if person else None
        if person is None or style is None:
            unnamed += 1
            cues.append(None)
            continue
        styles[style[0]] = style[1]
        names[style[0]] = short_pill_name(person)
        who[person] = who.get(person, 0) + 1
        cues.append(style[0])
    named_people = sorted({str(r["person"]) for r in rows})
    missing = [p for p in named_people if p not in known]
    if len(missing) == 1 and unknown_person == 0:
        names["GUEST"] = short_pill_name(missing[0])
    else:
        names["GUEST"] = "嘉宾"
    auto_suffix = f"；自动补色：{'、'.join(auto_notes)}" if auto_notes else ""
    if not styles:
        if has_guest_cue and names["GUEST"] != "嘉宾":
            out.write_text(
                json.dumps(
                    {"styles": styles, "cues": cues, "names": names, "host_name": names["LDS"]},
                    ensure_ascii=False,
                    indent=1,
                )
                + "\n",
                encoding="utf-8",
            )
            return out, (
                f"嘉宾颜色：定到人的嘉宾（{'、'.join(named_people)}）在 person_colours 里都没有登记颜色，按通用嘉宾样式"
                if named_people
                else ""
            )
        return None, (
            f"嘉宾颜色：定到人的嘉宾（{'、'.join(named_people)}）在 person_colours 里都没有登记颜色，按通用嘉宾样式"
            if named_people
            else ""
        )
    out.write_text(
        json.dumps(
            {"styles": styles, "cues": cues, "names": names, "host_name": names["LDS"]},
            ensure_ascii=False,
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    return out, ("嘉宾颜色（各用 person_colours 给她登记的颜色）：" + "、".join(f"{p} {n} 句 {known[p]['outline']}" for p, n in who.items())
                 + (f"；{'、'.join(missing)} 没有登记颜色" if missing else "")
                 + (f"；{unnamed} 句嘉宾句按通用嘉宾样式（没定到人或没有颜色）" if unnamed else "")
                 + auto_suffix)


def _burn_refusal(res: RemoteResult) -> StepOutcome | None:
    """The failure the step-5 script's exit code names (None: it succeeded)."""
    if res.rc == 11 and "GLYPH_MISSING" in res.stdout:
        return _fail("SUBTITLE_GLYPH_MISSING", "字幕里有主机上没有字体能画的字，烧出来会是方框；先在主机装上能画它的字体"
                     "（单色字体放进 assets/manual_lane/fonts 随代码部署即可，第 5 步把它加进 fontconfig；主机的 libass 不画彩色 emoji），再重跑第 5 步：" + res.stdout.split("GLYPH_MISSING", 1)[1][:300])
    if res.rc == 14:
        return _fail(STAGE_FAILED, "竖屏（窄于 16:9）的画面转 1920×1080 没做成：" + (res.stdout + res.stderr)[-300:])
    if res.rc == 15:
        return _fail(FINAL_NOT_LANDSCAPE, "烧出来的成片窄于 16:9（" + (res.stdout.strip().splitlines() or ["?"])[-1] + "），不是 1920×1080 横屏，不能进成片包")
    if res.rc != 0:
        return _fail(f"BURN_FAILED_RC{res.rc}", (res.stdout + res.stderr)[-400:])
    return None


def step5_burn(ctx: Ctx) -> StepOutcome:
    rd = ctx.remote_dir
    clip = ctx.state.data["clip"]
    recording_date = ctx.session["recording_date"]
    if clip.get("recording_date", recording_date) != recording_date:
        return _fail("INTRO_CLIP_DATE_MISMATCH", "clip and session recording dates differ")
    # The intro belongs to the manuscript: a one-shot intro is bound to its candidate id, and a successor (`<cid>_trim`,
    # `<cid>_r<N>`) is the same manuscript, so it asks for the intro under the manuscript's id, as the original did.  A
    # clip that is not a successor is its own manuscript: nothing changes for it.
    manuscript = publication_id.publication_cid(clip["cid"])
    identity_args = f"{shlex.quote(recording_date)} {shlex.quote(manuscript)}"
    try:
        pinned, online = _manuscript_intro(ctx, manuscript) if manuscript != clip["cid"] else (None, False)
    except IntroNotAttested as exc:
        return _fail("INTRO_NOT_ATTESTED", f"后继片要用线上那版的片头，但上传清单里读不到：{exc}")
    pin_env = f"MANUAL_LANE_PIN_INTRO={shlex.quote(pinned)} " if pinned else ""
    rule = _burn_rule(ctx)
    burned = _burned_lines(ctx, rule=rule)
    from .subtitle_track import parse_blocks

    cues = parse_blocks(burned.read_text(encoding="utf-8"))
    try:        # what is about to be burnt into the picture holds no listening mark or internal note, whichever door the text came in by
        assert_subtitle_cues(c["text"] for c in cues)
    except ContractRejection as exc:
        return _fail(exc.reason_code, exc.detail)
    snapshot = ({"version": 1, "inputs": _subtitle_inputs(ctx, burned), "rule": rule}
                if rule.get("watch_projection") else None)
    ctx.adapters.remote.put(burned, f"{rd}/burn/speaker.srt")
    persons, colour_line = _person_styles(ctx, burned)
    from . import voice_kind
    media_only = voice_kind.is_played_media(ctx, rule)
    has_non_host = any(c.get("speaker") == speaker_v8.GUEST_LABEL for c in cues)
    from . import screen_danmaku_ocr
    paired, given_up = reply_cards.pair(ctx.clip_dir, cues)
    if paired and (why := screen_danmaku_ocr.survey_for_replies(ctx)):
        return _fail("REPLY_LAYOUT_FAILED", f"配上了 {len(paired)} 张回应弹幕，但画面分区没做成，不能当作没有卡往下走（重跑第 5 步会重做分区）：{why}")
    cards, why_unplaced = reply_cards.place(ctx.clip_dir, paired, cues)
    if cards or (media_only and (has_non_host or persons is not None)):
        metadata = json.loads(persons.read_text(encoding="utf-8")) if persons else {}
        if media_only:
            metadata["pill_badges"] = False
        if cards:
            metadata["reply_cards"] = cards
        persons = _local(ctx, "burn/speaker.persons.json")
        _write_atomic(persons, json.dumps(metadata, ensure_ascii=False, indent=1))
    if persons is not None:
        ctx.adapters.remote.put(persons, f"{rd}/burn/speaker.persons.json")
    ctx.adapters.remote.put(REMOTE_TOOLS / "render_ass.py", f"{rd}/tools/render_ass.py")
    ctx.adapters.remote.put(REMOTE_TOOLS / "burn_subtitles.py", f"{rd}/tools/burn_subtitles.py")
    ctx.adapters.remote.put(REMOTE_TOOLS / "prepend_intro.py", f"{rd}/tools/prepend_intro.py")
    ctx.adapters.remote.put(REMOTE_TOOLS / "cover_stage.py", f"{rd}/tools/cover_stage.py")
    # libass finds a glyph the style's font lacks only through fontconfig, so the lane's fallback fonts (a monochrome
    # emoji font: 🥺 is newer than the host's Symbola) join the host's fonts there, for this step only.
    burned = '"$SRC"'      # the video burned: cut.mp4, or its 1920x1080 staging when the cut is narrower than 16:9 (cover_stage.py --video)
    body = (f"mkdir -p {rd}/burn {rd}/tools\n"
            f"printf '%s\\n' '<?xml version=\"1.0\"?><fontconfig><include ignore_missing=\"yes\">/etc/fonts/fonts.conf</include>' "
            f"'<dir>{REMOTE_LANE_FONTS}</dir><dir>{REMOTE_FONTS}</dir><cachedir>{rd}/burn/fontcache</cachedir></fontconfig>' > {rd}/burn/fonts.conf\n"
            f"export FONTCONFIG_FILE={rd}/burn/fonts.conf\n"
            f"if [ -f {rd}/burn/final.ass ]; then cp -f {rd}/burn/final.ass {rd}/burn/.prev.ass; else rm -f {rd}/burn/.prev.ass; fi\n"
            f"if [ -f {rd}/burn/final.burn.ass ]; then cp -f {rd}/burn/final.burn.ass {rd}/burn/.prev.burn.ass; else rm -f {rd}/burn/.prev.burn.ass; fi\n"
            f"{remote_python(f'{rd}/tools/render_ass.py {rd}/burn/speaker.srt {rd}/burn/final.ass {REMOTE_FONTS}' + (f' {rd}/burn/speaker.persons.json' if persons else ''))} || exit 11\n"
            # A frame narrower than 16:9 (a phone stream) is staged as 1920x1080 before the subtitles are burned (they are laid out for
            # 1920x1080); a 16:9 or wider cut is burned as it is (SRC is cut.mp4 itself).
            f"SRC=$({remote_python(f'{rd}/tools/cover_stage.py --video {rd}/cut/cut.mp4 {rd}/burn/stage.mp4')}) || exit 14\n"
            f"if ! {remote_python(f'{rd}/tools/burn_subtitles.py {burned} {rd}/burn/final.ass {REMOTE_LANE_FONTS} {rd}/burn/main_burned.mp4 {rd}/burn/.prev.ass')}; then "
            f"BURN_ASS={rd}/burn/final.ass; [ -f {rd}/burn/final.burn.ass ] && BURN_ASS={rd}/burn/final.burn.ass; "
            f"ffmpeg -hide_banner -loglevel error -y -i {burned} "
            f"-vf \"subtitles='$BURN_ASS':fontsdir='{REMOTE_LANE_FONTS}'\" "
            f"-c:v libx264 -preset veryfast -crf 20 -g 120 -x264-params stitchable=1 -c:a copy -movflags +faststart {rd}/burn/main_burned.mp4 || exit 12; "
            f"{remote_python(f'{rd}/tools/burn_subtitles.py --stamp {burned} {rd}/burn/final.ass {rd}/burn/main_burned.mp4')} || exit 12; "
            f"fi\n"
            f"rm -f {rd}/burn/.prev.ass {rd}/burn/.prev.burn.ass\n"
            f"MANUAL_LANE_INTRO_DIR={layout().intro_dir} {pin_env}"
            f"{remote_python(f'{rd}/tools/prepend_intro.py {rd}/burn/main_burned.mp4 {rd}/burn/final.mp4 ')}"
            f"{rd}/burn/intro_work {rd}/burn/intro_result.json {identity_args} || exit 13\n"
            f"{check_video_command(rd, 'burn/final.mp4')} || exit 15\n")
    res = _run_remote(ctx, "s5-burn", body, timeout=3600)
    if (refused := _burn_refusal(res)) is not None:
        return refused
    local_result = _local(ctx, "burn/intro_result.json")
    ctx.adapters.remote.get(f"{rd}/burn/intro_result.json", local_result)
    intro = json.loads(local_result.read_text(encoding="utf-8"))
    verdict = gates.intro_gate(intro)
    if not verdict.ok:
        return _fail(verdict.reason_code, verdict.detail)
    try:        # the look this clip was burned with, in the receipt the package seals (burn_look: the one definition of "current")
        intro["subtitle_style"] = burn_look.style_identity()
    except burn_look.LookUnreadable as exc:
        return _fail("SUBTITLE_STYLE_UNREADABLE", str(exc))
    _write_atomic(local_result, json.dumps(intro, ensure_ascii=False, indent=1))
    receipt = ctx.clip_dir / BURN_RULE_RECEIPT
    products = {"intro_result": str(local_result)}
    if snapshot:
        _write_atomic(receipt, json.dumps(snapshot, ensure_ascii=False, indent=2))
        products["subtitle_rule"] = str(receipt)
    else:
        receipt.unlink(missing_ok=True)
    process = [f"片头前置：{verdict.evidence.get('intro_id')}，偏移 {verdict.evidence.get('intro_offset_ms')} ms"]
    if verdict.evidence.get("intro_id") is None:
        process = [f"不加片头：本频道的片头清单写明不用片头（{intro.get('reason')}）"]
    elif manuscript != clip["cid"]:
        where = "线上那版" if online else "原片"
        if pinned is None and online:
            process.append(f"后继片的片头：「{manuscript}」线上那版的上传清单记的是没有片头，本片按当前频道的片头清单加了 {verdict.evidence.get('intro_id')}")
        elif pinned is None:
            process.append(f"后继片的片头：「{manuscript}」还没发布，它的 burn/intro_result.json 也读不到，按稿件 id 取片头")
        elif pinned != verdict.evidence.get("intro_id"):
            process.append(f"后继片的片头：{where}用的是 {pinned}，它已不在当前可选的片头里，改用了 {verdict.evidence.get('intro_id')}")
        else:
            process.append(f"后继片的片头：与「{manuscript}」{where}相同（{pinned}）")
    partial_hit = re.search(r"PARTIAL_REBURN_OK dirty_frames=(\d+) total_frames=(\d+) dirty_runs=(\d+)", res.stdout)
    if partial_hit:
        df, tf, dr = partial_hit.groups()
        process.append(f"字幕局部重烧：仅重编变动关键帧区间 {df}/{tf} 帧（{dr} 段），其余区间无损复用")
    elif "PARTIAL_REBURN_NOOP" in res.stdout:
        process.append("字幕局部重烧：ASS 台词与上一轮一致（0 帧重编），直接复用已烧录主片")
    if colour_line:
        process.append(colour_line)
    if cards:
        products["visual_plan"] = str(ctx.clip_dir / "burn/speaker.persons.json")
        process.append(f"匿名弹幕候选 {len(cards)} 条，保留完整口播字幕。")
    process.extend(reply_cards.report_lines(paired, given_up, cards, why_unplaced, res.stdout))
    return StepOutcome(True, products=products,
                       note=f"intro={verdict.evidence.get('intro_id')} offset={verdict.evidence.get('intro_offset_ms')}ms "
                            f"{rd}/burn/final.mp4",
                       process=process)
