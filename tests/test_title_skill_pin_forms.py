"""The three forms the pinned title-cover skill can come in (tests/title_skill_pin.py): the toolkit repository, the installed
directory the deploy and the CI runners hand over (AGENT_TOOLKIT_ROOT=<run>, <run>/skills -> title-skills/<pin>, SOURCE.json
saying which commit), and nothing.  An installed copy of the pinned commit must be used, not skipped: it is not a git repository."""
import json
import subprocess

import pytest

import title_skill_pin as pin

COMMIT = "a" * 40


def _install(toolkit, commit, *, skill_md=True):
    skill = toolkit / pin.SKILL_DIR
    (skill / "scripts").mkdir(parents=True)
    (skill / "SOURCE.json").write_text(json.dumps({"schema_version": "title-skill-source.v1", "commit": commit, "files": {}}))
    if skill_md:
        (skill / "SKILL.md").write_text("skill")
    return skill


@pytest.fixture
def pinned(monkeypatch, tmp_path):
    """A tree that pins COMMIT.  The test makes its own pin file: session_scripts() leaves the profile's own scripts when the tree
    carries none (the public snapshot does not ship config/title_skill_source.json), so a test of the pinned forms must not
    inherit whether the tree it runs in happens to have the file."""
    pin_file = tmp_path / "pin" / "title_skill_source.json"
    pin_file.parent.mkdir()
    pin_file.write_text(json.dumps({"agent_toolkit_commit": COMMIT}))
    monkeypatch.setattr(pin, "PIN_FILE", pin_file)


def test_an_installed_copy_of_the_pinned_commit_is_used_in_place(tmp_path, monkeypatch, pinned):
    toolkit = tmp_path / "run"
    skill = _install(toolkit, COMMIT)
    monkeypatch.setenv(pin.TOOLKIT_ENV, str(toolkit))
    assert pin.materialize(tmp_path / "session") == skill
    scripts, why = pin.session_scripts(tmp_path / "session")
    assert scripts == skill / "scripts" and why == ""


def test_an_installed_copy_of_another_commit_is_unavailable_and_names_both(tmp_path, monkeypatch, pinned):
    other = "b" * 40
    toolkit = tmp_path / "run"
    _install(toolkit, other)
    monkeypatch.setenv(pin.TOOLKIT_ENV, str(toolkit))
    with pytest.raises(pin.SkillUnavailable) as exc:
        pin.materialize(tmp_path / "session")
    assert COMMIT in str(exc.value) and other in str(exc.value)
    scripts, why = pin.session_scripts(tmp_path / "session")
    assert COMMIT in why and other in why and not scripts.exists()


def test_an_installed_copy_without_a_readable_commit_is_unavailable(tmp_path, monkeypatch, pinned):
    toolkit = tmp_path / "run"
    skill = _install(toolkit, COMMIT)
    (skill / "SOURCE.json").write_text("not json")
    monkeypatch.setenv(pin.TOOLKIT_ENV, str(toolkit))
    with pytest.raises(pin.SkillUnavailable, match=COMMIT):
        pin.materialize(tmp_path / "session")


def test_a_git_repository_toolkit_is_materialised_from_the_pinned_commit(tmp_path, monkeypatch):
    repo = tmp_path / "toolkit"
    (repo / pin.SKILL_DIR / "scripts").mkdir(parents=True)
    (repo / pin.SKILL_DIR / "SKILL.md").write_text("skill")
    (repo / pin.SKILL_DIR / "scripts" / "render_cover.py").write_text("x = 1\n")
    env = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", "."], [*env, "commit", "-q", "-m", "s"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    monkeypatch.setattr(pin, "pinned_commit", lambda: commit)
    monkeypatch.setenv(pin.TOOLKIT_ENV, str(repo))
    skill = pin.materialize(tmp_path / "session")
    assert skill == tmp_path / "session" / pin.SKILL_DIR
    assert (skill / "scripts" / "render_cover.py").read_text() == "x = 1\n"


def test_no_toolkit_is_unavailable_with_the_reason(tmp_path, monkeypatch, pinned):
    monkeypatch.setenv(pin.TOOLKIT_ENV, str(tmp_path / "absent"))
    with pytest.raises(pin.SkillUnavailable, match=COMMIT[:12]):
        pin.materialize(tmp_path / "session")


def test_a_tree_that_pins_nothing_keeps_the_profiles_own_scripts(tmp_path, monkeypatch):
    monkeypatch.setattr(pin, "PIN_FILE", tmp_path / "absent.json")
    assert pin.session_scripts(tmp_path / "session") == (None, "")
