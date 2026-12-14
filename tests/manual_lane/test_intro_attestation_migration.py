"""The one-time migration for manifests made before `package_attestation.intro` existed: it writes NEW files only (the chain binds the
old receipts and manifests by sha256), content-addressed by the manifest's sha256, and the consumer's one reader (`online_intro`)
finds them.  A dry run unless --apply; a rerun changes nothing; what cannot be derived is listed with its reason and stays missing."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from test_intro_attestation import HEX, _intro, _sha, _write

from src.autoslice import publication_registry
from src.autoslice.manual_lane import intro_attestation as ia
from src.autoslice.manual_lane import receipt_chain, title_history

RECEIPT = {"status": "PREPENDED", "intro_id": "Z4", "intro_offset_ms": 1000}


@pytest.fixture(autouse=True)
def runtime_base(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOSLICE_BASE", str(tmp_path / "base"))


def _published(tmp_path: Path, name: str, *, intro=None, receipt=RECEIPT, sealed=True, video_ok=True, package_gone=False) -> dict:
    """A published manuscript whose first publication's manifest was made `intro` (None: before the field existed) from a sealed
    package; returns its registry row."""
    pkg = tmp_path / "packages" / name
    pkg.mkdir(parents=True)
    (pkg / f"{name}.mp4").write_bytes(b"video-" + name.encode())
    item = {"stem": name, "video": f"{name}.mp4"}
    if sealed:
        item["intro_receipt"] = f"{name}.intro-receipt.json"
        (pkg / item["intro_receipt"]).write_text(json.dumps(receipt), encoding="utf-8")
    seal = _write(pkg / "review_manifest.json", {"items": [item]})
    video = {"path": str(pkg / f"{name}.mp4"), "sha256": _sha(pkg / f"{name}.mp4")}
    if not video_ok:
        (pkg / f"{name}.mp4").write_bytes(b"re-encoded afterwards")
    manifest = _write(tmp_path / "receipts" / name / "manifest.json", {
        "video": video, "package_attestation": {"package_root": str(pkg), "review_manifest": seal,
                                                **({"intro": intro} if intro is not None else {})}})
    first = _write(tmp_path / "receipts" / name / "first.json", {"schema_version": receipt_chain.FIRST_SCHEMA, "evidence": {"manifest": manifest}})
    if package_gone:
        for file in pkg.iterdir():
            file.unlink()
        pkg.rmdir()
    return {"candidate_id": name, "status": "published", "publication_reconciliation": {"authority": first}}


@pytest.fixture
def registry(tmp_path, monkeypatch):
    rows = {
        "fm-a": _published(tmp_path, "fm-a"),                                                    # derivable
        "fm-b": _published(tmp_path, "fm-b", intro=_intro("Z9")),                                # says its intro already
        "fm-c": _published(tmp_path, "fm-c", sealed=False),                                      # the seal names no intro receipt
        "fm-d": _published(tmp_path, "fm-d", video_ok=False),                                    # the package is not the video that went online
        "fm-e": _published(tmp_path, "fm-e", package_gone=True),                                 # the package is not on this host
        "fm-f": _published(tmp_path, "fm-f", receipt={"status": "PREPENDED", "intro_offset_ms": 5}),      # a receipt without an intro_id
        "fm-g": _published(tmp_path, "fm-g", receipt={"status": "NO_INTRO", "intro_offset_ms": 0}),       # the channel's intro was off: derivable
    }
    rows["fm-h"] = {"candidate_id": "fm-h", "status": "published", "publication_reconciliation": {"authority": {"path": str(tmp_path / "gone.json"), "sha256": HEX}}}
    monkeypatch.setattr(publication_registry, "load_publication_registry", lambda *a, **k: {"entries": list(rows.values())})
    monkeypatch.setattr(title_history, "bound_receipt",
                        lambda manuscript: rows[manuscript]["publication_reconciliation"]["authority"])
    return rows


def _tree(tmp_path: Path) -> dict[str, str]:
    """Every file below tmp_path except the migration's own directory, with its sha256."""
    own = tmp_path / "base" / "state" / "intro_attestations"
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(tmp_path.rglob("*")) if p.is_file() and own not in p.parents}


def _files(tmp_path: Path) -> list[str]:
    own = tmp_path / "base" / "state" / "intro_attestations"
    return sorted(p.name for p in own.glob("*")) if own.is_dir() else []


def test_a_dry_run_reports_and_writes_nothing(tmp_path, registry):
    before = _tree(tmp_path)
    report = ia.migrate(apply=False)
    assert (report["total"], report["already"], report["derivable"], report["written"]) == (8, 1, 2, 0)
    assert {u["candidate_id"] for u in report["underivable"]} == {"fm-c", "fm-d", "fm-e", "fm-f", "fm-h"}
    assert _files(tmp_path) == [] and _tree(tmp_path) == before


def test_apply_writes_new_files_only_and_the_consumers_one_reader_finds_them(tmp_path, registry):
    before = _tree(tmp_path)
    report = ia.migrate(apply=True)
    assert (report["derivable"], report["written"]) == (2, 2) and len(_files(tmp_path)) == 2
    assert _tree(tmp_path) == before                                                    # no existing file changed a byte, none removed
    assert ia.online_intro("fm-a") == "Z4"
    assert ia.online_intro("fm-b") == "Z9"                                              # its own manifest's field, not a file
    assert ia.online_intro("fm-g") is None                                              # attested: the version has no intro
    binding, manifest = ia.online_manifest(registry["fm-a"]["publication_reconciliation"]["authority"])
    doc = json.loads(ia.sidecar_path(binding["sha256"]).read_text(encoding="utf-8"))
    receipt_file = Path(manifest["package_attestation"]["package_root"]) / "fm-a.intro-receipt.json"
    assert doc["manifest"] == binding and doc["intro"] == {"intro_id": "Z4", "offset_ms": 1000, "sha256": _sha(receipt_file)}


def test_what_cannot_be_derived_is_listed_with_its_reason_stays_missing_and_stops_its_successors(tmp_path, registry):
    report = ia.migrate(apply=True)
    reasons = {u["candidate_id"]: u["reason"] for u in report["underivable"]}
    assert "intro_receipt" in reasons["fm-c"] and "视频不是上传清单绑定的那份" in reasons["fm-d"]
    assert "读不到成片包里的文件" in reasons["fm-e"] and "片头收据不全" in reasons["fm-f"] and reasons["fm-h"]
    for name in ("fm-c", "fm-d", "fm-e", "fm-f", "fm-h"):
        with pytest.raises(ia.IntroNotAttested):
            ia.online_intro(name)


def test_a_rerun_changes_nothing(tmp_path, registry):
    ia.migrate(apply=True)
    written = {p: hashlib.sha256(Path(tmp_path / "base/state/intro_attestations" / p).read_bytes()).hexdigest() for p in _files(tmp_path)}
    before = _tree(tmp_path)
    again = ia.migrate(apply=True)
    assert (again["already"], again["derivable"], again["written"]) == (3, 0, 0) and len(again["underivable"]) == 5
    assert _tree(tmp_path) == before
    assert written == {p: hashlib.sha256(Path(tmp_path / "base/state/intro_attestations" / p).read_bytes()).hexdigest() for p in _files(tmp_path)}


def test_nothing_is_written_when_a_sha_does_not_match(tmp_path, registry):
    binding = registry["fm-a"]["publication_reconciliation"]["authority"]
    _binding, manifest = ia.online_manifest(binding)
    Path(manifest["package_attestation"]["review_manifest"]["path"]).write_text("{}")      # the seal is no longer what the manifest bound
    manifest_path = Path(registry["fm-g"]["publication_reconciliation"]["authority"]["path"])
    Path(json.loads(manifest_path.read_text())["evidence"]["manifest"]["path"]).write_text("{}")       # and a manifest the receipt bound
    report = ia.migrate(apply=True)
    assert report["written"] == 0 and _files(tmp_path) == []
    reasons = {u["candidate_id"]: u["reason"] for u in report["underivable"]}
    assert "sha256 不符" in reasons["fm-a"] and "sha256 不符" in reasons["fm-g"]


def test_a_file_that_is_not_for_this_manifest_is_not_read(tmp_path, registry):
    ia.migrate(apply=True)
    binding, _manifest = ia.online_manifest(registry["fm-a"]["publication_reconciliation"]["authority"])
    path = ia.sidecar_path(binding["sha256"])
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["manifest"]["sha256"] = HEX
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ia.IntroNotAttested, match="不是这份上传清单的"):
        ia.online_intro("fm-a")
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(ia.IntroNotAttested, match="读不了"):
        ia.online_intro("fm-a")


def test_the_command_is_a_dry_run_unless_apply_and_prints_the_report(tmp_path, registry, capsys):
    assert ia.main([]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["apply"] is False and dry["written"] == 0 and _files(tmp_path) == []
    assert ia.main(["--apply"]) == 0
    done = json.loads(capsys.readouterr().out)
    assert done["apply"] is True and done["written"] == 2 and len(_files(tmp_path)) == 2
    assert set(done) == {"apply", "total", "already", "derivable", "written", "underivable"}
