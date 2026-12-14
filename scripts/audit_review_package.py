#!/usr/bin/env python3
"""Audit a sealed review package and retain the review check module's helpers."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autoslice.branding_intro import load_branding_intro_policy, policy_intros  # noqa: F401
from src.autoslice.qixi_corrected_package_finalization import QixiCorrectedPackageError  # noqa: F401
from src.autoslice.normal_first_publication_media_successor import NormalFirstPublicationMediaSuccessorError  # noqa: F401
from src.autoslice.subtitle_display_limits import DEFAULT_MAX_VISUAL_LINE_CHARS  # noqa: F401

AUDIT_SCHEMA_VERSION = "lidousha-review-package-audit.v2"
AUDIT_POLICY_EPOCH = "2026-09-17.host-only-v4-package-binding.v7"


def _text_len(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _parse_srt_time(value: str) -> float:
    hms, ms = value.split(",", 1)
    h, m, s = hms.split(":")
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def _parse_srt(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    text = path.read_bytes().decode("utf-8")
    cues: list[dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.splitlines()
        if len(lines) < 3 or "-->" not in lines[1]:
            continue
        start_raw, end_raw = [part.strip() for part in lines[1].split("-->", 1)]
        try:
            start = _parse_srt_time(start_raw)
            end = _parse_srt_time(end_raw)
        except Exception:
            continue
        cues.append({"index": lines[0], "start": start, "end": end, "timing": lines[1], "lines": lines[2:]})
    return cues


def _add_issue(
    issues: list[dict[str, Any]],
    code: str,
    *,
    stem: str = "",
    path: Path | None = None,
    detail: str = "",
    severity: str = "BLOCK",
) -> None:
    issue: dict[str, Any] = {"code": code, "severity": severity}
    if stem:
        issue["stem"] = stem
    if path is not None:
        issue["path"] = str(path)
    if detail:
        issue["detail"] = detail
    issues.append(issue)


def main(argv: list[str] | None = None) -> int:
    from src.autoslice.lane_publish.audit import audit

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--json", action="store_true", help="emit the complete audit receipt")
    args = parser.parse_args(argv)
    result = audit(args.package)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result["passed"]:
        print("PASS")
    else:
        for issue in result["issues"]:
            print(f"BLOCK {issue}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
