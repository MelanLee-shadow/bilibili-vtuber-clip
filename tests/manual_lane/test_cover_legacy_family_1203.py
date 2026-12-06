"""Exercise cover families across the old and new records through lane-publish."""

import json

import pytest

from src.autoslice.lane_publish import audit, cover_rotation, manifest, registry
from src.autoslice.lane_publish.cli import main
from src.autoslice.lane_publish.common import Refused
from test_lane_publish import TITLE, host as host, package


PORTRAITS = {"text": "top", "rows": "lines", "pack_layout": "portraits"}
STACKED = {"text": "top", "rows": "lines", "pack_layout": "stacked"}


@pytest.fixture
def pack_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "load", lambda root=None: json.loads(registry.path().read_text())
                        if registry.path().is_file() else {"entries": []})

    def make(name, template, actual=None, *, record_actual=None):
        clip = tmp_path / "task" / "clips" / name
        pkg = package(clip / "fmr", name=f"fm-24171230-{name}", video=name.encode())
        cover = pkg / f"{pkg.name}.cover.png"
        cand_dir = clip / "cover" / "cand"
        cand_dir.mkdir(parents=True)
        for image in (clip / "cover" / "cover.png", cand_dir / "screenshot.png"):
            image.write_bytes(cover.read_bytes())
        layout = {"template_id": template, "family": template, "text": "top", "rows": "lines", "fallback": None}
        if actual is not None:
            layout["actual_layout"] = actual
            layout["family"] = f"{actual['pack_layout']}-top-lines"
        choice = cand_dir / "choose.json"
        choice.write_text(json.dumps({"chosen": "screenshot", "rows": [
            {"id": "screenshot", "cover_layout": layout}]}), encoding="utf-8")
        record_layout = layout if record_actual is None else {**layout, "actual_layout": record_actual}
        record = clip / "title" / "candidates.json"
        record.parent.mkdir()
        record.write_text(json.dumps({"cover_route": {"method": "skill.candidates", "guests": {"source": "pack"},
                          "chosen": {"id": "screenshot", "template_id": template, "cover_layout": record_layout}}}),
                          encoding="utf-8")
        out = clip / "upload"
        out.mkdir()
        audit_path = out / "audit.json"
        audit_path.write_text(json.dumps(audit.audit(pkg)), encoding="utf-8")
        path = out / "authorized-upload-manifest.json"
        manifest.make(video=pkg / f"{pkg.name}.mp4", cover=cover, package_audit=audit_path,
                      title=TITLE, tags="虚拟主播,切片", final_human_review=None,
                      authorized_by="fixture", quote="fixture", out=path)
        return path, choice

    return make


@pytest.mark.parametrize("prior_measured", [False, True], ids=["legacy-first", "measured-first"])
@pytest.mark.parametrize("legacy_table", [False, True], ids=["renamed-table", "legacy-table"])
def test_actual_publication_rejects_a_repeated_family_across_formats(
        host, pack_manifest, capsys, monkeypatch, prior_measured, legacy_table):
    if legacy_table:
        table = cover_rotation._layout_table()
        previous_names = {"collab-portraits", "collab-stacked"}
        table["templates"] = [{**t, "family": t["template_id"]} if t["template_id"] in previous_names else t
                              for t in table["templates"]]
        monkeypatch.setattr(cover_rotation, "_layout_table", lambda: table)

    prior_layout, current_layout = (PORTRAITS, None) if prior_measured else (None, PORTRAITS)
    prior, _ = pack_manifest("prior", "collab-portraits", prior_layout)
    current, _ = pack_manifest("repeat", "collab-portraits", current_layout)
    for path, measured in ((prior, prior_measured), (current, not prior_measured)):
        chosen = json.loads((path.parent.parent / "title/candidates.json").read_text())["cover_route"]["chosen"]
        assert chosen["cover_layout"]["family"] == ("portraits-top-lines" if measured else "collab-portraits")
    assert main(["upload", "--manifest", str(prior)]) == 0
    assert main(["upload", "--manifest", str(current)]) == 3
    assert "都是 portraits-top-lines" in capsys.readouterr().err
    assert len(host.runs) == 1

    different, _ = pack_manifest("different", "collab-stacked", STACKED)
    assert main(["upload", "--manifest", str(different)]) == 0
    assert len(host.runs) == 2


def test_measured_layout_is_cross_checked_and_frozen(host, pack_manifest, capsys):
    with pytest.raises(Refused, match="实测版式不一致"):
        pack_manifest("disagrees", "collab-portraits", PORTRAITS, record_actual=STACKED)

    path, choice = pack_manifest("tampered", "collab-portraits", PORTRAITS)
    changed = json.loads(choice.read_text(encoding="utf-8"))
    changed["rows"][0]["cover_layout"]["actual_layout"] = STACKED
    choice.write_text(json.dumps(changed), encoding="utf-8")
    assert main(["upload", "--manifest", str(path)]) == 3
    assert "sha256 不符" in capsys.readouterr().err
    assert host.runs == []
