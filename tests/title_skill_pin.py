"""Where the title-cover skill is, for a test: the one definition (standard library only; conftest.py uses it at import).

The relation: production resolves the skill by the deployment layout -- the profile's `cover_skill_scripts`, relative to
the running code version (`<version>/skills/lidousha-title-cover/scripts`, installed by scripts/deploy_oci3_title_skill.py).
A development tree has no such directory beside it, and a person's own skill folders (~/.claude/skills, the toolkit's
working tree) are whatever they happen to hold today.  A test therefore never looks for the skill beside the worktree or in
a global folder: the root conftest.py materialises the skill at the commit config/title_skill_source.json pins -- the commit the
deploy installs -- from the agent-toolkit repository into the session's temporary root and points
MANUAL_LANE_COVER_SKILL_SCRIPTS (layout.py: the environment overrides the profile) at it.  Tests read it through
`layout().cover_skill_scripts` (step6_cover.COVER_RENDERER), or `skill_root()` for the skill's other files.

The agent-toolkit repository is found at AGENT_TOOLKIT_ROOT, default ~/Project/agent-toolkit; this module is the only place
that says so.  Without it (or without the pinned commit in it) the skill is unavailable: a test that needs it is reported
as skipped with the reason (conftest.py, pytest_runtest_makereport), never as a FileNotFoundError.
"""
import io
import json
import os
import subprocess
import tarfile
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[1]
PIN_FILE = REPO / "config" / "title_skill_source.json"
TOOLKIT_ENV = "AGENT_TOOLKIT_ROOT"
DEFAULT_TOOLKIT = "~/Project/agent-toolkit"
SKILL_DIR = "skills/lidousha-title-cover"      # in the toolkit repository, and under the materialised root
UNAVAILABLE_DIR = "title-skill-unavailable"    # the root of the configured location when the skill cannot be had: it never exists


class SkillUnavailable(Exception):
    """The pinned skill cannot be had on this machine; the message says why."""


def toolkit_root() -> Path:
    return Path(os.environ.get(TOOLKIT_ENV, DEFAULT_TOOLKIT)).expanduser()


def pinned_commit(pin_file: Path | None = None) -> str:
    pin_file = pin_file or PIN_FILE
    commit = str(json.loads(pin_file.read_text(encoding="utf-8"))["agent_toolkit_commit"])
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        raise ValueError(f"{pin_file}: agent_toolkit_commit must be a full commit SHA")
    return commit


def installed_skill(toolkit: Path, commit: str) -> Path | None:
    """The skill as the deploy installs it (scripts/deploy_oci3_title_skill.py): `toolkit`/skills/lidousha-title-cover carrying a
    SOURCE.json whose `commit` is the pinned one -- the form the CI runners hand over (AGENT_TOOLKIT_ROOT=<run>, <run>/skills ->
    title-skills/<pin>), which is not a git repository.  None when `toolkit` holds no such installation; SkillUnavailable when
    it holds another commit's."""
    installed = toolkit / SKILL_DIR
    source = installed / "SOURCE.json"
    if not source.is_file():
        return None
    try:
        found = json.loads(source.read_text(encoding="utf-8")).get("commit")
    except (OSError, ValueError, AttributeError):
        found = None
    if found != commit:
        raise SkillUnavailable(
            f"the installed title-cover skill at {installed} is not the pinned one: config/title_skill_source.json pins "
            f"{commit}, its SOURCE.json says {found}")
    if not (installed / "SKILL.md").is_file():
        raise SkillUnavailable(f"the installed title-cover skill at {installed} has no SKILL.md")
    return installed


def skill_files(pin_file: Path | None = None) -> list[str]:
    """The pinned skill's files, as paths relative to the toolkit root (`skills/lidousha-title-cover/scripts/face_zones.py`), in either
    form the skill comes in (installed_skill, or the commit in the toolkit repository: git ls-tree, nothing is extracted).  `pin_file`
    is the pin of the tree asked about (default: this tree's).  SkillUnavailable, with the reason, when the pinned skill is not here."""
    toolkit, commit = toolkit_root(), pinned_commit(pin_file)
    installed = installed_skill(toolkit, commit)
    if installed is not None:
        return sorted(p.relative_to(toolkit).as_posix() for p in installed.rglob("*") if p.is_file())
    done = subprocess.run(["git", "-C", str(toolkit), "ls-tree", "-r", "--name-only", commit, SKILL_DIR], capture_output=True)
    if done.returncode or not done.stdout.strip():
        raise SkillUnavailable(
            f"the title-cover skill at commit {commit[:12]} (config/title_skill_source.json) is not available: no such commit "
            f"in the agent-toolkit repository {toolkit} (set {TOOLKIT_ENV}): {done.stderr.decode(errors='replace').strip()[:200]}")
    return sorted(done.stdout.decode().splitlines())


def materialize(root: Path) -> Path:
    """The pinned skill's files under `root`/skills/lidousha-title-cover (reused when already there); that directory.  An
    installed copy of the pinned commit under the toolkit root (installed_skill) is used in place, nothing is copied."""
    skill = root / SKILL_DIR
    if (skill / "SKILL.md").is_file():
        return skill
    toolkit, commit = toolkit_root(), pinned_commit()
    installed = installed_skill(toolkit, commit)
    if installed is not None:
        return installed
    done = subprocess.run(["git", "-C", str(toolkit), "archive", "--format=tar", commit, SKILL_DIR], capture_output=True)
    if done.returncode:
        raise SkillUnavailable(
            f"the title-cover skill at commit {commit[:12]} (config/title_skill_source.json) is not available: no such commit "
            f"in the agent-toolkit repository {toolkit} (set {TOOLKIT_ENV}): {done.stderr.decode(errors='replace').strip()[:200]}")
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as tar:
        for member in tar.getmembers():
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
                raise ValueError(f"unsafe member in the skill archive: {member.name}")
            target = root.joinpath(*path.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tar.extractfile(member).read())
                target.chmod(0o644)
    return skill


def session_scripts(root: Path) -> tuple[Path | None, str]:
    """(the scripts directory this test session configures, why the skill is unavailable or "").  None = leave the profile's
    own: a tree that carries no pin (the public snapshot ships the skill inside the tree)."""
    if not PIN_FILE.is_file():
        return None, ""
    try:
        return materialize(root) / "scripts", ""
    except SkillUnavailable as exc:
        return root / UNAVAILABLE_DIR / SKILL_DIR / "scripts", str(exc)    # still named after the skill (cover_skill_name)


def scripts_dir() -> Path:
    """The skill's scripts directory as the lane resolves it (layout().cover_skill_scripts): what this session configured."""
    from src.autoslice.manual_lane.layout import layout

    return layout().cover_skill_scripts


def skill_module(name: str):
    """One of the skill's own modules (face_zones, cover_blocks) loaded by path, or the test is skipped when the skill is not here."""
    import importlib.util

    import pytest

    path = scripts_dir() / f"{name}.py"
    if not path.is_file():
        pytest.skip(f"the pinned title-cover skill has no {name}.py here: {path}")
    spec = importlib.util.spec_from_file_location(f"skill_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def skill_root() -> Path:
    """The skill's own directory (SKILL.md, references/, scripts/) as this session configured it."""
    return scripts_dir().parent


def require_skill_root() -> Path:
    """skill_root(), or the test is skipped (with the reason) when the pinned skill is not available on this machine."""
    import pytest

    root = skill_root()
    if not (root / "SKILL.md").is_file():
        pytest.skip(f"the pinned title-cover skill is not available here: {root} "
                    f"(commit in config/title_skill_source.json from the agent-toolkit repository {toolkit_root()}; set {TOOLKIT_ENV})")
    return root
