"""The channel: how a line sounds apart from whose voice it is.  Each person speaks through their own microphone, room
and sound path, so the level, the share of high frequencies and the bandwidth of their lines differ (owner
2010-04-11, 2010-05-27: the microphone's quality and the loudness tell people apart too).  These marks belong to one
recording, not to a person: the same guest sounds different on another day, and one fixed threshold moved about 5 dB
between two sessions.  So the channel is learnt inside the recording only:

- each line's features (`features`, the definitions of the arrival-truth diagnosis 2010-05-27, section 3.2) are taken
  relative to the recording (every feature centred and scaled over the recording's lines), so a gain change of the
  whole recording changes nothing;
- a multinomial logistic regression is fitted on the lines the other evidence settles surely (sure 高) in this very
  recording, each with its label: the person, or the group of people a line is known to be one of (`among`);
- it only vetoes (`veto`): a decided line whose channel points at another label with probability VETO_P or more is
  sent to review (undecided, `review`).  It never decides a line by itself: filling lines in from the channel made
  more mistakes than it saved (11-23: host/guest errors 6 -> 10).

Not used on: a line shorter than MIN_MS, a line where the voice changes (two people in one window colour each other's
features), a line with too few voiced frames.  A label needs FIT_MIN settled lines to be learnt; with fewer than two
labels there is nothing to tell apart and nothing is vetoed.  A fit can be sure and wrong (two people on one sound path:
11-24, where it vetoed 95 right conclusions and 19 wrong ones), so the channel first checks itself on the settled
lines, each judged by the fit without it: unless SELF_MIN of its sure calls there are right, it vetoes nothing.
Measured 2010-05-27 without the arrival (the owner's 217 lines and 15 clips of arrival truth): every veto was between
two guests; on 11-23, where that can be scored, 3 right and 3 wrong conclusions sent to review.  So it is not called
unless the caller passes `audio`, and nothing passes it yet."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

from .combine import Said
from .types import Line
from .voice import VoiceOpinion

NFFT, HOP = 2048, 512        # STFT at the audio's own rate (the definitions are for 48 kHz: 43 ms frames, 11 ms hop)
VOICED_TOP_DB = 25           # a voiced frame: speech band (200-4000 Hz) within this of the line's loudest frame ...
VOICED_FLOOR_DB = 12         # ... and this far above the recording's 10th percentile
FEATURES = ("hf12", "hf8", "hf4", "bw_db40", "roll95", "level", "level_iqr")
# not the steepest drop of the spectrum (`edge`): in a stream recording it is the stream codec's own cut at 17.5 kHz,
# the same for everyone (arrival-truth diagnosis 3.5.6)
MIN_MS = 1200                # shorter lines: the channel is not used on them
FIT_MIN = 5                  # settled lines a label needs to be learnt
VETO_P = 0.9                 # the channel vetoes only from this probability (arrival-truth 3.4: 0.9, veto only)
L2 = 1.0                     # ridge of the regression (on scaled features)
SELF_MIN = 0.9               # the share of its own sure (VETO_P) out-of-fold calls on the settled lines it must get right


def features(samples: np.ndarray, sr: int, lines: Sequence[Line]) -> list[dict[str, float] | None]:
    """Per line its channel features, None for a line with fewer than 3 voiced frames.  `samples`: mono, any scale.
    A feature whose band lies above the audio's Nyquist frequency is left out (a 16 kHz recording has no hf12)."""
    x = np.asarray(samples, dtype=np.float64)
    if len(x) < NFFT:
        return [None for _ in lines]
    n = 1 + (len(x) - NFFT) // HOP
    idx = np.arange(NFFT)[None, :] + HOP * np.arange(n)[:, None]
    P = np.abs(np.fft.rfft(x[idx] * np.hanning(NFFT), axis=1)) ** 2
    f = np.fft.rfftfreq(NFFT, 1 / sr)
    t_ms = (np.arange(n) * HOP + NFFT / 2) / sr * 1000
    nyq = sr / 2
    speech = 10 * np.log10(P[:, (f >= 200) & (f < 4000)].sum(1) + 1e-12)
    p10 = float(np.percentile(speech, 10))
    out: list[dict[str, float] | None] = []
    for line in lines:
        w = (t_ms >= int(line["start_ms"])) & (t_ms < int(line["end_ms"]))
        v = w.copy()
        if w.sum():
            sp = speech[w]
            v[w] = (sp >= sp.max() - VOICED_TOP_DB) & (sp >= p10 + VOICED_FLOOR_DB)
        if v.sum() < 3:
            out.append(None)
            continue
        out.append(_line_features(P[v], f, speech[v], nyq))
    return out


def _line_features(P: np.ndarray, f: np.ndarray, speech: np.ndarray, nyq: float) -> dict[str, float]:
    lt = P.mean(0)

    def e(lo: float, hi: float) -> float:
        return float(lt[(f >= lo) & (f < hi)].sum()) + 1e-15

    ldb = 10 * np.log10(lt + 1e-15)
    sm = np.array([ldb[(f >= fc / 2 ** (1 / 12)) & (f <= fc * 2 ** (1 / 12))].mean() if fc > 50 else ldb[k]
                   for k, fc in enumerate(f)])                         # 1/6-octave smoothing in dB
    top = min(20000.0, nyq)
    rng = (f >= 100) & (f <= top)
    peak = sm[rng].max()
    near = np.where(rng & (sm >= peak - 40))[0]
    c = np.cumsum(lt * rng)
    c /= c[-1]
    row = {"bw_db40": float(f[near.max()]) if len(near) else 0.0, "roll95": float(f[np.searchsorted(c, 0.95)]),
           "hf4": 10 * np.log10(e(4000, 8000) / e(100, 4000)), "level": float(np.median(speech)),
           "level_iqr": float(np.subtract(*np.percentile(speech, [75, 25])))}
    if nyq > 16000:
        row["hf8"] = 10 * np.log10(e(8000, 16000) / e(100, 8000))
    if nyq > 20000:
        row["hf12"] = 10 * np.log10(e(12000, 20000) / e(100, 8000))
    return row


def label(said: Said) -> str | None:
    """A conclusion as a channel label: the person, or the people it is one of joined by '|'; None: undecided."""
    if said["person"] is not None:
        return said["person"]
    among = said.get("among")
    return "|".join(sorted(among)) if among else None


def _compatible(a: str, b: str) -> bool:
    return bool(set(a.split("|")) & set(b.split("|")))


def _fit(X: np.ndarray, y: np.ndarray, k: int) -> np.ndarray:
    """Multinomial logistic regression, ridge L2, by Newton-free gradient steps (small data); returns W (d+1, k)."""
    Xb = np.hstack([X, np.ones((len(X), 1))])
    W = np.zeros((Xb.shape[1], k))
    Y = np.eye(k)[y]
    for _ in range(500):
        Z = Xb @ W
        Z -= Z.max(1, keepdims=True)
        Pr = np.exp(Z)
        Pr /= Pr.sum(1, keepdims=True)
        grad = Xb.T @ (Pr - Y) / len(Xb)
        grad[:-1] += L2 * W[:-1] / len(Xb)
        W -= 0.5 * grad
    return W


def _prob(X: np.ndarray, W: np.ndarray) -> np.ndarray:
    Z = np.hstack([X, np.ones((len(X), 1))]) @ W
    Z -= Z.max(1, keepdims=True)
    Pr = np.exp(Z)
    return Pr / Pr.sum(1, keepdims=True)


def veto(lines: Sequence[Line], said: Sequence[Said], feats: Sequence[Mapping[str, float] | None],
         voice: Sequence[VoiceOpinion]) -> list[Said]:
    """`said` with the lines the channel contradicts sent to review (see the module docstring).  The settled lines'
    own probabilities are out-of-fold (five folds), so a line never vouches for itself."""
    names = [k for k in FEATURES if all(ft is None or k in ft for ft in feats)]
    fx = {i: ft for i, ft in enumerate(feats) if ft is not None and not voice[i]["change"]
          and int(lines[i]["end_ms"]) - int(lines[i]["start_ms"]) >= MIN_MS}
    usable = sorted(fx)
    out = list(said)
    if len(usable) < 2 * FIT_MIN or not names:
        return out
    raw = np.array([[fx[i][k] for k in names] for i in usable])
    X = (raw - raw.mean(0)) / np.maximum(raw.std(0), 1e-9)                   # relative to this recording
    labels = [label(said[i]) if said[i]["sure"] == "高" else None for i in usable]
    counts: dict[str, int] = {}
    for lab in labels:
        if lab is not None:
            counts[lab] = counts.get(lab, 0) + 1
    classes = sorted(c for c, n in counts.items() if n >= FIT_MIN)
    if len(classes) < 2:
        return out
    known = {j: classes.index(lab) for j, lab in enumerate(labels) if lab in classes}
    train = sorted(known)
    y = np.array([known[j] for j in train])
    P = _prob(X, _fit(X[train], y, len(classes)))
    for fold in range(5):                                                    # out-of-fold for the settled lines
        held = [j for n, j in enumerate(train) if n % 5 == fold]
        kept = [j for n, j in enumerate(train) if n % 5 != fold]
        yk = np.array([known[j] for j in kept])
        if held and len(set(yk.tolist())) == len(classes):
            P[held] = _prob(X[held], _fit(X[kept], yk, len(classes)))
    sure_ = [j for j in train if P[j].max() >= VETO_P]                       # the channel checks itself first:
    if len(sure_) < FIT_MIN or sum(int(np.argmax(P[j])) == known[j] for j in sure_) < SELF_MIN * len(sure_):
        return out                                                           # its sure calls on settled lines
    for j, i in enumerate(usable):
        mine = label(said[i])
        best = int(np.argmax(P[j]))
        if mine is not None and P[j, best] >= VETO_P and not _compatible(classes[best], mine):
            out[i] = {"person": None, "sure": "不确定", "by": "channel-veto", "review": True,
                      "why": f"{said[i]['why']}；但信道（音量、高频、带宽）在本片里像 {classes[best]}（{P[j, best]:.2f}），送复核"}
    return out
