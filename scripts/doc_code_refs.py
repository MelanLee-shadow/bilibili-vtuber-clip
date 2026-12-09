#!/usr/bin/env python3
"""Names that step documents mention must exist in the repository (REQUIREMENTS §1, U683).

One definition of "a code name a document mentions" lives here; tests/test_doc_code_refs.py is the only
consumer that fails, `--table` prints the per-document status table, `--write-baseline` rewrites the
baseline of names that were already missing when the check was introduced.

Name kinds
  * file name        ``x.py`` / ``x.sh``  - exists if any repo file has that base name
  * repo path        ``a/b/x.py``         - exists if a repo file path ends with it (``../`` and the
                                            ``/opt/bilive/autoslice/repo/`` host prefix are dropped)
  * json path        ``config/x.json``    - only a path whose first segment is a top-level repo
                                            directory is checked; a bare ``x.json`` or ``state/x.json``
                                            names a runtime artifact, not repo code, and is not counted
  * test             ``tests/t.py::name`` - the file must exist and define ``def name`` (``[param]``
                                            suffix and ``Class::`` prefixes are ignored)
Existence has two homes: this repository, and the title-cover skill config/title_skill_source.json pins (the
deploy installs that one copy next to the code, so a document may name a file in either).  The skill is consulted only for a
name the repository does not have, and when it cannot be had (tests/title_skill_pin.py: SkillUnavailable) the check stops with
that reason instead of counting the name as present.
Skipped: URLs, host-absolute paths (``/home/..``, ``~/..``) that do not go through ``/repo/``,
placeholders (``<x>.py``, ``*.py``, ``{x}.py``).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "config/doc_code_refs_baseline.v1.json"
# Documents under check: the step documents, the skills written for this repo, the agent entry file and docs/oss/**,
# the preserved sources of the public snapshot (a name the private tree lacks cannot exist in the public one).
# (.agent/skills names 23 repo files today and all exist, so folding them in costs nothing and the one rule
# covers every document an agent is sent to read.)
DOC_GLOBS = ("docs/pipeline/**/*.md", ".agent/skills/**/*.md", "AGENTS.md", "docs/oss/**/*.md")
# The packages of the new pipeline: every src/autoslice subdirectory that is a package.
NEW_PIPELINE_PARENT = "src/autoslice"

_BOUNDARY = r"(?<![\w./~*<>{}$%@-])"
_NAME = r"(?:[\w.~-]*/)*[\w.-]+"
FILE_RE = re.compile(_BOUNDARY + r"(" + _NAME + r"\.(?:py|sh|json))(?![\w/*<>{}-])")
TEST_RE = re.compile(_BOUNDARY + r"((?:[\w.-]*/)*test_[\w.-]*\.py)((?:::[\w\[\]\-.,]+)+)")
HOST_REPO_PREFIX = re.compile(r"^/(?:opt|home|Users)/[^\s]*?/repo/")


def pinned_skill_files(root: Path = ROOT) -> list[str]:
    """Files of the title-cover skill `root` pins; [] for a tree with no pin (a public snapshot, a fake tree)."""
    pin = root / "config" / "title_skill_source.json"
    if not pin.is_file():
        return []
    sys.path.insert(0, str(ROOT / "tests"))
    try:
        import title_skill_pin
    finally:
        sys.path.remove(str(ROOT / "tests"))
    return title_skill_pin.skill_files(pin)


def repo_files(root: Path = ROOT) -> list[str]:
    """Tracked + untracked-not-ignored files (what a CI checkout would hold); rglob without .git."""
    if (root / ".git").exists():
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z"],
            check=True, capture_output=True).stdout
        return sorted({n.decode() for n in out.split(b"\0") if n and (root / n.decode()).is_file()})
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts)


class Index:
    def __init__(self, files: list[str], root: Path = ROOT, skill_files=None):
        """`skill_files`: callable returning the pinned skill's files (toolkit-relative paths); default reads the pin of `root`
        (none there = no skill)."""
        self.root = root
        self._skill_files = skill_files or (lambda: pinned_skill_files(root))
        self._skill: tuple[set[str], set[str]] | None = None
        self.files = set(files)
        self.names = {f.rsplit("/", 1)[-1] for f in files}
        self.tops = {f.split("/", 1)[0] for f in files if "/" in f}
        self.suffixes: set[str] = set()
        for f in files:
            parts = f.split("/")
            for i in range(len(parts)):
                self.suffixes.add("/".join(parts[i:]))

    def skill(self) -> tuple[set[str], set[str]]:
        """(base names, path suffixes) of the pinned skill's files; read on first use."""
        if self._skill is None:
            files = self._skill_files()
            self._skill = ({f.rsplit("/", 1)[-1] for f in files},
                           {"/".join(f.split("/")[i:]) for f in files for i in range(f.count("/") + 1)})
        return self._skill

    def name_exists(self, name: str) -> bool:
        return name in self.names or name in self.skill()[0]

    def path_exists(self, rel: str) -> bool:
        return rel in self.suffixes or rel in self.skill()[1]

    def has_test(self, rel: str, name: str) -> bool:
        hits = [f for f in self.files if f == rel or f.endswith("/" + rel)]
        pattern = re.compile(r"^\s*(?:async\s+)?def\s+" + re.escape(name) + r"\b", re.M)
        return any(pattern.search((self.root / f).read_text(encoding="utf-8", errors="replace"))
                   for f in hits)


def _repo_relative(token: str) -> str | None:
    """Repo-relative form of a path token, or None when it points outside the repo (host paths)."""
    m = HOST_REPO_PREFIX.match(token)
    if m:
        return token[m.end():]
    if token.startswith(("/", "~")):
        return None
    while token.startswith(("./", "../")):
        token = token.split("/", 1)[1]
    return token


def mentioned(text: str) -> dict[str, str]:
    """Checkable names in one document: {name: kind}; kind in file/path/json/test."""
    found: dict[str, str] = {}
    scrubbed = re.sub(r"https?://\S+", " ", text)
    for m in TEST_RE.finditer(scrubbed):
        rel = _repo_relative(m.group(1))
        if rel is None:
            continue
        func = re.sub(r"\[.*", "", m.group(2).split("::")[-1])
        found[f"{rel}::{func}"] = "test"
    for m in FILE_RE.finditer(scrubbed):
        token = m.group(1)
        rel = _repo_relative(token)
        if rel is None:
            continue
        if "/" not in rel:
            if rel.endswith(".json"):
                continue                       # bare x.json: runtime artifact name
            found.setdefault(rel, "file")
        elif rel.endswith(".json"):
            found.setdefault(rel, "json")      # filtered by top-level directory at check time
        else:
            found.setdefault(rel, "path")
    # A bare name is covered by a path token with the same base name (it can only fail if the path does).
    paths = {n.rsplit("/", 1)[-1] for n, k in found.items() if k in ("path", "json")}
    return {n: k for n, k in found.items() if not (k == "file" and n in paths)}


def missing(names: dict[str, str], index: Index) -> list[str]:
    out = []
    for name, kind in names.items():
        if kind == "file":
            ok = index.name_exists(name)
        elif kind == "path":
            ok = index.path_exists(name)
        elif kind == "json":
            if name.split("/", 1)[0] not in index.tops:
                continue                       # state/x.json, subs/x.json: runtime artifact
            ok = index.path_exists(name)
        else:
            rel, _, func = name.partition("::")
            # A missing test file is already reported as its own path token.
            ok = not index.path_exists(rel) or index.has_test(rel, func)
        if not ok:
            out.append(name)
    return sorted(out)


def documents(root: Path = ROOT) -> list[str]:
    return sorted({p.relative_to(root).as_posix() for g in DOC_GLOBS for p in root.glob(g) if p.is_file()})


def current_missing(root: Path = ROOT, index: Index | None = None) -> dict[str, list[str]]:
    index = index or Index(repo_files(root), root)
    result = {}
    for doc in documents(root):
        gone = missing(mentioned((root / doc).read_text(encoding="utf-8")), index)
        if gone:
            result[doc] = gone
    return result


def compare(current: dict[str, list[str]], baseline: dict[str, list[str]],
            mention: dict[str, set[str]]) -> tuple[list[str], list[str]]:
    """(new missing names, stale baseline entries). Stale = no longer mentioned, or exists now."""
    added, stale = [], []
    for doc in sorted(set(current) | set(baseline)):
        now, was = set(current.get(doc, [])), set(baseline.get(doc, []))
        added += [f"{doc}: {n}" for n in sorted(now - was)]
        for n in sorted(was - now):
            why = "no longer mentioned" if n not in mention.get(doc, set()) else "exists now"
            stale.append(f"{doc}: {n} ({why})")
    return added, stale


def mention_sets(root: Path = ROOT) -> dict[str, set[str]]:
    return {d: set(mentioned((root / d).read_text(encoding="utf-8"))) for d in documents(root)}


def new_pipeline_packages(root: Path = ROOT) -> list[str]:
    base = root / NEW_PIPELINE_PARENT
    return sorted(p.name for p in base.iterdir() if (p / "__init__.py").is_file())


def table(root: Path = ROOT) -> str:
    index = Index(repo_files(root), root)
    pkgs = new_pipeline_packages(root)
    in_pkg = {f.rsplit("/", 1)[-1] for f in index.files
              if any(f.startswith(f"{NEW_PIPELINE_PARENT}/{p}/") for p in pkgs) and f.endswith(".py")}
    rows = ["| 文档 | 提到 | 不存在 | 其中属于新流水线各包 |", "|---|--:|--:|--:|"]
    tot = [0, 0, 0]
    for doc in documents(root):
        names = mentioned((root / doc).read_text(encoding="utf-8"))
        checked = [n for n, k in names.items() if not (k == "json" and n.split("/", 1)[0] not in index.tops)]
        gone = missing(names, index)
        pk = sum(1 for n in checked if n.rsplit("/", 1)[-1].split("::")[0] in in_pkg
                 or n.split("::")[0].rsplit("/", 1)[-1] in in_pkg)
        rows.append(f"| {doc} | {len(checked)} | {len(gone)} | {pk} |")
        tot = [tot[0] + len(checked), tot[1] + len(gone), tot[2] + pk]
    rows.append(f"| 合计 | {tot[0]} | {tot[1]} | {tot[2]} |")
    return "\n".join(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--table", action="store_true")
    ap.add_argument("--write-baseline", action="store_true")
    args = ap.parse_args()
    if args.table:
        print(f"新流水线包（{NEW_PIPELINE_PARENT} 下带 __init__.py 的目录）: {new_pipeline_packages()}")
        print(table())
    if args.write_baseline:
        BASELINE.write_text(json.dumps(
            {"schema_version": 1, "missing": current_missing()}, ensure_ascii=False, indent=1,
            sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {BASELINE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
