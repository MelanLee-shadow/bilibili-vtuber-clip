"""The voice: which person's voice each line's own stretch of sound is closest to, with each person's voice learnt from
this recording itself.

A line is judged on its own windows (a window counts for the line when at least half of it lies inside the line), so a
line's neighbours do not speak for it; a line too short to hold OWN_MIN windows of its own is marked short and its
windows are borrowed from around it.  Each person's voice is a centre in the embedding space:
- a person's reference voice (a sample from elsewhere, when the caller has one) is compared with each line as recorded:
  a line below REF_NOT_MAX is not hers, and a line at REF_SEED_MIN or more is a seed of the person among those whose
  reference it is nearest (the order people come in does not matter).  The two thresholds are cosines of the
  embedder the windows come from, set for CAM++ with references from the same session; a reference from another day
  or another room is farther from its own person (11-23 against 10-30: median 0.38-0.40 to her own reference, below
  REF_NOT_MAX on 78-84% of her lines), and there these thresholds rule her out of her own lines;
- a person's reference from the same session (`same_session_voice`: her settled lines of another clip of the same
  session, over the same sound paths) is compared like the recording's own lines, with the recording's shared part
  taken out: it is a permanent part of her centre, from the start and through every round (an owner's labels of one
  clip teach every clip of the session: plan 2010-05-27 B2.7).  Raw cosines do not tell people of one session apart
  (11-23: a line's raw cosine to the other people's same-session references is mostly 0.5-0.75), so neither threshold
  above applies to it;
- start: the lines settled for a person (`seeds`: the context reading, plugged evidence, the reference) give that
  person's centre, once purified: a seed shorter than SEED_MIN_MS teaches nobody's voice (the line is still judged,
  and still decided by what settled it).  The 07-10 demo's second rule (a guest seed no nearer than 0.42 to the
  host's print from her solo streams) was measured 2010-05-27 on the owner's 217 lines and dropped: against the solo
  print it took 19 right lines from the person layer for 1 error, against references from another session 69, and
  with references from the same session it changed nothing.  The recording's voices are found by clustering its lines
  (`groups`), and a group holding nobody's seeds starts an anonymous centre;
- then, `rounds` times: every line long enough is given to its nearest centre among those it is not ruled out of (a
  seed line stays with its person) and each centre becomes the mean of the windows of its lines.  This is the bootstrap: the voices are learnt from the
  recording they are judged on, in its own room and over its own channel, which an enrolled sample is not.
A centre no evidence names stays anonymous ("?1", "?2"): its person is None, its lines carry the cluster, and
`combine` may name it from the context.  It is not named by elimination: with one person left without a centre, a
group nobody's seeds are in may as well be a laugh, a second microphone or the game's sound.

Every vector has the recording's mean (over the windows inside its lines) taken out first: what all its voices share
(the room, the call's channel, the game's sound) then no longer makes two voices look alike.

Per line: the mean cosine of its own windows to each centre, the margin between the best and the second, and the
windows' own best centres in order (`runs`), from which a line where the voice changes is seen (`change`: two centres
each holding CHANGE_MIN consecutive windows)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import NotRequired, TypedDict

import numpy as np

from .types import Line, Person, Window

OWN_SHARE = 0.5          # a window is a line's own when this share of it lies inside the line
OWN_MIN = 3              # own windows for the voice to judge a line (3 windows of 1 s every 0.25 s: about 1.5 s of sound)
CHANGE_MIN = 3           # consecutive windows of one centre that count as a turn inside a line
WINDOW_MARGIN = 0.05     # a window's best centre counts for a turn only by this cosine margin over the second
REF_SEED_MIN = 0.6       # cosine of a line's own windows to a person's reference voice (both as recorded, before the
                         # recording's mean is taken out) for the line to seed that person's centre
REF_NOT_MAX = 0.5        # below this cosine to a person's reference the line is not that person's
SEED_MIN_MS = 2000       # a seed teaches its person's voice only when the line lasts this long (a short excited line's
                         # embedding is unreliable: the 07-10 demo's purified seeds)
GROUP_MIN = 3            # lines for a group of the clustering to count as a voice (fewer: noise, a laugh, game sound)
MAX_GROUPS = 4           # the clustering also stops merging only once at most this many groups per person are left


class VoiceOpinion(TypedDict):
    person: str | None       # the best centre's person (None: an anonymous centre, or no windows)
    cluster: str             # the best centre: a person's name or "?k"
    scores: dict[str, float]
    margin: float
    own: int                 # own windows
    short: bool              # fewer than OWN_MIN own windows: judged on borrowed windows, or not at all
    change: bool
    runs: list[tuple[str, int, int]]     # (centre, start_ms, end_ms) of the windows' own best centres, merged
    turns: list[tuple[str, int, int]]    # a changing line cut where the voice changes: (centre, start_ms, end_ms) of
                                         # each turn of CHANGE_MIN windows, end to end over the line; [] otherwise
    weight: float            # the margin, 0 for a short or changing line: how far the voice itself stands by it
    kind: str
    why: str
    seed: NotRequired[str]


def _unit(x: np.ndarray) -> np.ndarray:
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-9)


def references(lines: Sequence[Line], windows: Sequence[Window], labels: Mapping[int, str]) -> dict[str, list[list[float]]]:
    """Reference voices from an earlier recording whose lines are settled ({line index: person}): each person's
    windows of her own lines long enough for the voice (OWN_MIN), as `Person.voice` takes them."""
    out: dict[str, list[list[float]]] = {}
    for i, idx in enumerate(own_windows(lines, windows)):
        if i in labels and len(idx) >= OWN_MIN:
            out.setdefault(labels[i], []).extend([float(x) for x in windows[k]["vector"]] for k in idx)
    return out


def own_windows(lines: Sequence[Line], windows: Sequence[Window]) -> list[list[int]]:
    """Per line, the windows lying at least OWN_SHARE inside it."""
    out = []
    for line in lines:
        a, b = int(line["start_ms"]), int(line["end_ms"])
        out.append([k for k, w in enumerate(windows)
                    if min(b, int(w["end_ms"])) - max(a, int(w["start_ms"])) >= OWN_SHARE * (int(w["end_ms"]) - int(w["start_ms"]))])
    return out


def _borrowed(line: Line, windows: Sequence[Window]) -> list[int]:
    """For a short line: the windows overlapping it, else the one whose centre is nearest its middle."""
    a, b = int(line["start_ms"]), int(line["end_ms"])
    near = [k for k, w in enumerate(windows) if min(b, int(w["end_ms"])) > max(a, int(w["start_ms"]))]
    if near or not windows:
        return near
    mid = (a + b) / 2
    return [min(range(len(windows)), key=lambda k: abs((int(windows[k]["start_ms"]) + int(windows[k]["end_ms"])) / 2 - mid))]


def bootstrap(lines: Sequence[Line], people: Sequence[Person], windows: Sequence[Window], *,
              seeds: Mapping[int, str] | None = None, rounds: int = 3) -> list[VoiceOpinion]:
    """One VoiceOpinion per line (see the module docstring).  `seeds`: {line index: person} settled by other evidence;
    `rounds` 0: the centres as they start (seeds, references, farthest lines), nothing learnt from the other lines."""
    seeds = dict(seeds or {})
    names = [p["name"] for p in people]
    if not windows:
        return [_empty(line) for line in lines]
    raw = _unit(np.asarray([w["vector"] for w in windows], dtype=np.float64))
    own = own_windows(lines, windows)
    spoken = sorted({k for idx in own for k in idx}) or list(range(len(windows)))
    mean = raw[spoken].mean(0)          # what every voice of the recording shares (room, channel, game sound)
    W = _unit(raw - mean)
    usable = [i for i, idx in enumerate(own) if len(idx) >= OWN_MIN]
    vec = {i: _unit(W[own[i]].mean(0)) for i in usable}

    ruled: dict[int, set[str]] = {i: set() for i in usable}
    refs = {p["name"]: _unit(_unit(np.asarray(p["voice"], dtype=np.float64)).mean(0)) for p in people if p.get("voice")}
    for i in usable:             # a reference from elsewhere: a line far from it is not hers; a line near it seeds the
        line = _unit(raw[own[i]].mean(0))      # person whose reference it is nearest (whatever order people come in)
        sims = {name: float(line @ ref) for name, ref in refs.items()}
        ruled[i] |= {name for name, s in sims.items() if s < REF_NOT_MAX and seeds.get(i) != name}
        near = [name for name, s in sims.items() if s >= REF_SEED_MIN]
        if near and i not in seeds:
            seeds[i] = max(near, key=sims.__getitem__)
    for i in [i for i in seeds if int(lines[i]["end_ms"]) - int(lines[i]["start_ms"]) < SEED_MIN_MS]:
        del seeds[i]
    here = {p["name"]: _unit(_unit(np.asarray(p["same_session_voice"], dtype=np.float64)) - mean)
            for p in people if p.get("same_session_voice")}
    centres = _start(usable, vec, own, W, seeds, names, here)

    keys = list(centres)
    for _ in range(rounds):
        C = np.stack([centres[k] for k in keys])
        given: dict[str, list[int]] = {k: [] for k in keys}
        for i in usable:
            k = seeds[i] if seeds.get(i) in centres else _nearest(C @ vec[i], keys, ruled[i])
            given[k].extend(own[i])
        for k in keys:
            if given[k] or k in here:
                centres[k] = _unit(np.vstack([W[given[k]], here.get(k, W[:0])]).mean(0))

    C = np.stack([centres[k] for k in keys])
    out = []
    for i, line in enumerate(lines):
        idx = own[i] if len(own[i]) >= OWN_MIN else (own[i] or _borrowed(line, windows))
        if not idx:
            out.append(_empty(line))
            continue
        sims = W[idx] @ C.T
        score = sims.mean(0)
        allowed = [j for j, k in enumerate(keys) if k not in ruled.get(i, ())] or list(range(len(keys)))
        order = sorted(allowed, key=lambda j: -score[j])
        best = keys[order[0]]
        margin = float(score[order[0]] - score[order[1]]) if len(order) > 1 else float(score[order[0]])
        runs = _runs(idx, sims, keys, windows)
        change = len({k for k, a, b, n in runs if n >= CHANGE_MIN}) > 1
        short = len(own[i]) < OWN_MIN
        person = best if best in names else None
        row: VoiceOpinion = {
            "person": person, "cluster": best, "scores": {k: round(float(v), 4) for k, v in zip(keys, score)},
            "margin": round(margin, 4), "own": len(own[i]), "short": short, "change": change,
            "runs": [(k, a, b) for k, a, b, _ in runs], "turns": _turns(line, runs) if change else [],
            "weight": 0.0 if short or change else round(margin, 4),
            "kind": "自举" if rounds else "起点", "why": _why(best, margin, len(own[i]), short, change, runs)}
        if i in seeds:
            row["seed"] = seeds[i]
        out.append(row)
    return out


def _nearest(sims: np.ndarray, keys: Sequence[str], ruled: set[str]) -> str:
    allowed = [j for j, k in enumerate(keys) if k not in ruled] or list(range(len(keys)))
    return keys[max(allowed, key=lambda j: sims[j])]


def groups(usable: Sequence[int], vec: Mapping[int, np.ndarray], k: int) -> list[list[int]]:
    """The recording's voices before any name: agglomerative clustering of the lines' vectors (average linkage on
    cosine), merged until no more than k groups of GROUP_MIN lines are left; the k largest, biggest first."""
    clusters = [[i] for i in usable]
    if not usable:
        return []
    V = np.stack([vec[i] for i in usable])
    sim = V @ V.T                       # average linkage, kept up to date by the Lance-Williams update
    np.fill_diagonal(sim, -np.inf)
    alive = list(range(len(usable)))
    while len(alive) > 1 and (sum(len(clusters[a]) >= GROUP_MIN for a in alive) > k or len(alive) > MAX_GROUPS * k):
        sub = sim[np.ix_(alive, alive)]
        x, y = (alive[int(j)] for j in np.unravel_index(int(np.argmax(sub)), sub.shape))
        nx, ny = len(clusters[x]), len(clusters[y])
        sim[x, :] = sim[:, x] = (nx * sim[x, :] + ny * sim[y, :]) / (nx + ny)
        sim[x, x] = -np.inf
        clusters[x] += clusters[y]
        alive.remove(y)
    return sorted((clusters[a] for a in alive), key=len, reverse=True)[:k]


def _start(usable: Sequence[int], vec: Mapping[int, np.ndarray], own: Sequence[Sequence[int]], W: np.ndarray,
           seeds: Mapping[int, str], names: Sequence[str], here: Mapping[str, np.ndarray]) -> dict[str, np.ndarray]:
    """The centres the rounds start from: a person with seeds starts from the mean of her seed lines (a group of the
    clustering may mix her with the next voice, her seeds do not), and the group holding most of her seeds is hers;
    a same-session reference (`here`, centred) joins her seeds' windows; the groups left start anonymous centres
    ("?1", ...), as many as people are left without a centre."""
    found = groups([i for i in usable if i not in seeds] + [i for i in usable if i in seeds], vec, len(names))
    centres: dict[str, np.ndarray] = {}
    taken: set[int] = set()
    by_seed = sorted(((sum(seeds.get(i) == n for i in g), n, gi) for gi, g in enumerate(found) for n in names), reverse=True)
    for count, name, gi in by_seed:
        if count and name not in centres and gi not in taken:
            centres[name] = _unit(W[[k for i in usable if seeds.get(i) == name for k in own[i]]].mean(0))
            taken.add(gi)
    for name in names:          # seeds in no group's majority; a same-session reference
        mine = [k for i in usable if seeds.get(i) == name for k in own[i]]
        if name in here:
            centres[name] = _unit(np.vstack([W[mine], here[name]]).mean(0))
            free = [gi for gi in range(len(found)) if gi not in taken]
            if free:            # her voice's group is hers: no anonymous centre starts on it
                taken.add(max(free, key=lambda gi: float(_unit(W[[k for i in found[gi] for k in own[i]]].mean(0)) @ centres[name])))
        elif name not in centres and mine:
            centres[name] = _unit(W[mine].mean(0))
    rest = [gi for gi in range(len(found)) if gi not in taken]
    missing = [n for n in names if n not in centres]
    for j, gi in enumerate(rest[:len(missing)]):
        centres[f"?{j + 1}"] = _unit(W[[k for i in found[gi] for k in own[i]]].mean(0))
    return centres


def _runs(idx: Sequence[int], sims: np.ndarray, keys: Sequence[str], windows: Sequence[Window]
          ) -> list[tuple[str, int, int, int]]:
    """(centre, start, end, windows) of consecutive windows with the same clear best centre; a window without a clear
    best (WINDOW_MARGIN) joins the run before it."""
    out: list[tuple[str, int, int, int]] = []
    for row, k in zip(sims, idx):
        order = np.argsort(-row)
        best = keys[int(order[0])]
        clear = len(keys) < 2 or row[order[0]] - row[order[1]] >= WINDOW_MARGIN
        a, b = int(windows[k]["start_ms"]), int(windows[k]["end_ms"])
        if out and (out[-1][0] == best or not clear):
            out[-1] = (out[-1][0], out[-1][1], b, out[-1][3] + (out[-1][0] == best))
        else:
            out.append((best, a, b, 1))
    return out


def _turns(line: Line, runs: Sequence[tuple[str, int, int, int]]) -> list[tuple[str, int, int]]:
    """The line cut at each change between turns of CHANGE_MIN windows (a shorter run is no turn, and two turns of one
    centre around it are one): a cut halfway between where the one turn's windows end and the next turn's begin, the
    first turn from the line's start and the last to its end."""
    held: list[tuple[str, int, int]] = []
    for k, a, b, n in runs:
        if n < CHANGE_MIN:
            continue
        if held and held[-1][0] == k:
            held[-1] = (k, held[-1][1], b)
        else:
            held.append((k, a, b))
    cuts = [(x[2] + y[1]) // 2 for x, y in zip(held, held[1:])]
    edges = [int(line["start_ms"]), *(min(max(c, int(line["start_ms"])), int(line["end_ms"])) for c in cuts), int(line["end_ms"])]
    return [(k, a, b) for (k, _, _), a, b in zip(held, edges, edges[1:])]


def _why(best: str, margin: float, own: int, short: bool, change: bool,
         runs: Sequence[tuple[str, int, int, int]]) -> str:
    if short:
        return f"句子太短（自己的声音窗 {own} 个），只能借前后的声音，声纹不作数"
    if change:
        turns = "、".join(f"{k} {a / 1000:.1f}–{b / 1000:.1f} 秒" for k, a, b, n in runs if n >= CHANGE_MIN)
        return f"句内声音换了人（{turns}）"
    return f"声音最像 {best}（领先第二名 {margin:.2f}，{own} 个声音窗）"


def _empty(line: Line) -> VoiceOpinion:
    return {"person": None, "cluster": "", "scores": {}, "margin": 0.0, "own": 0, "short": True, "change": False,
            "runs": [], "turns": [], "weight": 0.0, "kind": "无", "why": "这句时间里没有声音窗"}
