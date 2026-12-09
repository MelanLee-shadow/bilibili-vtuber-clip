#!/usr/bin/env python3
# brief-contract: writes <autoslice-root>/versions/<sha>/ <runtime-gc-root>/<sha>/ <autoslice-root>/.runtime-version-switch.lock ; reads: <autoslice-root>/current <runtime-gc-root>/current <sbin>/oci3-runtime-gc <autoslice-root>/.oci3-shadow-upload-<owner>/status.json <autoslice-root>/runtime-gc.json <autoslice-root>/state/publication_registry.runtime.v1.json <autoslice-root>/feature-overlays/ <proc>/ <etc>/systemd/system/ <etc>/cron.d/ <sbin>/ <crontabs>/ ; modes: dry-run=default,apply=--apply-as-root ; logs: stdout-json ; expects_change: apply-removes-only-unreferenced-non-retained-versions
"""Dry-run (default) or apply retirement of old deployed code versions.

Run both modes as root on the host (process/cron sources are root-readable); a
source that cannot be read refuses the whole run (both roots).  Pass ``--keep <full sha>`` for every staged
version that is about to be deployed.  The runtime-gc version tree
(``--runtime-gc-root``; absent = skipped) is retired by the same relation.
"""
import argparse
import json
from pathlib import Path
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.autoslice.version_retirement import PRODUCTION_GC_ROOT, PRODUCTION_ROOT, Layout, RetirementRefused, retire


def main(argv=None, *, geteuid=os.geteuid) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=PRODUCTION_ROOT)
    parser.add_argument('--runtime-gc-root', type=Path, default=PRODUCTION_GC_ROOT)
    parser.add_argument('--proc', type=Path, default=Path('/proc'))
    parser.add_argument('--etc', type=Path, default=Path('/etc'))
    parser.add_argument('--sbin', type=Path, default=Path('/usr/local/sbin'))
    parser.add_argument('--crontabs', type=Path, default=Path('/var/spool/cron/crontabs'))
    parser.add_argument('--keep', action='append', default=[], metavar='SHA',
                        help='full 40/64-hex version to retain (e.g. a STAGED version awaiting deployment)')
    parser.add_argument('--apply', action='store_true', help='delete candidates (root only); default is a dry-run')
    args = parser.parse_args(argv)
    layout = Layout(root=args.root, proc=args.proc, etc=args.etc, sbin=args.sbin, crontabs=args.crontabs,
                    gc_root=args.runtime_gc_root)
    try:
        if args.apply and geteuid() != 0:
            raise RetirementRefused('ROOT_REQUIRED: --apply must run as root')
        result = retire(layout, args.keep, apply=args.apply)
    except RetirementRefused as exc:
        print(json.dumps({'status': 'REFUSED', 'error': str(exc), 'removed': []}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['status'] in ('DRY_RUN', 'APPLIED') else 1


if __name__ == '__main__':
    raise SystemExit(main())
