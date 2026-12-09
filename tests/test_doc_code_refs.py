"""Names that step documents mention must exist in the repo; the baseline may only shrink (U683)."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
import doc_code_refs as refs
import title_skill_pin

SKILL_COMMIT = "b" * 40


def _repo(tmp_path, doc_text, tests="def test_ok():\n    pass\n"):
    for rel, text in {
        "src/autoslice/real_mod.py": "",
        "scripts/run_it.sh": "",
        "config/real.v1.json": "{}",
        "tests/test_real.py": tests,
        "docs/pipeline/10-step.md": doc_text,
    }.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _compare(root, baseline):
    return refs.compare(refs.current_missing(root), baseline, refs.mention_sets(root))


def test_repo_docs_match_baseline():
    baseline = json.loads(refs.BASELINE.read_text(encoding="utf-8"))["missing"]
    added, stale = refs.compare(refs.current_missing(), baseline, refs.mention_sets())
    assert not added, ("A document names a file or test that does not exist; fix the document, do not "
                       "grow config/doc_code_refs_baseline.v1.json:\n" + "\n".join(added))
    assert not stale, ("Baseline entries that are fixed or gone; delete them from "
                       "config/doc_code_refs_baseline.v1.json:\n" + "\n".join(stale))


def test_existing_names_are_green(tmp_path):
    root = _repo(tmp_path, "See `real_mod.py`, `src/autoslice/real_mod.py`, [r](../../scripts/run_it.sh), "
                           "`config/real.v1.json` and `tests/test_real.py::test_ok[case-1]`.")
    assert refs.current_missing(root) == {}


def test_new_missing_name_is_red(tmp_path):
    root = _repo(tmp_path, "Calls `real_mod.py` and `ghost_module.py`.")
    added, stale = _compare(root, {})
    assert added == ["docs/pipeline/10-step.md: ghost_module.py"] and not stale


def test_public_source_documents_under_docs_oss_are_checked(tmp_path):
    """docs/oss/** holds the preserved public documents; a name the private tree no longer has is red there too."""
    root = _repo(tmp_path, "Only `real_mod.py`.")
    public = root / "docs/oss/docs/pipeline/10-step.md"
    public.parent.mkdir(parents=True)
    public.write_text("Uses `real_mod.py`, `scripts/run_it.sh` and `ghost_module.py`.", encoding="utf-8")
    added, stale = _compare(root, {})
    assert added == ["docs/oss/docs/pipeline/10-step.md: ghost_module.py"] and not stale


def test_missing_path_and_missing_test_are_red(tmp_path):
    root = _repo(tmp_path, "`src/autoslice/ghost.py`, `tests/test_real.py::test_gone`, "
                           "`tests/test_nofile.py::test_x`.")
    added, _ = _compare(root, {})
    assert sorted(added) == [
        "docs/pipeline/10-step.md: src/autoslice/ghost.py",
        "docs/pipeline/10-step.md: tests/test_nofile.py",
        "docs/pipeline/10-step.md: tests/test_real.py::test_gone",
    ]


def test_baseline_entry_no_longer_mentioned_is_red(tmp_path):
    root = _repo(tmp_path, "Only `real_mod.py` now.")
    added, stale = _compare(root, {"docs/pipeline/10-step.md": ["ghost_module.py"]})
    assert not added and stale == ["docs/pipeline/10-step.md: ghost_module.py (no longer mentioned)"]


def test_baseline_entry_that_exists_now_is_red(tmp_path):
    root = _repo(tmp_path, "Mentions `real_mod.py` again.")
    added, stale = _compare(root, {"docs/pipeline/10-step.md": ["real_mod.py"]})
    assert not added and stale == ["docs/pipeline/10-step.md: real_mod.py (exists now)"]


def test_baselined_missing_name_is_green(tmp_path):
    root = _repo(tmp_path, "Mentions `ghost_module.py`.")
    assert _compare(root, {"docs/pipeline/10-step.md": ["ghost_module.py"]}) == ([], [])


def test_runtime_and_placeholder_names_are_not_code_names(tmp_path):
    root = _repo(tmp_path, "Writes `selection.json`, `state/run.json`, `/opt/bilive/autoslice/state/x.py`, "
                           "`~/x/y.py`, `<name>.py`, `*_test.py`, https://example.com/a/b.py, "
                           "`/opt/bilive/autoslice/repo/src/autoslice/real_mod.py`.")
    assert refs.current_missing(root) == {}


def test_new_pipeline_packages_are_the_package_directories_of_a_tree(tmp_path):
    """The rule, on a tree made here: a subdirectory with __init__.py is a package, sorted; a plain directory and a file are not."""
    base = tmp_path / refs.NEW_PIPELINE_PARENT
    for name in ("zeta", "alpha", "models"):
        (base / name).mkdir(parents=True)
        (base / name / "__init__.py").write_text("")
    (base / "plain_dir").mkdir()
    (base / "plain_dir" / "x.py").write_text("")
    (base / "loose.py").write_text("")
    assert refs.new_pipeline_packages(tmp_path) == ["alpha", "models", "zeta"]


@pytest.fixture
def pinned_skill(tmp_path, monkeypatch):
    """A tree pinning SKILL_COMMIT, and the skill installed in the form the deploy hands over (title_skill_pin.installed_skill)."""
    toolkit = tmp_path / "toolkit"
    skill = toolkit / title_skill_pin.SKILL_DIR
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text("skill")
    (skill / "SOURCE.json").write_text(json.dumps({"commit": SKILL_COMMIT}))
    (skill / "scripts" / "face_zones.py").write_text("")
    monkeypatch.setenv(title_skill_pin.TOOLKIT_ENV, str(toolkit))
    root = _repo(tmp_path / "tree", "Uses `face_zones.py` and `scripts/face_zones.py`.")
    (root / "config" / "title_skill_source.json").write_text(json.dumps({"agent_toolkit_commit": SKILL_COMMIT}))
    return root


def test_a_file_of_the_pinned_skill_exists(pinned_skill):
    assert refs.current_missing(pinned_skill) == {}


def test_a_name_in_neither_the_repo_nor_the_pinned_skill_is_red(pinned_skill):
    (pinned_skill / "docs/pipeline/10-step.md").write_text("`face_zones.py`, `scripts/face_zones.py`, `ghost_zones.py`.")
    assert refs.current_missing(pinned_skill) == {"docs/pipeline/10-step.md": ["ghost_zones.py"]}


def test_an_unavailable_skill_is_an_error_not_a_pass(pinned_skill, monkeypatch, tmp_path):
    empty = tmp_path / "empty-toolkit"
    empty.mkdir()
    monkeypatch.setenv(title_skill_pin.TOOLKIT_ENV, str(empty))
    with pytest.raises(title_skill_pin.SkillUnavailable, match="not available"):
        refs.current_missing(pinned_skill)


def test_the_skill_is_not_read_when_the_repo_has_every_name(pinned_skill, monkeypatch, tmp_path):
    (pinned_skill / "docs/pipeline/10-step.md").write_text("Only `real_mod.py`.")
    monkeypatch.setenv(title_skill_pin.TOOLKIT_ENV, str(tmp_path / "nowhere"))
    assert refs.current_missing(pinned_skill) == {}
