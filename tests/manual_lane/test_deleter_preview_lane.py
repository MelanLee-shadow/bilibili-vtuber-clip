"""scripts/deleter_preview.lane_entries reads what the lane's real `auto_run --dry-run` prints (the preview's view of the lane reclaim)."""
import json

import pytest
from scripts import deleter_preview as dp
from src.autoslice.manual_lane import auto_run as ar
from test_reclaim_dry_run import LATER, fixture, listed


def test_lane_entries_are_exactly_the_files_of_the_real_dry_run_report(tmp_path, monkeypatch):
    _work, task, _base, _registry = fixture(tmp_path, monkeypatch)
    report = ar.reclaim_dry_run(task, now=LATER)
    entries = dp.lane_entries(json.dumps(report, ensure_ascii=False, indent=2))
    assert listed(report) and {entry.path for entry in entries} == listed(report)
    assert sum(entry.bytes for entry in entries) == report["total_bytes"]
    assert {entry.group for entry in entries} >= {*report["by_clip"]} and {entry.reason for entry in entries} >= {"intermediates", "final"}


def test_a_reclaim_that_could_not_be_listed_is_an_error_not_an_empty_list():
    report = {"schema": "manual-lane.reclaim-dry-run.v1", "by_day": {}, "by_clip": {"c1": [{"cid": "c1", "what": "intermediates", "status": "FAILED", "detail": "rc=1"}]}}
    with pytest.raises(ValueError, match="could not be listed"):
        dp.lane_entries(json.dumps(report))
    with pytest.raises(ValueError, match="not a lane reclaim dry-run"):
        dp.lane_entries(json.dumps({"status": "REFUSED"}))
