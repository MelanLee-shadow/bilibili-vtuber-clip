"""Free BGM song-lyrics crawler & unified synced-lyrics deduplication for all channels.

When a non-singing clip displays an on-screen scrolling synced-lyrics widget (`synced_lyrics=True`),
we extract any visible song title / lyric lines, look up the full canonical lyrics via:
  1. Channel `known_songs.json` (offline);
  2. Public LRCLIB lyrics API (`lrclib.net`);
  3. Public NetEase Cloud Music search + lyric API (`music.163.com`);
verified strictly against the on-screen title or observed OCR lyric lines (anti-false-positive).
Any cue whose words are purely BGM lyrics (either visible on-screen or matching the verified canonical
song lyrics while the lyric widget is active) is marked `watch_display="omit"` across ALL channels
(including Lidousha with `speaker_v8` and cold-start channels without `speaker_v8`) without paying
for a full-clip High-tier `speaker-video` LLM call.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from . import channel, parallel, speaker_v8, step4_other_voices as ov, text_overlap
from .lane_rules import rules

CACHE_REL = "speaker/bgm_lyrics.json"
OFFSCREEN_CACHE_REL = "speaker/bgm_offscreen_lyrics.json"
LRCLIB_SEARCH = "https://lrclib.net/api/search"
NETEASE_SEARCH = "https://music.163.com/api/search/get/web"
NETEASE_LYRIC = "https://music.163.com/api/song/lyric"
USER_AGENT = "vtuber-slice-manual-lane/1.0 (bgm-lyrics-dedupe)"
_LRC_TAG_RE = re.compile(r"\[[^\[\]]*\]")
_META_LINE_RE = re.compile(r"^(?:作词|作曲|编曲|制作人|混音|和声|演唱|词|曲|OP|ED|Lyricist|Composer|Arranger)\s*[:：]", re.I)
_SONG_MENTION_TOKENS = (
    "歌", "唱", "这首", "那首", "一首", "哪首", "曲", "音乐", "bgm",
    "前奏", "副歌", "间奏", "旋律", "伴奏", "原唱", "好听", "难听",
    "放给", "听一下", "听听", "你们听", "在放", "播放", "点歌", "《",
)


def parse_lyric_lines(raw: str) -> list[str]:
    out: list[str] = []
    for line in str(raw or "").splitlines():
        cleaned = " ".join(_LRC_TAG_RE.sub(" ", line).split()).strip()
        if not cleaned or _META_LINE_RE.match(cleaned):
            continue
        if len(text_overlap.letters(cleaned)) >= 2:
            out.append(cleaned)
    return out


def _http_get_json(url: str, timeout: float = 8.0) -> Any:
    with parallel.slot("lookup"):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Referer": "https://music.163.com/"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))


def _verified_match(title_hint: str, observed_lines: Sequence[str], cand_title: str, cand_lines: Sequence[str]) -> bool:
    if not cand_lines:
        return False
    t_key, c_key = text_overlap.letters(title_hint).casefold(), text_overlap.letters(cand_title).casefold()
    if len(t_key) >= 2 and (t_key == c_key or (len(t_key) >= 3 and (t_key in c_key or c_key in t_key))):
        return True
    obs_clean = [obs for obs in observed_lines if len(text_overlap.letters(obs)) >= 4]
    for obs in obs_clean:
        obs_k = text_overlap.letters(obs).casefold()
        for line in cand_lines:
            line_k = text_overlap.letters(line).casefold()
            if not line_k:
                continue
            if obs_k in line_k or (len(line_k) >= 4 and line_k in obs_k) or ov.coverage(obs, line) >= 0.80:
                return True
    return False


def has_partial_lyric_overlap(
    cue_text: str,
    start_s: float,
    end_s: float,
    cue_frames: Sequence[Mapping[str, Any]],
    canonical_lines: Sequence[str] = (),
) -> bool:
    """True when a cue shares a >=4-char run anywhere or a >=3-char edge run with active synced/canonical lyrics."""
    tk = text_overlap.letters(cue_text).casefold()
    if len(tk) < 3:
        return False
    win_s = float(rules("other_voices")["screen_window_s"])
    pool: list[str] = list(canonical_lines)
    for f in cue_frames:
        if not (f.get("ok") and f.get("synced_lyrics")):
            continue
        ft = float(f.get("t") or 0.0)
        if not (start_s - win_s <= ft <= end_s + win_s):
            continue
        raw = str(f.get("video_subtitle") or "").strip()
        if raw:
            pool.append(raw)
            pool.extend(p for p in raw.split() if p != raw)
        for reg in f.get("subtitle_regions") or ():
            if isinstance(reg, Mapping) and reg.get("text"):
                pool.append(str(reg["text"]))
    seen: set[str] = set()
    for line in pool:
        lk = text_overlap.letters(line).casefold()
        if len(lk) < 4 or lk in seen:
            continue
        seen.add(lk)
        m = SequenceMatcher(None, tk, lk, autojunk=False).find_longest_match(0, len(tk), 0, len(lk))
        if m.size >= 4 or (m.size >= 3 and (m.a == 0 or m.a + m.size == len(tk))):
            return True
    return False


def matches_canonical_lyric(cue_text: str, canonical_lines: Sequence[str]) -> bool:
    cue_k = text_overlap.letters(cue_text).casefold()
    if len(cue_k) < 3 or not canonical_lines:
        return False
    n = len(canonical_lines)
    for i, line in enumerate(canonical_lines):
        spans = [line]
        if i + 1 < n:
            spans.append(f"{line} {canonical_lines[i + 1]}")
        for span in spans:
            span_k = text_overlap.letters(span).casefold()
            if not span_k or len(cue_k) > len(span_k) + 2:
                continue
            if cue_k in span_k or ov.coverage(cue_text, span) >= 0.80:
                return True
    return False


def _lookup_allowed(ctx: Any) -> bool:
    if ctx is None:
        return False
    lkp = getattr(getattr(ctx, "adapters", None), "lookup", None)
    return lkp is not None and not type(lkp).__name__.startswith("_Forbidden")


def resolve_for_clip(
    ctx: Any,
    screen_frames: Sequence[Mapping[str, Any]],
    cue_frames: Sequence[Mapping[str, Any]],
    *,
    http_json: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    clip_dir: Path | None = getattr(ctx, "clip_dir", None)
    if clip_dir is not None and (cache := clip_dir / CACHE_REL).is_file():
        try:
            doc = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("lines"), list):
                return doc
        except (OSError, ValueError):
            pass

    title_hint, artist_hint = "", ""
    if clip_dir is not None and (layout_path := clip_dir / "subs/screen_layout.json").is_file():
        try:
            bgm = ((json.loads(layout_path.read_text(encoding="utf-8")).get("zones") or {}).get("bgm_widget") or {})
            title_hint = str(bgm.get("song_title") or "").strip()
            artist_hint = str(bgm.get("artist") or "").strip()
        except (OSError, ValueError):
            pass

    observed: list[str] = []
    for f in (*screen_frames, *cue_frames):
        if f.get("ok") and f.get("synced_lyrics") and (sub := str(f.get("video_subtitle") or "").strip()):
            if sub not in observed:
                observed.append(sub)

    result: dict[str, Any] = {"matched": False, "title": title_hint, "artist": artist_hint, "source": "none", "lines": []}

    known_path = channel.ASSETS / "known_songs.json"
    if known_path.is_file():
        try:
            songs = json.loads(known_path.read_text(encoding="utf-8")).get("songs") or []
            for song in songs:
                fp_lines = [str(x) for x in (song.get("fingerprint") or []) if str(x).strip()]
                stitle = str(song.get("title") or "")
                if _verified_match(title_hint, observed, stitle, fp_lines):
                    result = {"matched": True, "title": stitle, "artist": str(song.get("artist") or ""), "source": "known_songs", "lines": fp_lines}
                    break
        except (OSError, ValueError):
            pass

    fetch = http_json if http_json is not None else (_http_get_json if _lookup_allowed(ctx) else None)
    queries: list[str] = []
    if title_hint:
        queries.append(f"{title_hint} {artist_hint}".strip())
    clean_parts: list[str] = []
    for obs in observed:
        for seg in [s.strip() for s in re.split(r"\s+", obs) if s.strip()] + [obs]:
            if 4 <= len(text_overlap.letters(seg)) <= 24 and seg not in clean_parts:
                clean_parts.append(seg)
    for seg in sorted(clean_parts, key=lambda s: (" " in s, -min(len(text_overlap.letters(s)), 14)))[:4]:
        if seg not in queries:
            queries.append(seg)

    if not result["matched"] and fetch is not None:
        for q in queries:
            try:
                rows = fetch(f"{LRCLIB_SEARCH}?q={urllib.parse.quote(q)}")
            except Exception:
                rows = None
            if not isinstance(rows, list):
                continue
            for item in rows[:5]:
                if not isinstance(item, dict):
                    continue
                lines = parse_lyric_lines(item.get("plainLyrics") or item.get("syncedLyrics") or "")
                ctitle = str(item.get("trackName") or item.get("name") or "")
                if _verified_match(title_hint, observed, ctitle, lines):
                    result = {"matched": True, "title": ctitle, "artist": str(item.get("artistName") or ""), "source": "lrclib", "lines": lines}
                    break
            if result["matched"]:
                break

    if not result["matched"] and fetch is not None:
        for q in queries:
            try:
                sdoc = fetch(f"{NETEASE_SEARCH}?s={urllib.parse.quote(q)}&type=1&limit=3")
                songs = ((sdoc.get("result") or {}).get("songs") or []) if isinstance(sdoc, dict) else []
            except Exception:
                songs = []
            for s in songs[:3]:
                sid = s.get("id") if isinstance(s, dict) else None
                if not sid:
                    continue
                try:
                    ldoc = fetch(f"{NETEASE_LYRIC}?lv=-1&id={sid}")
                    raw_lrc = ((ldoc.get("lrc") or {}).get("lyric") or "") if isinstance(ldoc, dict) else ""
                except Exception:
                    raw_lrc = ""
                lines = parse_lyric_lines(raw_lrc)
                ctitle = str(s.get("name") or "")
                artists = "/".join(str(a.get("name") or "") for a in (s.get("artists") or []) if isinstance(a, dict) and a.get("name"))
                if _verified_match(title_hint, observed, ctitle, lines):
                    result = {"matched": True, "title": ctitle, "artist": artists, "source": "netease", "lines": lines}
                    break
            if result["matched"]:
                break

    if clip_dir is not None and (result["matched"] or observed or title_hint):
        out = clip_dir / CACHE_REL
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return result


def try_fast_omit_synced_lyrics(
    ctx: Any,
    fused: list[dict[str, Any]],
    asked: Sequence[int],
    final_cues: Sequence[Mapping[str, Any]],
    video: Any,
    calls: list[Any],
    process: list[str],
    *,
    plain_fn: Callable[[str], str],
    already_on_screen_fn: Callable[..., list[str]],
    apply_watch_display_fn: Callable[..., None],
) -> tuple[list[dict[str, Any]], list[Any], list[str]] | None:
    showing = [f for f in video.screen.frames if f["ok"] and f.get("video_playing")]
    if not (showing and all(f.get("synced_lyrics") for f in showing)
            and ov.own_subtitles(video.cue.frames) and not any(ov.is_unresolved(f) for f in video.cue.frames)):
        return None

    bgm_doc = resolve_for_clip(ctx, video.screen.frames, video.cue.frames)
    canonical_lines = bgm_doc["lines"] if bgm_doc.get("matched") else []
    before_lines = [" ".join(plain_fn(str(c["text"])).split()) for c in final_cues]
    canonical_omits: list[int] = []

    for i in asked:
        txt, prior = before_lines[i], (before_lines[i - 1] if i > 0 else "")
        rest = ov.without_shown(txt, float(final_cues[i]["start_s"]), float(final_cues[i]["end_s"]), video.cue.frames, prior)
        c_start, c_end = float(final_cues[i]["start_s"]), float(final_cues[i]["end_s"])
        by_screen = not any(ch.isalnum() for ch in rest)
        by_canon = not by_screen and bool(canonical_lines) and matches_canonical_lyric(txt, canonical_lines)
        pure_lyric = by_screen or by_canon
        partial = not pure_lyric and has_partial_lyric_overlap(txt, c_start, c_end, video.cue.frames, canonical_lines)
        no_lyric_overlap = (text_overlap.letters(rest) == text_overlap.letters(txt)) and not by_canon and not partial
        hp = fused[i].get("host_prob")
        pure_host = no_lyric_overlap and (video.screen_only or fused[i]["speaker"] == speaker_v8.HOST or hp is None or float(hp) >= 0.30)
        if not (pure_lyric or pure_host):
            return None
        if by_canon:
            canonical_omits.append(i)

    for i in canonical_omits:
        fused[i].pop("unshown", None)
    for i in asked:
        fused[i].update(speaker=speaker_v8.HOST, speaker_how="同步歌词机械去重，其余归主播", speaker_cpa=None)
    song_note = f"（匹配曲库《{bgm_doc['title']}》标准歌词 {len(canonical_lines)} 行）" if bgm_doc.get("matched") else ""
    process.append(f"同步歌词栏{song_note}：逐句画面歌词与台词无混合句，直接按歌词去重（未调 speaker-video）")
    asr_dir = ctx.clip_dir / "asr" if ctx is not None else None
    process.extend(already_on_screen_fn(fused, final_cues, video.cue.frames, {}, asr_dir))
    apply_watch_display_fn(fused, final_cues, video.cue.frames, {})
    for i in canonical_omits:
        fused[i].update(
            video_subtitled=True,
            on_screen=1.0,
            watch_display="omit",
            watch_speech_source="video",
            watch_reason=f"整句匹配背景歌曲《{bgm_doc['title']}》标准歌词且画面存在同步歌词栏",
        )
    for row in fused:
        if row["speaker"] == speaker_v8.HOST and row.get("watch_display") == "default":
            row.update(watch_display="host", watch_speech_source="host")
    return fused, calls, process


def _verified_offscreen_match(
    guest_texts: Sequence[str],
    all_texts: Sequence[str],
    cand_lines: Sequence[str],
) -> bool:
    """Strict title-less song verification: >=2 distinct cues match canonical lines, or >=8-char exact/high-coverage lyric."""
    if not cand_lines:
        return False
    guest_hits = {
        text_overlap.letters(t).casefold()
        for t in guest_texts
        if len(text_overlap.letters(t)) >= 4 and matches_canonical_lyric(t, cand_lines)
    }
    if not guest_hits:
        return False
    all_hits = {
        text_overlap.letters(t).casefold()
        for t in all_texts
        if len(text_overlap.letters(t)) >= 4 and matches_canonical_lyric(t, cand_lines)
    }
    if len(all_hits) >= 2:
        return True
    n = len(cand_lines)
    for txt in guest_texts:
        tk = text_overlap.letters(txt).casefold()
        if len(tk) < 8:
            continue
        for i, line in enumerate(cand_lines):
            spans = [line, *( [f"{line} {cand_lines[i + 1]}"] if i + 1 < n else [] )]
            for span in spans:
                sk = text_overlap.letters(span).casefold()
                if sk and len(tk) <= len(sk) + 2 and (tk in sk or ov.coverage(txt, span) >= 0.85):
                    return True
    return False


def resolve_offscreen_for_cues(
    ctx: Any,
    guest_texts: Sequence[str],
    all_texts: Sequence[str],
    *,
    http_json: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Check `known_songs.json`, LRCLIB, and NetEase for off-screen BGM/song lyrics when no screen lyric widget exists."""
    queries = sorted(
        {t.strip() for t in guest_texts if 5 <= len(text_overlap.letters(t)) <= 28},
        key=lambda s: -min(len(text_overlap.letters(s)), 16),
    )[:3]
    clip_dir: Path | None = getattr(ctx, "clip_dir", None)
    if clip_dir is not None and (cache := clip_dir / OFFSCREEN_CACHE_REL).is_file():
        try:
            doc = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and doc.get("queries") == queries and isinstance(doc.get("lines"), list):
                return doc
        except (OSError, ValueError):
            pass

    result: dict[str, Any] = {
        "matched": False, "title": "", "artist": "", "source": "none", "queries": queries, "lines": [],
    }
    if not guest_texts:
        return result

    known_path = channel.ASSETS / "known_songs.json"
    if known_path.is_file():
        try:
            songs = json.loads(known_path.read_text(encoding="utf-8")).get("songs") or []
            for song in songs:
                fp_lines = [str(x) for x in (song.get("fingerprint") or []) if str(x).strip()]
                if _verified_offscreen_match(guest_texts, all_texts, fp_lines):
                    result = {
                        "matched": True, "title": str(song.get("title") or ""),
                        "artist": str(song.get("artist") or ""), "source": "known_songs",
                        "queries": queries, "lines": fp_lines,
                    }
                    break
        except (OSError, ValueError):
            pass

    fetch = http_json if http_json is not None else (_http_get_json if _lookup_allowed(ctx) else None)
    if not result["matched"] and fetch is not None and queries:
        for q in queries:
            try:
                rows = fetch(f"{LRCLIB_SEARCH}?q={urllib.parse.quote(q)}")
            except Exception:
                rows = None
            for item in (rows[:5] if isinstance(rows, list) else ()):
                if not isinstance(item, dict):
                    continue
                lines = parse_lyric_lines(item.get("plainLyrics") or item.get("syncedLyrics") or "")
                if _verified_offscreen_match(guest_texts, all_texts, lines):
                    result = {
                        "matched": True, "title": str(item.get("trackName") or item.get("name") or ""),
                        "artist": str(item.get("artistName") or ""), "source": "lrclib",
                        "queries": queries, "lines": lines,
                    }
                    break
            if result["matched"]:
                break

    if not result["matched"] and fetch is not None and queries:
        for q in queries:
            try:
                sdoc = fetch(f"{NETEASE_SEARCH}?s={urllib.parse.quote(q)}&type=1&limit=3")
                songs = ((sdoc.get("result") or {}).get("songs") or []) if isinstance(sdoc, dict) else []
            except Exception:
                songs = []
            for s in songs[:3]:
                sid = s.get("id") if isinstance(s, dict) else None
                if not sid:
                    continue
                try:
                    ldoc = fetch(f"{NETEASE_LYRIC}?lv=-1&id={sid}")
                    raw_lrc = ((ldoc.get("lrc") or {}).get("lyric") or "") if isinstance(ldoc, dict) else ""
                except Exception:
                    raw_lrc = ""
                lines = parse_lyric_lines(raw_lrc)
                if _verified_offscreen_match(guest_texts, all_texts, lines):
                    artists = "/".join(
                        str(a.get("name") or "") for a in (s.get("artists") or [])
                        if isinstance(a, dict) and a.get("name")
                    )
                    result = {
                        "matched": True, "title": str(s.get("name") or ""),
                        "artist": artists, "source": "netease",
                        "queries": queries, "lines": lines,
                    }
                    break
            if result["matched"]:
                break

    if clip_dir is not None and queries and (result["matched"] or fetch is not None):
        out = clip_dir / OFFSCREEN_CACHE_REL
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return result


def host_mentions_song(
    final_cues: Sequence[Mapping[str, Any]],
    decided: Sequence[Mapping[str, Any]],
    *,
    song_title: str = "",
    artist: str = "",
    lyric_indices: Sequence[int] = (),
) -> bool:
    """Whether any host cue introduces, comments on, names, or quotes the song (foreground song vs background BGM)."""
    t_key = text_overlap.letters(song_title).casefold()
    a_key = text_overlap.letters(artist).casefold()
    lyric_keys = [
        text_overlap.letters(str(final_cues[i].get("text") or "")).casefold()
        for i in lyric_indices
        if 0 <= i < len(final_cues) and len(text_overlap.letters(str(final_cues[i].get("text") or ""))) >= 3
    ]
    for i, (cue, row) in enumerate(zip(final_cues, decided)):
        if row.get("speaker") != speaker_v8.HOST or i in lyric_indices:
            continue
        raw = str(cue.get("text") or "")
        low = raw.casefold()
        if any(tok in low for tok in _SONG_MENTION_TOKENS):
            return True
        hk = text_overlap.letters(raw).casefold()
        if len(t_key) >= 2 and t_key in hk:
            return True
        if len(a_key) >= 2 and a_key in hk:
            return True
        for lk in lyric_keys:
            m = SequenceMatcher(None, hk, lk, autojunk=False).find_longest_match(0, len(hk), 0, len(lk))
            if m.size >= 3:
                return True
    return False


def settle_offscreen_bgm_cues(
    ctx: Any,
    final_cues: Sequence[Mapping[str, Any]],
    decided: Sequence[Any],
    guest_indices: Sequence[int],
    *,
    bcast_lines: set[int],
    http_json: Callable[[str], Any] | None = None,
) -> set[int]:
    """Identify verified off-screen song lyrics among solo non-host cues; omit when unmentioned BGM, keep when mentioned."""
    unexplained = [i for i in guest_indices if 0 <= i < len(final_cues) and (i + 1) not in bcast_lines]
    if not unexplained:
        return set()
    all_texts = [" ".join(str(c.get("text") or "").split()) for c in final_cues]
    guest_texts = [all_texts[i] for i in unexplained if len(text_overlap.letters(all_texts[i])) >= 4]
    if not guest_texts:
        return set()
    doc = resolve_offscreen_for_cues(ctx, guest_texts, all_texts, http_json=http_json)
    if not doc.get("matched"):
        return set()
    canon = doc["lines"]
    matched = {i + 1 for i in unexplained if matches_canonical_lyric(all_texts[i], canon)}
    if not matched:
        return set()
    mentioned = host_mentions_song(
        final_cues, decided,
        song_title=str(doc.get("title") or ""),
        artist=str(doc.get("artist") or ""),
        lyric_indices=[idx - 1 for idx in sorted(matched)],
    )
    if not mentioned:
        title_label = str(doc.get("title") or "BGM")
        for i in sorted(idx - 1 for idx in matched):
            row = decided[i]
            if isinstance(row, dict) and row.get("source") != "维护者":
                row.update(
                    watch_display="omit",
                    watch_speech_source="bgm",
                    watch_original_text=all_texts[i],
                    watch_reason=f"单人场未提及的背景音乐《{title_label}》歌词自动省略",
                )
        for j, row in enumerate(decided):
            if isinstance(row, dict) and "watch_display" not in row and j < len(all_texts):
                row["watch_display"] = "host" if row.get("speaker") == speaker_v8.HOST else "guest"
                row["watch_original_text"] = all_texts[j]
    return matched
