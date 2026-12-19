"""Repro (OCI3): a runtime-registry row whose authority receipt is gone makes every registry load fail; a `_trim`
successor then stops at step 7 with ONLINE_TAGS_UNREADABLE although its manuscript has no registry row at all, and the stop
note does not say which row/file is broken."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_published_revision import _successor

from src.autoslice import publication_registry as pr
from src.autoslice.manual_lane import revision_authority
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import title_history


def _broken_registry(tmp_path: Path, monkeypatch) -> Path:
    static = tmp_path / "static.json"
    static.write_text(json.dumps({"schema_version": pr.REGISTRY_SCHEMA, "entries": []}), encoding="utf-8")
    gone = tmp_path / "greentea-repair" / "upload" / "same-bv-repair-completed.json"      # never created = deleted by a cleanup
    recon = {"schema_version": "publication-reconciliation.v1", "status": "VERIFIED_SAME_BV",
             "candidate_id": "fm-20261202-other", "recording_date": "2026-12-02", "bvid": "BV1LUktzaEv9",
             "authority": {"path": str(gone), "sha256": "0" * 64, "bytes": 1661}}
    runtime = tmp_path / "runtime.json"
    runtime.write_text(json.dumps({"schema_version": "publication-reconciliation-registry.v1", "entries": [
        {"candidate_id": "fm-20261202-other", "recording_date": "2026-12-02", "status": "published",
         "bvid": "BV1LUktzaEv9", "publication_reconciliation": recon}]}), encoding="utf-8")
    monkeypatch.setattr(title_history, "load_publication_registry",
                        lambda: pr.load_publication_registry(static, runtime_path=runtime))
    return gone


def test_step_7_of_a_trim_successor_names_the_registry_row_and_file_that_cannot_be_read(tmp_path, monkeypatch):
    gone = _broken_registry(tmp_path, monkeypatch)
    ctx, _rec = _successor(tmp_path / "succ", monkeypatch, cid="clip_trim")
    out = si.step7_tags(ctx)
    assert not out.ok and out.reason == "ONLINE_TAGS_UNREADABLE"
    assert "fm-20261202-other" in out.note and str(gone) in out.note, out.note           # which row, which file
    assert "已发布稿件的后继片" not in out.note, out.note                                    # nothing was learnt about the manuscript


def test_a_plain_clip_never_reads_the_registry_at_step_7(tmp_path, monkeypatch):
    """The same broken registry does not touch a clip that is not a successor: this is why the sibling clip passed."""
    _broken_registry(tmp_path, monkeypatch)
    ctx, _rec = _successor(tmp_path / "plain", monkeypatch, cid="clip")
    assert revision_authority.online_tags(ctx) is None


def test_a_long_root_reader_stderr_still_shows_the_exception_that_stopped_step_7(tmp_path, monkeypatch):
    """The root reader's traceback is long; its last line names the row and the file first.  A 300-character tail kept
    only the end of that line, and the stop note's own cut (600) came before it."""
    from src.autoslice.manual_lane import step_io
    from src.autoslice.manual_lane.step_io import RemoteResult

    cause = ("ValueError: PUBLICATION_RUNTIME_REGISTRY_INVALID: fm-20261202-other: authority missing: /gone/upload/receipt.json"
             + " (also unreadable: " + ", ".join(f"/home/user/manual-work/lane/task/clips/c{i}/upload/receipt.json" for i in range(6)) + ")")
    assert len(cause) > 400                                                    # its start (row and file) is beyond a 300-character tail
    stderr = "".join(f'  File "/opt/x/frame{i}.py", line {i}, in call_{i}\n    raise_through_{i}()\n' for i in range(60)) + cause + "\n"
    assert len(stderr) > 3000

    def refuse(*_a, **_k):
        raise PermissionError("[Errno 13] Permission denied: '/root-only/reports/receipt.completed.json'")

    monkeypatch.setattr(title_history, "serve", refuse)                      # this process cannot read: the root boundary is asked
    monkeypatch.setattr(step_io, "_run_remote", lambda *_a, **_k: RemoteResult(1, "", stderr))
    ctx, _rec = _successor(tmp_path / "succ", monkeypatch, cid="clip_trim")
    out = si.step7_tags(ctx)
    assert not out.ok and out.reason == "ONLINE_TAGS_UNREADABLE"
    assert cause in out.note, out.note


@pytest.mark.parametrize("ask", [lambda ctx: title_history.published_status(ctx, "clip"),
                                 lambda ctx: title_history.published_row(ctx, "clip"),
                                 lambda ctx: title_history.used_packages(ctx, "clip")])
def test_every_registry_question_through_the_boundary_keeps_the_cause_of_a_long_stderr(tmp_path, monkeypatch, ask):
    """One reader behind every question of steps 6-10 (`_remote_read`): the cause survives for each of them, not only step 7's."""
    from src.autoslice.manual_lane import step_io
    from src.autoslice.manual_lane.step_io import RemoteResult

    cause = "ValueError: PUBLICATION_RUNTIME_REGISTRY_INVALID: fm-20261202-other: authority missing: /gone/receipt.json"
    stderr = "".join(f"  File frame{i}.py, line {i}\n    call_{i}()\n" for i in range(80)) + cause + "\n" + "tail line\n" * 40
    monkeypatch.setattr(step_io, "_run_remote", lambda *_a, **_k: RemoteResult(1, "", stderr))
    ctx, _rec = _successor(tmp_path / "succ", monkeypatch, cid="clip_trim")
    monkeypatch.setattr(title_history, "serve", lambda *_a: (_ for _ in ()).throw(PermissionError("[Errno 13] Permission denied: '/x'")))
    with pytest.raises(RuntimeError) as err:
        ask(ctx)
    assert cause in str(err.value)
