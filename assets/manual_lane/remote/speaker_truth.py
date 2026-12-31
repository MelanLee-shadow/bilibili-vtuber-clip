#!/usr/bin/env python3
"""OCI3 only.  The speaker truth store and the retraining loop of the voiceprint speaker classifier (the channel's request).

The channel owner's labels live in assets/<channel>/speaker_truth/ as speaker-truth.v1 JSON files.
On the host each clip of a truth set becomes one feature set: the clip's audio,
one unit per labelled line, the labels, and the v8 features of those units (CAM++ embedding, microphone features, voice
statistics, computed by the frozen v8 code through speaker_v8_run.sh, so training and production read the same
features).  The frozen v8 workspace (the 10-30 trio session, 1013 lines) is the base set.

  add-set   one clip of a truth set (--truth F --clip CID) -> one feature set (features computed on the host); the
            older page exports (--labels) are kept for the sets built before the store existed
  retrain   fit the v8 recipe (late-fusion stacking: per-block LR on emb / mic / voice -> LR) on the base and every
            training set, and measure it against the classifier production uses now on lines it was not trained on:
            each set is scored by a model fitted without its whole session (and, separately, without only that set);
            the base set by 8-fold question-grouped cross-validation.  Writes report.json and a version directory with
            the layout speaker_v8_run.sh reads (code/, in/truth_rows.json, out/final/classifier.json, score.py).

  session   one session's own voice samples (src/autoslice/manual_lane/session_voices.py `samples_doc`): features
            per clip, the v8 recipe on the base plus the samples, and the self-check the switch rule reads: the owner-
            labelled lines of each sample clip scored by the frozen v8 and by the session classifier fitted without
            that clip.  Writes session.json and the session classifier's version directory; whether a session's clips
            use it is `session_voices.switch` over session.json, run by step 4 (session_voices.v8_env;
            docs/pipeline/manual-lane-supervision.md, 说话人真值与本场样本).

Nothing else here switches production: the profile's speaker_v8 paths are changed by a commit, after the report shows
the new version is better on the held-out lines (see docs/pipeline/manual-lane-supervision.md).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

OTHER = "其他"                       # a voice that is not a participant (a video, a game): its own class
GUEST_ANY = "嘉宾（不分是谁）"
OTHER_SPELLINGS = {"其他", "其他人", "视频", "动画"}   # and 「非<主播>」
SKIP = {"", "None", "未知", "不确定", "删掉", "混说", "一句多人"}
SPECS = [(("emb",), 0.3), (("mic",), 0.1), (("voice",), 0.1)]




BLOCK_C = {"emb": 0.3, "mic": 0.1, "voice": 0.1, "bre": 0.1, "text": 1.0}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def softmax(z):
    z = z - z.max(1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(1, keepdims=True)


def l2(x):
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-9)


def norm_speaker(s):
    s = str(s or "").strip()
    if s in SKIP:
        return None
    if s in OTHER_SPELLINGS or (s.startswith("非") and len(s) > 1):
        return OTHER
    if s == GUEST_ANY or s in {"连线", "嘉宾"}:
        return GUEST_ANY
    return s


# ------------------------------------------------------------------------------------------------ add-set
def srt_cues(path):
    out = {}
    for block in Path(path).read_text(encoding="utf-8").strip().split("\n\n"):
        lines = block.strip().split("\n")
        m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+) --> (\d+):(\d+):(\d+)[,.](\d+)", lines[1] if len(lines) > 1 else "")
        if not m:
            continue
        g = list(map(int, m.groups()))
        out[int(lines[0])] = (((g[0] * 60 + g[1]) * 60 + g[2]) * 1000 + g[3], ((g[4] * 60 + g[5]) * 60 + g[6]) * 1000 + g[7],
                              re.sub(r"^\[[^\]]*\]\s*", "", " ".join(lines[2:])))
    return out


def labelled_lines(a):
    """[(key, start_ms, end_ms, speaker as written, text)] in the media's timeline."""
    if a.truth:                   # a speaker-truth.v1 set: the rows of this clip (and its revisions), on its clock
        doc = json.loads(Path(a.truth).read_text(encoding="utf-8"))
        rows = [(r["id"], r["start_ms"] + a.offset_ms, r["end_ms"] + a.offset_ms, r["speaker"], r["text"])
                for r in doc["rows"] if re.sub(r"_r\d+$", "", r["clip"]) == re.sub(r"_r\d+$", "", a.clip)]
        if not rows:
            sys.exit(f"{a.truth}: no rows of {a.clip}")
        return doc, rows
    doc = json.loads(Path(a.labels).read_text(encoding="utf-8"))
    labels = doc.get("labels", doc)
    rows = []
    if a.srt:                     # Labels keyed by "clip:cue_number" use the cue times in final.srt.
        cues = srt_cues(a.srt)
        for k, v in labels.items():
            cid, _, n = str(k).rpartition(":")
            if cid != a.clip or not n.isdigit() or int(n) not in cues:
                continue
            s, e, text = cues[int(n)]
            rows.append((k, s + a.offset_ms, e + a.offset_ms, v if isinstance(v, str) else v.get("speaker"), text))
    else:                         # older pages: {key: {speaker, abs_start_ms, abs_end_ms, text, in_cut, use}}
        for k, v in labels.items():
            if a.key_prefix and not str(k).startswith(a.key_prefix):
                continue
            if not isinstance(v, dict) or v.get("in_cut") is False or "abs_start_ms" not in v:
                continue
            rows.append((k, int(v["abs_start_ms"]) + a.offset_ms, int(v["abs_end_ms"]) + a.offset_ms, v.get("speaker"),
                         v.get("text", "")))
    return doc, rows


def add_set(a):
    root = Path(a.root)
    d = root / "sets" / a.set
    if d.exists() and not a.replace:
        sys.exit(f"set {a.set} exists (--replace to rebuild)")
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    doc, rows = labelled_lines(a)
    units, labels, skipped = [], [], {}
    for i, (k, s, e, spk, text) in enumerate(sorted(rows, key=lambda r: r[1])):
        sp = norm_speaker(spk)
        if sp is None or e - s < 200 or s < 0:
            skipped[str(spk)] = skipped.get(str(spk), 0) + 1
            continue
        uid = f"{a.set}-u{i}"
        units.append(dict(id=uid, seg=a.set, s=int(s), e=int(e), lw=int(e), kind="line"))
        labels.append(dict(id=uid, key=str(k), speaker=sp, written=str(spk), text=text, dur_s=round((e - s) / 1000, 2)))
    meta = dict(set=a.set, session=a.session, use=a.use, media=str(a.media), offset_ms=a.offset_ms,
                labels_file=str(a.truth or a.labels), truth_set=doc.get("set") if a.truth else None,
                exported_at=doc.get("exported_at"), page=doc.get("page") or doc.get("package") or doc.get("cues_version"),
                changed=len(doc.get("changed") or []), n_units=len(units), skipped=skipped,
                speakers={s: sum(1 for r in labels if r["speaker"] == s) for s in sorted({r["speaker"] for r in labels})},
                note=a.note or "")
    (d / "units.json").write_text(json.dumps({"units": units}, ensure_ascii=False), encoding="utf-8")
    (d / "labels.json").write_text(json.dumps({"rows": labels}, ensure_ascii=False, indent=0), encoding="utf-8")
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    log("set", a.set, json.dumps(meta["speakers"], ensure_ascii=False), "skipped", skipped)
    env = dict(os.environ, SPEAKER_V8_CODE_DIR=a.v8_code, SPEAKER_V8_PYTHON=a.v8_python, SPEAKER_V8_MODEL=a.v8_model,
               SPEAKER_V8_SCORE=a.v8_score)
    r = subprocess.run(["bash", a.run_script, a.set, str(a.media), str(d / "work"), str(d / "units.json")], env=env,
                       capture_output=True, text=True)
    if "SPEAKER_V8_DONE" not in r.stdout:
        sys.exit(f"features failed: {r.stdout[-300:]} {r.stderr[-300:]}")
    for f in ("emb_units.npz", "feats.npz", "pred.json"):
        shutil.copy(d / "work" / "out" / f, d / f)
    shutil.rmtree(d / "work" / "audio", ignore_errors=True)
    shutil.rmtree(d / "work" / "wav", ignore_errors=True)
    log("features done", a.set)


# ------------------------------------------------------------------------------------------------ data
class Rows:
    """All labelled lines: blocks emb/mic/voice, label, set, session, cross-validation group, duration."""

    def __init__(self):
        self.emb, self.mic, self.voice, self.bre, self.text = [], [], [], [], []
        self.spk, self.set, self.session, self.group, self.dur, self.use, self.v8 = [], [], [], [], [], [], []

    def add(self, emb, mic, voice, spk, set_, session, group, dur, use, v8probs, bre=None, text=""):
        self.bre.append(bre)
        self.text.append(text or "")
        self.emb.append(emb)
        self.mic.append(mic)
        self.voice.append(voice)
        for lst, v in ((self.spk, spk), (self.set, set_), (self.session, session), (self.group, group), (self.dur, dur),
                       (self.use, use), (self.v8, v8probs)):
            lst.append(v)

    def done(self):
        self.emb = l2(np.asarray(self.emb, dtype=np.float64))
        self.mic = np.asarray(self.mic, dtype=np.float64)
        self.voice = np.asarray(self.voice, dtype=np.float64)
        self.bre = np.asarray(self.bre, dtype=np.float64)
        self.text = np.asarray(self.text, dtype=object)
        for k in ("spk", "set", "session", "group", "use"):
            setattr(self, k, np.asarray(getattr(self, k)))
        self.dur = np.asarray(self.dur, dtype=np.float64)
        self.n = len(self.spk)
        return self

    def block(self, b):
        return {"emb": self.emb, "mic": self.mic, "voice": self.voice, "bre": self.bre}[b]


def load_base(R, base, host):
    """The frozen v8 workspace's truth rows (10-30 trio session), grouped by question as v8 was."""
    U = json.load(open(base / "in" / "units.json"))["units"]
    uidx = {u["id"]: k for k, u in enumerate(U)}
    E = np.load(base / "out" / "emb_units.npz")
    F = np.load(base / "out" / "feats.npz")
    cues = {c["id"]: c for c in json.load(open(base / "in" / "all_cues.json"))["cues"]}
    T = json.load(open(base / "in" / "truth.json"))
    n = 0
    for r in T["rows"]:
        k = uidx[r["id"]]
        if not E["ok"][k]:
            continue
        q = cues[r["id"]]["q"] if r["id"] in cues else r["q"]
        R.add(E["emb"][k], F["feats"][k], F["voice"][k], r["speaker"], "base-20261030", "20261030", f"base:q{q}",
              (U[k]["e"] - U[k]["s"]) / 1000, "train", None, bre=F["bre"][k], text=r.get("text", ""))
        n += 1
    log("base rows", n)


def load_sets(R, root, host, skip=(), legacy=False):
    """The feature sets under root/sets.  Only those built from the truth store (meta truth_set) unless `legacy`: a
    set built from an older page export may hold labels a later truth set replaced (11-23's trio-* sets: his 11-25
    relabelling of the same clips is 2026-11-23.owner-20261125, revised on 12-19 as 2026-11-23.owner-20261219)."""
    metas = []
    for d in sorted((root / "sets").glob("*")):
        if not (d / "meta.json").exists() or not (d / "emb_units.npz").exists() or d.name.startswith(tuple(skip)):
            continue
        meta = json.load(open(d / "meta.json"))
        if not meta.get("truth_set") and not legacy:
            log("set", meta["set"], "skipped: not built from the truth store (--legacy-sets to use it)")
            continue
        U = json.load(open(d / "units.json"))["units"]
        lab = {r["id"]: r for r in json.load(open(d / "labels.json"))["rows"]}
        E, F = np.load(d / "emb_units.npz"), np.load(d / "feats.npz")
        ids = [str(i) for i in E["ids"]]
        pred = {p["id"]: p for p in json.load(open(d / "pred.json"))["predictions"]}
        k_of = {i: k for k, i in enumerate(ids)}
        n = 0
        for u in U:
            k = k_of[u["id"]]
            if not E["ok"][k]:
                continue
            r = lab[u["id"]]
            R.add(E["emb"][k], F["feats"][k], F["voice"][k], r["speaker"], meta["set"], meta["session"], f"set:{meta['set']}",
                  r["dur_s"], meta["use"], pred.get(u["id"], {}).get("probs"), bre=F["bre"][k], text=r.get("text", ""))
            n += 1
        meta["n_rows"] = n
        metas.append(meta)
        log("set", meta["set"], meta["session"], meta["use"], n)
    return metas


# ------------------------------------------------------------------------------------------------ model (v8 recipe)
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold, StratifiedGroupKFold, StratifiedKFold


class TextPrep:
    """Char 1-3 grams of the line's text (tf-idf, fitted on the training lines only)."""

    def __init__(self, R, idx):
        from sklearn.feature_extraction.text import TfidfVectorizer
        self.vec = TfidfVectorizer(analyzer="char", ngram_range=(1, 3), min_df=2, sublinear_tf=True)
        self.vec.fit(list(R.text[idx]))

    def x(self, R, idx):
        return self.vec.transform(list(R.text[idx]))


class Prep:
    def __init__(self, R, blocks, idx):
        self.blocks, self.stat = blocks, {}
        for b in blocks:
            A = R.block(b)[idx]
            self.stat[b] = (np.nanmean(A, 0), np.nanstd(A, 0) + 1e-6, 1 / math.sqrt(A.shape[1]))

    def x(self, R, idx):
        parts = []
        for b in self.blocks:
            mu, sd, w = self.stat[b]
            Z = (R.block(b)[idx] - mu) / sd
            parts.append(np.where(np.isnan(Z), 0, Z) * w)
        return np.hstack(parts)


def pad(p, classes, model_classes):
    out = np.full((len(p), len(classes)), 1e-6)
    for j, c in enumerate(model_classes):
        out[:, int(c)] = p[:, j]
    return out / out.sum(1, keepdims=True)


def fit_stack(R, tr, classes):
    """tr: row indices to train on; returns predict(idx) -> (n, len(classes)) probabilities and the export dict."""
    tr = np.asarray(tr)
    y = np.array([classes.index(s) for s in R.spk[tr]])
    g = R.group[tr]
    K = len(classes)

    def base(rows, bl, C):
        pre = TextPrep(R, rows) if bl == ("text",) else Prep(R, list(bl), rows)
        yy = np.array([classes.index(s) for s in R.spk[rows]])
        m = LogisticRegression(C=C, max_iter=600).fit(pre.x(R, rows), yy)
        return pre, m

    Z = np.zeros((len(tr), K * len(SPECS)))
    for a_, b_ in GroupKFold(min(8, len(set(g)))).split(Z, groups=g):
        for j, (bl, C) in enumerate(SPECS):
            pre, m = base(tr[a_], bl, C)
            Z[b_, K * j:K * j + K] = np.log(pad(m.predict_proba(pre.x(R, tr[b_])), classes, m.classes_))
    stk = LogisticRegression(C=1.0, max_iter=800).fit(Z, y)
    fs = [base(tr, bl, C) for bl, C in SPECS]

    def predict(idx):
        zs = [np.log(pad(m.predict_proba(pre.x(R, idx)), classes, m.classes_)) for pre, m in fs]
        return pad(stk.predict_proba(np.hstack(zs)), classes, stk.classes_)

    def export():
        if any(bl == ("text",) for bl, _ in SPECS):
            return None                      # the text base is not exported to production yet (evaluation only)
        bases = []
        for (bl, C), (pre, m) in zip(SPECS, fs, strict=True):
            full = np.zeros((K, m.coef_.shape[1]))
            icp = np.full(K, -30.0)
            coef, intercept = softmax_rows(m)
            for j, c in enumerate(m.classes_):
                full[int(c)] = coef[j]
                icp[int(c)] = intercept[j]
            bases.append(dict(blocks=list(bl), C=C, coef=full.tolist(), intercept=icp.tolist(),
                              standardize={b: dict(mean=np.nan_to_num(pre.stat[b][0]).tolist(), sd=pre.stat[b][1].tolist(),
                                                   block_scale=float(pre.stat[b][2])) for b in bl}))
        assert list(stk.classes_) == list(range(K)), "every class needs training rows"
        coef, intercept = softmax_rows(stk)
        return dict(bases=bases, stacker=dict(C=1.0, coef=coef.tolist(), intercept=intercept.tolist()))
    return predict, export


def softmax_rows(m):
    """A fitted LR's weights as one row per class for the scorer's softmax: a two-class LR keeps one row (the second
    class's log-odds), which is softmax over rows [0, w] and intercepts [0, b]."""
    if m.coef_.shape[0] == 1 and len(m.classes_) == 2:
        return np.vstack([np.zeros_like(m.coef_[0]), m.coef_[0]]), np.array([0.0, float(m.intercept_[0])])
    return m.coef_, m.intercept_


def calibrate(P, y):
    best = (1e9, 1.0)
    for T in np.arange(0.3, 3.01, 0.05):
        Q = softmax(np.log(np.clip(P, 1e-9, 1)) * T)
        ll = -np.mean(np.log(np.clip(Q[np.arange(len(y)), y], 1e-9, 1)))
        best = min(best, (ll, float(T)))
    return round(best[1], 2)


def host_guest_scores(p_host, top_is_host, truth_host, thresholds=(None, 0.5, 0.6, 0.7, 0.8, 0.9)):
    """Accuracy of host-vs-anyone-else decisions: argmax (None) and host iff top is host and p >= threshold."""
    out = {}
    for t in thresholds:
        pred = top_is_host if t is None else (top_is_host & (p_host >= t))
        tag = "argmax" if t is None else f">={t}"
        out[tag] = dict(acc=round(float((pred == truth_host).mean()), 4), correct=int((pred == truth_host).sum()),
                        host_recall=round(float(pred[truth_host].mean()), 4) if truth_host.any() else None,
                        guest_recall=round(float((~pred[~truth_host]).mean()), 4) if (~truth_host).any() else None)
    return out


def frozen_probs(R, idx, clf, host):
    """The classifier production uses now, on rows idx (set rows carry pred.json from add-set; base rows are not
    re-scored: v8 was trained on all of them)."""
    ph, top = [], []
    for k in idx:
        p = R.v8[k]
        ph.append(float(p.get(host, 0.0)))
        top.append(max(p, key=p.get) == host)
    return np.array(ph), np.array(top)


def retrain(a):
    root, base, out = Path(a.root), Path(a.base), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    host = a.host
    R = Rows()
    load_base(R, base, host)
    metas = load_sets(R, root, host, [s for s in a.skip.split(",") if s], legacy=a.legacy_sets)
    R.done()
    named = [s for s in sorted(set(R.spk[R.use == "train"])) if s != GUEST_ANY]
    counts = {s: int(((R.spk == s) & (R.use == "train")).sum()) for s in named}
    classes = [host] + [s for s in named if s != host and counts[s] >= a.min_rows]
    trainable = (R.use == "train") & np.isin(R.spk, classes)
    log("classes", classes, "train rows", int(trainable.sum()), counts)
    truth_host = R.spk == host
    report = dict(classes=classes, train_counts=counts, sets=metas, host=host, method="v8 recipe: stack emb(0.3)/mic(0.1)/voice(0.1) LR -> LR(C=1), GroupKFold OOF",
                  per_set={}, base_cv={})
    # ---- each set: frozen v8 vs a model fitted without the set's whole session, and without only the set
    for meta in metas:
        s = meta["set"]
        idx = np.where(R.set == s)[0]
        th = truth_host[idx]
        ph0, top0 = frozen_probs(R, idx, None, host)
        res = dict(n=len(idx), session=meta["session"], use=meta["use"], speakers=meta["speakers"],
                   frozen_v8=host_guest_scores(ph0, top0, th))
        for tag, keep in (("without_session", R.session != meta["session"]), ("without_set", R.set != s)):
            tr = np.where(trainable & keep)[0]
            if not len(tr):
                continue
            pred, _ = fit_stack(R, tr, classes)
            P = pred(idx)
            top = P.argmax(1) == 0
            res[tag] = host_guest_scores(P[:, 0], top, th)
            named_rows = np.isin(R.spk[idx], classes)
            if named_rows.any():
                y = np.array([classes.index(x) for x in R.spk[idx][named_rows]])
                res[tag]["named_acc"] = round(float((P[named_rows].argmax(1) == y).mean()), 4)
        report["per_set"][s] = res
        log("set", s, json.dumps({k: v.get("argmax") if isinstance(v, dict) else v for k, v in res.items()
                                   if k in ("frozen_v8", "without_session", "without_set")}, ensure_ascii=False))
    # ---- the base session: 8-fold question-grouped CV, base only (= v8 recipe) vs base + every training set
    bidx = np.where(R.set == "base-20261030")[0]
    folds = list(GroupKFold(8).split(bidx, groups=R.group[bidx]))
    oof = {k: np.zeros((len(bidx), len(classes))) for k in ("base_only", "with_sets")}
    for a_, b_ in folds:
        hold = set(R.group[bidx[b_]])
        for k in oof:
            keep = trainable & ~np.isin(R.group, list(hold)) & ((R.set == "base-20261030") if k == "base_only" else True)
            pred, _ = fit_stack(R, np.where(keep)[0], classes)
            oof[k][b_] = pred(bidx[b_])
    th = truth_host[bidx]
    for k, P in oof.items():
        y = np.array([classes.index(x) for x in R.spk[bidx]])
        report["base_cv"][k] = dict(named_acc=round(float((P.argmax(1) == y).mean()), 4), host_guest=host_guest_scores(P[:, 0], P.argmax(1) == 0, th))
    log("base cv", json.dumps({k: (v["named_acc"], v["host_guest"]["argmax"]["acc"]) for k, v in report["base_cv"].items()}))
    # ---- the candidate: every training row; temperature from leave-group-out probabilities
    tr = np.where(trainable)[0]
    oofP = np.zeros((len(tr), len(classes)))
    for a_, b_ in GroupKFold(10).split(tr, groups=R.group[tr]):
        pred, _ = fit_stack(R, tr[a_], classes)
        oofP[b_] = pred(tr[b_])
    T = calibrate(oofP, np.array([classes.index(x) for x in R.spk[tr]]))
    pred, export = fit_stack(R, tr, classes)
    report["candidate"] = dict(version=a.version, temperature=T, n_train=int(len(tr)), blocks=[bl[0] for bl, _ in SPECS])
    exported = export()
    if exported is None:
        (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        log("evaluation only (a base is not exportable yet); report", out / "report.json")
        return
    clf = dict(type="late-fusion stacking: per-block multinomial LR -> second-level multinomial LR", version=a.version,
               class_order=classes, n_train=int(len(tr)), temperature=T, **exported,
               trained_on=dict(base="20261030 trio (frozen v8 truth)", sets=[m["set"] for m in metas if m["use"] == "train"]),
               usage="per block x=(raw-mean)/sd*block_scale (NaN->0), p=softmax(coef@x+intercept); stacker input = log p of each base in order; softmax(stacker); then softmax(log p * temperature)")
    vd = write_version(out / a.version, base, clf)
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    log("wrote", vd, "report", out / "report.json")


def _write_json_atomic(path: Path, payload, *, indent: int | None = 1) -> None:
    """Write strict JSON (rejecting NaN/Infinity) atomically via same-directory temp file."""
    text = json.dumps(payload, ensure_ascii=False, indent=indent, allow_nan=False) + ("\n" if indent is not None else "")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_version(vd, base, clf):
    """A classifier as a workspace with the frozen v8 layout speaker_v8_run.sh reads."""
    (vd / "code").mkdir(parents=True, exist_ok=True)
    (vd / "in").mkdir(exist_ok=True)
    (vd / "out" / "final").mkdir(parents=True, exist_ok=True)
    for f in ("oci3_embed.py", "oci3_feats.py"):
        txt = (base / "code" / f).read_text(encoding="utf-8").replace(str(base), str(vd))
        (vd / "code" / f).write_text(txt, encoding="utf-8")
    (vd / "in" / "truth_rows.json").write_text("[]", encoding="utf-8")
    out_clf = dict(clf)
    if "single_vod" not in out_clf:
        base_clf_p = base / "out" / "final" / "classifier.json"
        if base_clf_p.is_file():
            try:
                base_sv = json.loads(base_clf_p.read_text(encoding="utf-8")).get("single_vod")
                if isinstance(base_sv, dict) and base_sv:
                    out_clf["single_vod"] = base_sv
            except (OSError, json.JSONDecodeError):
                pass
    _write_json_atomic(vd / "out" / "final" / "classifier.json", out_clf, indent=None)
    enroll_src = base / "out" / "emb_enroll.npz"
    if enroll_src.is_file():
        shutil.copy(enroll_src, vd / "out" / "emb_enroll.npz")
    shutil.copy(Path(__file__).with_name("speaker_score.py"), vd / "score.py")
    return vd


# ------------------------------------------------------------------------------------------------ session
def v8_features(a, name, media, units, work):
    """The frozen v8's features and predictions for `units` of one media file (cached in `work`)."""
    if not (work / "pred.json").exists():
        work.mkdir(parents=True, exist_ok=True)
        (work / "units.json").write_text(json.dumps({"units": units}, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ, SPEAKER_V8_CODE_DIR=a.v8_code, SPEAKER_V8_PYTHON=a.v8_python, SPEAKER_V8_MODEL=a.v8_model,
                   SPEAKER_V8_SCORE=a.v8_score)
        r = subprocess.run(["bash", a.run_script, name, str(media), str(work / "work"), str(work / "units.json")], env=env,
                           capture_output=True, text=True, check=False)
        if "SPEAKER_V8_DONE" not in r.stdout:
            sys.exit(f"features failed for {name}: {r.stdout[-300:]} {r.stderr[-300:]}")
        for f in ("emb_units.npz", "feats.npz", "pred.json"):
            shutil.copy(work / "work" / "out" / f, work / f)
        shutil.rmtree(work / "work", ignore_errors=True)
    return np.load(work / "emb_units.npz"), np.load(work / "feats.npz"), json.loads((work / "pred.json").read_text())


def add_samples(a, R, doc, root):
    """Each sample clip's lines into R (set = the clip, use = the sample's tier, label = its class); returns the clips
    used and those whose media is missing."""
    clips, missing, used = {}, {}, []
    for s in doc["samples"]:
        clips.setdefault(s["clip"], []).append(s)
    for cid, rows in sorted(clips.items()):
        media = Path(doc["media"][cid])
        if not media.is_file():
            missing[cid] = str(media)
            continue
        units = [dict(id=f"{cid}:{s['start_ms']}", seg=cid, s=s["start_ms"], e=s["end_ms"], lw=s["end_ms"], kind="line")
                 for s in rows]
        E, F, pred = v8_features(a, cid, media, units, root / "clips" / cid)
        k_of = {str(i): k for k, i in enumerate(E["ids"])}
        probs = {p["id"]: p["probs"] for p in pred["predictions"]}
        for u, s in zip(units, rows, strict=True):
            k = k_of.get(u["id"])
            if k is None or not E["ok"][k]:
                continue
            R.add(E["emb"][k], F["feats"][k], F["voice"][k], s["cls"], cid, "session", f"{cid}:{s['start_ms']}",
                  (s["end_ms"] - s["start_ms"]) / 1000, s["tier"], probs.get(u["id"]), bre=F["bre"][k], text=s.get("text", ""))
        used.append(cid)
    return used, missing


def session(a):
    """Self-check and version directory of one session's classifier (see the module doc).  Classes: the samples
    document's (session_voices.classes_of: the host and every participant, guests on one shared voice path as that
    path); the base's lines of a participant on the shared path count as that path.  Measured on the owner-labelled
    lines only: each sample clip that has them is left out, the classifier fitted on the base and the other sample
    clips, and the clip's owner lines scored by it and by the frozen v8, each at step 4's host threshold for its own
    classes (--host-min-known when every participant is one of its classes, else --host-min)."""
    root, base = Path(a.out), Path(a.base)
    if (root / "session.json").exists():
        sys.exit(f"{root / 'session.json'} exists: one directory per run")
    doc = json.loads(Path(a.samples).read_text(encoding="utf-8"))
    classes, people = doc["classes"], set(doc["session"]["participants"])
    if classes[0] != a.host:
        sys.exit(f"classes {classes}: the host {a.host} first")
    path_of = {p: s["person"] for s in doc["samples"] for p in s.get("among", ())}
    R = Rows()
    load_base(R, base, a.host)
    R.spk = [path_of.get(x, x) for x in R.spk]
    used, missing = add_samples(a, R, doc, root)
    R.done()
    base_idx = np.where((R.set == "base-20261030") & np.isin(R.spk, classes))[0]
    mine = R.set != "base-20261030"
    counts = {c: dict(lines=int(((R.spk == c) & mine).sum()), seconds=round(float(R.dur[(R.spk == c) & mine].sum()), 1))
              for c in classes}

    def threshold(names):
        return a.host_min_known if people <= set(names) else a.host_min

    def score(P, idx, thr):
        y = np.array([classes.index(R.spk[k]) for k in idx])
        top = P.argmax(1)
        said_host = (top == 0) & (P[:, 0] >= thr)
        hi = P.max(1) >= 0.9
        return dict(n=int(len(idx)), person_err=int((top != y).sum()), hg_err=int((said_host != (y == 0)).sum()),
                    hi_n=int(hi.sum()), hi_err=int((hi & (top != y)).sum()))

    def frozen(idx):
        P = np.zeros((len(idx), len(classes)))
        for j, k in enumerate(idx):
            for c, v in (R.v8[k] or {}).items():
                c2 = path_of.get(c, c)
                if c2 in classes:
                    P[j, classes.index(c2)] += float(v)
        return P

    frozen_names = sorted({c for k in np.where(mine)[0] for c in (R.v8[k] or {})})
    thresholds = dict(frozen=threshold(frozen_names), session=threshold(classes))
    report = dict(schema="speaker-session.v2", session=doc["session"], classes=classes, host=a.host, thresholds=thresholds,
                  clips=used, missing_media=missing, counts=counts, measured_on="owner-labelled lines of the left-out clip",
                  self_check=None, per_clip={}, version=None,
                  method="v8 recipe (fit_stack) on the frozen base + the samples, unweighted; leave one sample clip out")
    trainable = all(((R.spk == c) & ((R.set == "base-20261030") | mine)).any() for c in classes)
    if len(used) >= 2 and trainable:
        total = {k: dict(n=0, person_err=0, hg_err=0, hi_n=0, hi_err=0) for k in ("frozen", "session")}
        for cid in used:
            test = np.where((R.set == cid) & (R.use == "owner"))[0]
            if not len(test):
                continue
            others = np.where(np.isin(R.set, [c for c in used if c != cid]))[0]
            pred, _ = fit_stack(R, np.r_[base_idx, others], classes)
            report["per_clip"][cid] = {"frozen": score(frozen(test), test, thresholds["frozen"]),
                                       "session": score(pred(test), test, thresholds["session"])}
            for k, v in report["per_clip"][cid].items():
                for f in total[k]:
                    total[k][f] += v[f]
            log("self-check", cid, json.dumps(report["per_clip"][cid]))
        report["self_check"] = total
        pred, export = fit_stack(R, np.r_[base_idx, np.where(mine)[0]], classes)
        clf = dict(type="late-fusion stacking: per-block multinomial LR -> second-level multinomial LR", version=a.version,
                   class_order=classes, n_train=int(len(base_idx) + mine.sum()), temperature=1.0,
                   **export(), trained_on=dict(base="20261030 trio (frozen v8 truth)", session_clips=used),
                   usage="as speaker_score.py; temperature 1: the self-check measured these probabilities uncalibrated")
        report["version"] = str(write_version(root / a.version, base, clf))
    root.mkdir(parents=True, exist_ok=True)
    (root / "session.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    log("session", json.dumps(report["self_check"]), "counts", json.dumps(counts, ensure_ascii=False), "missing media",
        list(missing))


# ------------------------------------------------------------------------------------------------ single-vod v2 export
def _huber_center_train(emb, speaker_basis, dur_s=None, delta=0.35, n_iter=15, min_cues=4):
    e = l2(np.asarray(emb, dtype=np.float64))
    if e.ndim != 2 or e.shape[0] == 0:
        return e
    obs_mask = np.linalg.norm(e, axis=1) > 1e-9
    e_out = np.where(obs_mask[:, None], e, 0.0)
    if int(np.sum(obs_mask)) < min_cues:
        return e_out
    u = np.asarray(speaker_basis, dtype=np.float64)
    q, _ = np.linalg.qr(u, mode="reduced") if u.size else (np.zeros((e.shape[1], 0)), None)
    e_obs = e[obs_mask]
    if dur_s is not None:
        d_arr = np.maximum(np.asarray(dur_s, dtype=np.float64).reshape(-1)[obs_mask], 0.05)
        base_w = d_arr / (d_arr + 0.6)
    else:
        base_w = np.ones(e_obs.shape[0], dtype=np.float64)
    base_w = base_w / max(float(base_w.sum()), 1e-12)
    c = (base_w[:, None] * e_obs).sum(axis=0)
    for _ in range(n_iter):
        dist = np.linalg.norm(e_obs - c[None, :], axis=1)
        hw = np.where(dist <= delta, 1.0, delta / np.maximum(dist, 1e-12))
        tw = base_w * hw
        if float(tw.sum()) < 1e-12:
            break
        c = (tw[:, None] * e_obs).sum(axis=0) / float(tw.sum())
    c_perp = c - (c @ q) @ q.T if q.shape[1] else c
    e_out[obs_mask] = e_obs - c_perp[None, :]
    return e_out


def _fit_std_lr(X, y, C, sample_weight=None, class_weight=None, as_softmax=False):
    X_fin = np.where(np.isfinite(X), np.asarray(X, dtype=np.float64), np.nan)
    has_fin = np.any(np.isfinite(X_fin), axis=0)
    mu = np.zeros(X_fin.shape[1], dtype=np.float64)
    sd = np.ones(X_fin.shape[1], dtype=np.float64)
    if np.any(has_fin):
        mu[has_fin] = np.nanmean(X_fin[:, has_fin], axis=0)
        sd_fin = np.nanstd(X_fin[:, has_fin], axis=0) + 1e-6
        sd[has_fin] = np.where(np.isfinite(sd_fin) & (sd_fin > 1e-6), sd_fin, 1.0)
    mu = np.where(np.isfinite(mu), mu, 0.0)
    scale = 1.0 / math.sqrt(max(X_fin.shape[1], 1))
    Z = np.where(np.isfinite(X_fin), (X_fin - mu) / sd, 0.0) * scale
    m = LogisticRegression(C=C, max_iter=800, class_weight=class_weight, random_state=42)
    m.fit(Z, y, sample_weight=sample_weight)
    coef, intercept = softmax_rows(m) if as_softmax else (m.coef_, m.intercept_)
    return dict(
        mean=mu.tolist(),
        sd=sd.tolist(),
        block_scale=float(scale),
        coef=coef.tolist(),
        intercept=intercept.tolist(),
    ), m, (mu, sd, scale)


def _pred_std_lr_logit(X, cfg):
    mu = np.asarray(cfg["mean"], dtype=np.float64)
    sd = np.maximum(np.nan_to_num(np.asarray(cfg["sd"], dtype=np.float64), nan=1.0, posinf=1.0, neginf=1.0), 1e-9)
    scale = float(cfg.get("block_scale", 1.0))
    X_arr = np.asarray(X, dtype=np.float64)
    Z = np.where(np.isfinite(X_arr), (X_arr - mu) / sd, 0.0) * scale
    w = np.asarray(cfg["coef"], dtype=np.float64)
    b = np.asarray(cfg["intercept"], dtype=np.float64)
    return (Z @ w.T + b[None, :]).reshape(-1)


def _degradation_cues_train(d_arr, v_raw, bre_raw=None):
    """Exact 4-d bounded degradation vector q_t matching single_vod_speaker.degradation_cues."""
    d = np.maximum(np.asarray(d_arr, dtype=np.float64).reshape(-1), 0.05)
    n = d.shape[0]
    q_dur = 1.0 / (1.0 + d / 0.8)
    voiced = np.full(n, 0.75, dtype=np.float64)
    f0_sd = np.zeros(n, dtype=np.float64)
    if v_raw is not None:
        v = np.asarray(v_raw, dtype=np.float64)
        if v.ndim == 2 and v.shape[0] == n:
            if v.shape[1] >= 5:
                voiced = np.where(np.isfinite(v[:, 4]), v[:, 4], 0.3)
            if v.shape[1] >= 4:
                f0_sd = np.where(np.isfinite(v[:, 3]), v[:, 3], 0.0)
    q_unv = np.clip(1.0 - voiced, 0.0, 1.0)
    q_f0 = np.clip(f0_sd / 0.35, 0.0, 2.0)
    b_flat = np.zeros(n, dtype=np.float64)
    if bre_raw is not None:
        b = np.asarray(bre_raw, dtype=np.float64)
        if b.ndim == 2 and b.shape[0] == n and b.shape[1] >= 2:
            b_flat = np.where(np.isfinite(b[:, 1]), b[:, 1], 0.0)
    q_flat = np.clip(b_flat, 0.0, 1.0)
    return np.column_stack([q_dur, q_unv, q_f0, q_flat])


def _valid_binary_splits(splits, y_bin):
    """Return True iff every fold has sufficient rows of both classes in train and validation covers all rows."""
    if len(splits) < 2:
        return False
    min_cls = int(min(np.sum(y_bin == 0), np.sum(y_bin == 1)))
    min_tr_cls = min(3, max(1, min_cls // 2))
    covered = np.zeros(len(y_bin), dtype=bool)
    for tr_i, va_i in splits:
        if len(tr_i) == 0 or len(va_i) == 0:
            return False
        y_tr = y_bin[tr_i]
        if int(np.sum(y_tr == 0)) < min_tr_cls or int(np.sum(y_tr == 1)) < min_tr_cls:
            return False
        covered[va_i] = True
    return bool(np.all(covered))


def _choose_cone_cv_splits(e_hat, y_bin, sess):
    """Choose leakage-free CV splits that never collapse OOF on label-collinear groups."""
    uniq_g = np.unique(sess)
    pos_g = {g for g in uniq_g if np.any(y_bin[sess == g] == 1)}
    neg_g = {g for g in uniq_g if np.any(y_bin[sess == g] == 0)}
    has_multiclass_groups = bool(pos_g & neg_g)

    if len(uniq_g) >= 2 and len(pos_g) >= 2 and len(neg_g) >= 2:
        if has_multiclass_groups:
            cand = list(GroupKFold(min(8, len(uniq_g))).split(e_hat, groups=sess))
            if _valid_binary_splits(cand, y_bin):
                return cand
        n_sg = min(8 if has_multiclass_groups else 5, len(pos_g), len(neg_g))
        if n_sg >= 2:
            cand = list(StratifiedGroupKFold(n_splits=n_sg).split(e_hat, y_bin, groups=sess))
            if _valid_binary_splits(cand, y_bin):
                return cand

    min_cls = int(min(np.sum(y_bin == 0), np.sum(y_bin == 1)))
    if min_cls >= 2:
        return list(StratifiedKFold(n_splits=min(5, min_cls), shuffle=True, random_state=42).split(e_hat, y_bin))
    return None


def _fit_cone_stacking(
    e_hat,
    v_raw,
    d_arr,
    y_bin,
    sess,
    sw,
    c_emb_bin,
    c_voice_bin,
    bre_raw=None,
    *,
    class_weight=None,
):
    """Fit sign-preserving monotone cone stacking (w_cone, gamma_bin, b_host) via non-degenerate OOF."""
    from scipy.optimize import minimize

    if len(np.unique(y_bin)) < 2:
        return [1.0, 0.3], [0.35, 0.15, 0.15, 0.10], 0.0

    splits = _choose_cone_cv_splits(e_hat, y_bin, sess)
    oof = np.zeros((len(y_bin), 2), dtype=np.float64)
    if splits is not None:
        for tr_i, va_i in splits:
            ec, _, _ = _fit_std_lr(e_hat[tr_i], y_bin[tr_i], C=c_emb_bin, sample_weight=sw[tr_i], class_weight=class_weight)
            vc, _, _ = _fit_std_lr(v_raw[tr_i], y_bin[tr_i], C=c_voice_bin, sample_weight=sw[tr_i], class_weight=class_weight)
            oof[va_i, 0] = _pred_std_lr_logit(e_hat[va_i], ec)
            oof[va_i, 1] = _pred_std_lr_logit(v_raw[va_i], vc)
    else:
        ec, _, _ = _fit_std_lr(e_hat, y_bin, C=c_emb_bin, sample_weight=sw, class_weight=class_weight)
        vc, _, _ = _fit_std_lr(v_raw, y_bin, C=c_voice_bin, sample_weight=sw, class_weight=class_weight)
        oof[:, 0] = _pred_std_lr_logit(e_hat, ec)
        oof[:, 1] = _pred_std_lr_logit(v_raw, vc)

    Q = _degradation_cues_train(d_arr, v_raw, bre_raw)
    yf = y_bin.astype(np.float64)
    if class_weight == "balanced":
        pos_frac = max(float(np.mean(yf == 1.0)), 1e-6)
        neg_frac = max(float(np.mean(yf == 0.0)), 1e-6)
        bw = np.where(yf == 1.0, 0.5 / pos_frac, 0.5 / neg_frac)
    else:
        bw = np.ones_like(yf)

    def loss_fn(theta):
        w = np.exp(theta[:2])
        gam = np.logaddexp(0.0, theta[2:6])
        b0 = theta[6]
        llr = (oof @ w) / (1.0 + Q @ gam) + b0
        bce = float(np.mean(bw * np.logaddexp(0.0, np.where(yf == 1.0, -llr, llr))))
        reg = 1e-3 * (float(np.sum((w - 1.0) ** 2)) + float(np.sum(gam ** 2)))
        return bce + reg

    init = np.array([math.log(0.7), math.log(0.3), -1.0, -1.5, -1.5, -2.0, 0.0], dtype=np.float64)
    res = minimize(loss_fn, init, method="L-BFGS-B")
    th = res.x
    w_cone = np.exp(th[:2]).tolist()
    gamma_bin = np.logaddexp(0.0, th[2:6]).tolist()
    b_host = float(th[6])
    return w_cone, gamma_bin, b_host


def build_single_vod_head(
    emb,
    voice,
    dur_s,
    speakers,
    sessions,
    host,
    *,
    bre=None,
    guest_classes=None,
    binary_class_weight=None,
    c_emb_bin=0.30,
    c_voice_bin=0.10,
    c_emb_mc=0.60,
    c_voice_mc=0.15,
    tau_os=0.55,
    kappa_os=12.0,
):
    """Fit and export deterministic ``single-vod.v2`` open-set hierarchical head (no mic block)."""
    e_raw = l2(np.asarray(emb, dtype=np.float64))
    v_raw = np.asarray(voice, dtype=np.float64)
    b_raw = np.asarray(bre, dtype=np.float64) if bre is not None else None
    d_arr = np.maximum(np.asarray(dur_s, dtype=np.float64), 0.05)
    spk = np.asarray(speakers)
    sess = np.asarray(sessions)
    sw = d_arr / (d_arr + 0.40)

    if guest_classes is None:
        guest_classes = sorted({str(s) for s in spk if s not in (host, OTHER, GUEST_ANY) and int((spk == s).sum()) >= 20})
    else:
        guest_classes = [str(g) for g in guest_classes if str(g) != host]

    # Build speaker basis U from host + enrolled guests + host-vs-nonhost difference
    basis_cols = []
    host_mask = spk == host
    if host_mask.any():
        basis_cols.append(l2(e_raw[host_mask].mean(axis=0, keepdims=True))[0])
    for g in guest_classes:
        gm = spk == g
        if gm.any():
            basis_cols.append(l2(e_raw[gm].mean(axis=0, keepdims=True))[0])
    neg_mask = ~host_mask
    if host_mask.any() and neg_mask.any():
        diff_v = e_raw[host_mask].mean(axis=0, keepdims=True) - e_raw[neg_mask].mean(axis=0, keepdims=True)
        basis_cols.append(l2(diff_v)[0])
    basis = np.stack(basis_cols, axis=1) if basis_cols else np.zeros((e_raw.shape[1], 0), dtype=np.float64)

    # Session-wise speaker-orthogonal Huber centering (no re-normalization)
    e_hat = np.empty_like(e_raw)
    for s_id in sorted(set(sess)):
        idx = np.where(sess == s_id)[0]
        e_hat[idx] = _huber_center_train(e_raw[idx], basis, dur_s=d_arr[idx], delta=0.35, n_iter=15)

    # Stage 1: Binary host cone (emb + voice, ZERO mic) with OOF L-BFGS-B cone stacking
    y_bin = (spk == host).astype(int)
    emb_bin_cfg, _, _ = _fit_std_lr(e_hat, y_bin, C=c_emb_bin, sample_weight=sw, class_weight=binary_class_weight)
    voice_bin_cfg, _, _ = _fit_std_lr(v_raw, y_bin, C=c_voice_bin, sample_weight=sw, class_weight=binary_class_weight)
    w_cone, gamma_bin, b_host = _fit_cone_stacking(
        e_hat,
        v_raw,
        d_arr,
        y_bin,
        sess,
        sw,
        c_emb_bin,
        c_voice_bin,
        bre_raw=b_raw,
        class_weight=binary_class_weight,
    )

    # Gallery centroids on centered embeddings (plus global-mean-centered centroids for open-set cosine)
    mu_global = np.asarray(emb_bin_cfg["mean"], dtype=np.float64)
    gallery = {}
    gallery_centered = {}
    for c in [host, *guest_classes]:
        cm = spk == c
        if cm.any():
            m_c = e_hat[cm].mean(axis=0, keepdims=True)
            gallery[c] = l2(m_c)[0].tolist()
            gallery_centered[c] = l2(m_c - mu_global[None, :])[0].tolist()

    head = {
        "schema": "single-vod.v2",
        "host": host,
        "guest_classes": list(guest_classes),
        "huber_delta": 0.35,
        "speaker_basis": basis.tolist(),
        "emb_bin": emb_bin_cfg,
        "voice_bin": voice_bin_cfg,
        "w_cone": w_cone,
        "gamma_bin": gamma_bin,
        "b_host": b_host,
        "gallery_centroids": gallery,
        "gallery_centroids_centered": gallery_centered,
        "b_other": 0.0,
        "kappa_os": float(kappa_os),
        "tau_os": float(tau_os),
        "T_0": 1.0,
        "gamma_mc": [0.25, 0.10, 0.10, 0.05],
        "epsilon_smooth": 0.05,
    }

    # Stage 2: Open-set non-host multiclass head (enrolled guests >= 1, class-balanced)
    if len(guest_classes) >= 1:
        head["non_host_priors"] = [1.0 / (len(guest_classes) + 1)] * (len(guest_classes) + 1)
    if len(guest_classes) >= 2:
        nh_mask = np.isin(spk, guest_classes)
        y_nh = np.array([guest_classes.index(s) for s in spk[nh_mask]])
        emb_mc_cfg, _, _ = _fit_std_lr(
            e_hat[nh_mask], y_nh, C=c_emb_mc, sample_weight=sw[nh_mask], as_softmax=True, class_weight="balanced"
        )
        voice_mc_cfg, _, _ = _fit_std_lr(
            v_raw[nh_mask], y_nh, C=c_voice_mc, sample_weight=sw[nh_mask], as_softmax=True, class_weight="balanced"
        )
        head["emb_mc"] = emb_mc_cfg
        head["voice_mc"] = voice_mc_cfg
        head["w_mc"] = [1.0, 0.30]
    elif len(guest_classes) == 1:
        g0 = guest_classes[0]
        g0_mask = spk == g0
        bg_mask = (spk != host) & (~g0_mask)
        if int(g0_mask.sum()) >= 5 and int(bg_mask.sum()) >= 5:
            nh_mask = g0_mask | bg_mask
            y_nh = np.where(spk[nh_mask] == g0, 0, 1)
            emb_mc_cfg, _, _ = _fit_std_lr(
                e_hat[nh_mask], y_nh, C=c_emb_mc, sample_weight=sw[nh_mask], as_softmax=True, class_weight="balanced"
            )
            voice_mc_cfg, _, _ = _fit_std_lr(
                v_raw[nh_mask], y_nh, C=c_voice_mc, sample_weight=sw[nh_mask], as_softmax=True, class_weight="balanced"
            )
            head["emb_mc"] = emb_mc_cfg
            head["voice_mc"] = voice_mc_cfg
            head["w_mc"] = [1.0, 0.30]
    return head


def export_single_vod(a):
    """CLI ``export-single-vod``: train & export ``single_vod`` head into ``classifier.json``."""
    root, base = Path(a.root), Path(a.base)
    R = Rows()
    load_base(R, base, a.host)
    load_sets(R, root, a.host, [s for s in a.skip.split(",") if s], legacy=a.legacy_sets)
    R.done()
    keep = R.use == "train"
    head = build_single_vod_head(
        R.emb[keep], R.voice[keep], R.dur[keep], R.spk[keep], R.group[keep], a.host, bre=R.bre[keep]
    )
    out_p = Path(a.out)
    if out_p.is_file():
        doc = json.loads(out_p.read_text(encoding="utf-8"))
        doc["single_vod"] = head
    else:
        doc = {"single_vod": head}
    _write_json_atomic(out_p, doc, indent=1)
    log("exported single-vod.v2 head ->", out_p, "guests=", head["guest_classes"])


def _load_valid_npz_block(z, default_sess: str):
    """Load an NPZ feature block, filtering out ``ok == False`` and zero/non-finite embeddings."""
    emb_raw = np.asarray(z["emb"], dtype=np.float64)
    n_raw = emb_raw.shape[0]
    valid = np.all(np.isfinite(emb_raw), axis=1) & (np.linalg.norm(emb_raw, axis=1) > 1e-9)
    if "ok" in z and len(z["ok"]) == n_raw:
        valid &= np.asarray(z["ok"], dtype=bool)
    if not np.any(valid):
        raise ValueError(f"no valid observed rows in feature archive ({default_sess})")
    emb = l2(emb_raw[valid])
    voice = np.asarray(z["voice"], dtype=np.float64)[valid]
    dur = np.maximum(np.asarray(z["dur_s"], dtype=np.float64)[valid], 0.05)
    sess = np.asarray(z["session"], dtype=str)[valid] if "session" in z else np.full(len(emb), default_sess)
    bre = None
    if "bre" in z:
        b_arr = np.asarray(z["bre"], dtype=np.float64)
        if b_arr.ndim == 2 and b_arr.shape[0] == n_raw and b_arr.shape[1] >= 2:
            bre = b_arr[valid]
    return emb, voice, dur, sess, bre


def cold_start_solo(a):
    """CLI ``cold-start-solo``: stratified multi-day solo sampling + shared negative cohort (Module A.3)."""
    pos_z = np.load(a.solo_npz, allow_pickle=True)
    neg_z = np.load(a.neg_npz, allow_pickle=True)
    pos_emb, pos_voice, pos_dur, pos_sess, pos_bre = _load_valid_npz_block(pos_z, "solo-0")
    if pos_voice.ndim == 2 and pos_voice.shape[1] >= 4:
        pos_f0 = pos_voice[:, 3]
    elif pos_voice.ndim == 2 and pos_voice.shape[1] > 1:
        pos_f0 = pos_voice[:, 1]
    else:
        pos_f0 = np.zeros(len(pos_emb))

    # Stratified selection: short 25%, high-arousal 25%, normal 50%, N_+ in [80, 150]
    rng = np.random.default_rng(42)
    n_target = min(max(80, int(a.n_pos)), 150, len(pos_emb))
    finite_f0 = pos_f0[np.isfinite(pos_f0)]
    p75_f0 = float(np.percentile(finite_f0, 75)) if len(finite_f0) else 0.0
    short_i = np.where((pos_dur >= 0.35) & (pos_dur < 1.2))[0]
    arous_i = np.where((pos_dur >= 1.2) & np.isfinite(pos_f0) & (pos_f0 >= p75_f0))[0]
    norm_i = np.where((pos_dur >= 1.2) & (~np.isfinite(pos_f0) | (pos_f0 < p75_f0)))[0]
    chosen = []
    for pool, quota in ((short_i, n_target // 4), (arous_i, n_target // 4), (norm_i, n_target - 2 * (n_target // 4))):
        if len(pool):
            take = min(len(pool), quota)
            chosen.extend(rng.choice(pool, size=take, replace=False).tolist())
    if len(chosen) < n_target:
        rem = [i for i in range(len(pos_emb)) if i not in set(chosen)]
        if rem:
            chosen.extend(rng.choice(rem, size=min(len(rem), n_target - len(chosen)), replace=False).tolist())
    sel = np.asarray(sorted(set(chosen)), dtype=int)

    neg_emb, neg_voice, neg_dur, neg_sess, neg_bre = _load_valid_npz_block(neg_z, "cohort")

    emb = np.vstack([pos_emb[sel], neg_emb])
    voice = np.vstack([pos_voice[sel], neg_voice])
    dur = np.concatenate([pos_dur[sel], neg_dur])
    spk = np.concatenate([np.full(len(sel), a.host), np.full(len(neg_emb), OTHER)])
    sess = np.concatenate([pos_sess[sel], neg_sess])
    if pos_bre is not None and neg_bre is not None:
        d_b = min(pos_bre.shape[1], neg_bre.shape[1])
        bre = np.vstack([pos_bre[sel, :d_b], neg_bre[:, :d_b]])
    elif pos_bre is not None:
        bre = np.vstack([pos_bre[sel], np.zeros((len(neg_emb), pos_bre.shape[1]), dtype=np.float64)])
    elif neg_bre is not None:
        bre = np.vstack([np.zeros((len(sel), neg_bre.shape[1]), dtype=np.float64), neg_bre])
    else:
        bre = None

    head = build_single_vod_head(
        emb,
        voice,
        dur,
        spk,
        sess,
        a.host,
        bre=bre,
        guest_classes=[],
        binary_class_weight="balanced",
        c_emb_bin=0.25,
        c_voice_bin=0.08,
    )
    head["cold_start_solo"] = True
    out_p = Path(a.out)
    _write_json_atomic(out_p, {"single_vod": head}, indent=1)
    log("exported cold-start solo head ->", out_p, "n_pos=", len(sel), "n_neg=", len(neg_emb))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("add-set")
    s.add_argument("--root", required=True)
    s.add_argument("--set", required=True)
    s.add_argument("--session", required=True)
    s.add_argument("--use", choices=("train", "eval"), default="train")
    s.add_argument("--media", required=True)
    src = s.add_mutually_exclusive_group(required=True)
    src.add_argument("--truth", default="", help="a set of the truth store (speaker-truth.v1); with --clip")
    src.add_argument("--labels", default="", help="legacy JSON labels keyed by clip:cue_number or rows with absolute times")
    s.add_argument("--offset-ms", type=int, default=0, help="media time = label time + offset")
    s.add_argument("--key-prefix", default="")
    s.add_argument("--srt", default="", help="use final.srt for cue times with --labels keyed by clip:cue_number and --clip")
    s.add_argument("--clip", default="")
    s.add_argument("--note", default="")
    s.add_argument("--replace", action="store_true")
    for k in ("v8-code", "v8-python", "v8-model", "v8-score", "run-script"):
        s.add_argument("--" + k, required=True)
    r = sub.add_parser("retrain")
    r.add_argument("--root", required=True)
    r.add_argument("--base", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--version", required=True)
    r.add_argument("--host", required=True, help="the channel host's name as written in the labels")
    r.add_argument("--min-rows", type=int, default=30)
    r.add_argument("--skip", default="", help="comma-separated set-name prefixes to leave out (ablation)")
    r.add_argument("--blocks", default="emb,mic,voice", help="base models of the stack: emb,mic,voice[,bre][,text]")
    r.add_argument("--legacy-sets", action="store_true", help="also the sets built from older page exports")
    e = sub.add_parser("session")
    e.add_argument("--samples", required=True, help="session_voices.py samples output")
    e.add_argument("--base", required=True)
    e.add_argument("--out", required=True)
    e.add_argument("--version", required=True)
    e.add_argument("--host", required=True)
    e.add_argument("--host-min", type=float, required=True, help="step 4's host threshold for this session")
    e.add_argument("--host-min-known", type=float, required=True,
                   help="step 4's host threshold when every participant is one of the classifier's classes")
    for k in ("v8-code", "v8-python", "v8-model", "v8-score", "run-script"):
        e.add_argument("--" + k, required=True)
    sv = sub.add_parser("export-single-vod")
    sv.add_argument("--root", required=True)
    sv.add_argument("--base", required=True)
    sv.add_argument("--out", required=True)
    sv.add_argument("--host", required=True)
    sv.add_argument("--skip", default="")
    sv.add_argument("--legacy-sets", action="store_true")
    cs = sub.add_parser("cold-start-solo")
    cs.add_argument("--solo-npz", required=True)
    cs.add_argument("--neg-npz", required=True)
    cs.add_argument("--out", required=True)
    cs.add_argument("--host", required=True)
    cs.add_argument("--n-pos", type=int, default=120)
    a = ap.parse_args()
    if a.cmd == "add-set":
        add_set(a)
    elif a.cmd == "session":
        session(a)
    elif a.cmd == "export-single-vod":
        export_single_vod(a)
    elif a.cmd == "cold-start-solo":
        cold_start_solo(a)
    else:
        SPECS[:] = [((b,), BLOCK_C[b]) for b in a.blocks.split(",")]
        retrain(a)


if __name__ == "__main__":
    main()
