"""Which intro a published manuscript's version online carries, said once and read one way.

Written at the generating end: lane_publish make-manifest puts `package_attestation.intro` = {intro_id, offset_ms, sha256} into the
upload manifest of every publication and repair (`from_receipt` reads it off the package's intro receipt; sha256 is that file's).
Read only through the registry row's receipt chain (`online_intro`): the manifest of the version online now (`online_manifest`), then
`attested`.  A successor clip's step 5 (manual_lane/step5_burn) asks for nothing else, and a manifest that says nothing stops it
(IntroNotAttested): the intro is never guessed from the manuscript's id or read from a working directory.

Manifests made before the field existed cannot be changed (the chain binds them by sha256), so the one-time migration (`python -m
src.autoslice.manual_lane.intro_attestation [--apply]`, a dry run unless --apply) writes a NEW file for each, content-addressed by the
sha256 the chain already binds for that manifest: `<base>/state/intro_attestations/<manifest sha256>.json`, which names that manifest
and carries the same {intro_id, offset_ms, sha256}, derived from the package that went online (its sealed intro receipt, checked
against the manifest's own bindings).  `attested` reads the manifest's own field and, only when the manifest has none, that file:
one function, one result shape.  This module imports nothing that is new on a host, so it runs there before anything else is deployed."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SCHEMA = "intro-attestation.v1"
_HEX = re.compile(r"[0-9a-f]{64}")


class IntroNotAttested(ValueError):
    """The upload manifest of the version online does not say which intro it carries (or the way to it is broken).  A ValueError
    whose cause is the OSError of an unreadable file, so title_history.read_through_boundary reads again where the file is readable."""


class Underivable(Exception):
    """The intro of a published version cannot be derived from what it went online with."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def from_receipt(receipt: Mapping[str, Any], file_sha256: str) -> dict[str, Any]:
    """{intro_id, offset_ms, sha256} of the package's intro receipt (whose own file sha256 is `file_sha256`): the prepended intro's
    id and length, or, for a channel whose intro is off (declared_no_intro), intro_id None and offset 0.  ValueError when the
    receipt is neither."""
    from src.autoslice.profile.intro_receipt import declared_no_intro

    if declared_no_intro(receipt):
        return {"intro_id": None, "offset_ms": 0, "sha256": file_sha256}
    intro_id, offset = receipt.get("intro_id"), receipt.get("intro_offset_ms")
    if receipt.get("status") != "PREPENDED" or not isinstance(intro_id, str) or not intro_id or type(offset) is not int or offset <= 0:
        raise ValueError(f"片头收据不全（status={receipt.get('status')!r} intro_id={intro_id!r} intro_offset_ms={offset!r}）")
    return {"intro_id": intro_id, "offset_ms": offset, "sha256": file_sha256}


def whole(intro: object) -> bool:
    """Whether `intro` is a whole record: an intro with an id and a length, or the declared absence (None, 0)."""
    if not isinstance(intro, dict) or type(intro.get("offset_ms")) is not int or not _HEX.fullmatch(str(intro.get("sha256") or "")):
        return False
    intro_id = intro.get("intro_id")
    return (isinstance(intro_id, str) and bool(intro_id) and intro["offset_ms"] > 0) or (intro_id is None and intro["offset_ms"] == 0)


def sidecar_path(manifest_sha256: str) -> Path:
    from src.autoslice.base.base_default import default_base       # the base the registry's runtime overlay is read from, the same rule

    return Path(os.environ.get("AUTOSLICE_BASE", default_base())) / "state" / "intro_attestations" / f"{manifest_sha256}.json"


def _bound_json(binding: object, what: str) -> tuple[Path, str, dict[str, Any]]:
    """(path, sha256, the JSON object) of the file a {path, sha256} binding names, checked against that sha256."""
    if not isinstance(binding, dict) or not Path(str(binding.get("path") or "")).is_absolute():
        raise IntroNotAttested(f"{what}没有绑定")
    path = Path(str(binding["path"]))
    data = path.read_bytes()
    if _sha(data) != str(binding.get("sha256") or "").removeprefix("sha256:"):
        raise IntroNotAttested(f"{what}与登记绑定的 sha256 不符：{path}")
    value = json.loads(data.decode("utf-8"))
    if not isinstance(value, dict):
        raise IntroNotAttested(f"{what}不是 JSON 对象：{path}")
    return path, _sha(data), value


def online_manifest(binding: object) -> tuple[dict[str, str], dict[str, Any]]:
    """({path, sha256}, the upload manifest) of the version online now, for the registry row's receipt binding `binding`: the
    manifest of the latest completion that changed the video (`Chain.predecessor_completed`), else of the first publication.  Not
    `used_packages`' last element: it runs first-publication-first and then latest-first, cover completions among them, so its order
    does not say which video is online; a cover repair changes no video.  IntroNotAttested when the chain cannot be walked."""
    from . import receipt_chain

    try:
        chain = receipt_chain.resolve(binding)
        if chain.predecessor_completed is not None:
            manifest_binding = json.loads(chain.predecessor_completed.read_text(encoding="utf-8")).get("manifest")
        else:
            evidence = json.loads(chain.first_receipt.read_text(encoding="utf-8")).get("evidence")
            manifest_binding = evidence.get("manifest") if isinstance(evidence, dict) else None
        path, sha, manifest = _bound_json(manifest_binding, "上线那版的上传清单")
    except IntroNotAttested:
        raise
    except (OSError, ValueError) as exc:      # ReceiptChainError is a ValueError
        raise IntroNotAttested(f"走不通回执链：{type(exc).__name__}: {exc}") from exc
    return {"path": str(path), "sha256": sha}, manifest


def attested(manifest_binding: Mapping[str, str], manifest: Mapping[str, Any]) -> dict[str, Any] | None:
    """The intro record of this manifest: its own `package_attestation.intro`, else (a manifest made before the field existed) the
    migration's file for it.  None when it has neither; IntroNotAttested when what is there is not whole or not for this manifest."""
    attestation = manifest.get("package_attestation")
    intro = attestation.get("intro") if isinstance(attestation, dict) else None
    if intro is None:
        path = sidecar_path(manifest_binding["sha256"])
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise IntroNotAttested(f"补记 {path} 读不了：{type(exc).__name__}: {exc}") from exc
        if (not isinstance(doc, dict) or doc.get("schema_version") != SCHEMA
                or doc.get("manifest") != {"path": manifest_binding["path"], "sha256": manifest_binding["sha256"]}):
            raise IntroNotAttested(f"补记 {path} 不是这份上传清单的")
        intro = doc.get("intro")
    if not whole(intro):
        raise IntroNotAttested("上传清单里的片头记录不全（package_attestation.intro）：不按稿件 id 猜")
    return intro


def online_intro(manuscript: str) -> str | None:
    """The intro of the version of the published `manuscript` that is online now (the registry row's receipt chain, `online_manifest`,
    `attested`): its id, or None when the version attests it has no intro (the channel's intro was off).  IntroNotAttested says why
    when it cannot be read: never a guess."""
    from . import title_history

    try:
        binding = title_history.bound_receipt(manuscript)
    except (OSError, ValueError) as exc:
        raise IntroNotAttested(f"「{manuscript}」的登记读不通：{type(exc).__name__}: {exc}") from exc
    try:
        manifest_binding, manifest = online_manifest(binding)
        intro = attested(manifest_binding, manifest)
    except IntroNotAttested as exc:
        raise IntroNotAttested(f"「{manuscript}」{exc}") from exc
    if intro is None:
        from . import intro_online_match

        try:
            intro = dict(
                intro_online_match.attest_from_online_video(
                    manuscript,
                    manifest_binding,
                    schema_version=SCHEMA,
                    sidecar_file=sidecar_path(manifest_binding["sha256"]),
                )
            )
        except OSError as exc:
            raise IntroNotAttested(f"「{manuscript}」写线上片头补记失败：{type(exc).__name__}: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - fail closed on any missing bvid / network / decode / non-unique match
            raise IntroNotAttested(
                f"「{manuscript}」线上那版的上传清单没有片头记录（package_attestation.intro 缺，也没有补记；{exc}）：不按稿件 id 猜"
            ) from exc
    return intro["intro_id"]


# ----- the one-time migration -------------------------------------------------------------------------------------------------
def derive(manifest_binding: Mapping[str, str], manifest: Mapping[str, Any]) -> dict[str, Any]:
    """The migration file for a manifest that has no intro record: {intro_id, offset_ms, sha256} from the sealed intro receipt of the
    package the manifest attests, once the package is shown to be the one that went online (the seal is the bytes the manifest
    bound, the video is the one it bound).  Underivable, with the reason, when any of that does not hold."""
    attestation = manifest.get("package_attestation")
    root = Path(str(attestation.get("package_root") or "")) if isinstance(attestation, dict) else Path("")
    try:
        if not root.is_absolute():
            raise Underivable("清单没有成片包（package_attestation.package_root）")
        try:
            _p, _s, seal = _bound_json(attestation.get("review_manifest"), "封存清单")
        except (IntroNotAttested, ValueError) as exc:
            raise Underivable(str(exc)) from exc
        items = [i for i in seal.get("items") or [] if isinstance(i, dict) and i.get("stem") == root.name]
        if len(items) != 1:
            raise Underivable(f"封存清单里名为 {root.name} 的条目有 {len(items)} 条")
        item = items[0]
        video, bound_video = item.get("video"), manifest.get("video")
        if not isinstance(video, str) or not isinstance(bound_video, dict) or _sha((root / video).read_bytes()) != str(
                bound_video.get("sha256") or "").removeprefix("sha256:"):
            raise Underivable("包里的视频不是上传清单绑定的那份")
        name = item.get("intro_receipt")
        if not isinstance(name, str) or not name:
            raise Underivable("封存清单没有片头收据（items[].intro_receipt）：包里没有可推的片头记录")
        data = (root / name).read_bytes()
        try:
            receipt = json.loads(data.decode("utf-8"))
            if not isinstance(receipt, dict):
                raise ValueError("不是 JSON 对象")
            intro = from_receipt(receipt, _sha(data))
        except ValueError as exc:
            raise Underivable(f"{name}：{exc}") from exc
    except OSError as exc:
        raise Underivable(f"读不到成片包里的文件：{type(exc).__name__}: {exc}") from exc
    return {"schema_version": SCHEMA, "manifest": {"path": manifest_binding["path"], "sha256": manifest_binding["sha256"]},
            "intro": intro, "derived_from": {"package_root": str(root), "intro_receipt": name, "review_manifest": attestation["review_manifest"]}}


def migrate(*, apply: bool) -> dict[str, Any]:
    """One pass over the registry's published manuscripts: how many, which already say their intro, which can be derived, which were
    written (`apply`), which cannot (candidate_id and why).  Writes only new files; reruns find them (`already`)."""
    from src.autoslice.publication_registry import load_publication_registry

    rows = [r for r in load_publication_registry()["entries"] if r.get("status") == "published"]
    already, derivable, written, underivable = 0, 0, 0, []
    for row in rows:
        candidate = str(row.get("candidate_id"))
        try:
            manifest_binding, manifest = online_manifest((row.get("publication_reconciliation") or {}).get("authority"))
            if attested(manifest_binding, manifest) is not None:
                already += 1
                continue
            doc = derive(manifest_binding, manifest)
        except (IntroNotAttested, Underivable) as exc:
            underivable.append({"candidate_id": candidate, "reason": str(exc)})
            continue
        derivable += 1
        if apply:
            path = sidecar_path(manifest_binding["sha256"])
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
            written += 1
    return {"apply": apply, "total": len(rows), "already": already, "derivable": derivable, "written": written,
            "underivable": underivable}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the intro record of published versions that predate package_attestation.intro "
                                                 "(new files only; a dry run unless --apply).")
    parser.add_argument("--apply", action="store_true", help="write the files (default: only report)")
    print(json.dumps(migrate(apply=parser.parse_args(argv).apply), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
