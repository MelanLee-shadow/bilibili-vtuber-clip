"""Shared fixtures for the finished-media review lane tests.

The rehearsal runs on a synthetic finished clip made here (``build_media``): a short tone-and-black-frame video with an
intro stretch, its subtitles, ASS, cover, title and intro receipt, a source recording with silence at the cut points, and the
context subtitles around it.  Every provider answer is a recorded one: the BCUT and jianying results are written from the
subtitles (the answer a recogniser gives when it hears them), and a stub CPA tag call.  Nothing here touches the network and
nothing of a real streamer's recording, subtitles or danmaku is stored: the repository is exported publicly.

The media are made once per pytest run (tests/finished_media_review/conftest.py: ``fmr_media``, shared by the xdist workers
under the session's base temp directory) and are read-only; a test writes only into its own package.

The REVIEW.md written here is a rehearsal fixture, NOT a real review report.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SLUG = "clip1"
DATE = "2026-10-30"
CID = f"fm-{DATE.replace('-', '')}-{SLUG}"
EXTRA = (
    "Please be advised, 李豆沙是侄女，对于侄女来说的异性朋友和heterosexual的异性朋友来说，"
    "会有subtle difference"
)

INTRO_MS = 2_000                    # the synthetic roster's one intro
MAIN_MS = 66_000                    # the clip's own length (the intro stands before it)
PIECE = (120_000, 186_000)          # the clip's interval in the source recording (66 s: over the talk minimum of 60 s)
SOURCE_MS = 200_000
CONTEXT_ZERO_MS = 5_000             # the context subtitles' clock zero in the source (source_zero_srt_ms)
ROSTER_SHA = hashlib.sha256(b"synthetic roster intro").hexdigest()
INTRO_ID = "synthetic-intro-1"

# (speaker, text), one cue each, in a 3.9 s step; the lines the title and the cover quote are in them verbatim
HOST, GUEST = "host", "guest"
LINES = (
    (HOST, "今天先聊聊周末整理书架的事"),
    (HOST, "结果翻出一本很早以前的旧漫画"),
    (HOST, "下一题 朋友问我最喜欢哪一个"),
    (GUEST, "我觉得都不错啊不用选吧"),
    (HOST, "先别急着下结论"),
    (HOST, "我选都不选"),
    (HOST, "这不能算数吧"),
    (HOST, "李豆沙认真想了十秒钟"),
    (GUEST, "那你到底选哪一个呢"),
    (HOST, "好吧我选中间"),
    (HOST, "你们看这样是不是公平多了"),
    (HOST, "反正我已经想好了"),
    (HOST, "这本漫画我要留着慢慢看"),
    (HOST, "下次再来聊别的书"),
)
TITLE_BODY = "被问最喜欢哪个？她先说“我选都不选”，又改口“我选中间”"
COVER_LINES = ["先别急着下结论", "这不能算数吧"]
HOOK = "被问最喜欢哪个？她先说都不选又改口选中间"
TAGS = [{"tag": "整理书架", "why": "话题"}, {"tag": "旧漫画", "why": "话题"}]

_MEDIA: SimpleNamespace | None = None


def _ts(ms: int) -> str:
    s, milli = divmod(ms, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{milli:03d}"


def _srt(rows: list[tuple[int, int, str]]) -> str:
    return "\n".join(f"{n}\n{_ts(a)} --> {_ts(b)}\n{text}\n" for n, (a, b, text) in enumerate(rows, 1))


def cue_times() -> list[tuple[int, int]]:
    return [(800 + i * 3_900, 800 + i * 3_900 + 3_000) for i in range(len(LINES))]


def roster() -> dict:
    """The intro roster of the channel as these tests have it (the real one is the channel's, and is a different one in each
    tree: the public export ships it switched off).  conftest.py puts it in place of the profile's own for every module."""
    from src.autoslice.profile.branding_intro import BRANDING_INTRO_SCHEMA_V2

    return {"schema_version": BRANDING_INTRO_SCHEMA_V2, "enabled": True,
            "intros": [{"intro_id": INTRO_ID, "video": {"sha256": ROSTER_SHA, "duration_ms": INTRO_MS}}]}


def _run(command: list[str]) -> None:
    done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=300)
    assert done.returncode == 0, (command, done.stderr[-800:])


def _tone_video(out: Path, seconds: float, *, with_video: bool = True, silence: tuple = ()) -> None:
    audio = f"sine=f=220:r=16000:d={seconds}"
    if silence:
        audio += "," + "volume=enable='" + "+".join(f"between(t,{a},{b})" for a, b in silence) + "':volume=0"
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    if with_video:
        command += ["-f", "lavfi", "-i", f"color=c=black:s=320x180:r=10:d={seconds}"]
    command += ["-f", "lavfi", "-i", audio]
    command += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"] if with_video else ["-vn"]
    command += ["-c:a", "aac", "-ar", "16000", "-ac", "1", "-b:a", "32k", "-shortest", str(out)]
    _run(command)


def build_media(directory: Path) -> SimpleNamespace:
    """Make the synthetic clip and everything the lane reads around it into `directory` (empty or absent)."""
    from PIL import Image

    from scripts import free_asr_client
    from scripts.apply_speaker_turn_overrides import HOST_SPEAKER
    from src.autoslice import subtitle_rendering
    from src.autoslice.cover_canvas import _COVER_CANVAS
    from src.autoslice.channel_envelope import render_talk_title
    from src.autoslice.cover_style import MIN_PUNCH, SAFE_X0, SAFE_X1
    from src.autoslice.profile.branding_intro import CHANNEL_PROFILE, probe_media, stream_contract
    from src.autoslice.upload_description import description_for_title

    directory.mkdir(parents=True, exist_ok=True)
    label = {HOST: CHANNEL_PROFILE.host_speaker_label, GUEST: CHANNEL_PROFILE.guest_speaker_label}
    assert label[HOST] == HOST_SPEAKER
    times = cue_times()
    plain = _srt([(a, b, text) for (a, b), (_, text) in zip(times, LINES)])
    speaker = _srt([(a, b, f"[{label[who]}] {text}") for (a, b), (who, text) in zip(times, LINES)])
    m = paths(directory)
    video, srt, speaker_srt, ass = m.video, m.srt, m.speaker_srt, m.ass
    srt.write_text(plain, encoding="utf-8")
    speaker_srt.write_text(speaker, encoding="utf-8")
    subtitle_rendering._write_sapphire_ass_from_srt(speaker_srt, ass)
    title = render_talk_title(TITLE_BODY)
    m.title_text = title
    m.title.write_text(title + "\n", encoding="utf-8")
    m.description.write_text(description_for_title(title, submission=True) + "\n", encoding="utf-8")
    # the finished video: the intro stretch, then the clip; the source recording: silence where the clip is cut out of it
    _tone_video(video, (INTRO_MS + MAIN_MS) / 1000)
    start, end = PIECE
    _tone_video(m.source, SOURCE_MS / 1000, with_video=False,
                silence=((start / 1000 - 1, start / 1000 + 1), (end / 1000 - 1, end / 1000 + 1)))
    probe = probe_media(video)
    m.intro_receipt.write_text(json.dumps({
        "status": "PREPENDED", "intro_id": INTRO_ID, "intro_media_sha256": ROSTER_SHA, "intro_offset_ms": INTRO_MS,
        "main_duration_ms_before": probe["duration_ms"] - INTRO_MS, "method": "reencode",
        "policy_manifest_sha256": hashlib.sha256(b"synthetic roster").hexdigest(),
        "verification": {"duration_ms": probe["duration_ms"], "stream_contract": stream_contract(probe)},
    }, indent=2), encoding="utf-8")
    context = [(a, a + 2_500, f"前后文第{n}句") for n, a in enumerate(range(100_000, 210_000, 11_000), 1)]
    m.transcript.write_text(_srt([(a + CONTEXT_ZERO_MS, b + CONTEXT_ZERO_MS, text) for a, b, text in context]),
                            encoding="utf-8")
    Image.new("RGB", _COVER_CANVAS, (40, 70, 110)).save(m.cover, "PNG")
    m.cover_render.write_text(json.dumps({"lines": [
        {"text": line, "size": MIN_PUNCH + 20, "x": SAFE_X0 + 40, "w": SAFE_X1 - SAFE_X0 - 200} for line in COVER_LINES]}),
        encoding="utf-8")
    # what a recogniser answers to the clip's audio: its sentences, each in its time in the finished video (after the intro)
    answer = {"utterances": [{"start_time": a + INTRO_MS, "end_time": b + INTRO_MS, "transcript": text, "words": []}
                             for (a, b), (_, text) in zip(times, LINES)]}
    m.bcut.write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
    m.jianying.write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
    assert free_asr_client.to_srt(answer)
    for path in directory.iterdir():
        path.chmod(0o444)
    return m


def paths(directory: Path) -> SimpleNamespace:
    """The clip's files in the media directory, by name."""
    d = Path(directory)
    return SimpleNamespace(
        dir=d, source=d / "source.m4a", transcript=d / "transcript.srt", title=d / "title.txt",
        description=d / "description.txt", intro_receipt=d / "intro_receipt.json", cover=d / "cover.png",
        cover_render=d / "cover.render.json", bcut=d / "bcut.json", jianying=d / "jianying.json",
        video=d / f"{SLUG}.mp4", srt=d / f"{SLUG}.srt", speaker_srt=d / f"{SLUG}.speaker.srt", ass=d / f"{SLUG}.ass")


def use_media(directory: Path) -> SimpleNamespace:
    """Point the helpers at the media a session made (once per run: conftest.fmr_media)."""
    global _MEDIA
    _MEDIA = paths(directory)
    return _MEDIA


def media() -> SimpleNamespace:
    assert _MEDIA is not None, "the fmr_media fixture (tests/finished_media_review/conftest.py) was not used"
    return _MEDIA


def title_text() -> str:
    return media().title.read_text(encoding="utf-8").strip()


def member_document(*, extra: str | None = EXTRA) -> dict:
    m = media()
    start, end = PIECE
    member = {
        "schema_version": "finished-media-member.v1",
        "member_slug": SLUG,
        "recording_date": DATE,
        "maker": {"kind": "AGENT", "id": MAKER_ID},
        "files": {
            "video": str(m.video), "srt": str(m.srt), "speaker_srt": str(m.speaker_srt), "ass": str(m.ass),
            "cover": str(m.cover), "title": str(m.title), "description": str(m.description),
            "intro_receipt": str(m.intro_receipt),
        },
        "source": {
            "pieces": [{"path": str(m.source), "start_ms": start, "end_ms": end}],
            "context_srt": {"path": str(m.transcript), "source_zero_srt_ms": CONTEXT_ZERO_MS},
        },
        "selection_hook": HOOK,
        "doubts": [],
        "cover_claims": {"lines": list(COVER_LINES), "render_json": str(m.cover_render)},
        "speaker_claims": [],
    }
    if extra is not None:
        member["description_extra"] = extra
    return member


def recorded_adapters():
    from scripts import free_asr_client
    from src.autoslice.final_subtitle_audio_gate import (
        FinalSubtitleAudioGateAdapters,
        _default_extract_audio,
    )
    from src.autoslice.finished_media_review import checks

    bcut = json.loads(media().bcut.read_text(encoding="utf-8"))
    jianying = json.loads(media().jianying.read_text(encoding="utf-8"))
    adapters = checks.Adapters()
    adapters.gate = FinalSubtitleAudioGateAdapters(
        extract_audio=_default_extract_audio, transcribe_bcut=lambda _a: bcut, to_srt=free_asr_client.to_srt)
    adapters.jianying = lambda _a: jianying
    return adapters


def stub_tags(root: Path, cid: str) -> Path:
    from scripts.suggest_upload_tags import generate_upload_tags

    title = (root / f"{cid}.title.txt").read_text(encoding="utf-8").strip()
    out = generate_upload_tags(title, root / f"{cid}.srt", llm_call=lambda _p: json.dumps({"tags": TAGS}))
    path = root.parent / f"{cid}.tags-fixture.json"
    path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return path


def build_checked_package(tmp: Path, *, extra: str | None = EXTRA, authority_for=None) -> tuple[Path, str]:
    """init + check (recorded providers); returns (package root, candidate id).

    ``authority_for(root, cid)`` may return a validated same-BV repair authority for the record.
    """
    from src.autoslice.finished_media_review import checks, member as mm, package

    tmp.mkdir(parents=True, exist_ok=True)
    member_path = tmp / "member.json"
    member_path.write_text(json.dumps(member_document(extra=extra), ensure_ascii=False), encoding="utf-8")
    root = mm.init_package(member_path, tmp / "out")
    member = mm.load_member(mm.member_copy_path(root, mm.member_candidate_id(mm.load_member(member_path))))
    cid = mm.member_candidate_id(member)
    ctx = checks.Context(root=root, cid=cid, member=member, adapters=recorded_adapters())
    checks.run_checks(ctx, tags_from=stub_tags(root, cid))
    authority = authority_for(root, cid) if authority_for else None
    assert package.write_record(ctx, repair_authority=authority) is not None
    return root, cid


MAKER_ID = "fmr-rehearsal-maker"
REVIEWER_ID = "fmr-rehearsal-reviewer"
REVIEW_TEXT = "# 复审报告（演练夹具）\n\n自由格式；车道不读内容，只绑定哈希。\n"


def write_review(path: Path, text: str = REVIEW_TEXT) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def attest_and_seal(root: Path, cid: str, *, verdict: str = "PASS", reviewer_id: str = REVIEWER_ID,
                    review_text: str = REVIEW_TEXT, repair_authority=None) -> dict:
    """The library calls behind ``attest`` then ``seal`` (seal only follows PASS)."""
    from src.autoslice.finished_media_review import member as mm, package, receipt

    member = mm.load_member(mm.member_copy_path(root, cid))
    review = write_review(root.parent / f"{cid}.review-input.md", review_text)
    doc = receipt.build_receipt(root, cid, member, review=review, reviewer_id=reviewer_id, verdict=verdict)
    receipt.write_receipt(root, cid, doc)
    if doc["verdict"] == "PASS":
        package.write_review_manifest(root, cid, member, repair_authority=repair_authority)
    return doc


def clone_package(src: Path, dst: Path) -> Path:
    """Hard-link clone; tests must replace files (unlink + write), never append in place."""
    shutil.copytree(src, dst, copy_function=os.link)
    return dst


def replace_bytes(path: Path, data: bytes) -> None:
    path.unlink()
    path.write_bytes(data)
