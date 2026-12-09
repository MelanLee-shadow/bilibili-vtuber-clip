"""Record production through ordinary check/attest/seal, with synthetic media checks.

The published clip is the first-publication fixture (tests/first_publication_fixture.py); its title was edited afterwards,
and the old-format title receipt of that edit is a hand-written file sealed by monkeypatching the sealed set
(lane_publish.title_receipt: the receipt is accepted by the sha256 of its bytes, so a file nobody sealed is refused)."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import finished_media_review as cli
from src.autoslice import publication_registry
from src.autoslice.finished_media_review import checks, member, receipt
from src.autoslice.finished_media_review.audit import package_problems
from src.autoslice.finished_media_review.common import file_sha, load_json, write_json
from src.autoslice.lane_publish import authority as lane_authority
from src.autoslice.lane_publish import title_receipt as sealed_receipts
from src.autoslice.surface_canon import CHANNEL_PROFILE
from tests.first_publication_fixture import (  # noqa: F401  (first_publication_registries is a fixture)
    TITLE as ORIGINAL,
    _new_bv_fixture,
    _reconcile_new,
    authority_sidecar_path,
    first_publication_registries,
)

CANDIDATE = "fm-20100420-receipt-a"
CURRENT = f"{CHANNEL_PROFILE.talk_title_prefix}改过一次的标题"      # the title the edit gave the published BV
SECOND = f"{CHANNEL_PROFILE.talk_title_prefix}另一个标题"


def build_authority(fixture: dict, title: str) -> dict:
    """The lane's own same-BV authority of the published clip for a package that carries `title`."""
    return lane_authority.build(authority_sidecar_path(fixture["manifest_path"]), candidate_id=CANDIDATE, title=title,
                                entries=publication_registry.load_publication_registry()["entries"])


def write_receipt(path: Path, authority: dict, **binding) -> Path:
    """A receipt of the retired title-repair tool, as data: the title edit that gave the BV `final_title`."""
    fields = {key: authority[key] for key in ("bvid", "aid", "cid", "candidate_id")}
    doc = {"schema_version": sealed_receipts.SCHEMA_VERSION, "status": "VERIFIED_TITLE_ONLY",
           "binding": {**fields, "original_title": ORIGINAL, "final_title": CURRENT, **binding}}
    write_json(path, doc)
    return path


def seal_receipt(monkeypatch, path: Path) -> Path:
    """Put the bytes of `path` into the sealed set (and nothing else): what a receipt sealed on production is."""
    monkeypatch.setattr(sealed_receipts, "SEALED_TITLE_RECEIPT_SHA256", frozenset({hashlib.sha256(path.read_bytes()).hexdigest()}))
    return path


@pytest.fixture
def case(tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    # check/seal/attest validate the repair authority through the default registry read (no registry
    # parameter down the CLI chain): first_publication_registries points it at this test's tmp registry.
    # The lane's own authority check reads the runtime registry of AUTOSLICE_BASE on top of the channel's static one, so the BV
    # must not be one the production registry already holds (the fixture's default is).
    published = _new_bv_fixture(tmp_path / "first", candidate=CANDIDATE, date="2010-04-20", title=ORIGINAL, bvid="BV1Aa0000001")
    _reconcile_new(published)
    # the lane's own authority (lane_publish/authority.py) reads the registry of this host's runtime base
    monkeypatch.setenv("AUTOSLICE_BASE", str(published["base"]))
    root = tmp_path / "successor"
    root.mkdir()
    cid = CANDIDATE
    files = member.package_files(root, cid)
    for key, path in files.items():
        path.write_bytes(member.PNG_MAGIC if key == "cover" else b"synthetic media input")
    files["intro_receipt"].write_text("{}\n", encoding="utf-8")
    files["title"].write_text(CURRENT + "\n", encoding="utf-8")
    doc = {
        "schema_version": "finished-media-member.v1", "recording_date": "2010-04-20",
        "member_slug": "receipt-a", "maker": {"kind": "AGENT", "id": "maker"},
        "files": {key: str(path) for key, path in files.items()},
        "source": {"pieces": [{"path": str(files["video"]), "start_ms": 0, "end_ms": 1000}],
                   "context_srt": {"path": str(files["srt"]), "source_zero_srt_ms": 0}},
        "selection_hook": "synthetic hook", "doubts": [], "cover_claims": {"lines": ["synthetic"]},
    }
    input_member = tmp_path / "member.json"
    write_json(input_member, doc)
    root = member.init_package(input_member, tmp_path / "new")
    cid = root.name
    assert cid == CANDIDATE
    authority_doc = build_authority(published, CURRENT)
    assert authority_doc["observed_public_title"] == ORIGINAL and authority_doc["title"] == CURRENT
    authority = tmp_path / "repair-authority.json"
    write_json(authority, authority_doc)
    title_receipt = seal_receipt(monkeypatch, write_receipt(tmp_path / "title-receipt.json", authority_doc))

    # Only media/content tools are synthetic. CLI context, authority, record writer,
    # title receipt check, attestation, sealing and audit are production code.
    def synthetic_checks(ctx, *, tags_from=None):
        a1 = checks.a1_seal(ctx)
        ctx.record.update({
            "subtitle_audio_correspondence": {"status": "PASS"}, "upload_tags": {},
            "_intro": {}, "_burned_preview": {},
        })
        rows = [a1] + [checks.row(key, "PASS") for key in receipt.A_IDS if key != "A1"]
        auto = {"candidate_id": ctx.cid, "checks": rows}
        write_json(ctx.evidence / "auto-checks.json", auto)
        return auto

    monkeypatch.setattr(checks, "run_checks", synthetic_checks)
    monkeypatch.setattr(cli, "_recorded_adapters", lambda _args: checks.Adapters())
    return SimpleNamespace(root=root, cid=cid, published=published, authority_doc=authority_doc, authority=authority,
                           title_receipt=title_receipt, monkeypatch=monkeypatch)


def check(case, *, title_receipt=True, authority=True):
    argv = ["check", "--package", str(case.root)]
    if authority:
        argv += ["--repair-authority", str(case.authority)]
    if title_receipt:
        argv += ["--title-receipt", str(case.title_receipt)]
    return cli.main(argv)


def attest(case):
    review = case.root / "REVIEW.md"
    review.write_text("Synthetic review fixture, not a real content review.\n", encoding="utf-8")
    assert cli.main(["attest", "--package", str(case.root), "--review", str(review),
                     "--reviewer-id", "reviewer", "--verdict", "PASS"]) == 0


def seal(case, path=None):
    argv = ["seal", "--package", str(case.root), "--repair-authority", str(case.authority)]
    if path is not None:
        argv += ["--title-receipt", str(path)]
    return cli.main(argv)


def record(case):
    return load_json(member.record_path(case.root, case.cid))


def test_check_recheck_attest_seal_preserve_the_receipt_reference(case):
    assert check(case) == 0
    expected = {"receipt": {"path": str(case.title_receipt.resolve()),
                             "sha256": file_sha(case.title_receipt).removeprefix("sha256:")}}
    assert record(case)["verified_title_repair"] == expected
    title = record(case)["publish_staging"]["title"]
    sealed_receipts.validate_sealed_title_receipt(      # the reference the record keeps is a receipt that is accepted as it stands
        Path(expected["receipt"]["path"]), authority=case.authority_doc, candidate_id=case.cid, title=title)
    before = member.record_path(case.root, case.cid).read_bytes()
    assert check(case) == 0
    assert member.record_path(case.root, case.cid).read_bytes() == before
    attest(case)
    assert seal(case, case.title_receipt) == 0
    assert member.record_path(case.root, case.cid).read_bytes() == before
    assert package_problems(case.root) == []


def test_seal_requires_exact_same_reference(case, capsys):
    assert check(case) == 0
    attest(case)
    assert seal(case) == 2
    assert "FMR_TITLE_RECEIPT_MISSING" in capsys.readouterr().err
    other = case.title_receipt.with_name("identical-but-different-path.json")
    other.write_bytes(case.title_receipt.read_bytes())
    assert seal(case, other) == 2
    assert "FMR_TITLE_RECEIPT_RECORD_MISMATCH" in capsys.readouterr().err
    assert not (case.root / "review_manifest.json").exists()
    assert seal(case, case.title_receipt) == 0


def _title_is_second(case):
    """The package carries another title than the receipt's edit gave (authority and title file agree on it)."""
    member.package_files(case.root, case.cid)["title"].write_text(SECOND + "\n", encoding="utf-8")
    case.authority_doc = build_authority(case.published, SECOND)
    write_json(case.authority, case.authority_doc)


def _edited_after_sealing(case):
    doc = load_json(case.title_receipt)
    doc["binding"]["final_title"] = SECOND          # the sealed set still holds the bytes it had
    write_json(case.title_receipt, doc)


def _sealed(change):
    def mutate(case):
        doc = load_json(case.title_receipt)
        change(doc)
        write_json(case.title_receipt, doc)
        seal_receipt(case.monkeypatch, case.title_receipt)
    return mutate


@pytest.mark.parametrize("mutate,code", [
    (_title_is_second, "TITLE_RECEIPT_TITLE_CHAIN_INVALID"),
    (_sealed(lambda d: d.update(status="PUBLIC_PENDING")), "TITLE_RECEIPT_INVALID"),
    (_sealed(lambda d: d["binding"].update(cid=d["binding"]["cid"] + 1)), "TITLE_RECEIPT_IDENTITY_DRIFT"),
    (_sealed(lambda d: d["binding"].update(bvid="BV1058316009")), "TITLE_RECEIPT_IDENTITY_DRIFT"),
    (_edited_after_sealing, "TITLE_RECEIPT_NOT_SEALED"),
], ids=["title-not-the-receipts", "not-verified", "other-cid", "other-bv", "edited-after-sealing"])
def test_check_rejects_invalid_title_receipt_before_writing_record(case, capsys, mutate, code):
    mutate(case)
    assert check(case) == 2
    err = capsys.readouterr().err
    assert "FMR_TITLE_RECEIPT_INVALID" in err and code in err
    assert not member.record_path(case.root, case.cid).exists()


def test_a_receipt_nobody_sealed_is_refused(case, capsys):
    case.monkeypatch.setattr(sealed_receipts, "SEALED_TITLE_RECEIPT_SHA256", frozenset())
    assert check(case) == 2
    assert "TITLE_RECEIPT_NOT_SEALED" in capsys.readouterr().err
    assert not member.record_path(case.root, case.cid).exists()


def test_title_receipt_requires_authority(case, capsys):
    assert check(case, authority=False) == 2
    assert "FMR_TITLE_RECEIPT_REQUIRES_REPAIR_AUTHORITY" in capsys.readouterr().err
    assert not member.record_path(case.root, case.cid).exists()


def test_seal_checks_the_receipt_again_after_check(case, capsys):
    assert check(case) == 0
    attest(case)
    _edited_after_sealing(case)
    assert seal(case, case.title_receipt) == 2
    err = capsys.readouterr().err
    assert "FMR_TITLE_RECEIPT_INVALID" in err and "TITLE_RECEIPT_NOT_SEALED" in err
    assert not (case.root / "review_manifest.json").exists()


def test_seal_cannot_add_receipt_to_plain_record(case, capsys):
    assert check(case, title_receipt=False) == 0
    attest(case)
    assert seal(case, case.title_receipt) == 2
    assert "FMR_TITLE_RECEIPT_RECORD_MISMATCH" in capsys.readouterr().err


@pytest.mark.parametrize("authority", [False, True])
def test_without_receipt_record_retains_legacy_bytes(case, authority):
    assert check(case, title_receipt=False, authority=authority) == 0
    path = member.record_path(case.root, case.cid)
    before = path.read_bytes()
    original = copy.deepcopy(record(case))
    assert "verified_title_repair" not in original
    assert check(case, title_receipt=False, authority=authority) == 0
    assert path.read_bytes() == before
    # The writer's legacy byte contract: sorted, indented UTF-8, unchanged fields.
    files = member.package_files(case.root, case.cid)
    expected = {
        "schema_version": "finished-media-review-record.v1", "record_kind": "FINISHED_MEDIA_REVIEW",
        "delivery_candidate_id": case.cid, "recording_date": "2010-04-20",
        "pieces": original["pieces"], "artifact_hashes": original["artifact_hashes"],
        "publish_staging": {"title": CURRENT},
        "burned_preview": {"ass_path": str(files["ass"]), "branding_intro": {}},
        "subtitle_audio_correspondence": {"status": "PASS"}, "upload_tags": {},
        "unresolved_findings_disclosed": [],
        "auto_checks_sha256": file_sha(case.root / "evidence/auto-checks.json"),
    }
    if authority:
        expected["recovery_publication_authority"] = case.authority_doc
    assert before == (json.dumps(expected, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
