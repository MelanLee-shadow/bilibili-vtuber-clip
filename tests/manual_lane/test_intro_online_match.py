"""Step 5 fallback when an older published manifest lacks `package_attestation.intro`: match the online Bilibili
video's opening against the channel's intro library (video frames + audio RMS envelope + prepended offset), write the
content-addressed sidecar only on a unique exact match, and fail closed on 0, multiple, or partial matches."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest
from test_intro_attestation import Chain
from test_successor_keeps_published import _burn

from src.autoslice.manual_lane import intro_attestation as ia
from src.autoslice.manual_lane import intro_online_match as iom
from src.autoslice.manual_lane import title_history
from src.autoslice.manual_lane.intro_online_match import IntroCandidate, OpeningFingerprint
from src.autoslice.manual_lane.step5_burn import step5_burn

FAKE_V_SRC = "/synthetic/online-video.m4s"
FAKE_A_SRC = "/synthetic/online-audio.m4s"


def _synthetic_fp(seed: int, duration_ms: int, *, tail_frames: int = 0) -> OpeningFingerprint:
    n_v = round(duration_ms / 1000.0 * iom.VIDEO_FPS)
    n_a = round(duration_ms / 1000.0 * (iom.AUDIO_RATE / iom.AUDIO_STEP))
    frames = [
        tuple(
            128.0 + 90.0 * math.sin(0.31 * (seed + 1) * t + 0.17 * p + seed * 1.9)
            for p in range(iom.FRAME_PIXELS)
        )
        for t in range(n_v)
    ]
    for t in range(tail_frames):
        frames.append(tuple(40.0 + ((t * 13 + p * 7) % 150) for p in range(iom.FRAME_PIXELS)))
    rms = [
        500.0 + 350.0 * math.sin(0.23 * (seed + 2) * k + seed * 2.7)
        for k in range(n_a + tail_frames * 2)
    ]
    return OpeningFingerprint(video_frames=tuple(frames), audio_rms=tuple(rms))


def _cand(tmp_path: Path, intro_id: str, seed: int, duration_ms: int = 3000) -> IntroCandidate:
    media = tmp_path / f"{intro_id}.mp4"
    raw = f"media-{intro_id}-{seed}".encode("utf-8")
    media.write_bytes(raw)
    return IntroCandidate(
        intro_id=intro_id,
        duration_ms=duration_ms,
        media_sha256=hashlib.sha256(raw).hexdigest(),
        media_path=media,
    )


def test_unique_online_match_writes_sidecar_once_and_unblocks_step5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOSLICE_BASE", str(tmp_path / "base"))
    chain = Chain(tmp_path / "chain", first=None)
    monkeypatch.setattr(title_history, "bound_receipt", lambda _m: chain.bound)
    monkeypatch.setattr(
        title_history,
        "load_publication_registry",
        lambda *_a, **_k: {"entries": [{"candidate_id": "orig", "status": "published", "bvid": "BV1Mnxr6cE8g", "recording_date": "2026-10-30"}]},
    )

    c1 = _cand(tmp_path, "Z1", 1, 3000)
    c2 = _cand(tmp_path, "Z2", 2, 4000)
    c3 = _cand(tmp_path, "Z3", 3, 2500)
    fps = {
        str(c1.media_path): _synthetic_fp(1, 3000),
        str(c2.media_path): _synthetic_fp(2, 4000),
        str(c3.media_path): _synthetic_fp(3, 2500),
        FAKE_V_SRC: _synthetic_fp(2, 4000, tail_frames=40),
    }
    dash_calls: list[str] = []

    monkeypatch.setattr(iom, "load_eligible_candidates", lambda _m, _d: [c1, c2, c3])
    monkeypatch.setattr(
        iom,
        "fetch_online_dash",
        lambda bvid: (dash_calls.append(bvid) or 9901, FAKE_V_SRC, FAKE_A_SRC),
    )
    monkeypatch.setattr(iom, "extract_opening", lambda v, _a, **_kw: fps[v])

    ctx = _burn(tmp_path, "orig_r2", manuscript_intro="Z2")
    out = step5_burn(ctx)
    assert out.ok and "MANUAL_LANE_PIN_INTRO=Z2 " in ctx.adapters.remote.scripts[-1][1]
    assert dash_calls == ["BV1Mnxr6cE8g"]

    binding, _man = ia.online_manifest(chain.bound)
    sidecar = ia.sidecar_path(binding["sha256"])
    assert sidecar.is_file()
    doc = json.loads(sidecar.read_text(encoding="utf-8"))
    assert doc["schema_version"] == ia.SCHEMA
    assert doc["manifest"] == binding
    assert doc["intro"] == {"intro_id": "Z2", "offset_ms": 4000, "sha256": c2.media_sha256}
    assert doc["derived_from"]["online_bvid"] == "BV1Mnxr6cE8g"

    # Subsequent reads hit the persisted sidecar directly and never touch Bilibili again
    monkeypatch.setattr(iom, "fetch_online_dash", lambda _b: (_ for _ in ()).throw(AssertionError("should not fetch again")))
    assert ia.online_intro("orig") == "Z2"


@pytest.mark.parametrize("case", ["no_intro", "ambiguous_two", "partial_prefix"])
def test_zero_multiple_or_partial_matches_fail_closed_and_write_no_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    monkeypatch.setenv("AUTOSLICE_BASE", str(tmp_path / "base"))
    chain = Chain(tmp_path / "chain", first=None)
    monkeypatch.setattr(title_history, "bound_receipt", lambda _m: chain.bound)
    monkeypatch.setattr(
        title_history,
        "load_publication_registry",
        lambda *_a, **_k: {"entries": [{"candidate_id": "orig", "status": "published", "bvid": "BV1zbsJ6HEW1", "recording_date": "2026-11-14"}]},
    )

    c1 = _cand(tmp_path, "Z1", 1, 3000)
    c2 = _cand(tmp_path, "Z2", 1 if case == "ambiguous_two" else 2, 3000)
    fp1 = _synthetic_fp(1, 3000)
    fp2 = _synthetic_fp(1 if case == "ambiguous_two" else 2, 3000)
    if case == "no_intro":
        online = _synthetic_fp(9, 3000, tail_frames=40)
    elif case == "ambiguous_two":
        online = _synthetic_fp(1, 3000, tail_frames=40)
    else:
        other = _synthetic_fp(8, 3000, tail_frames=40)
        mid = len(fp1.video_frames) // 2
        online = OpeningFingerprint(
            video_frames=fp1.video_frames[:mid] + other.video_frames[mid:],
            audio_rms=fp1.audio_rms[: len(fp1.audio_rms)] + other.audio_rms,
        )

    fps = {str(c1.media_path): fp1, str(c2.media_path): fp2, FAKE_V_SRC: online}
    monkeypatch.setattr(iom, "load_eligible_candidates", lambda _m, _d: [c1, c2])
    monkeypatch.setattr(iom, "fetch_online_dash", lambda _b: (1001, FAKE_V_SRC, FAKE_A_SRC))
    monkeypatch.setattr(iom, "extract_opening", lambda v, _a, **_kw: fps[v])

    ctx = _burn(tmp_path, "orig_r2", manuscript_intro="Z1")
    out = step5_burn(ctx)
    assert not out.ok and out.reason == "INTRO_NOT_ATTESTED" and "不按稿件 id 猜" in out.note
    assert not ctx.adapters.remote.scripts
    binding, _man = ia.online_manifest(chain.bound)
    assert not ia.sidecar_path(binding["sha256"]).exists()


def test_one_shot_entries_sharing_media_with_rotation_do_not_collide_for_ordinary_clips(tmp_path: Path) -> None:
    intro_dir = tmp_path / "intros"
    intro_dir.mkdir()
    shared = intro_dir / "shared.mp4"
    shared.write_bytes(b"shared-z5-bytes")
    sha = hashlib.sha256(shared.read_bytes()).hexdigest()
    manifest = tmp_path / "branding_intro.v1.json"
    manifest.write_text(
        json.dumps(
            {
                "enabled": True,
                "policy": {"mandatory": True, "applies_to": ["talk"], "position": "prepend"},
                "rotation": {"mode": "main-sha256"},
                "intros": [
                    {
                        "intro_id": "Z5-rotation",
                        "video": {"sha256": sha, "duration_ms": 5000},
                        "runtime_media_paths": [str(shared)],
                    },
                    {
                        "intro_id": "Z5-oneshot",
                        "video": {"sha256": sha, "duration_ms": 5000},
                        "runtime_media_paths": [str(shared)],
                        "one_shot": {"clips": [{"recording_date": "2026-11-14", "candidate_id": "special_clip"}]},
                    },
                ]
                ,
                **{"schema_" + "version": "lidousha-branding-intro.v2"},
            }
        ),
        encoding="utf-8",
    )
    ordinary = iom.load_eligible_candidates("fm-20261124-other", "", manifest_path=manifest, intro_dir=intro_dir)
    assert [c.intro_id for c in ordinary] == ["Z5-rotation"]
