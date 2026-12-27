"""End-to-end offline rehearsal of the finished-media review lane on the synthetic clip (fmr_support.py).

Providers are recorded answers only.  The judgement is a mechanical rehearsal
fixture, so these tests prove the machinery, not a review conclusion.
"""

import json

import pytest

import fmr_support as fs


@pytest.fixture(scope="module")
def sealed(tmp_path_factory):
    root, cid = fs.build_checked_package(tmp_path_factory.mktemp("fmr-e2e"))
    receipt = fs.attest_and_seal(root, cid)
    return root, cid, receipt


def test_every_automatic_check_passes_on_clip1(sealed):
    root, _, _ = sealed
    auto = json.loads((root / "evidence/auto-checks.json").read_text(encoding="utf-8"))
    status = {row["id"]: row["status"] for row in auto["checks"]}
    assert {k: v for k, v in status.items() if v not in {"PASS"}} == {"A13": "SKIPPED_UNAVAILABLE"}


def test_receipt_passes_and_lane_audit_accepts(sealed):
    from src.autoslice.lane_publish import audit as lane_audit

    root, _, receipt = sealed
    assert receipt["verdict"] == "PASS"
    audit = lane_audit.audit(root)
    assert audit["passed"] is True and audit["blocking_issue_count"] == 0, audit["issues"]
    assert "receipt" in audit["audited_inputs"]          # the audit read the review receipt, bound by the seal


def test_the_lane_upload_tools_own_audit_accepts_the_sealed_package_and_refuses_a_changed_one(sealed, tmp_path):
    from src.autoslice.finished_media_review.common import file_sha
    from src.autoslice.lane_publish import audit as lane_audit

    root, cid, _ = sealed
    result = lane_audit.audit(root)
    assert result["passed"] is True and result["blocking_issue_count"] == 0, result["issues"]
    work = fs.clone_package(root, tmp_path / "out" / "2026-10-30" / root.name)
    assert lane_audit.audit(work)["passed"] is True
    receipt = work / f"{cid}.finished-media-review.json"
    doc = json.loads(receipt.read_text(encoding="utf-8"))
    doc["reviewer"] = dict(doc["reviewer"], id=doc["maker"]["id"])          # the maker signs off its own package
    fs.replace_bytes(receipt, json.dumps(doc, ensure_ascii=False).encode("utf-8"))
    seal = work / "review_manifest.json"
    sealed_doc = json.loads(seal.read_text(encoding="utf-8"))
    sealed_doc["items"][0]["receipt_sha256"] = file_sha(receipt)             # and re-seals it by hand
    fs.replace_bytes(seal, json.dumps(sealed_doc, ensure_ascii=False).encode("utf-8"))
    refused = lane_audit.audit(work)
    assert refused["passed"] is False and any("FMR_REVIEWER_IS_MAKER" in i for i in refused["issues"]), refused["issues"]


def _lane_manifest(work, cid, audit_path, out, *extra):
    """The lane upload tool's make-manifest on a sealed package of the lane: (return code, the manifest's words)."""
    from src.autoslice.lane_publish.cli import main

    title = (work / f"{cid}.title.txt").read_text(encoding="utf-8").strip()
    argv = ["make-manifest", "--video", str(work / f"{cid}.mp4"), "--cover", str(work / f"{cid}.cover.png"),
            "--package-audit", str(audit_path), "--title", title, "--authorized-by", "测试", "--quote",
            "频道授权：审查通过的切片直接上传；未通过流水线审查的改到通过再上传。", "--out", str(out), *extra]
    return main(argv)


@pytest.fixture
def lane_season(monkeypatch):
    """The channel's collection comes from the profile on a real host; the rehearsal gives it as test_lane_publish does."""
    from src.autoslice.lane_publish import manifest

    monkeypatch.setattr(manifest, "_season", lambda: {"lane": "talk", "season_title": "测试合集", "season_id": 11,
                                                      "section_id": 22, "source": "profile:test"})


def _record_tags(work, cid) -> str:
    record = json.loads((work / f"{cid}.record.json").read_text(encoding="utf-8"))
    return ",".join(record["upload_tags"]["final_tags"])


def test_make_manifest_and_verify_carry_the_packages_description_with_its_extra(sealed, tmp_path, capsys, lane_season):
    from src.autoslice.lane_publish import audit as lane_audit
    from src.autoslice.lane_publish.cli import main
    from src.autoslice.upload_description import PROJECT_ATTRIBUTION_LINE, description_for_title

    root, cid, _ = sealed
    work = fs.clone_package(root, tmp_path / "out" / "2026-10-30" / root.name)
    audit_path = work / "package_audit.json"
    audit_path.write_text(json.dumps(lane_audit.audit(work)), encoding="utf-8")
    manifest = work / "m.upload_manifest.json"
    rc = _lane_manifest(work, cid, audit_path, manifest, "--tags", _record_tags(work, cid))
    assert rc == 0, capsys.readouterr().err
    data = json.loads(manifest.read_text(encoding="utf-8"))
    # the lane posts the description file the package was sealed with
    assert data["description"] == (work / f"{cid}.description.txt").read_text(encoding="utf-8").strip()
    assert data["package_attestation"]["review_manifest"]["path"] == str(work / "review_manifest.json")
    assert main(["verify", "--manifest", str(manifest)]) == 0
    # The description definition the package's description is written from (the A9 check recomputes it with the extra).
    submission = description_for_title((work / f"{cid}.title.txt").read_text(encoding="utf-8").strip(),
                                       submission=True, extra=fs.EXTRA)
    assert submission.endswith("\n" + fs.EXTRA + "\n\n" + PROJECT_ATTRIBUTION_LINE)
    # a file the manifest binds that changed afterwards is refused by verify
    video = work / f"{cid}.mp4"
    fs.replace_bytes(video, video.read_bytes() + b"\0")
    capsys.readouterr()
    assert main(["verify", "--manifest", str(manifest)]) != 0


def test_without_extra_make_manifest_and_verify_take_the_packages_description(tmp_path, capsys, lane_season):
    from src.autoslice.lane_publish import audit as lane_audit
    from src.autoslice.lane_publish.cli import main

    root, cid = fs.build_checked_package(tmp_path / "noextra", extra=None)
    fs.attest_and_seal(root, cid)
    audit_path = tmp_path / "audit.json"
    audit_path.write_text(json.dumps(lane_audit.audit(root)), encoding="utf-8")
    manifest = tmp_path / "m.json"
    assert _lane_manifest(root, cid, audit_path, manifest, "--tags", _record_tags(root, cid)) == 0, capsys.readouterr().err
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["description"] == (root / f"{cid}.description.txt").read_text(encoding="utf-8").strip()
    assert main(["verify", "--manifest", str(manifest)]) == 0


def test_description_extra_lines_render_one_per_line_after_the_related_lines(sealed):
    from src.autoslice.upload_description import PROJECT_ATTRIBUTION_LINE, description_for_title

    root, cid, _ = sealed
    title = (root / f"{cid}.title.txt").read_text(encoding="utf-8").strip()
    lines = [fs.EXTRA + ".", "第二行简介"]
    base = description_for_title(title).removesuffix("\n\n" + PROJECT_ATTRIBUTION_LINE)
    assert description_for_title(title, extra=lines) == base + "\n" + lines[0] + "\n" + lines[1] + "\n\n" + PROJECT_ATTRIBUTION_LINE
