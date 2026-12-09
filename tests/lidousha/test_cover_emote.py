"""Emote-sticker cover subject feature (维护者 2009-11-29).

The official sticker may REPLACE the live-frame character redraw only on a
strong articulated reason from the art-direction judge (mutually exclusive
subjects); "companion" is reserved for 分身 memes / depicting her fans kmx; songs never use
emotes; every resolution failure downgrades to the default character redraw
instead of blocking the cover.
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autoslice import cover_emote
from src.autoslice.cover_emote import EmoteEntry, EmoteLibrary, load_emote_library

TALK_TITLE = "【李豆沙】全场都在打call，她当场看傻"
TALK_TEXT = "全场都在打call\n她当场看傻"
SONG_TITLE = "【李豆沙】豆沙歌，《旅行的意义》"
SONG_TEXT = "《旅行的意义》"
STRONG_REASON = "全场大合唱应援气氛,打call表情包完全对上"


def _full_text_contract() -> dict[str, object]:
    return {
        "schema_version": "lidousha-full-text-cover-contract.v1",
        "status": "AUTHORIZED",
        "authority": "REVIEWER_EXPLICIT",
        "scope": "FULL_TEXT_COVER",
        "cover_text_sha256": "sha256:"
        + hashlib.sha256(TALK_TEXT.encode("utf-8")).hexdigest(),
        "reason": "emote tests isolate subject routing from cover text",
    }


def _entry(**overrides) -> EmoteEntry:
    base = dict(
        id="09",
        label="打call",
        subject="lidousha",
        file="09_李豆沙_打call.png",
        hd_file="hd/09_李豆沙_打call.png",
        hd_sha256="0" * 64,
        baked_text="",
        description="双手各挥一根蓝色荧光棒应援",
        use_when="应援打call",
    )
    base.update(overrides)
    return EmoteEntry(**base)


def _library(*entries: EmoteEntry) -> EmoteLibrary:
    return EmoteLibrary(enabled=True, entries=entries or (_entry(),))


def _sticker_with_media(tmp_path: Path, monkeypatch, **overrides) -> EmoteEntry:
    """A synthetic sticker whose bytes exist under AUTOSLICE_EMOTE_DIR and whose
    manifest sha matches those bytes (tests never depend on the gitignored
    real media)."""
    from PIL import Image

    media_root = tmp_path / "emotes"
    entry = _entry(**overrides)
    target = media_root / entry.hd_file
    target.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (256, 256), (250, 250, 250, 255)).save(target)
    entry = _entry(**{**overrides, "hd_sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
    monkeypatch.setenv(cover_emote.EMOTE_MEDIA_ROOT_ENV, str(media_root))
    return entry


# ---------------------------------------------------------------------------
# Committed manifest
# ---------------------------------------------------------------------------

def test_committed_emote_library_loads_with_25_valid_entries():
    library = load_emote_library(ROOT)
    assert library
    assert len(library.entries) == 25
    assert len(library.ids) == 25
    for entry in library.entries:
        assert entry.label and entry.description and entry.use_when
        assert entry.hd_file.startswith("hd/")
        assert entry.subject in ("lidousha", "panda_creature")
    # 25 只是熊猫 is the panda-creature sticker (companion stand-in for her
    # fans kmx — kimo熊 is the fans' name, not a mascot).
    assert library.get("25").subject == "panda_creature"
    # Baked captions are recorded so the prompt can order their omission.
    assert library.get("01").baked_text == "别走好吗"


# ---------------------------------------------------------------------------
# Loader fail-open
# ---------------------------------------------------------------------------

def test_load_emote_library_fails_open_without_profile(tmp_path):
    assert not load_emote_library(tmp_path)


@pytest.mark.parametrize(
    "payload",
    [
        "not json at all",
        json.dumps({"schema_version": "other.v1", "emotes": []}),
        json.dumps({"schema_version": "lidousha-emote-library.v1", "emotes": "nope"}),
        # duplicate id
        json.dumps(
            {
                "schema_version": "lidousha-emote-library.v1",
                "emotes": [
                    {"id": "01", "label": "a", "file": "a.png", "hd_file": "hd/a.png", "hd_sha256": "0" * 64},
                    {"id": "01", "label": "b", "file": "b.png", "hd_file": "hd/b.png", "hd_sha256": "1" * 64},
                ],
            }
        ),
        # unsafe absolute media path
        json.dumps(
            {
                "schema_version": "lidousha-emote-library.v1",
                "emotes": [
                    {"id": "01", "label": "a", "file": "a.png", "hd_file": "/etc/passwd", "hd_sha256": "0" * 64},
                ],
            }
        ),
        # malformed sha
        json.dumps(
            {
                "schema_version": "lidousha-emote-library.v1",
                "emotes": [
                    {"id": "01", "label": "a", "file": "a.png", "hd_file": "hd/a.png", "hd_sha256": "zz"},
                ],
            }
        ),
    ],
)
def test_load_emote_library_fails_open_on_malformed_manifest(tmp_path, monkeypatch, payload):
    manifest = tmp_path / "emote_library.v1.json"
    manifest.write_text(payload, encoding="utf-8")

    class _StubProfile:
        def asset_file(self, key, repo_root=None):
            assert key == "emote_library"
            return manifest

    monkeypatch.setattr(cover_emote, "load_channel_profile", lambda root: _StubProfile())
    assert not load_emote_library(tmp_path)


def test_load_emote_library_respects_enabled_false(tmp_path, monkeypatch):
    manifest = tmp_path / "emote_library.v1.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": "lidousha-emote-library.v1",
                "enabled": False,
                "emotes": [
                    {"id": "01", "label": "a", "file": "a.png", "hd_file": "hd/a.png", "hd_sha256": "0" * 64},
                ],
            }
        ),
        encoding="utf-8",
    )

    class _StubProfile:
        def asset_file(self, key, repo_root=None):
            return manifest

    monkeypatch.setattr(cover_emote, "load_channel_profile", lambda root: _StubProfile())
    library = load_emote_library(tmp_path)
    assert not library                      # disabled ⇒ falsy ⇒ never offered
    assert len(library.entries) == 1        # but entries stay inspectable


# ---------------------------------------------------------------------------
# Candidate eligibility (CPA still scores actual fit)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Art direction integration
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Prompt branches
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Media resolution + companion composite
# ---------------------------------------------------------------------------


def test_committed_manifest_declares_free_runtime_root():
    library = load_emote_library(ROOT)
    assert "/opt/bilive/autoslice/assets/emote" in library.runtime_roots


# ---------------------------------------------------------------------------
# Staging integration (reference swap + disclosed downgrade)
# ---------------------------------------------------------------------------

def _write_media(tmp_path: Path) -> Path:
    media = tmp_path / "recuts" / "clip.mp4"
    media.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=blue:s=320x180:d=1",
            "-pix_fmt", "yuv420p", str(media),
        ],
        check=True,
        capture_output=True,
    )
    return media


def _fake_image_edit(captured: dict):
    from PIL import Image

    def image_edit(*, output_path, request_path, response_path, reference_path, prompt, **_kwargs):
        captured["reference_path"] = Path(reference_path)
        captured["prompt"] = prompt
        request_path.write_text("{}", encoding="utf-8")
        response_path.write_text("{}", encoding="utf-8")
        Image.new("RGB", (1920, 1080), (30, 80, 140)).save(output_path)
        return {"status": "AI_BACKGROUND_READY", "output_path": str(output_path)}

    image_edit.cpa_cache_identity = {"transport": "offline-fixture", "model": "solid-color-existing-image-fixture"}
    return image_edit


def _judge_pick(emote_id: str = "09", mode: str = "replace", hook_color: str | None = None):
    def judge(_prompt: str) -> str:
        payload = {"emote": {"id": emote_id, "mode": mode, "reason": STRONG_REASON}}
        if hook_color is not None:
            payload["hook_color"] = hook_color
        return json.dumps(
            payload, ensure_ascii=False
        )

    judge.cpa_cache_identity = {"transport": "offline-fixture", "emote_id": emote_id, "mode": mode, "hook_color": hook_color}
    return judge
