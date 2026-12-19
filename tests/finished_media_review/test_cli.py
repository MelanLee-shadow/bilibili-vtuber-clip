"""CLI flow: init, check, template, attest, seal (recorded providers only)."""

import json

import fmr_support as fs


def run_cli(*argv):
    from scripts import finished_media_review as cli

    return cli.main(list(argv))


def test_cli_full_flow(tmp_path, capsys, monkeypatch):
    member = tmp_path / "member.json"
    member.write_text(json.dumps(fs.member_document(), ensure_ascii=False), encoding="utf-8")
    assert run_cli("init", "--member", str(member), "--out-root", str(tmp_path / "work")) == 0
    root = capsys.readouterr().out.strip().splitlines()[-1]
    from pathlib import Path

    root = Path(root)
    cid = root.name
    assert root.parent.name == "2026-10-30" and root.parent.parent.name == "out"
    tags = fs.stub_tags(root, cid)
    assert run_cli("check", "--package", str(root), "--tags-from", str(tags),
                   "--bcut-recorded", str(fs.media().bcut),
                   "--jianying-recorded", str(fs.media().jianying)) == 0
    assert (root / "findings.md").read_text(encoding="utf-8").strip().endswith("无")
    findings = (root / "findings.md").read_text(encoding="utf-8")
    review = fs.write_review(tmp_path / "REVIEW.md")
    # the maker cannot review their own package; a missing report is refused too
    assert run_cli("attest", "--package", str(root), "--review", str(review),
                   "--reviewer-id", fs.MAKER_ID, "--verdict", "PASS") == 2
    assert run_cli("attest", "--package", str(root), "--review", str(tmp_path / "missing.md"),
                   "--reviewer-id", "reviewer-x", "--verdict", "PASS") == 2
    assert not (root / f"{cid}.finished-media-review.json").exists()
    # a FAIL verdict is recorded (exit 1) but cannot be sealed
    assert run_cli("attest", "--package", str(root), "--review", str(review),
                   "--reviewer-id", "reviewer-x", "--verdict", "FAIL") == 1
    assert run_cli("seal", "--package", str(root)) == 1
    assert not (root / "review_manifest.json").exists()
    assert run_cli("attest", "--package", str(root), "--review", str(review),
                   "--reviewer-id", "reviewer-x", "--verdict", "PASS") == 0
    assert (root / "REVIEW.md").is_file()
    assert (root / "findings.md").read_text(encoding="utf-8") == findings  # attest never rewrites check output
    assert run_cli("seal", "--package", str(root)) == 0
    assert (root / "review_manifest.json").is_file()
    # the CLI-built package goes through the lane's upload tool: its audit -> make-manifest -> verify
    from src.autoslice.lane_publish import audit as lane_audit, manifest as lane_manifest
    from src.autoslice.lane_publish.cli import main as lane_main

    monkeypatch.setattr(lane_manifest, "_season", lambda: {"lane": "talk", "season_title": "测试合集", "season_id": 11,
                                                           "section_id": 22, "source": "profile:test"})
    audit = lane_audit.audit(root)
    assert audit["passed"] is True, audit["issues"]
    (root / "package_audit.json").write_text(json.dumps(audit), encoding="utf-8")
    title = (root / f"{cid}.title.txt").read_text(encoding="utf-8").strip()
    tags = ",".join(json.loads((root / f"{cid}.record.json").read_text(encoding="utf-8"))["upload_tags"]["final_tags"])
    manifest = root / "m.upload_manifest.json"
    assert lane_main(["make-manifest", "--video", str(root / f"{cid}.mp4"), "--cover", str(root / f"{cid}.cover.png"),
                      "--package-audit", str(root / "package_audit.json"), "--title", title, "--tags", tags,
                      "--authorized-by", "测试", "--quote", "频道授权：审查通过的切片直接上传；未通过流水线审查的改到通过再上传。",
                      "--out", str(manifest)]) == 0
    assert lane_main(["verify", "--manifest", str(manifest)]) == 0
    receipt = json.loads((root / f"{cid}.finished-media-review.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == "PASS" and receipt["reviewer"] == {"kind": "AGENT", "id": "reviewer-x"}
    assert set(receipt) == {"schema_version", "candidate_id", "recording_date", "title_sha256", "maker",
                            "reviewer", "verdict", "bindings", "auto_checks", "review", "created_at"}


def test_cli_media_and_subtitles_stay_byte_identical(tmp_path, capsys):
    import hashlib

    member = tmp_path / "member.json"
    member.write_text(json.dumps(fs.member_document(), ensure_ascii=False), encoding="utf-8")
    run_cli("init", "--member", str(member), "--out-root", str(tmp_path / "work"))
    from pathlib import Path

    root = Path(capsys.readouterr().out.strip().splitlines()[-1])
    cid = root.name
    names = ("mp4", "srt", "speaker.srt", "ass", "cover.png", "title.txt")
    before = {n: hashlib.sha256((root / f"{cid}.{n}").read_bytes()).hexdigest() for n in names}
    run_cli("check", "--package", str(root), "--tags-from", str(fs.stub_tags(root, cid)),
            "--bcut-recorded", str(fs.media().bcut),
            "--jianying-recorded", str(fs.media().jianying))
    after = {n: hashlib.sha256((root / f"{cid}.{n}").read_bytes()).hexdigest() for n in names}
    assert before == after
    made = {"mp4": fs.media().video, "srt": fs.media().srt}
    assert before["mp4"] == hashlib.sha256(made["mp4"].read_bytes()).hexdigest()
    assert before["srt"] == hashlib.sha256(made["srt"].read_bytes()).hexdigest()
