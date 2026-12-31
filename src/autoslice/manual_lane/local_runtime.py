"""Ownership and credential probes shared by media-host scripts and preflight."""

from __future__ import annotations

import os
import shlex
from pathlib import Path

# The same stdlib probe runs under the actual command's UID. It reports metadata
# only. A missing optional file is distinct from a broken or unsafe path.
_CREDENTIAL_PROBE = '''
import os, stat, sys
from pathlib import Path

path = Path(sys.argv[1])
owner = os.geteuid() if sys.argv[2] == 'user' else 0
try:
    entry = path.lstat()
except FileNotFoundError:
    sys.exit(1)
except OSError as exc:
    print(f'credential probe failed: {exc}', file=sys.stderr)
    sys.exit(2)
try:
    target = path.resolve(strict=True)
    info = target.stat()
    mode = stat.S_IMODE(info.st_mode)
    parents = [p.stat() for p in {path.parent, target.parent}]
    if (entry.st_uid != owner or info.st_uid != owner or not stat.S_ISREG(info.st_mode)
            or (mode != 0o600 if sys.argv[2] == 'user' else mode & 0o077)
            or any(p.st_uid not in (0, owner) or p.st_mode & 0o022 for p in parents)
            or not os.access(target, os.R_OK)):
        raise OSError('expected a private regular file and protected parent directories')
except (OSError, RuntimeError) as exc:
    print(f'unsafe credential {path}: {exc}', file=sys.stderr)
    sys.exit(2)
'''


def credential_probe(path: str, *, python: str, local: bool) -> str:
    return shlex.join([python, "-I", "-c", _CREDENTIAL_PROBE, path, "user" if local else "root"])


def credential_loaded(name: str) -> str:
    if name == "cpa":
        return (
            '([ -n "${CPA_BASE_URL:-}" ] && [ -n "${CPA_API_KEY:-}" ]) '
            '|| ([ -z "${CPA_BASE_URL:-}" ] && ([ -n "${GEMINI_API_KEY:-}" ] || [ -n "${OPENAI_API_KEY:-}" ]))'
        )
    if name == "mai":
        return '[ -n "${MAI_API_KEY:-}" ]'
    if name == "moss":
        return '[ -n "${MOSS_API_KEY:-}" ]'
    return "false"


def root_owned(path: str) -> bool:
    try:
        return Path(path).lstat().st_uid == 0
    except FileNotFoundError:
        return False
    except PermissionError:
        return root_owned(str(Path(path).parent))


def archive_needs_sudo(path: str) -> bool:
    """Whether reading `path` requires root escalation (root-owned and unreadable by the effective user)."""
    p = Path(path)
    try:
        info = p.lstat()
    except FileNotFoundError:
        return False
    except PermissionError:
        return root_owned(str(p.parent))
    return info.st_uid == 0 and not os.access(p, os.R_OK | os.X_OK)


def local_directory_probe(path: str, *, python: str, missing_ok: bool = False, writable: bool = True) -> str:
    code = '''
import os, stat, sys
from pathlib import Path
p = Path(sys.argv[1])
optional = sys.argv[2] == 'optional'
require_owner = sys.argv[3] == 'owner'
try:
    info = p.stat()
except FileNotFoundError:
    if optional and not p.is_symlink():
        sys.exit(0)
else:
    owner_ok = (info.st_uid == os.geteuid()) if require_owner else True
    perm = (os.R_OK | os.W_OK | os.X_OK) if require_owner else (os.R_OK | os.X_OK)
    if stat.S_ISDIR(info.st_mode) and owner_ok and os.access(p, perm):
        sys.exit(0)
msg = 'expected a writable directory owned by the effective user' if require_owner else 'expected a readable directory'
sys.exit(f'{msg}: {p}')
'''
    return shlex.join([python, "-I", "-c", code, path, "optional" if missing_ok else "required",
                       "owner" if writable else "readable"])
