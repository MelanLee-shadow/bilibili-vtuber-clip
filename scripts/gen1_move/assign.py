# ruff: noqa
# Fable 的分包方案核对(清理令 D 第 3 步)，收进仓库。运行:
#   python3 -I scripts/gen1_move/assign.py <源码根> <static-surface.json>
# 输出每个包的行数、包之间的依赖边、违反分层的边和循环。
# 与原件的差别只有两处：归包表改从 structure.py 取(同一份)，层号表改从
# tests/test_import_layers.py 取(层号只写一处)；其余逻辑未动。
import sys, os, io, contextlib, collections, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from scripts.gen1_move.structure import ASSIGNMENT as A, KNOT_HEAVY, load_slice, module_package
from tests.test_import_layers import PACKAGE_LAYERS as LAYER
root, surf = sys.argv[1], sys.argv[2]
g = load_slice(root, surf)
close, lines, d, M, deps = g['close'], g['lines'], g['d'], g['M'], g['deps']
pkg = module_package()
seeds = set()
for sec in ('from_new_packages', 'from_entry_scripts'):
    for mn, v in d[sec].items(): seeds |= {(mn, n) for n in v['names']}
# the two knots: follow only the small names, not the heavy function (KNOT_HEAVY from structure.py)
seen, _ = close(seeds - KNOT_HEAVY); per = lines(seen)
unassigned = sorted(m for m in per if m not in pkg)
print('modules in closure without the two heavy functions:', len(per), 'lines', sum(per.values()))
print('unassigned:', unassigned)
tot = collections.Counter(); cnt = collections.Counter()
for m, v in per.items(): tot[pkg.get(m, '?')] += v; cnt[pkg.get(m, '?')] += 1
for p in A: print(f"  {p:18s} modules {cnt[p]:3d}  lines {tot[p]:6d}")
edges = collections.Counter(); ex = {}
for mn, n in seen:
    m = M(mn)
    for node in m.defs.get(n, []):
        for (m2, n2) in deps(m, node):
            if (m2, n2) in seen and pkg.get(mn) != pkg.get(m2):
                e = (pkg.get(mn, '?'), pkg.get(m2, '?')); edges[e] += 1; ex.setdefault(e, f'{mn}.{n} -> {m2}.{n2}')
print('--- package edges (from -> to: count, example)')
bad = []
for (a, b), c in sorted(edges.items()):
    la, lb = LAYER.get(a, 9), LAYER.get(b, 9)
    flag = '' if lb < la else ('SAME-LAYER' if lb == la else 'UPWARD')
    if flag == 'UPWARD': bad.append((a, b))
    print(f"  {a:12s} -> {b:12s} {c:4d}  {flag:10s} {ex[(a, b)]}")
# cycle check among packages
adj = collections.defaultdict(set)
for a, b in edges: adj[a].add(b)
def cyc():
    out = []
    def dfs(u, stack, onstack, vis):
        vis.add(u); stack.append(u); onstack.add(u)
        for v in adj[u]:
            if v in onstack: out.append(stack[stack.index(v):] + [v])
            elif v not in vis: dfs(v, stack, onstack, vis)
        stack.pop(); onstack.discard(u)
    vis = set()
    for u in list(adj):
        if u not in vis: dfs(u, [], set(), vis)
    return out
print('upward edges:', bad); print('cycles:', cyc())
