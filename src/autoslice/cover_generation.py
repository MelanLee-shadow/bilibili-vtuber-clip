"""Profile-driven AI cover generation, art direction, and title overlay."""

from __future__ import annotations

from src.autoslice.evidence_identity import file_sha256 as _evidence_file_sha256
import json
import os
import re
import urllib.error
import urllib.request  # noqa: F401 — existing transport monkeypatch surface
from pathlib import Path
from typing import Callable, Mapping, NamedTuple, Sequence

from src.autoslice.cover_image_models import DEFAULT_CANDIDATES as _COVER_DEFAULT_CANDIDATES, PRIMARY_MODEL as _COVER_PRIMARY_MODEL
from src.autoslice.cover_punch_semantics import PUNCH_LINE_MAX_EM, wrap_approved_punch_line, validate_cover_punch_semantic_review  # noqa: F401
from src.autoslice.cover_font_paths import cover_fallback_font_candidates, resolve_cover_fonts_dir
from src.autoslice.cover_story_direction import _COVER_BG_BUSY as _COVER_BG_BUSY, _COVER_BG_CALM  # noqa: F401
from src.autoslice.provider_slots import provider_transport
from src.autoslice.cpa_image_edit import perform_image_edit
from src.autoslice.cover_profile_assets import CHANNEL_PROFILE, ROOT  # noqa: F401
from src.autoslice.cover_canvas import _COVER_CANVAS, _COVER_REQUEST_SIZE


def _sha256(path: Path) -> str:
    digest = _evidence_file_sha256(path)
    return digest


def _profile_fontsdir(media_path: Path | None = None) -> Path | None:
    return resolve_cover_fonts_dir(media_path, channel_profile=CHANNEL_PROFILE, root=ROOT)


_COVER_TALK_LAYOUTS = ("left-split", "right-split", "banner")
_COVER_SONG_LAYOUT = "song-clean"
_COVER_BASE_FILL = (255, 246, 214)


_COVER_HOOK_COLORS = {
    "yellow": (255, 198, 41),
    "pink": (255, 92, 138),
    "purple": (150, 106, 245),
    "blue": (58, 141, 237),
    "orange": (255, 140, 60),
    "red": (233, 69, 69),
}


def _cpa_image_model_candidates() -> tuple[str, ...]:
    preferred = os.environ.get("CPA_IMAGE_MODEL", _COVER_PRIMARY_MODEL).strip()
    if not preferred:
        preferred = _COVER_PRIMARY_MODEL
    if preferred == _COVER_PRIMARY_MODEL:
        return _COVER_DEFAULT_CANDIDATES      # the one chain, defined in cover_image_models
    return (preferred,)


def _explicit_cpa_model_unavailable(status_code: int, raw: str) -> bool:
    """Only explicit routing/model availability errors authorize fallback."""

    if status_code not in {400, 404}:
        return False
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, Mapping):
        error = payload.get("error")
        if isinstance(error, Mapping) and error.get("code") == "client_model_unavailable":
            return True
        if isinstance(error, Mapping) and status_code == 400:
            message = error.get("message")
            if isinstance(message, str) and re.match(
                r"^Model\s+\S+\s+is not supported on /v1/images/generations or /v1/images/edits(?:\.|$)",
                message, re.IGNORECASE,
            ):
                return True
    lowered = raw.lower()
    return "client_model_unavailable" in lowered or "可用渠道不存在" in raw


def _normalize_cover_canvas(path: Path) -> tuple[int, int]:
    """Force the AI background onto the 1920x1080 canvas the text-overlay zones
    assume: scale-to-cover + center-crop (never letterbox/stretch)."""
    from PIL import Image

    with Image.open(path) as img:
        img = img.convert("RGB")
        if img.size != _COVER_CANVAS:
            scale = max(_COVER_CANVAS[0] / img.width, _COVER_CANVAS[1] / img.height)
            new_w = max(_COVER_CANVAS[0], int(round(img.width * scale)))
            new_h = max(_COVER_CANVAS[1], int(round(img.height * scale)))
            resized = img.resize((new_w, new_h), Image.LANCZOS)
            left = (new_w - _COVER_CANVAS[0]) // 2
            top = (new_h - _COVER_CANVAS[1]) // 2
            img = resized.crop((left, top, left + _COVER_CANVAS[0], top + _COVER_CANVAS[1]))
        img.save(path)
        return img.size


@provider_transport(timeout_result=lambda: {"status": "FAILED", "reason_code": "CPA_IMAGE_EDIT_PROVIDER_CAPACITY", "detail": "provider capacity wait timed out", "attempted_models": []})
def _call_cpa_image_edit(
    *,
    base_url: str,
    api_key: str,
    reference_path: Path,
    style_reference_paths: Sequence[Path] = (),
    output_path: Path,
    prompt: str,
    request_path: Path,
    response_path: Path,
    timeout_seconds: float = 600.0,
    model_candidates: Sequence[str] | None = None,
    normalize_canvas: Callable[[Path], tuple[int, int]] | None = None,
) -> dict[str, object]:
    return perform_image_edit(
        base_url=base_url, api_key=api_key, reference_path=reference_path,
        style_reference_paths=style_reference_paths,
        output_path=output_path, prompt=prompt, request_path=request_path,
        response_path=response_path, timeout_seconds=timeout_seconds,
        model_candidates=model_candidates or _cpa_image_model_candidates(),
        request_size=_COVER_REQUEST_SIZE,
        normalize_canvas=normalize_canvas or _normalize_cover_canvas,
        make_body=_multipart_form_data, file_sha256=_sha256,
        explicit_model_unavailable=_explicit_cpa_model_unavailable,
    )


def _multipart_form_data(
    *,
    fields: Mapping[str, str],
    files: Mapping[str, tuple[str, bytes, str]]
    | Sequence[tuple[str, tuple[str, bytes, str]]],
) -> tuple[bytes, str]:
    boundary = "----HermesVtuberSliceCoverBoundary"
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.extend(
            [
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
                value.encode(),
                b"\r\n",
            ]
        )
    file_items = files.items() if isinstance(files, Mapping) else files
    for name, (filename, content, content_type) in file_items:
        chunks.extend(
            [
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode(),
                f"Content-Type: {content_type}\r\n\r\n".encode(),
                content,
                b"\r\n",
            ]
        )
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


_COVER_SCRIM_SIDE = {"color": (8, 16, 44), "alpha": 172, "pad": 48, "feather": 26}
_COVER_SCRIM_BAR = {"color": (8, 16, 44), "alpha": 168, "pad": 44, "feather": 24}
_COVER_SCRIM_SOFT = {"color": (6, 12, 34), "alpha": 140, "pad": 58, "feather": 34}
_COVER_LAYOUT_RENDER = {







    "left-split": {"zone": (960, 66, 1660, 1014), "angle": -4.0, "scrim": _COVER_SCRIM_SIDE, "max_lines": 8, "max_size": 360},
    "right-split": {"zone": (260, 66, 960, 1014), "angle": -3.0, "scrim": _COVER_SCRIM_SIDE, "max_lines": 8, "max_size": 360},
    "banner": {"zone": (260, 16, 1660, 486), "angle": -2.0, "scrim": _COVER_SCRIM_BAR, "max_lines": 4, "max_size": 360},
    "footer": {"zone": (260, 730, 1660, 1060), "angle": 0.0, "scrim": _COVER_SCRIM_BAR, "max_lines": 2, "max_size": 300},
    "song-clean": {"zone": (260, 110, 1000, 940), "angle": -4.0, "scrim": _COVER_SCRIM_SOFT, "max_lines": 7, "max_size": 320},
}






COVER_MIN_TALK_FONT_SIZE = 120
_COVER_MIN_EMPH = COVER_MIN_TALK_FONT_SIZE
_COVER_OPENING_PUNCT = "“‘《〈「『（(【[｛{"
_COVER_CLOSING_PUNCT = "”’》〉」』）)】]｝}，,、；;：:！!？?。…"


class _CoverFontChoice(NamedTuple):
    """One concrete whole-cover font face: a font file plus a TTC face index."""

    path: Path
    face_index: int = 0

    @property
    def name(self) -> str:
        if self.face_index:
            return f"{self.path.name}#{self.face_index}"
        return self.path.name

    @property
    def stem(self) -> str:
        return self.path.stem


def _cover_fallback_font_path():
    """Return the first committed whole-cover fallback (never mix fonts)."""
    candidates = _cover_fallback_font_candidates()
    return candidates[0] if candidates else None


def _cover_fallback_font_candidates() -> list[Path]:
    return cover_fallback_font_candidates(channel_profile=CHANNEL_PROFILE, root=ROOT)


def _punch_wrap(
    fragment: str, *, max_em: float = PUNCH_LINE_MAX_EM, max_lines: int = 2
) -> list[str]:
    """Legacy entry point for the immutable reviewed-punch line contract."""
    del max_lines
    return wrap_approved_punch_line(fragment, max_em=max_em)
