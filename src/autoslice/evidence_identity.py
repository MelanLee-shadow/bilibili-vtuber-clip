"""Identity of durable evidence: content plus its validated source binding.

A byte-identical restore or copy of an evidence file necessarily gets a new
inode/device placement and ctime; its size and mtime are restorable file
attributes. Whether stored evidence "is still the same piece of evidence" is
therefore decided by its content sha256 (with size and mtime as the recorded,
restorable attributes) and the already validated source binding, never by
placement (device, inode, ctime, nlink, owner). Placement keeps its legitimate
uses: a stable read within one process, hard-link alias/independence checks
between two *current* files, create-only/ownership safety, locks and GC.
41 records the rule.
"""
from __future__ import annotations


from .base.evidence_identity import regular_file_sha256 as regular_file_sha256, file_sha256 as file_sha256  # noqa: F401


