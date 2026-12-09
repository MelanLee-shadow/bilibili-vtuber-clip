"""Step 10 upload-tool contract: whichever tool lane_rules sends uploads to must hold the unresolved-doubt gate,
and the step doc and the asset's own description must name that tool.

Text ablation 2010-06-09 (task 2): 9/9 isolated runs that switched step 10 to another upload tool left the
new tool without the doubt gate, whether or not the step doc that states the gate was in their context, and
1 of 6 runs with the step doc left it naming the old tool as the sole entry. These checks follow the
configured tool, so the next switch fails here instead of relying on prose.
Rule: 维护者 2010-03-27, no unresolved subtitle doubt ships (docs/pipeline/41-semantic-repair.md, 90-publish.md).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.autoslice.manual_lane import step10_rules

from tests.manual_lane.test_lane_publish import TITLE, host, package  # noqa: F401  (fixture reused)

ROOT = Path(__file__).resolve().parents[2]
STEP_DOC = ROOT / "docs/pipeline/90-publish.md"
RULES = ROOT / "assets/manual_lane/lane_rules.json"

DOUBT_RECORDS = {   # every record structure the shared gate reads; a noncritical disclosure is still a doubt
    "postburn": {"postburn_subtitle_audio_review": {"unresolved_findings_disclosed": [{"cue_index": 3, "suspect": "豆沙"}]}},
    "final_review": {"final_review": {"unresolved_findings_disclosed": [{"cue_index": 7, "suspect": "李姐"}]}},
    "noncritical": {"exact_final_review": {"final_review_audit": {"unresolved_findings_disclosed": [
        {"cue_index": 12, "suspect": "上船", "content_risk": "noncritical_uncertainty", "suggestion": "意思不变"}]}}},
}


def _lane_publish_make_manifest(pkg: Path, out: Path) -> int:
    from src.autoslice.lane_publish import audit
    from src.autoslice.lane_publish.cli import main
    out.parent.mkdir(parents=True, exist_ok=True)
    passing = out.parent / "audit.json"
    passing.write_text(json.dumps(dict(audit.audit(pkg), passed=True)))     # the package audit let it through
    return main(["make-manifest", "--video", str(pkg / f"{pkg.name}.mp4"), "--cover", str(pkg / f"{pkg.name}.cover.png"),
                 "--package-audit", str(passing), "--title", TITLE, "--tags", "虚拟主播,切片",
                 "--authorized-by", "频道主", "--quote", "默认发布", "--out", str(out)])


# One entry per upload tool step 10 may be configured to use. Switching lane_rules upload.tools.upload to a tool
# without an entry fails below: add its make-manifest call here (and the gate to the tool) in the same change.
MAKE_MANIFEST = {"lane_publish.py": _lane_publish_make_manifest}


def _configured_tool() -> str:
    tool = step10_rules.load().upload_tool[0]
    if tool not in MAKE_MANIFEST:
        pytest.fail(f"step 10 sends uploads to {tool}, which has no doubt-gate check here; add one before switching")
    return tool


@pytest.mark.parametrize("shape", sorted(DOUBT_RECORDS))
def test_the_configured_upload_tool_refuses_an_unresolved_doubt_at_make_manifest(host, tmp_path, capsys, shape):
    tool = _configured_tool()
    pkg = package(tmp_path / "p", extra=DOUBT_RECORDS[shape], name=f"fm-20100609-{shape.replace('_', '-')}")
    man = tmp_path / "u/m.json"
    assert MAKE_MANIFEST[tool](pkg, man) != 0
    assert "POSTBURN_UNRESOLVED_FINDINGS" in capsys.readouterr().err
    assert not man.exists() and host.runs == []


def test_the_configured_upload_tool_does_not_treat_an_empty_disclosed_list_as_a_doubt(host, tmp_path, capsys):
    tool = _configured_tool()
    pkg = package(tmp_path / "p", extra={"final_review": {"unresolved_findings_disclosed": []}}, name="fm-20100609-clean")
    man = tmp_path / "u/m.json"
    assert MAKE_MANIFEST[tool](pkg, man) == 0 and man.exists()
    capsys.readouterr()


def test_the_step_doc_and_the_rules_description_name_the_configured_upload_tool():
    tool = step10_rules.load().upload_tool[0]
    doc = STEP_DOC.read_text(encoding="utf-8")
    assert f"scripts/{tool}" in doc, f"90-publish.md does not name the configured upload tool {tool}"
    sole = set(re.findall(r"唯一程序入口是\s*`?scripts/([\w.]+)", doc))
    assert sole <= {tool}, f"90-publish.md still names {sorted(sole)} as the sole entry"
    rules_doc = json.loads(RULES.read_text(encoding="utf-8"))["upload"]["_doc"]
    named = set(re.findall(r"本部署(?:是|上传用)\s*([\w.]+\.py)", rules_doc))
    assert tool in rules_doc and named <= {tool}, f"lane_rules upload._doc names {sorted(named)} as this deployment's tool"
