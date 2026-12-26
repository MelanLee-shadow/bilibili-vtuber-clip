"""Local X-ASR-zh-en INT8 (sherpa-onnx) recognizer adapter for free_asr_client.

Zero top-level third-party imports: `sherpa_onnx` and `numpy` are imported lazily
inside function bodies so OSS/controller environments without them import and
collect cleanly.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

try:
    from scripts import _free_asr_state as _fas
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _free_asr_state as _fas  # type: ignore[no-redef]

AsrError = _fas.AsrError
ensure = _fas.ensure
require = _fas.require

SAMPLE_RATE = 16000
DEFAULT_CONFIG: dict[str, Any] = {
    "model_dir": "",
    "encoder": "encoder-epoch-99-avg-1.int8.onnx",
    "decoder": "decoder-epoch-99-avg-1.onnx",
    "joiner": "joiner-epoch-99-avg-1.int8.onnx",
    "tokens": "tokens.txt",
    "bpe_vocab": "x_asr_bpe.vocab",
    "modeling_unit": "bpe",
    "decoding_method": "modified_beam_search",
    "num_threads": 3,
    "hotwords_score": 1.5,
    "chunk_min_s": 15.0,
    "chunk_max_s": 25.0,
    "chunk_hard_max_s": 28.0,
    "valley_window_ms": 200,
    "valley_stride_ms": 50,
    "overlap_s": 1.4,
    "silence_dbfs": -55.0,
    "lag_ms": 380,
    "max_token_char_ms": 140,
    "min_token_cap_ms": 160,
}

_STRONG_PUNCT = frozenset("。！？!?；;")
_SOFT_PUNCT = frozenset("，,、：:")
_RECOGNIZER_LOCK = threading.Lock()
_RECOGNIZER_CACHE: dict[tuple[str, int, str, float], Any] = {}


def _unconfigured_error(msg: str) -> AsrError:
    err = AsrError(msg, failure_class="PROVIDER_ERROR")
    err.unconfigured = True  # type: ignore[attr-defined]
    return err


def _load_xasr_config(overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    rules_path = Path(
        os.environ.get("MANUAL_LANE_RULES")
        or (Path(__file__).resolve().parents[1] / "assets" / "manual_lane" / "lane_rules.json")
    )
    if rules_path.is_file():
        try:
            doc = json.loads(rules_path.read_text(encoding="utf-8"))
            sec = (doc.get("asr") or {}).get("local_xasr") if isinstance(doc, dict) else None
            if isinstance(sec, dict):
                cfg.update(sec)
        except (OSError, ValueError):
            pass
    if overrides:
        cfg.update(overrides)
    env_dir = (os.environ.get("FREE_ASR_XASR_MODEL_DIR") or "").strip()
    if env_dir:
        cfg["model_dir"] = env_dir
    return cfg


def load_bpe_vocab(path: Path) -> set[str]:
    """Read first-column token symbols from `x_asr_bpe.vocab` or `tokens.txt`."""
    vocab: set[str] = set()
    if not path.is_file():
        return vocab
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        tok = line.split()[0]
        if tok:
            vocab.add(tok)
    return vocab


@ensure(lambda result: len(result) == len(set(result)))
@ensure(lambda result: all(bool(p.strip()) for p in result))
def filter_bpe_hotwords(phrases: Sequence[str], vocab: set[str] | frozenset[str]) -> list[str]:
    """Filter hotword phrases to those whose characters (CJK and ASCII) exist in `vocab` (idempotent)."""
    vocab_chars: set[str] = set()
    ascii_letters_lower: set[str] = set()
    ascii_other: set[str] = set()
    for tok in vocab:
        stripped = tok.lstrip("\u2581")
        if len(stripped) == 1:
            vocab_chars.add(stripped)
        if len(tok) == 1:
            vocab_chars.add(tok)
        if stripped and not (stripped.startswith("<") and stripped.endswith(">")):
            for c in stripped:
                if c.isascii():
                    if c.isalpha():
                        ascii_letters_lower.add(c.lower())
                    else:
                        ascii_other.add(c)
    out: list[str] = []
    seen: set[str] = set()
    for raw in phrases:
        phrase = " ".join(str(raw).split())
        if not phrase or phrase in seen:
            continue
        ok = True
        for ch in phrase:
            if ch.isspace():
                continue
            if ch.isascii():
                if ch.isalpha():
                    if ch.lower() not in ascii_letters_lower:
                        ok = False
                        break
                elif ch not in ascii_other:
                    ok = False
                    break
                continue
            if ch not in vocab_chars and ch not in vocab and f"\u2581{ch}" not in vocab:
                ok = False
                break
        if ok:
            seen.add(phrase)
            out.append(phrase)
    return out


def _read_hotwords_arg(hotwords: Sequence[str] | Path | str | None) -> list[str]:
    if hotwords is None:
        env_hw = (os.environ.get("FREE_ASR_XASR_HOTWORDS_FILE") or "").strip()
        if not env_hw:
            return []
        hotwords = Path(env_hw)
    if isinstance(hotwords, (Path, str)):
        p = Path(hotwords)
        if not p.is_file():
            return []
        return [line.strip() for line in p.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    return [str(x).strip() for x in hotwords if str(x).strip()]


def _decode_audio_f32(sound: bytes) -> Any:
    import numpy as np

    proc = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0",
            "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "1", "-ar", str(SAMPLE_RATE), "pipe:1",
        ],
        input=sound,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AsrError(
            f"local_xasr ffmpeg decode failed (rc={proc.returncode}): {proc.stderr.decode('utf-8', 'replace')[:200]}",
            failure_class="PROVIDER_ERROR",
        )
    if not proc.stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(proc.stdout, dtype=np.float32)


def find_energy_valley_splits(
    samples: Any,
    *,
    sample_rate: int = SAMPLE_RATE,
    chunk_min_s: float = 15.0,
    chunk_max_s: float = 25.0,
    chunk_hard_max_s: float = 28.0,
    valley_window_ms: int = 200,
    valley_stride_ms: int = 50,
) -> list[float]:
    """Compute low-RMS energy-valley split points 0 = t_0 < t_1 < ... < t_M = T."""
    import numpy as np

    arr = np.asarray(samples, dtype=np.float64)
    n = int(len(arr))
    if n <= 0:
        return [0.0]
    total_s = n / float(sample_rate)
    if total_s <= chunk_hard_max_s:
        return [0.0, total_s]

    win_n = max(1, int(round(sample_rate * valley_window_ms / 1000.0)))
    stride_n = max(1, int(round(sample_rate * valley_stride_ms / 1000.0)))
    sq = arr ** 2
    csum = np.empty(n + 1, dtype=np.float64)
    csum[0] = 0.0
    np.cumsum(sq, out=csum[1:])

    splits = [0.0]
    cur_s = 0.0
    while total_s - cur_s > chunk_hard_max_s:
        lo_s = cur_s + chunk_min_s
        hi_s = min(cur_s + chunk_max_s, total_s - 0.2)
        if hi_s <= lo_s:
            cur_s = min(total_s, cur_s + chunk_max_s)
            splits.append(cur_s)
            continue
        lo_i = max(0, min(n - 1, int(round(lo_s * sample_rate))))
        hi_i = max(lo_i, min(n - 1, int(round(hi_s * sample_rate))))
        best_i = lo_i
        best_energy = float("inf")
        half = win_n // 2
        for center in range(lo_i, hi_i + 1, stride_n):
            a = max(0, center - half)
            b = min(n, a + win_n)
            if b <= a:
                continue
            mean_sq = (csum[b] - csum[a]) / float(b - a)
            if mean_sq < best_energy:
                best_energy = mean_sq
                best_i = center
        next_s = best_i / float(sample_rate)
        if next_s <= cur_s + 0.1:
            next_s = min(total_s, cur_s + chunk_max_s)
        splits.append(next_s)
        cur_s = next_s
    if splits[-1] < total_s:
        splits.append(total_s)
    return splits


def _chunk_dbfs(samples: Any) -> float:
    import numpy as np

    if len(samples) == 0:
        return -180.0
    rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
    return 20.0 * math.log10(max(rms, 1e-9))


def _norm_tok(tok: str) -> str:
    return tok.replace("\u2581", "").strip().lower()


def effective_overlap_half_s(overlap_s: float, lag_ms: int, safety_margin_ms: int = 200) -> float:
    """Bilateral overlap half-width delta >= (lag_ms + safety_margin_ms) / 1000 so no split blind zone can occur."""
    return max(float(overlap_s) / 2.0, (int(lag_ms) + int(safety_margin_ms)) / 1000.0)


def voronoi_clip_chunk_tokens(
    chunks: Sequence[dict[str, Any]],
    *,
    duration_ms: int,
    lag_ms: int = 380,
    max_token_char_ms: int = 140,
    min_token_cap_ms: int = 160,
    dup_window_ms: int = 120,
) -> list[dict[str, Any]]:
    """Apply pause-tail capping, -lag_ms shift, Voronoi half-open clipping, and boundary dedup."""
    retained: list[dict[str, Any]] = []
    for ch in chunks:
        toks = ch.get("tokens") or []
        ts_list = ch.get("timestamps") or []
        if not toks or not ts_list:
            continue
        a_s = float(ch["a_s"])
        b_s = float(ch["b_s"])
        lo_ms = 0 if ch.get("is_first") else int(round(1000.0 * float(ch["t_prev_s"])))
        hi_ms = duration_ms if ch.get("is_last") else int(round(1000.0 * float(ch["t_curr_s"])))
        is_first = bool(ch.get("is_first"))
        b_ms = int(round(1000.0 * b_s))

        raw_starts = [int(round(1000.0 * (a_s + float(t)))) for t in ts_list]
        chunk_kept: list[dict[str, Any]] = []
        n_tok = min(len(toks), len(raw_starts))
        for j in range(n_tok):
            raw_tok = str(toks[j])
            r_start = raw_starts[j]
            clean_len = max(1, len(raw_tok.replace("\u2581", "").strip()))
            cap = max(min_token_cap_ms, max_token_char_ms * clean_len)
            if j + 1 < n_tok:
                r_end = min(raw_starts[j + 1], r_start + cap)
            else:
                r_end = min(b_ms, r_start + 200)
            s_hat = max(0, r_start - lag_ms)
            e_hat = max(s_hat + 10, r_end - lag_ms)
            in_voronoi = (lo_ms <= s_hat <= hi_ms) if is_first else (lo_ms < s_hat <= hi_ms)
            if not in_voronoi:
                continue
            chunk_kept.append({"token": raw_tok, "start_time": s_hat, "end_time": e_hat})

        if chunk_kept and retained:
            first_k = chunk_kept[0]
            prev_k = retained[-1]
            n1, n2 = _norm_tok(first_k["token"]), _norm_tok(prev_k["token"])
            if n1 and n1 == n2 and (first_k["start_time"] - prev_k["start_time"]) < dup_window_ms:
                chunk_kept.pop(0)
        retained.extend(chunk_kept)
    return retained


def _join_tokens_text(tokens: Sequence[dict[str, Any]]) -> str:
    parts: list[str] = []
    for item in tokens:
        raw = str(item.get("token") or "")
        if not raw:
            continue
        if raw.startswith("\u2581"):
            piece = raw.lstrip("\u2581")
            if parts and parts[-1] and parts[-1][-1].isascii() and parts[-1][-1].isalnum() and piece and piece[0].isascii():
                parts.append(" " + piece)
            else:
                parts.append(piece)
        else:
            parts.append(raw)
    return "".join(parts).strip()


def _has_word_content(label: str) -> bool:
    return any(ch.isalnum() for ch in label)


def segment_tokens_to_utterances(tokens: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deterministically segment calibrated BPE tokens into natural 10-26 char utterances."""
    if not tokens:
        return []
    utterances: list[dict[str, Any]] = []
    buf: list[dict[str, Any]] = []
    char_count = 0

    def _flush() -> None:
        nonlocal buf, char_count
        if not buf:
            return
        text = _join_tokens_text(buf)
        if text:
            words: list[dict[str, Any]] = []
            for t in buf:
                label = str(t["token"]).replace("\u2581", "").strip()
                if label and _has_word_content(label):
                    words.append(
                        {
                            "label": label,
                            "start_time": int(t["start_time"]),
                            "end_time": int(t["end_time"]),
                        }
                    )
            utterances.append(
                {
                    "start_time": int(buf[0]["start_time"]),
                    "end_time": int(buf[-1]["end_time"]),
                    "transcript": text,
                    "words": words,
                }
            )
        buf = []
        char_count = 0

    for idx, tok in enumerate(tokens):
        buf.append(tok)
        clean = str(tok["token"]).replace("\u2581", "").strip()
        char_count += len(clean)
        last_ch = clean[-1] if clean else ""
        next_gap = (
            int(tokens[idx + 1]["start_time"]) - int(tok["end_time"])
            if idx + 1 < len(tokens)
            else 0
        )
        should_split = (
            (last_ch in _STRONG_PUNCT and char_count >= 2)
            or (last_ch in _SOFT_PUNCT and char_count >= 9)
            or (next_gap >= 350 and char_count >= 8)
            or (char_count >= 26)
        )
        if should_split:
            _flush()
    _flush()
    return utterances


def _subdivide_coemitted_words(raw_words: Sequence[tuple[str, int, int]]) -> list[tuple[str, int, int]]:
    """Proportionally subdivide consecutive words sharing identical raw [start, end] frames."""
    out: list[tuple[str, int, int]] = []
    n = len(raw_words)
    i = 0
    while i < n:
        j = i + 1
        g_s, g_e = raw_words[i][1], raw_words[i][2]
        while j < n and raw_words[j][1] == g_s and raw_words[j][2] == g_e:
            j += 1
        k = j - i
        if k >= 2 and g_e - g_s >= k:
            span = g_e - g_s
            for r in range(k):
                sub_s = g_s + (span * r) // k
                sub_e = g_s + (span * (r + 1)) // k
                out.append((raw_words[i + r][0], sub_s, sub_e))
        else:
            out.extend(raw_words[i:j])
        i = j
    return out


@require(lambda duration_ms: duration_ms >= 100)
@ensure(lambda duration_ms, result: all(0 <= u["start_time"] < u["end_time"] <= duration_ms for u in result))
@ensure(lambda result: all(a["end_time"] <= b["start_time"] for a, b in zip(result, result[1:])))
@ensure(lambda result: all(
    all(u["start_time"] <= w["start_time"] < w["end_time"] <= u["end_time"] for w in u["words"])
    and all(a["end_time"] <= b["start_time"] for a, b in zip(u["words"], u["words"][1:]))
    for u in result
))
def project_monotonic_utterances(cues: Sequence[Mapping[str, Any]], duration_ms: int) -> list[dict[str, Any]]:
    """Idempotent monotonic non-overlapping projection Pi_mono onto [0, max(40, duration_ms - 10)]."""
    hi_bound = max(40, int(duration_ms) - 10)
    out: list[dict[str, Any]] = []
    cursor = 0
    for cue in cues:
        text = str(cue.get("transcript") or "").strip()
        if not text:
            continue
        raw_s = int(cue.get("start_time", 0))
        raw_e = int(cue.get("end_time", raw_s + 10))
        if raw_s >= hi_bound:
            break
        raw_words: list[tuple[str, int, int]] = []
        for w in cue.get("words") or ():
            if not isinstance(w, Mapping):
                continue
            label = str(w.get("label") or "").strip()
            if not label:
                continue
            w_s = int(w.get("start_time", raw_s))
            w_e = int(w.get("end_time", w_s + 1))
            raw_words.append((label, w_s, w_e))
        m_count = len(raw_words)
        s = max(cursor, raw_s)
        if s >= hi_bound:
            break
        if m_count > 0 and hi_bound - s < m_count and hi_bound - cursor >= m_count:
            s = hi_bound - m_count
        min_span = min(max(1, m_count), hi_bound - s)
        e = max(s + min_span, min(raw_e, hi_bound))
        words_out: list[dict[str, Any]] = []
        if m_count > 0:
            sub_words = _subdivide_coemitted_words(raw_words)
            w_cursor = s
            for idx, (label, sub_s, sub_e) in enumerate(sub_words):
                max_we = e - (m_count - 1 - idx)
                if max_we <= w_cursor:
                    break
                ws = max(w_cursor, min(sub_s, max_we - 1))
                we = max(ws + 1, min(sub_e, max_we))
                words_out.append({"label": label, "start_time": ws, "end_time": we})
                w_cursor = we
        out.append({"start_time": s, "end_time": e, "transcript": text, "words": words_out})
        cursor = e
    return out


def _get_recognizer(
    cfg: Mapping[str, Any],
    hotwords: Sequence[str],
    *,
    log: Callable[..., object] = print,
) -> Any:
    try:
        import sherpa_onnx  # type: ignore[import-not-found]
    except ImportError as exc:
        raise _unconfigured_error(
            "local_xasr unavailable: sherpa_onnx is not installed (install sherpa-onnx on the media host)"
        ) from exc

    model_dir_raw = str(cfg.get("model_dir") or "").strip()
    if not model_dir_raw:
        raise _unconfigured_error(
            "local_xasr unavailable: model_dir is not configured (set FREE_ASR_XASR_MODEL_DIR or manual_lane.json xasr_model_dir)"
        )
    model_dir = Path(model_dir_raw).expanduser().resolve()
    req_files = {k: model_dir / str(cfg[k]) for k in ("encoder", "decoder", "joiner", "tokens")}
    missing = [f"{k}={p}" for k, p in req_files.items() if not p.is_file()]
    if missing:
        raise _unconfigured_error(
            f"local_xasr unavailable: missing model files in {model_dir}: {', '.join(missing)}"
        )

    modeling_unit = str(cfg.get("modeling_unit") or "bpe")
    bpe_path = model_dir / str(cfg.get("bpe_vocab") or "x_asr_bpe.vocab")
    has_bpe_vocab = bpe_path.is_file()
    vocab = load_bpe_vocab(bpe_path) if has_bpe_vocab else load_bpe_vocab(req_files["tokens"])
    filtered_hw = filter_bpe_hotwords(hotwords, vocab)
    hw_text = "\n".join(filtered_hw)
    if hw_text and "bpe" in modeling_unit.lower() and not has_bpe_vocab:
        log(f"[local_xasr] WARNING: bpe_vocab missing at {bpe_path}; omitting hotwords to avoid sherpa_onnx crash")
        hw_text = ""
    hw_sha = hashlib.sha256(hw_text.encode("utf-8")).hexdigest() if hw_text else ""
    num_threads = max(1, int(cfg.get("num_threads") or 3))
    hw_score = float(cfg.get("hotwords_score") or 1.5)
    cache_key = (str(model_dir), num_threads, hw_sha, hw_score)

    if cache_key in _RECOGNIZER_CACHE:
        return _RECOGNIZER_CACHE[cache_key]

    kwargs: dict[str, Any] = {
        "tokens": str(req_files["tokens"]),
        "encoder": str(req_files["encoder"]),
        "decoder": str(req_files["decoder"]),
        "joiner": str(req_files["joiner"]),
        "num_threads": num_threads,
        "sample_rate": SAMPLE_RATE,
        "feature_dim": 80,
        "decoding_method": str(cfg.get("decoding_method") or "modified_beam_search"),
        "modeling_unit": modeling_unit,
    }
    if has_bpe_vocab:
        kwargs["bpe_vocab"] = str(bpe_path)
    hw_tmp_path: str | None = None
    try:
        if hw_text:
            with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8", delete=False) as tf:
                tf.write(hw_text + "\n")
                hw_tmp_path = tf.name
            kwargs["hotwords_file"] = hw_tmp_path
            kwargs["hotwords_score"] = hw_score
        recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(**kwargs)
    finally:
        if hw_tmp_path:
            try:
                os.unlink(hw_tmp_path)
            except OSError:
                pass
    _RECOGNIZER_CACHE[cache_key] = recognizer
    return recognizer


def transcribe_local_xasr(
    sound: bytes,
    *,
    poll_interval: float = 0.0,
    poll_timeout: float = 900.0,
    log: Callable[..., object] = print,
    hotwords: Sequence[str] | Path | str | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Transcribe audio bytes locally via X-ASR-zh-en INT8 (sherpa-onnx)."""
    del poll_interval, poll_timeout
    cfg = _load_xasr_config(config)
    hw_list = _read_hotwords_arg(hotwords)
    t0 = time.monotonic()

    with _RECOGNIZER_LOCK:
        recognizer = _get_recognizer(cfg, hw_list, log=log)
        samples = _decode_audio_f32(sound)
        n = int(len(samples))
        if n <= 0:
            return {"utterances": []}
        duration_ms = int(round(1000.0 * n / float(SAMPLE_RATE)))
        if duration_ms < 100:
            return {"utterances": []}

        splits = find_energy_valley_splits(
            samples,
            sample_rate=SAMPLE_RATE,
            chunk_min_s=float(cfg["chunk_min_s"]),
            chunk_max_s=float(cfg["chunk_max_s"]),
            chunk_hard_max_s=float(cfg["chunk_hard_max_s"]),
            valley_window_ms=int(cfg["valley_window_ms"]),
            valley_stride_ms=int(cfg["valley_stride_ms"]),
        )
        total_s = n / float(SAMPLE_RATE)
        delta_s = effective_overlap_half_s(float(cfg["overlap_s"]), int(cfg["lag_ms"]))
        silence_dbfs = float(cfg["silence_dbfs"])
        n_chunks = max(0, len(splits) - 1)
        decoded_chunks: list[dict[str, Any]] = []

        for k in range(n_chunks):
            t_prev = splits[k]
            t_curr = splits[k + 1]
            log_a = max(0, min(n, int(round(t_prev * SAMPLE_RATE))))
            log_b = max(log_a, min(n, int(round(t_curr * SAMPLE_RATE))))
            if _chunk_dbfs(samples[log_a:log_b]) < silence_dbfs:
                continue
            a_s = max(0.0, t_prev - delta_s)
            b_s = min(total_s, t_curr + delta_s)
            sl_a = max(0, min(n, int(round(a_s * SAMPLE_RATE))))
            sl_b = max(sl_a, min(n, int(round(b_s * SAMPLE_RATE))))
            stream = recognizer.create_stream()
            stream.accept_waveform(SAMPLE_RATE, samples[sl_a:sl_b])
            recognizer.decode_stream(stream)
            res = stream.result
            decoded_chunks.append(
                {
                    "a_s": a_s,
                    "b_s": b_s,
                    "t_prev_s": t_prev,
                    "t_curr_s": t_curr,
                    "is_first": k == 0,
                    "is_last": k == n_chunks - 1,
                    "tokens": list(getattr(res, "tokens", ()) or ()),
                    "timestamps": list(getattr(res, "timestamps", ()) or ()),
                }
            )

    tokens = voronoi_clip_chunk_tokens(
        decoded_chunks,
        duration_ms=duration_ms,
        lag_ms=int(cfg["lag_ms"]),
        max_token_char_ms=int(cfg["max_token_char_ms"]),
        min_token_cap_ms=int(cfg["min_token_cap_ms"]),
    )
    raw_utterances = segment_tokens_to_utterances(tokens)
    utterances = project_monotonic_utterances(raw_utterances, duration_ms)
    log(f"[local_xasr] done in {time.monotonic() - t0:.1f}s: {len(utterances)} utterances")
    return {"utterances": utterances}
