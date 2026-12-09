"""Collect target-bound independent ASR candidates for the ordinary CPA judge."""
from __future__ import annotations


import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from src.autoslice.jingting_chunker import parse_srt_cues


_RECEIPT_FIELDS = (
    "schema_version", "status", "authority", "mutation_authorized",
    "candidate_exposure", "witness_request_sha256", "witness_protocol",
    "provider", "model", "source_media_sha256", "source_crop_sha256",
    "secondary_audio_sha256", "provider_input_audio_sha256",
    "provider_response_sha256", "timeline_binding", "native_segments",
    "target_overlap_segments", "served_from_cache",
)


_RECUT_PROVENANCE_SCHEMA = "lidousha-speaker-recut-provenance.v1"
_PADDED_CONTEXT_PROVENANCE_NAME = "padded-context.provenance.json"


def _sha256(value: object) -> str | None:
    if isinstance(value, str):
        value = value.removeprefix("sha256:")
    if not isinstance(value, str) or len(value) != 64:
        return None
    return value if all(c in "0123456789abcdefABCDEF" for c in value) else None


def _file_sha256(path_value: object) -> str | None:
    if not isinstance(path_value, str) or not path_value:
        return None
    try:
        path = Path(path_value)
        if path.is_symlink() or not path.is_file():
            return None
        # One in-process digest per file placement (evidence_identity): cold
        # replay revalidates every observation's source binding, and the same
        # recording must not be re-read once per observation.
        from src.autoslice.evidence_identity import regular_file_sha256
        result = regular_file_sha256(path)
        if result is None:
            return None
        from src.autoslice.media_copy_provenance import record_source_read
        record_source_read(path, result)
        return result
    except (OSError, ValueError):
        return None


def _read_json(path_value: object) -> Mapping[str, Any] | None:
    if not isinstance(path_value, str) or not path_value:
        return None
    try:
        path = Path(path_value)
        if path.is_symlink() or not path.is_file():
            return None
        raw = path.read_bytes()
        value = json.loads(raw)
        from src.autoslice.media_copy_provenance import record_source_read
        record_source_read(path, hashlib.sha256(raw).hexdigest())
    except (OSError, UnicodeError, ValueError):
        return None
    return value if isinstance(value, Mapping) else None


def _same_digest(left: object, right: object) -> bool:
    left_digest, right_digest = _sha256(left), _sha256(right)
    return bool(
        left_digest is not None
        and right_digest is not None
        and left_digest.lower() == right_digest.lower()
    )


def _source_context_media_binding(
    current_request: Mapping[str, Any],
    media_path: str,
    media_sha: str,
    provenance_path: Path,
    provenance: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Validate the explicit source-context padding provenance.

    The ordinary producer writes ``<padded>.provenance.json`` with ``inputs``
    and per-piece sidecars.  The source-context stage has a different,
    explicit one-piece envelope: ``padded-context.provenance.json`` binds the
    materialized context bytes to the immutable recording and its absolute
    interval.  Keep this adapter narrow and fail closed; it must never turn a
    similarly named or incomplete JSON file into a recording identity.
    """
    if provenance.get("schema_version") != _RECUT_PROVENANCE_SCHEMA:
        return None
    declared_padded_path = provenance.get("padded_path")
    if not isinstance(declared_padded_path, str) or Path(declared_padded_path).is_symlink():
        return None
    if not _path_matches(declared_padded_path, media_path):
        return None
    actual_media_sha = _file_sha256(media_path)
    if actual_media_sha is None or not _same_digest(actual_media_sha, media_sha):
        return None
    if not _same_digest(provenance.get("padded_sha256"), actual_media_sha):
        return None

    source_path_value = provenance.get("source_path")
    if not isinstance(source_path_value, str) or Path(source_path_value).is_symlink():
        return None
    source_sha = _file_sha256(source_path_value)
    if source_sha is None or not _same_digest(provenance.get("source_sha256"), source_sha):
        return None
    clip = current_request.get("clip_context_binding")
    sources = clip.get("source_media_sha256s") if isinstance(clip, Mapping) else None
    if not isinstance(sources, list) or not any(
        _same_digest(value, source_sha) for value in sources
    ):
        return None

    start_ms = provenance.get("source_start_ms")
    end_ms = provenance.get("source_end_ms")
    padded_duration_ms = provenance.get("padded_duration_ms")
    if (
        type(start_ms) is not int
        or type(end_ms) is not int
        or not 0 <= start_ms < end_ms
        or type(padded_duration_ms) is not int
        or padded_duration_ms != end_ms - start_ms
    ):
        return None
    for key in ("parent_full_hash_recomputed", "parent_full_decode_repeated"):
        if type(provenance.get(key)) is not bool:
            return None

    rows = provenance.get("piece_provenance_rows")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
        return None
    row = rows[0]
    piece_id = row.get("piece_id")
    if not isinstance(piece_id, str) or not piece_id:
        return None
    if (
        not isinstance(row.get("source_path"), str)
        or Path(row["source_path"]).is_symlink()
        or not _path_matches(row.get("source_path"), source_path_value)
        or not _same_digest(row.get("source_sha256"), source_sha)
        or row.get("source_start_ms") != start_ms
        or row.get("source_end_ms") != end_ms
        or row.get("start_ms") != start_ms
        or row.get("end_ms") != end_ms
        or row.get("duration_ms") != end_ms - start_ms
        or not isinstance(row.get("materialized_path"), str)
        or Path(row["materialized_path"]).is_symlink()
        or not _path_matches(row.get("materialized_path"), media_path)
        or not _same_digest(row.get("materialized_sha256"), actual_media_sha)
    ):
        return None

    provenance_sha = _file_sha256(str(provenance_path))
    if provenance_sha is None:
        return None
    return {
        "role": "PRODUCER_PADDED_MEDIA_FROM_RECORDING",
        "media_sha256": actual_media_sha,
        "recording_sha256": source_sha,
        "recording_start_ms": start_ms,
        "recording_end_ms": end_ms,
        "padded_provenance_path": str(provenance_path),
        "padded_provenance_sha256": provenance_sha,
        "piece_count": 1,
        "piece_id": piece_id,
        "piece_source_interval_ms": [start_ms, end_ms],
    }


def _bound_derived_media_sha256(path_value: object, expected: object) -> str | None:
    """Reopen bound derived bytes without moving their provenance identity."""
    if not isinstance(path_value, str) or not isinstance(expected, str):
        return None
    from .bound_media_recovery import resolve_bound_media
    try:
        physical = resolve_bound_media(Path(path_value), expected)
    except (ValueError, OSError):
        return None
    return _file_sha256(str(physical))


def _final_recut_media_binding(
    current_request: Mapping[str, Any], media_path: str, media_sha: str,
    provenance_path: Path, provenance: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Replay the normal final-recut writer's source chain, not a padded envelope.

    The same schema name is used for two distinct producer representations.
    A final recut contains the original padded/piece documents and an extra
    crop edge. Validate those documents against their original sidecars and
    actual bytes before accepting the delivered media as range evidence.
    This is source identity only: no subtitle, audio receipt or clock is moved.
    """
    final = provenance.get("final_recut")
    padded = provenance.get("padded")
    pieces = provenance.get("source_piece")
    pieces = [pieces] if isinstance(pieces, Mapping) else pieces
    if (not isinstance(final, Mapping) or not isinstance(padded, Mapping)
            or not isinstance(pieces, list) or not pieces
            or not all(isinstance(row, Mapping) for row in pieces)
            or not _path_matches(final.get("output_path"), media_path)
            or not _same_digest(final.get("output_sha256"), media_sha)
            or not _same_digest(_bound_derived_media_sha256(media_path, media_sha), media_sha)):
        return None
    parent_path = final.get("source_path")
    if (not isinstance(parent_path, str) or Path(parent_path).is_symlink()
            or _path_matches(parent_path, media_path)):
        return None
    parent_sha = _bound_derived_media_sha256(parent_path, final.get("source_sha256"))
    parent_proof_path = Path(parent_path).with_suffix(".provenance.json")
    parent_proof = _read_json(str(parent_proof_path))
    # Normal final recuts are made from the producer's padded concatenation.
    # Do not recurse into an arbitrary final-recut chain or a cyclic sidecar.
    if (parent_sha is None or not _same_digest(final.get("source_sha256"), parent_sha)
            or not isinstance(parent_proof, Mapping) or parent_proof != padded
            or "final_recut" in parent_proof
            or not _path_matches(padded.get("output_path"), parent_path)
            or not _same_digest(padded.get("output_sha256"), parent_sha)
            or not isinstance(padded.get("inputs"), list)
            or len(padded["inputs"]) != len(pieces)):
        return None
    for item, piece in zip(padded["inputs"], pieces, strict=True):
        if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
            return None
        actual_piece = _read_json(str(Path(item["path"]).with_suffix(".provenance.json")))
        if actual_piece is None:
            return None
        # prepare_source_media annotates a reused piece in memory without
        # rewriting its immutable sidecar. This status is not source identity
        # or proof of current availability; the actual source bytes below are
        # still mandatory even for SOURCE_ROOT_UNAVAILABLE historical rows.
        metadata_key = "source_revalidation_status"
        known_statuses = (None, "HASH_BOUND_CACHE_REUSED_SOURCE_PATH_PRESENT",
                          "HASH_BOUND_CACHE_SOURCE_ROOT_UNAVAILABLE")
        if (piece.get(metadata_key) not in known_statuses
                or actual_piece.get(metadata_key) not in known_statuses
                or {k: v for k, v in piece.items() if k != metadata_key}
                != {k: v for k, v in actual_piece.items() if k != metadata_key}):
            return None
    # This internal projection validates a parent identity; it is never sent
    # to a provider or persisted as a rebound check/witness request. The outer
    # entry already checked the caller's explicit delivered-media declaration.
    parent_request = {**current_request, "source_media_sha256": parent_sha}
    parent = _range_media_source_binding(parent_request, parent_path, parent_sha)
    if parent is None or parent.get("role") not in {
        "PRODUCER_PADDED_MEDIA_FROM_RECORDING", "PRODUCER_PADDED_MEDIA_FROM_RECORDING_CHAIN",
    }:
        return None
    start, end = final.get("start_ms"), final.get("end_ms")
    if (type(start) is not int or type(end) is not int or not 0 <= start < end
            or any(type(row.get("start_ms")) is not int or type(row.get("end_ms")) is not int
                   for row in pieces)
            or end > sum(row["end_ms"] - row["start_ms"] for row in pieces)):
        return None
    absolute_start = final.get("absolute_source_start_ms")
    absolute_end = final.get("absolute_source_end_ms")
    if len(pieces) == 1:
        if (type(absolute_start) is not int or type(absolute_end) is not int
                or (absolute_start, absolute_end)
                != (pieces[0]["start_ms"] + start, pieces[0]["start_ms"] + end)):
            return None
    elif absolute_start is not None or absolute_end is not None:
        return None  # A multi-piece recut has no single absolute recording clock.
    proof_sha = _file_sha256(str(provenance_path))
    if proof_sha is None:
        return None
    return {"role": "PRODUCER_FINAL_RECUT_FROM_RECORDING", "media_sha256": media_sha,
            "parent_media_sha256": parent_sha, "final_recut_interval_ms": [start, end],
            "final_recut_provenance_path": str(provenance_path),
            "final_recut_provenance_sha256": proof_sha,
            "parent_media_source_binding": parent,
            "absolute_source_start_ms": absolute_start, "absolute_source_end_ms": absolute_end}


def _range_media_source_binding(
    current_request: Mapping[str, Any], media_path: str, media_sha: str,
) -> dict[str, Any] | None:
    """Keep recording identity separate from a producer's actual audio media.

    A saved range can use the padded recut while clip context keeps the original
    recording. Reuse the ordinary producer's existing provenance files and
    actual bytes; a declaration of two hashes alone cannot establish this link.
    """
    clip = current_request.get("clip_context_binding")
    sources = clip.get("source_media_sha256s") if isinstance(clip, Mapping) else None
    if not isinstance(sources, list) or not sources:
        return None
    requested_sha = current_request.get("source_media_sha256")
    if requested_sha is not None and not any(
        _same_digest(requested_sha, value) for value in [media_sha, *sources]
    ):
        return None
    padded_path = Path(media_path).with_suffix(".provenance.json")
    legacy_present = padded_path.exists() or padded_path.is_symlink()
    padded = _read_json(str(padded_path))
    from src.autoslice.media_copy_provenance import SCHEMA as COPY_SCHEMA, replay_copy_binding
    if isinstance(padded, Mapping) and padded.get("schema_version") == COPY_SCHEMA:
        return replay_copy_binding(current_request, media_path, media_sha, padded_path, padded)
    if any(_same_digest(value, media_sha) for value in sources):
        return {"role": "DIRECT_RECORDING_MEDIA", "media_sha256": media_sha}
    if isinstance(padded, Mapping) and padded.get("schema_version") == _RECUT_PROVENANCE_SCHEMA:
        if "final_recut" in padded:
            return _final_recut_media_binding(
                current_request, media_path, media_sha, padded_path, padded,
            )
        # A same-stem source-context sidecar is still an explicit source
        # envelope; validate it with the narrow adapter below.  If it is
        # malformed, return UNKNOWN rather than trying another sibling.
        return _source_context_media_binding(
            current_request, media_path, media_sha, padded_path, padded,
        )
    if not legacy_present:
        # The source-context stage records one immutable envelope beside its
        # ``source-context.mp4`` under this fixed name.  Do not scan the
        # directory or fall back when an existing same-stem sidecar is bad.
        explicit_path = Path(media_path).parent / _PADDED_CONTEXT_PROVENANCE_NAME
        explicit = _read_json(str(explicit_path))
        if isinstance(explicit, Mapping):
            return _source_context_media_binding(
                current_request, media_path, media_sha, explicit_path, explicit,
            )
        return None
    if (
        not isinstance(padded, Mapping)
        or not _path_matches(padded.get("output_path"), media_path)
        or not _same_digest(padded.get("output_sha256"), media_sha)
        or not isinstance(padded.get("inputs"), list)
        or not padded["inputs"]
    ):
        return None

    pieces: list[dict[str, Any]] = []
    seen_piece_paths: set[str] = set()
    seen_piece_inodes: set[tuple[int, int]] = set()
    seen_recovered_inodes: set[tuple[int, int]] = set()
    previous_end_by_source: dict[str, int] = {}
    for input_row in padded["inputs"]:
        if not isinstance(input_row, Mapping) or not isinstance(input_row.get("path"), str):
            return None
        piece_path = Path(input_row["path"])
        # _file_sha256 rejects links, but check the path before resolving it so
        # a symlink cannot pass the provenance path comparison below.
        if piece_path.is_symlink():
            return None
        physical_piece = piece_path
        if not piece_path.exists():
            from .bound_media_recovery import resolve_bound_media
            try:
                physical_piece = resolve_bound_media(piece_path, input_row.get("sha256"))
            except (ValueError, OSError):
                return None
        original_present = physical_piece.absolute() == piece_path.absolute()
        if not physical_piece.is_file() or physical_piece.is_symlink():
            return None
        piece_key = str(piece_path)
        try:
            piece_stat = physical_piece.stat()
        except OSError:
            return None
        piece_identity = str(piece_path.resolve())
        inode_identity = (piece_stat.st_dev, piece_stat.st_ino)
        if (piece_identity in seen_piece_paths or inode_identity in seen_piece_inodes
                or (original_present and inode_identity in seen_recovered_inodes)):
            return None
        seen_piece_paths.add(piece_identity)
        # A runtime copy can serve several distinct, non-overlapping logical
        # pieces with identical bytes. Keep original path/clock provenance and
        # reject aliases of any extant original in either iteration order;
        # recovery placement is not a piece ID.
        if original_present:
            seen_piece_inodes.add(inode_identity)
        else:
            seen_recovered_inodes.add(inode_identity)
        piece_sha = _file_sha256(str(physical_piece))
        if piece_sha is None or not _same_digest(input_row.get("sha256"), piece_sha):
            return None

        piece_provenance_path = piece_path.with_suffix(".provenance.json")
        piece = _read_json(str(piece_provenance_path))
        if (
            not isinstance(piece, Mapping)
            or not _path_matches(piece.get("output_path"), piece_key)
            or not _same_digest(piece.get("output_sha256"), piece_sha)
            or type(piece.get("start_ms")) is not int
            or type(piece.get("end_ms")) is not int
            or not 0 <= piece["start_ms"] < piece["end_ms"]
        ):
            return None

        source_path = piece.get("source_path")
        source_sha = _file_sha256(source_path)
        piece_provenance_sha = _file_sha256(str(piece_provenance_path))
        if (
            source_sha is None
            or piece_provenance_sha is None
            or not all(
                _same_digest(piece.get(key), source_sha)
                for key in ("source_sha256", "source_media_binding")
            )
            or not any(_same_digest(value, source_sha) for value in sources)
        ):
            return None
        previous_end = previous_end_by_source.get(source_sha)
        if previous_end is not None and piece["start_ms"] < previous_end:
            return None
        previous_end_by_source[source_sha] = piece["end_ms"]
        pieces.append(
            {
                "piece_path": piece_key,
                "piece_sha256": piece_sha,
                "piece_provenance_path": str(piece_provenance_path),
                "piece_provenance_sha256": piece_provenance_sha,
                "recording_sha256": source_sha,
                "recording_start_ms": piece["start_ms"],
                "recording_end_ms": piece["end_ms"],
            }
        )

    padded_sha = _file_sha256(str(padded_path))
    if padded_sha is None:
        return None
    if len(pieces) == 1:
        piece = pieces[0]
        # Preserve the original single-piece contract.  A single producer
        # piece must still be the actual padded bytes, as before this chain
        # support was added.
        if not _same_digest(piece["piece_sha256"], media_sha):
            return None
        return {
            "role": "PRODUCER_PADDED_MEDIA_FROM_RECORDING",
            "media_sha256": media_sha,
            "recording_sha256": piece["recording_sha256"],
            "recording_start_ms": piece["recording_start_ms"],
            "recording_end_ms": piece["recording_end_ms"],
            "padded_provenance_path": str(padded_path),
            "padded_provenance_sha256": padded_sha,
            "piece_provenance_path": piece["piece_provenance_path"],
            "piece_provenance_sha256": piece["piece_provenance_sha256"],
        }

    # A concat/recut can contain more than one producer piece.  Keep the
    # ordered intervals and each recording identity explicit; do not claim the
    # concatenated bytes are themselves a recording or silently bridge gaps.
    return {
        "role": "PRODUCER_PADDED_MEDIA_FROM_RECORDING_CHAIN",
        "media_sha256": media_sha,
        "piece_count": len(pieces),
        "pieces": pieces,
        "recording_sha256s": [piece["recording_sha256"] for piece in pieces],
        "padded_provenance_path": str(padded_path),
        "padded_provenance_sha256": padded_sha,
    }


def _path_matches(left: object, right: object) -> bool:
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    try:
        return Path(left).resolve() == Path(right).resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def _cue_grid(srt_text: str) -> list[tuple[int, int, bool]]:
    return [(cue.start_ms, cue.end_ms, bool(cue.text.strip())) for cue in parse_srt_cues(srt_text)]


def same_physical_cue_grid(original_srt: str, original_offset_ms: object,
                           current_srt: str, current_offset_ms: object) -> bool:
    """The same cue grid on the source clock (local time + its own offset).

    A padded-clock SRT (offset 0) and the delivery SRT (offset 9800) of one
    clip are one physical grid; a local-millisecond comparison of the two is a
    clock-representation artefact, not an identity difference (41 共同核当前
    请求、物理源、源/交付时钟).
    """
    if type(original_offset_ms) is not int or type(current_offset_ms) is not int:
        return False
    def physical(srt, offset):
        return [(start + offset, end + offset, filled) for start, end, filled in _cue_grid(srt)]
    return physical(original_srt, original_offset_ms) == physical(current_srt, current_offset_ms)


def bind_request(request: Mapping[str, Any], **fields: Any) -> dict[str, Any]:
    bound = {**request, **fields}
    bound.pop("request_sha256", None)
    bound["request_sha256"] = hashlib.sha256(json.dumps(
        bound, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    return bound
