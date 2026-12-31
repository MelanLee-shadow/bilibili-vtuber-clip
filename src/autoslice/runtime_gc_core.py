"""Pure discrete algebra kernel for project-scoped runtime garbage collection.

Seven-line specification card:
1. Inputs: lexical paths, observed filesystem nodes with (dev, ino, dentry, nlink,
   512*st_blocks, st_size), declarative delete candidates with cover roots and safety
   guards, claimed root/file sets, and GC run observations.
2. Outputs: canonical path keys, segment-boundary containment predicates, honest
   hardlink release/trapped accounting, protection-vetoed cover-reduced plans,
   minimal pure-uncovered space antichains, and folded history ledgers.
3. Objective: exact deterministic accounting for (C1) uncovered space audit,
   (C2) daily stock-semilattice x flow-monoid history ledger, (C3) unified
   declarative plan reduction, and (C4) dentry-inode hardlink accounting.
4. Constraints: zero filesystem I/O, zero subprocesses, zero external runtime
   dependencies (executable stdlib fallback when icontract is absent), fail-closed
   handling of concurrent nlink drift, and non-mutation of caller inputs.
5. Identifiability: unique canonical outputs on static snapshots via fixed total
   tie-breaking orders; external unscanned links beyond project roots remain
   counted rather than guessed.
6. Construction: fixpoint path normalization, segment-prefix tree poset, dentry
   deduplication with canonical last-link integer attribution, protection-ideal
   unit veto with guard-monotone DAG maxima, upper-set minimal antichain prefix
   propagation, and idempotent stock/flow ledger folding.
7. Verification boundaries: guarded by @icontract pre/postconditions, Hypothesis
   @given properties, algebraic idempotence micro-exhaustion, and bidirectional
   TSV differential testing against specs/RuntimeGcCoreSpec.hs --oracle.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence, Set as AbstractSet
import copy
from dataclasses import dataclass, field
import functools
import importlib
import inspect
from typing import TYPE_CHECKING, Any, TypeVar

_F = TypeVar("_F", bound=Callable[..., Any])

if TYPE_CHECKING:
    class _IcontractNS:
        @staticmethod
        def require(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]: ...

        @staticmethod
        def ensure(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]: ...

    icontract = _IcontractNS
else:
    try:  # pragma: no cover - optional in minimal production virtualenvs
        _ic = importlib.import_module("icontract")
        ensure, require = _ic.ensure, _ic.require
    except ImportError:  # pragma: no cover - executable stdlib fallback shim
        def _mk_contract(pred: Callable[..., Any], check_result: bool) -> Callable[[_F], _F]:
            def _dec(fn: _F) -> _F:
                sig = inspect.signature(fn)
                pos_names: list[str] = []
                defaults: dict[str, Any] = {}
                for pname, param in sig.parameters.items():
                    if param.kind in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    ):
                        pos_names.append(pname)
                    if param.default is not inspect.Parameter.empty:
                        defaults[pname] = param.default
                pos_tuple = tuple(pos_names)
                pnames = tuple(inspect.signature(pred).parameters)
                all_param_names = set(sig.parameters)

                @functools.wraps(fn)
                def _wrap(*a: Any, **k: Any) -> Any:
                    env = dict(defaults) if defaults else {}
                    for idx, val in enumerate(a):
                        if idx < len(pos_tuple):
                            env[pos_tuple[idx]] = val
                    if k:
                        env.update(k)
                    if not check_result:
                        pre_env = {x: env[x] for x in pnames if x in env}
                        if not pred(**pre_env):
                            raise AssertionError(f"precondition failed in {fn.__name__}")
                        return fn(*a, **k)
                    res = fn(*a, **k)
                    post_env = {x: (res if x == "result" else env[x]) for x in pnames if x == "result" or x in all_param_names}
                    if not pred(**post_env):
                        raise AssertionError(f"postcondition failed in {fn.__name__}")
                    return res

                return _wrap  # type: ignore[return-value]

            return _dec

        def require(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]:
            return _mk_contract(pred, False)

        def ensure(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]:
            return _mk_contract(pred, True)

    class _IcontractNS:
        require = staticmethod(require)
        ensure = staticmethod(ensure)

    icontract = _IcontractNS


HISTORY_SCHEMA = "runtime-gc-history.v1"
MIN_RECORDED_RUN_IDS_WINDOW = 2000
RECORDED_RUN_IDS_JOURNAL_MULTIPLIER = 4
_VALID_ACTION_KINDS = frozenset({"unlink_file", "rmtree_dir"})


@dataclass(frozen=True)
class ObservedNode:
    path: str
    device: int
    inode: int
    parent_device: int
    parent_inode: int
    basename: str
    is_dir: bool
    nlink: int
    allocated_bytes: int
    logical_bytes: int


@dataclass(frozen=True)
class HardlinkAccountingResult:
    reclaimable_allocated_bytes: int
    reclaimable_hardlink_allocated_bytes: int
    reclaimable_hardlink_inodes: int
    trapped_by_hardlink_bytes: int
    trapped_hardlink_inodes: int
    drift_uncertain_bytes: int
    per_path_allocated_bytes: dict[str, int]
    trapped_inodes: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class DeclarativeCandidate:
    item_id: str
    sub_deleter: str
    priority_rank: int
    action_kind: str
    unit_id: str
    order_rank: int
    target_path: str
    cover_roots: tuple[str, ...]
    guards: frozenset[str]


@dataclass(frozen=True)
class ReducedPlanResult:
    selected: tuple[DeclarativeCandidate, ...]
    vetoed_ids: tuple[str, ...]
    subsumed_ids: tuple[str, ...]


@dataclass(frozen=True)
class UncoveredEntry:
    path: str
    is_dir: bool
    allocated_bytes: int
    exclusive_allocated_bytes: int
    shared_with_covered_bytes: int
    logical_bytes: int
    file_count: int


@dataclass(frozen=True)
class UncoveredAuditResult:
    total_uncovered_allocated_bytes: int
    total_uncovered_exclusive_bytes: int
    entries: tuple[UncoveredEntry, ...]


@dataclass(frozen=True)
class GcRunObservation:
    run_id: str
    timestamp_epoch: float
    day_utc: str
    mode: str
    status: str
    free_bytes_before: int
    free_bytes_after: int | None
    pressure: bool
    bucket_allocated_bytes: dict[str, int]
    retained_reason_allocated_bytes: dict[str, int]
    uncovered_allocated_bytes: int
    trapped_by_hardlink_bytes: int
    estimated_reclaimable_bytes: int
    accounted_freed_bytes: int
    bucket_total_allocated_bytes: dict[str, int] = field(default_factory=dict)


def _is_nonneg_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _normalize_step(raw: str) -> str:
    trimmed = raw.strip()
    if not trimmed:
        return "."
    slashed = trimmed.replace("\\", "/")
    is_abs = slashed.startswith("/")
    segs = [seg for seg in slashed.split("/") if seg != "" and seg != "."]
    if is_abs:
        return "/" if not segs else "/" + "/".join(segs)
    return "." if not segs else "/".join(segs)


def _normalize_key_fast(raw_path: str) -> str:
    if (
        len(raw_path) > 1
        and raw_path[0] == "/"
        and "\\" not in raw_path
        and "//" not in raw_path
        and "/." not in raw_path
        and raw_path[-1] != "/"
        and not raw_path[-1].isspace()
    ):
        return raw_path
    cur = _normalize_step(raw_path)
    while True:
        nxt = _normalize_step(cur)
        if nxt == cur:
            return cur
        cur = nxt


def _ancestor_keys_inclusive(norm_path: str) -> tuple[str, ...]:
    """All normalized segment-prefix ancestors of ``norm_path`` including itself.

    Satisfies ``r in _ancestor_keys_inclusive(p) <=> path_is_under_or_equal(p, r)``
    for all canonical normalized keys ``p`` and ``r``.
    """
    if norm_path == "/":
        return ("/",)
    if norm_path.startswith("/"):
        parts = norm_path[1:].split("/")
        acc: list[str] = ["/"]
        cur = ""
        for part in parts:
            cur = f"{cur}/{part}"
            acc.append(cur)
        return tuple(acc)
    if norm_path == ".":
        return (".",)
    parts = norm_path.split("/")
    acc = []
    cur = ""
    for idx, part in enumerate(parts):
        cur = part if idx == 0 else f"{cur}/{part}"
        acc.append(cur)
    return tuple(acc)


def _valid_observed_node(node: Any) -> bool:
    return (
        isinstance(node, ObservedNode)
        and isinstance(node.path, str)
        and _is_nonneg_int(node.device)
        and _is_nonneg_int(node.inode)
        and _is_nonneg_int(node.parent_device)
        and _is_nonneg_int(node.parent_inode)
        and isinstance(node.basename, str)
        and len(node.basename) > 0
        and isinstance(node.is_dir, bool)
        and _is_nonneg_int(node.nlink)
        and _is_nonneg_int(node.allocated_bytes)
        and _is_nonneg_int(node.logical_bytes)
    )


def _valid_hardlink_inputs(
    observed_nodes: Sequence[ObservedNode],
    delete_paths: AbstractSet[str],
) -> bool:
    if not all(_valid_observed_node(n) for n in observed_nodes):
        return False
    norm_nodes = [_normalize_key_fast(n.path) for n in observed_nodes]
    node_set = set(norm_nodes)
    if len(norm_nodes) != len(node_set):
        return False
    if not all(isinstance(p, str) for p in delete_paths):
        return False
    norm_del = {_normalize_key_fast(p) for p in delete_paths}
    return norm_del.issubset(node_set)


def _valid_reduce_inputs(
    candidates: Sequence[DeclarativeCandidate],
    protected_paths: AbstractSet[str],
    all_known_paths: AbstractSet[str],
) -> bool:
    if not all(isinstance(p, str) for p in protected_paths):
        return False
    if not all(isinstance(p, str) for p in all_known_paths):
        return False
    seen_ids: set[str] = set()
    for c in candidates:
        if not isinstance(c, DeclarativeCandidate):
            return False
        if not isinstance(c.item_id, str) or not c.item_id or c.item_id in seen_ids:
            return False
        seen_ids.add(c.item_id)
        if not isinstance(c.sub_deleter, str) or not c.sub_deleter:
            return False
        if isinstance(c.priority_rank, bool) or not isinstance(c.priority_rank, int):
            return False
        if c.action_kind not in _VALID_ACTION_KINDS:
            return False
        if not isinstance(c.unit_id, str) or not c.unit_id:
            return False
        if not _is_nonneg_int(c.order_rank):
            return False
        if not isinstance(c.target_path, str):
            return False
        if not isinstance(c.cover_roots, tuple) or len(c.cover_roots) < 1:
            return False
        if not all(isinstance(r, str) for r in c.cover_roots):
            return False
        if not isinstance(c.guards, frozenset) or not all(isinstance(g, str) for g in c.guards):
            return False
    return True


def _valid_audit_inputs(
    tree_nodes: Sequence[ObservedNode],
    claimed_roots: AbstractSet[str],
    claimed_files: AbstractSet[str],
    threshold_bytes: int,
) -> bool:
    if not _is_nonneg_int(threshold_bytes):
        return False
    if not all(isinstance(p, str) for p in claimed_roots):
        return False
    if not all(isinstance(p, str) for p in claimed_files):
        return False
    if not all(_valid_observed_node(n) for n in tree_nodes):
        return False
    norm_paths = [_normalize_key_fast(n.path) for n in tree_nodes]
    return len(norm_paths) == len(set(norm_paths))


def _valid_fold_inputs(
    previous_ledger: Mapping[str, Any] | None,
    observation: GcRunObservation,
    max_journal_entries: int,
) -> bool:
    if not isinstance(max_journal_entries, int) or isinstance(max_journal_entries, bool) or max_journal_entries < 1:
        return False
    if previous_ledger is not None and not isinstance(previous_ledger, Mapping):
        return False
    if not isinstance(observation, GcRunObservation):
        return False
    if not isinstance(observation.run_id, str) or not observation.run_id:
        return False
    if not isinstance(observation.day_utc, str) or not observation.day_utc:
        return False
    if isinstance(observation.timestamp_epoch, bool) or not isinstance(observation.timestamp_epoch, (int, float)):
        return False
    if not _is_nonneg_int(observation.free_bytes_before):
        return False
    if observation.free_bytes_after is not None and not _is_nonneg_int(observation.free_bytes_after):
        return False
    if not isinstance(observation.pressure, bool):
        return False
    if not (
        _is_nonneg_int(observation.uncovered_allocated_bytes)
        and _is_nonneg_int(observation.trapped_by_hardlink_bytes)
        and _is_nonneg_int(observation.estimated_reclaimable_bytes)
        and _is_nonneg_int(observation.accounted_freed_bytes)
    ):
        return False
    if observation.accounted_freed_bytes > observation.estimated_reclaimable_bytes:
        return False
    if observation.status in {"DRY_RUN", "REFUSED"} and observation.accounted_freed_bytes != 0:
        return False
    if not all(isinstance(k, str) and _is_nonneg_int(v) for k, v in observation.bucket_allocated_bytes.items()):
        return False
    if not all(isinstance(k, str) and _is_nonneg_int(v) for k, v in observation.retained_reason_allocated_bytes.items()):
        return False
    return True


def _valid_bucket_total_inputs(observation: GcRunObservation) -> bool:
    if not isinstance(observation.bucket_total_allocated_bytes, Mapping):
        return False
    if not all(
        isinstance(k, str) and _is_nonneg_int(v)
        for k, v in observation.bucket_total_allocated_bytes.items()
    ):
        return False
    if observation.bucket_total_allocated_bytes:
        for b_name in set(observation.bucket_allocated_bytes) | set(observation.bucket_total_allocated_bytes):
            if observation.bucket_total_allocated_bytes.get(b_name, 0) < observation.bucket_allocated_bytes.get(
                b_name, 0
            ):
                return False
    return True


@icontract.require(lambda raw_path: isinstance(raw_path, str))
@icontract.ensure(
    lambda result: isinstance(result, str)
    and len(result) >= 1
    and "\\" not in result
    and "//" not in result
    and result == result.strip()
    and (result == "/" or not result.endswith("/"))
    and (result == "." or "." not in result.split("/"))
)
def normalize_gc_path_key(raw_path: str) -> str:
    """Fixpoint lexical path normalization preserving ``..`` segments."""
    return _normalize_key_fast(raw_path)


@icontract.require(lambda child_path, root_path: isinstance(child_path, str) and isinstance(root_path, str))
@icontract.ensure(
    lambda child_path, root_path, result: isinstance(result, bool)
    and (_normalize_key_fast(child_path) != _normalize_key_fast(root_path) or result is True)
    and (
        not result
        or _normalize_key_fast(root_path) == "/"
        or _normalize_key_fast(child_path) == _normalize_key_fast(root_path)
        or _normalize_key_fast(child_path).startswith(_normalize_key_fast(root_path) + "/")
    )
)
def path_is_under_or_equal(child_path: str, root_path: str) -> bool:
    """Segment-boundary containment relation on canonical normalized path keys."""
    child = _normalize_key_fast(child_path)
    root = _normalize_key_fast(root_path)
    if child == root:
        return True
    if root == "/":
        return child.startswith("/")
    return child.startswith(root + "/")


@icontract.require(lambda observed_nodes, delete_paths: _valid_hardlink_inputs(observed_nodes, delete_paths))
@icontract.ensure(
    lambda delete_paths, result: (
        isinstance(result, HardlinkAccountingResult)
        and result.reclaimable_allocated_bytes >= 0
        and 0 <= result.reclaimable_hardlink_allocated_bytes <= result.reclaimable_allocated_bytes
        and result.reclaimable_hardlink_inodes >= 0
        and result.trapped_by_hardlink_bytes >= 0
        and result.trapped_hardlink_inodes == len(result.trapped_inodes)
        and list(result.trapped_inodes) == sorted(set(result.trapped_inodes))
        and result.drift_uncertain_bytes >= 0
        and all(v >= 0 for v in result.per_path_allocated_bytes.values())
        and sum(result.per_path_allocated_bytes.values()) == result.reclaimable_allocated_bytes
        and set(result.per_path_allocated_bytes.keys()) == {_normalize_key_fast(p) for p in delete_paths}
    )
)
def account_hardlinks(
    observed_nodes: Sequence[ObservedNode],
    delete_paths: AbstractSet[str],
) -> HardlinkAccountingResult:
    """Honest block accounting for non-directory hardlink groups with last-link attribution.

    Concurrent nlink drift is evaluated across ALL observed aliases of each touched inode
    (including un-deleted retained aliases), preventing optimistic reclaim over-reporting
    when a retained alias reveals ``nlink`` conflict or ``k_V > nlink``.
    """
    norm_del = sorted({_normalize_key_fast(p) for p in delete_paths})
    del_set = set(norm_del)
    all_nondir_by_inode: dict[tuple[int, int], list[ObservedNode]] = {}
    del_nondir_by_inode: dict[tuple[int, int], list[tuple[str, ObservedNode]]] = {}
    for node in observed_nodes:
        if node.is_dir:
            continue
        ikey = (node.device, node.inode)
        all_nondir_by_inode.setdefault(ikey, []).append(node)
        norm_p = _normalize_key_fast(node.path)
        if norm_p in del_set:
            del_nondir_by_inode.setdefault(ikey, []).append((norm_p, node))

    reclaimable = 0
    reclaimable_hl = 0
    reclaimable_hl_inodes = 0
    trapped = 0
    trapped_inodes_list: list[tuple[int, int]] = []
    drift = 0
    sink_alloc: dict[str, int] = {}

    for ikey in sorted(del_nondir_by_inode):
        grp_items = sorted(del_nondir_by_inode[ikey], key=lambda pair: pair[0])
        obs_group = all_nondir_by_inode[ikey]
        dentry_keys_del = {
            (n.parent_device, n.parent_inode, n.basename)
            for _, n in grp_items
        }
        dentry_keys_obs = {
            (n.parent_device, n.parent_inode, n.basename)
            for n in obs_group
        }
        k_s = len(dentry_keys_del)
        k_v = len(dentry_keys_obs)
        nlinks = {n.nlink for n in obs_group}
        min_blocks = min(n.allocated_bytes for n in obs_group)
        max_nlink = max(nlinks) if nlinks else 0
        has_drift = len(nlinks) != 1 or max_nlink <= 0 or k_v > max_nlink
        if has_drift:
            drift += min_blocks
        elif k_s == max_nlink:
            reclaimable += min_blocks
            if max_nlink > 1:
                reclaimable_hl += min_blocks
                reclaimable_hl_inodes += 1
            sink_path = grp_items[-1][0]
            sink_alloc[sink_path] = min_blocks
        else:
            trapped += min_blocks
            trapped_inodes_list.append(ikey)

    per_path = {p: sink_alloc.get(p, 0) for p in norm_del}
    return HardlinkAccountingResult(
        reclaimable_allocated_bytes=reclaimable,
        reclaimable_hardlink_allocated_bytes=reclaimable_hl,
        reclaimable_hardlink_inodes=reclaimable_hl_inodes,
        trapped_by_hardlink_bytes=trapped,
        trapped_hardlink_inodes=len(trapped_inodes_list),
        drift_uncertain_bytes=drift,
        per_path_allocated_bytes=per_path,
        trapped_inodes=tuple(trapped_inodes_list),
    )


@icontract.require(
    lambda candidates, protected_paths, all_known_paths=frozenset(): _valid_reduce_inputs(
        candidates, protected_paths, all_known_paths
    )
)
@icontract.ensure(
    lambda candidates, result: (
        isinstance(result, ReducedPlanResult)
        and len(result.selected) + len(result.vetoed_ids) + len(result.subsumed_ids) == len(candidates)
        and {c.item_id for c in result.selected}.isdisjoint(result.vetoed_ids)
        and {c.item_id for c in result.selected}.isdisjoint(result.subsumed_ids)
        and set(result.vetoed_ids).isdisjoint(result.subsumed_ids)
        and (
            {c.item_id for c in result.selected} | set(result.vetoed_ids) | set(result.subsumed_ids)
            == {c.item_id for c in candidates}
        )
        and list(result.vetoed_ids) == sorted(result.vetoed_ids)
        and list(result.subsumed_ids) == sorted(result.subsumed_ids)
        and list(result.selected)
        == sorted(
            result.selected,
            key=lambda c: (_normalize_key_fast(c.target_path), c.priority_rank, c.item_id),
        )
    )
)
def reduce_declarative_plan(
    candidates: Sequence[DeclarativeCandidate],
    protected_paths: AbstractSet[str],
    all_known_paths: AbstractSet[str] = frozenset(),
) -> ReducedPlanResult:
    """Apply bidirectional protection veto (unit-contagious) and guard-monotone cover reduction."""
    if not candidates:
        return ReducedPlanResult(selected=(), vetoed_ids=(), subsumed_ids=())

    norm_prot = {_normalize_key_fast(p) for p in protected_paths}
    prot_ancestors: set[str] = set()
    for w in norm_prot:
        prot_ancestors.update(_ancestor_keys_inclusive(w))

    c_roots: dict[str, tuple[str, ...]] = {}
    c_target: dict[str, str] = {}
    universe: set[str] = {_normalize_key_fast(p) for p in all_known_paths}
    for c in candidates:
        roots_norm = tuple(sorted({_normalize_key_fast(r) for r in c.cover_roots}))
        target_norm = _normalize_key_fast(c.target_path)
        c_roots[c.item_id] = roots_norm
        c_target[c.item_id] = target_norm
        universe.add(target_norm)
        universe.update(roots_norm)

    vetoed_units: set[str] = set()
    for c in candidates:
        for r in c_roots[c.item_id]:
            if r in prot_ancestors or any(anc in norm_prot for anc in _ancestor_keys_inclusive(r)):
                vetoed_units.add(c.unit_id)
                break

    vetoed_ids = tuple(sorted(c.item_id for c in candidates if c.unit_id in vetoed_units))
    valid_cands = [c for c in candidates if c.unit_id not in vetoed_units]
    if not valid_cands:
        return ReducedPlanResult(selected=(), vetoed_ids=vetoed_ids, subsumed_ids=())

    root_to_holders: dict[str, list[DeclarativeCandidate]] = {}
    for c in valid_cands:
        for r in c_roots[c.item_id]:
            root_to_holders.setdefault(r, []).append(c)

    cover_set: dict[str, set[str]] = {c.item_id: set() for c in valid_cands}
    for p in universe:
        for anc in _ancestor_keys_inclusive(p):
            holders = root_to_holders.get(anc)
            if holders:
                for h in holders:
                    cover_set[h.item_id].add(p)

    unit_cover: dict[str, set[str]] = {}
    unit_guards: dict[str, set[str]] = {}
    for c in valid_cands:
        unit_cover.setdefault(c.unit_id, set()).update(cover_set[c.item_id])
        unit_guards.setdefault(c.unit_id, set()).update(c.guards)

    subsumed_set: set[str] = set()
    for c in valid_cands:
        c_id = c.item_id
        c_cov = cover_set[c_id]
        u_cov = unit_cover[c.unit_id]
        u_grd = unit_guards[c.unit_id]
        first_root = c_roots[c_id][0]
        seen_outer: set[str] = set()
        dominated = False
        for anc in _ancestor_keys_inclusive(first_root):
            for outer in root_to_holders.get(anc, ()):
                o_id = outer.item_id
                if o_id == c_id or o_id in seen_outer:
                    continue
                seen_outer.add(o_id)
                o_cov = cover_set[o_id]
                if not u_cov.issubset(o_cov) or not u_grd.issubset(outer.guards):
                    continue
                if (
                    len(c_cov) < len(o_cov)
                    or len(c.guards) < len(outer.guards)
                    or (outer.priority_rank, o_id) < (c.priority_rank, c_id)
                ):
                    dominated = True
                    break
            if dominated:
                break
        if dominated:
            subsumed_set.add(c_id)

    subsumed_ids = tuple(sorted(subsumed_set))
    selected = tuple(
        sorted(
            (c for c in valid_cands if c.item_id not in subsumed_set),
            key=lambda c: (c_target[c.item_id], c.priority_rank, c.item_id),
        )
    )
    return ReducedPlanResult(selected=selected, vetoed_ids=vetoed_ids, subsumed_ids=subsumed_ids)


@icontract.require(
    lambda tree_nodes, claimed_roots, claimed_files, threshold_bytes: _valid_audit_inputs(
        tree_nodes, claimed_roots, claimed_files, threshold_bytes
    )
)
@icontract.ensure(
    lambda threshold_bytes, result: (
        isinstance(result, UncoveredAuditResult)
        and 0 <= result.total_uncovered_exclusive_bytes <= result.total_uncovered_allocated_bytes
        and all(
            e.allocated_bytes >= threshold_bytes
            and 0 <= e.exclusive_allocated_bytes <= e.allocated_bytes
            and e.shared_with_covered_bytes == e.allocated_bytes - e.exclusive_allocated_bytes
            and e.logical_bytes >= 0
            and e.file_count >= (0 if e.is_dir else 1)
            for e in result.entries
        )
        and list(result.entries) == sorted(result.entries, key=lambda e: (-e.allocated_bytes, e.path))
        and result.total_uncovered_allocated_bytes
        >= max((e.allocated_bytes for e in result.entries), default=0)
    )
)
def audit_uncovered_space(
    tree_nodes: Sequence[ObservedNode],
    claimed_roots: AbstractSet[str],
    claimed_files: AbstractSet[str],
    threshold_bytes: int,
) -> UncoveredAuditResult:
    """Compute minimal pure-uncovered antichain with inode-deduplicated physical block accounting."""
    if not tree_nodes:
        return UncoveredAuditResult(0, 0, ())

    node_by_path: dict[str, ObservedNode] = {}
    inode_bytes: dict[tuple[int, int], int] = {}
    for node in tree_nodes:
        norm_p = _normalize_key_fast(node.path)
        node_by_path[norm_p] = node
        ikey = (node.device, node.inode)
        prev_b = inode_bytes.get(ikey)
        inode_bytes[ikey] = node.allocated_bytes if prev_b is None else min(prev_b, node.allocated_bytes)

    norm_roots = {_normalize_key_fast(r) for r in claimed_roots}
    norm_files = {_normalize_key_fast(f) for f in claimed_files}

    claimed_paths: set[str] = set()
    covered_inodes: set[tuple[int, int]] = set()
    has_claimed_desc: set[str] = set()
    for p, node in node_by_path.items():
        ancs = _ancestor_keys_inclusive(p)
        is_claimed = (not node.is_dir and p in norm_files) or any(a in norm_roots for a in ancs)
        if is_claimed:
            claimed_paths.add(p)
            covered_inodes.add((node.device, node.inode))
            for a in ancs:
                if a in node_by_path:
                    has_claimed_desc.add(a)

    u_pure = set(node_by_path.keys()) - has_claimed_desc
    min_roots = {
        u
        for u in u_pure
        if not any(anc in u_pure for anc in _ancestor_keys_inclusive(u)[:-1])
    }

    subtrees: dict[str, list[ObservedNode]] = {u: [] for u in min_roots}
    all_uncovered_inodes: set[tuple[int, int]] = set()
    for v in u_pure:
        node = node_by_path[v]
        all_uncovered_inodes.add((node.device, node.inode))
        for anc in _ancestor_keys_inclusive(v):
            if anc in min_roots:
                subtrees[anc].append(node)
                break

    total_alloc = sum(inode_bytes[ik] for ik in all_uncovered_inodes)
    total_excl = sum(inode_bytes[ik] for ik in all_uncovered_inodes if ik not in covered_inodes)

    entries: list[UncoveredEntry] = []
    for u in min_roots:
        root_node = node_by_path[u]
        members = subtrees[u]
        sub_inodes = {(m.device, m.inode) for m in members}
        alloc = sum(inode_bytes[ik] for ik in sub_inodes)
        if alloc < threshold_bytes:
            continue
        excl = sum(inode_bytes[ik] for ik in sub_inodes if ik not in covered_inodes)
        shared = alloc - excl
        logical = sum(m.logical_bytes for m in members if not m.is_dir)
        f_count = sum(1 for m in members if not m.is_dir)
        entries.append(
            UncoveredEntry(
                path=u,
                is_dir=root_node.is_dir,
                allocated_bytes=alloc,
                exclusive_allocated_bytes=excl,
                shared_with_covered_bytes=shared,
                logical_bytes=logical,
                file_count=f_count,
            )
        )

    entries.sort(key=lambda e: (-e.allocated_bytes, e.path))
    return UncoveredAuditResult(
        total_uncovered_allocated_bytes=total_alloc,
        total_uncovered_exclusive_bytes=total_excl,
        entries=tuple(entries),
    )


@icontract.require(
    lambda previous_ledger, observation, max_journal_entries=500: _valid_fold_inputs(
        previous_ledger, observation, max_journal_entries
    )
)
@icontract.ensure(
    lambda previous_ledger, observation, max_journal_entries, result: (
        isinstance(result, dict)
        and result.get("schema_version") == HISTORY_SCHEMA
        and observation.run_id in result["recorded_run_ids"]
        and (
            (
                previous_ledger is not None
                and observation.run_id in (previous_ledger.get("recorded_run_ids") or ())
            )
            or (1 <= len(result["journal"]) <= max_journal_entries)
        )
        and observation.day_utc in result["daily_timeline"]
        and result["daily_timeline"][observation.day_utc]["min_free_bytes"]
        <= result["daily_timeline"][observation.day_utc]["latest_free_bytes"]
        and result["daily_timeline"][observation.day_utc]["cumulative_accounted_freed_bytes"]
        >= observation.accounted_freed_bytes
        and result["daily_timeline"][observation.day_utc]["runs_total"] >= 1
        and (previous_ledger is None or result is not previous_ledger)
    )
)
@icontract.ensure(
    lambda previous_ledger, observation, max_journal_entries, result: (
        (
            previous_ledger is not None
            and observation.run_id in (previous_ledger.get("recorded_run_ids") or ())
        )
        or (
            1
            <= len(result["recorded_run_ids"])
            <= max(
                max_journal_entries * RECORDED_RUN_IDS_JOURNAL_MULTIPLIER,
                MIN_RECORDED_RUN_IDS_WINDOW,
            )
            and {e["run_id"] for e in result["journal"]}.issubset(set(result["recorded_run_ids"]))
            and isinstance(
                result["daily_timeline"][observation.day_utc].get("latest_bucket_total_allocated_bytes"),
                dict,
            )
            and isinstance(
                result["daily_timeline"][observation.day_utc].get("max_bucket_total_allocated_bytes"),
                dict,
            )
            and all(
                result["daily_timeline"][observation.day_utc]["max_bucket_total_allocated_bytes"].get(b, 0) >= v
                for b, v in observation.bucket_total_allocated_bytes.items()
            )
            and result["journal"][-1].get("bucket_total_allocated_bytes")
            == dict(sorted(observation.bucket_total_allocated_bytes.items()))
        )
    )
)
def fold_history_ledger(
    previous_ledger: Mapping[str, Any] | None,
    observation: GcRunObservation,
    *,
    max_journal_entries: int = 500,
) -> dict[str, Any]:
    """Fold one GC run observation into the stock-semilattice x flow-monoid history ledger."""
    if not _valid_bucket_total_inputs(observation):
        raise AssertionError(
            "precondition failed in fold_history_ledger: invalid or non-dominating bucket_total_allocated_bytes"
        )
    if previous_ledger is None:
        doc: dict[str, Any] = {
            "schema_version": HISTORY_SCHEMA,
            "updated_at_epoch": 0.0,
            "recorded_run_ids": [],
            "daily_timeline": {},
            "journal": [],
        }
    else:
        doc = copy.deepcopy(dict(previous_ledger))
        doc.setdefault("schema_version", HISTORY_SCHEMA)
        doc.setdefault("updated_at_epoch", 0.0)
        doc.setdefault("recorded_run_ids", [])
        doc.setdefault("daily_timeline", {})
        doc.setdefault("journal", [])

    if observation.run_id in set(doc["recorded_run_ids"]):
        return doc

    doc["recorded_run_ids"].append(observation.run_id)
    max_run_ids = max(
        max_journal_entries * RECORDED_RUN_IDS_JOURNAL_MULTIPLIER,
        MIN_RECORDED_RUN_IDS_WINDOW,
    )
    if len(doc["recorded_run_ids"]) > max_run_ids:
        doc["recorded_run_ids"] = doc["recorded_run_ids"][-max_run_ids:]
    doc["updated_at_epoch"] = max(float(doc.get("updated_at_epoch") or 0.0), float(observation.timestamp_epoch))

    eff_free = (
        observation.free_bytes_after
        if observation.free_bytes_after is not None
        else observation.free_bytes_before
    )
    obs_min_free = min(observation.free_bytes_before, eff_free)
    obs_retained_total = sum(int(v) for v in observation.retained_reason_allocated_bytes.values())
    obs_bucket_total = dict(sorted(observation.bucket_total_allocated_bytes.items()))
    disk_delta = (
        observation.free_bytes_after - observation.free_bytes_before
        if observation.free_bytes_after is not None
        else None
    )

    timeline: dict[str, dict[str, Any]] = doc["daily_timeline"]
    day_key = observation.day_utc
    prev_day = timeline.get(day_key)
    if prev_day is None:
        day_rec: dict[str, Any] = {
            "day_utc": day_key,
            "latest_timestamp_epoch": observation.timestamp_epoch,
            "latest_free_bytes": eff_free,
            "min_free_bytes": obs_min_free,
            "latest_pressure": bool(observation.pressure),
            "latest_bucket_allocated_bytes": dict(sorted(observation.bucket_allocated_bytes.items())),
            "latest_bucket_total_allocated_bytes": dict(obs_bucket_total),
            "max_bucket_total_allocated_bytes": dict(obs_bucket_total),
            "latest_retained_reason_allocated_bytes": dict(
                sorted(observation.retained_reason_allocated_bytes.items())
            ),
            "max_retained_total_allocated_bytes": obs_retained_total,
            "latest_uncovered_allocated_bytes": observation.uncovered_allocated_bytes,
            "max_uncovered_allocated_bytes": observation.uncovered_allocated_bytes,
            "latest_trapped_by_hardlink_bytes": observation.trapped_by_hardlink_bytes,
            "max_trapped_by_hardlink_bytes": observation.trapped_by_hardlink_bytes,
            "cumulative_accounted_freed_bytes": observation.accounted_freed_bytes,
            "runs_total": 1,
            "runs_applied": 1 if observation.status == "APPLIED" else 0,
            "runs_partial": 1 if observation.status == "PARTIAL" else 0,
            "runs_refused": 1 if observation.status == "REFUSED" else 0,
        }
    else:
        day_rec = dict(prev_day)
        prev_latest_total = dict(prev_day.get("latest_bucket_total_allocated_bytes") or {})
        prev_max_total = dict(prev_day.get("max_bucket_total_allocated_bytes") or {})
        if observation.timestamp_epoch >= day_rec["latest_timestamp_epoch"]:
            day_rec["latest_timestamp_epoch"] = observation.timestamp_epoch
            day_rec["latest_free_bytes"] = eff_free
            day_rec["latest_pressure"] = bool(observation.pressure)
            day_rec["latest_bucket_allocated_bytes"] = dict(
                sorted(observation.bucket_allocated_bytes.items())
            )
            day_rec["latest_bucket_total_allocated_bytes"] = dict(obs_bucket_total)
            day_rec["latest_retained_reason_allocated_bytes"] = dict(
                sorted(observation.retained_reason_allocated_bytes.items())
            )
            day_rec["latest_uncovered_allocated_bytes"] = observation.uncovered_allocated_bytes
            day_rec["latest_trapped_by_hardlink_bytes"] = observation.trapped_by_hardlink_bytes
        else:
            day_rec["latest_bucket_total_allocated_bytes"] = dict(sorted(prev_latest_total.items()))
        merged_max_total: dict[str, int] = {}
        for b_key in sorted(set(prev_max_total) | set(obs_bucket_total)):
            merged_max_total[b_key] = max(
                int(prev_max_total.get(b_key, 0)),
                int(obs_bucket_total.get(b_key, 0)),
            )
        day_rec["max_bucket_total_allocated_bytes"] = merged_max_total
        day_rec["min_free_bytes"] = min(day_rec["min_free_bytes"], obs_min_free)
        day_rec["max_retained_total_allocated_bytes"] = max(
            day_rec["max_retained_total_allocated_bytes"], obs_retained_total
        )
        day_rec["max_uncovered_allocated_bytes"] = max(
            day_rec["max_uncovered_allocated_bytes"], observation.uncovered_allocated_bytes
        )
        day_rec["max_trapped_by_hardlink_bytes"] = max(
            day_rec["max_trapped_by_hardlink_bytes"], observation.trapped_by_hardlink_bytes
        )
        day_rec["cumulative_accounted_freed_bytes"] += observation.accounted_freed_bytes
        day_rec["runs_total"] += 1
        if observation.status == "APPLIED":
            day_rec["runs_applied"] += 1
        elif observation.status == "PARTIAL":
            day_rec["runs_partial"] += 1
        elif observation.status == "REFUSED":
            day_rec["runs_refused"] += 1

    timeline[day_key] = day_rec
    doc["daily_timeline"] = dict(sorted(timeline.items()))

    doc["journal"].append(
        {
            "run_id": observation.run_id,
            "timestamp_epoch": observation.timestamp_epoch,
            "day_utc": day_key,
            "mode": observation.mode,
            "status": observation.status,
            "estimated_reclaimable_bytes": observation.estimated_reclaimable_bytes,
            "accounted_freed_bytes": observation.accounted_freed_bytes,
            "free_bytes_before": observation.free_bytes_before,
            "free_bytes_after": observation.free_bytes_after,
            "disk_delta_bytes": disk_delta,
            "trapped_by_hardlink_bytes": observation.trapped_by_hardlink_bytes,
            "uncovered_allocated_bytes": observation.uncovered_allocated_bytes,
            "bucket_total_allocated_bytes": dict(obs_bucket_total),
            "sub_deleter_statuses": {},
        }
    )
    if len(doc["journal"]) > max_journal_entries:
        doc["journal"] = doc["journal"][-max_journal_entries:]
    return doc
