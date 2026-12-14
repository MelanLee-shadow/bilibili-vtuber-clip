"""A run writes only under the task root it was started on.  12-13 (h1213-nimade-evidence D1): a sandbox copy of a
production task, `run --until 2`, wrote cut/cut.mp4, snap logs, probe.json and steps/s2-*.sh into the PRODUCTION work
directory, because the copied state's clip.remote_dir was the production one.  Two layers, both on the ordinary path:
reading a copied state moves the clip's recorded work directory onto the run's own work root (layout.rebase_to_work_root);
a write target that still lies outside the run's roots is refused before anything is written (task_root.confine)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from src.autoslice.manual_lane import adapters, cli, published_retitle, replay_rescue_config  # noqa: F401 - imported before the patch (a lazy import inside it would freeze the fake)
from src.autoslice.manual_lane import layout as layout_mod
from src.autoslice.manual_lane.adapters import LocalRemote
from src.autoslice.manual_lane.layout import layout
from src.autoslice.manual_lane.state import ClipState

CID, DAY = "c1", "2026-12-07"


@pytest.fixture
def world(tmp_path, monkeypatch, real_production_root):
    """The production work root (an existing directory on this host) and the profile layout that names it."""
    prod = tmp_path / "manual-work"
    prod.mkdir()
    profile = tmp_path / "profile"
    profile.mkdir()
    doc = json.loads((Path(layout_mod.REPO_ROOT) / "profiles/lidousha/manual_lane.json").read_text(encoding="utf-8"))
    doc["work_root"] = str(prod)
    (profile / layout_mod.LAYOUT_FILE).write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.delenv("MANUAL_LANE_WORK_ROOT", raising=False)
    monkeypatch.setenv("MANUAL_LANE_ROOM_ID", "1")
    monkeypatch.setattr(layout_mod, "_profile_dir", lambda env: profile)
    layout_mod.layout.cache_clear()
    monkeypatch.setattr(adapters, "_LAYOUT", dataclasses.replace(adapters._LAYOUT, work_root=str(prod)))
    return prod


def _task_with_state(task: Path, remote_dir: str) -> None:
    (task / "state").mkdir(parents=True)
    clip = {"cid": CID, "recording_date": DAY, "remote_dir": remote_dir}
    ClipState.create(task / "state" / f"{CID}.json", clip=clip, session={})   # type: ignore[arg-type]


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _copy_of_production(world: Path, tmp_path: Path) -> tuple[Path, str]:
    """A production task whose clip has its work directory in production, and the copy of that task made elsewhere."""
    prod_remote = f"{world}/{DAY}/{CID}"
    production = world / "lane" / "task"
    _task_with_state(production, prod_remote)
    sandbox = tmp_path / "sandbox" / "task"
    sandbox.mkdir(parents=True)
    (sandbox / "state").mkdir()
    (sandbox / "state" / f"{CID}.json").write_bytes((production / "state" / f"{CID}.json").read_bytes())
    return sandbox, prod_remote


def test_a_copied_task_works_in_its_own_work_root_and_production_is_untouched(world, tmp_path):
    sandbox, prod_remote = _copy_of_production(world, tmp_path)
    before = _tree(world)
    assert cli.main(["status", "--task-dir", str(sandbox)]) == 0
    ctx = cli._ctx(sandbox, CID, on_media_host=True)                       # the ordinary construction of a run's context
    mine = f"{sandbox.resolve()}/.work-root/{DAY}/{CID}"
    assert ctx.remote_dir == mine and ctx.adapters.remote.scripts_dir == f"{mine}/steps"
    assert ctx.adapters.remote.run_script(name="s2-cut", body="true", timeout=30).rc == 0       # a real write, as step 2 does
    assert (Path(mine) / "steps" / "s2-cut.sh").is_file()
    assert _tree(world) == before                                            # old code: <production>/<day>/<cid>/steps/s2-cut.sh
    assert (sandbox / "state" / f"{CID}.json").read_text(encoding="utf-8").count(prod_remote) == 1   # the copy is read, not rewritten


def test_the_copy_of_a_copy_follows_the_newest_root(world, tmp_path):
    first, _ = _copy_of_production(world, tmp_path)
    assert cli.main(["status", "--task-dir", str(first)]) == 0
    state = ClipState.load(first / "state" / f"{CID}.json")
    state.save()                                                             # the first sandbox's own record: <first>/.work-root/...
    second = tmp_path / "second" / "task"
    (second / "state").mkdir(parents=True)
    (second / "state" / f"{CID}.json").write_bytes((first / "state" / f"{CID}.json").read_bytes())
    layout_mod.unbind_task_work_root()
    assert cli.main(["status", "--task-dir", str(second)]) == 0
    assert ClipState.load(second / "state" / f"{CID}.json").data["clip"]["remote_dir"] == f"{second.resolve()}/.work-root/{DAY}/{CID}"


def test_a_production_task_is_unchanged(world):
    production = world / "lane" / "task"
    _task_with_state(production, f"{world}/{DAY}/{CID}")
    assert cli.main(["status", "--task-dir", str(production)]) == 0
    ctx = cli._ctx(production, CID, on_media_host=True)
    assert ctx.remote_dir == f"{world}/{DAY}/{CID}" and ctx.adapters.remote.scripts_dir == f"{world}/{DAY}/{CID}/steps"


def test_a_recorded_path_the_rebase_cannot_place_is_refused_before_anything_is_written(world, tmp_path, capsys):
    """An absolute work directory in neither the production root nor a task work root (a hand-edited state): the run
    stops, nonzero, naming the target; the directory is not created."""
    elsewhere = tmp_path / "elsewhere" / DAY / CID
    sandbox = tmp_path / "sandbox" / "task"
    _task_with_state(sandbox, str(elsewhere))
    assert cli.main(["run", "--task-dir", str(sandbox), "--cid", CID, "--until", "2", "--on-media-host"]) == 2
    assert "WRITE_OUTSIDE_TASK_ROOT" in capsys.readouterr().out
    assert not elsewhere.exists() and not (tmp_path / "elsewhere").exists()


def test_the_write_primitives_refuse_a_target_outside_the_task_root(world, tmp_path):
    from src.autoslice.manual_lane.task_root import WriteOutsideTaskRoot

    sandbox = tmp_path / "sandbox" / "task"
    sandbox.mkdir(parents=True)
    assert cli.main(["status", "--task-dir", str(sandbox)]) == 0
    source = tmp_path / "payload"
    source.write_text("x", encoding="utf-8")
    inside = LocalRemote(scripts_dir=f"{sandbox.resolve()}/.work-root/{DAY}/{CID}/steps")
    inside.put(source, f"{sandbox.resolve()}/.work-root/{DAY}/{CID}/tools/payload")
    with pytest.raises(WriteOutsideTaskRoot):
        inside.put(source, f"{world}/{DAY}/{CID}/tools/payload")
    with pytest.raises(WriteOutsideTaskRoot):
        LocalRemote(scripts_dir=f"{world}/{DAY}/{CID}/steps")
    with pytest.raises(WriteOutsideTaskRoot):
        LocalRemote(scripts_dir=f"{sandbox.resolve()}/../other/steps")        # `..` does not walk out of the root
    plan = world / DAY / CID / "upload" / "retitle-x"
    plan.mkdir(parents=True)
    with pytest.raises(WriteOutsideTaskRoot):
        published_retitle._drop_unsent({"plan_dir": str(plan)})
    assert plan.is_dir()                                                      # a copied record never removes production's plan
    assert not (world / DAY / CID / "tools").exists()
