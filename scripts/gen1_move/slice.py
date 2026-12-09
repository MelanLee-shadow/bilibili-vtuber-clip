# ruff: noqa
# Fable 的量具(清理令 D 第 3 步)收进仓库。与原件的差别只有一处(行政裁定 d4-batch1-2 TASK-2):
# 依赖图把函数体、类体、条件分支里的 import 一并收进来(原件只收模块顶层，漏了函数体里才 import 的旧模块)。运行:
#   python3 -I scripts/gen1_move/slice.py <源码根> <static-surface.json> <输出.json>
# 被 structure.load_slice / assign.py / move_table.py 复用，不另写第二份。搬完即撤(新结构文件第六节)。
import ast, json, os, sys, collections
root, surf, out = sys.argv[1], sys.argv[2], sys.argv[3]
pk = os.path.join(root, 'src', 'autoslice')
old = {f[:-3] for f in os.listdir(pk) if f.endswith('.py') and f != '__init__.py'}
OPTIONS = {'deep_imports': True}  # 测试用: 关掉即回到原件只收顶层 import 的行为
class Mod:
    def __init__(s, name):
        s.name = name; s.src = open(os.path.join(pk, name + '.py'), encoding='utf-8').read()
        s.loc = s.src.count('\n') + 1
        s.tree = ast.parse(s.src); s.defs = {}; s.imp = {}; s.alias = {}; s.star = []
        s.walk(s.tree.body)
        if OPTIONS['deep_imports']:
            # 函数体、类体里才 import 的旧模块也是依赖(原件只收模块顶层，漏了它们)
            for x in ast.walk(s.tree):
                if isinstance(x, (ast.ImportFrom, ast.Import)): s.record(x)
    def tgt(s, t, node):
        if isinstance(t, ast.Name): s.defs.setdefault(t.id, []).append(node)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts: s.tgt(e, node)
    def record(s, n):
        if isinstance(n, ast.ImportFrom):
            m = n.module or ''
            parts = m.split('.') if m else []
            if n.level == 1 or parts[:1] == ['autoslice'] or parts[:2] == ['src', 'autoslice']:
                rest = parts if n.level == 1 else (parts[1:] if parts[0] == 'autoslice' else parts[2:])
                if not rest:
                    for a in n.names:
                        if a.name in old: s.alias[a.asname or a.name] = a.name
                elif rest[0] in old and len(rest) == 1:
                    for a in n.names:
                        if a.name == '*': s.star.append(rest[0])
                        else: s.imp[a.asname or a.name] = (rest[0], a.name)
        elif isinstance(n, ast.Import):
            for a in n.names:
                p = a.name.split('.')
                if p[:1] == ['autoslice'] and len(p) == 2 and p[1] in old and a.asname: s.alias[a.asname] = p[1]
                if p[:2] == ['src', 'autoslice'] and len(p) == 3 and p[2] in old and a.asname: s.alias[a.asname] = p[2]
    def walk(s, body):
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)): s.defs.setdefault(n.name, []).append(n)
            elif isinstance(n, ast.Assign):
                for t in n.targets: s.tgt(t, n)
            elif isinstance(n, (ast.AnnAssign, ast.AugAssign)): s.tgt(n.target, n)
            elif isinstance(n, (ast.ImportFrom, ast.Import)): s.record(n)
            elif isinstance(n, ast.If): s.walk(n.body); s.walk(n.orelse)
            elif isinstance(n, ast.Try):
                s.walk(n.body); s.walk(n.orelse); s.walk(n.finalbody)
                for h in n.handlers: s.walk(h.body)
            elif isinstance(n, (ast.With,)): s.walk(n.body)
mods = {}
def M(name):
    if name not in mods: mods[name] = Mod(name)
    return mods[name]
def deps(m, node):
    r = set()
    for x in ast.walk(node):
        if isinstance(x, ast.Name):
            if x.id in m.defs: r.add((m.name, x.id))
            elif x.id in m.imp: r.add(m.imp[x.id])
        elif isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id in m.alias:
            r.add((m.alias[x.value.id], x.attr))
    return r
def close(seeds):
    seen = set(); todo = list(seeds); miss = []
    while todo:
        mn, n = todo.pop()
        if (mn, n) in seen or mn not in old: continue
        seen.add((mn, n)); m = M(mn)
        if n in m.defs:
            for node in m.defs[n]: todo.extend(deps(m, node))
        elif n in m.imp: todo.append(m.imp[n])
        elif n in m.alias: pass
        else:
            hit = False
            for st in m.star:
                if n in M(st).defs or n in M(st).imp: todo.append((st, n)); hit = True
            if not hit and n != '__file__': miss.append((mn, n))
    return seen, miss
def lines(seen):
    per = collections.Counter(); nodes = set()
    for mn, n in seen:
        m = M(mn)
        for node in m.defs.get(n, []):
            k = (mn, node.lineno, node.end_lineno)
            if k in nodes: continue
            nodes.add(k); per[mn] += node.end_lineno - node.lineno + 1
    return per
d = json.load(open(surf, encoding='utf-8'))
def seeds_of(sec): return {(mn, n) for mn, v in d[sec].items() for n in v['names']}
def consumers(v):
    c = set()
    for n, info in v['names'].items():
        for site in info['calls'] + info['refs'] + info['imported_at']:
            p = site.split('/')
            c.add(p[2] if p[0] == 'src' else 'scripts/' + p[1].split(':')[0])
    return c
res = {}
for label, seeds in (('new_packages', seeds_of('from_new_packages')), ('entry_scripts', seeds_of('from_entry_scripts')), ('union', seeds_of('from_new_packages') | seeds_of('from_entry_scripts'))):
    seen, miss = close(seeds); per = lines(seen)
    direct = {mn for mn, _ in seeds}
    res[label] = {'seed_names': len(seeds), 'direct_modules': len(direct), 'direct_modules_loc': sum(M(x).loc for x in direct),
                  'closure_names': len(seen), 'closure_modules': len(per), 'closure_lines': sum(per.values()),
                  'pulled_modules': len(set(per) - direct), 'pulled_lines': sum(v for k, v in per.items() if k not in direct),
                  'unresolved': sorted(miss)[:20], 'per_module': dict(per)}
    print(label, {k: v for k, v in res[label].items() if k not in ('per_module', 'unresolved')}, 'unresolved', len(miss))
u = res['union']['per_module']; un = res['new_packages']['per_module']
cons = {}
for sec in ('from_new_packages', 'from_entry_scripts'):
    for mn, v in d[sec].items(): cons.setdefault(mn, set()).update(consumers(v))
rows = []
for mn in sorted(u, key=lambda k: -u[k]):
    rows.append({'module': mn, 'loc': M(mn).loc, 'slice': u[mn], 'direct': mn in cons, 'consumers': sorted(cons.get(mn, []))})
res['rows'] = rows
json.dump(res, open(out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
print('--- top 45 modules by slice lines (union) ---')
for r in rows[:45]:
    print(f"{r['slice']:6d} /{r['loc']:5d}  {'D' if r['direct'] else 'p'}  {r['module']:40s} {','.join(c.replace('scripts/','s:') for c in r['consumers'])[:90]}")
print('pulled-only modules:', sum(1 for r in rows if not r['direct']), 'lines', sum(r['slice'] for r in rows if not r['direct']))
print('unresolved sample', res['union']['unresolved'])
