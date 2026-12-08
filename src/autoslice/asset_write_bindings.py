"""Which receipts bind the bytes of a profile asset (docs/pipeline/80, "资产写入先查绑定面").

A write to a profile asset is free when no receipt of an unfinished clip binds the asset's bytes, and is a
deployment-class change when one does.  Until 2010-06-11 the surfaces were derived from the old runner: its stage
snapshots, the Song proof closure, the broad pipeline fingerprint, the package audit policy, the cover checkpoint,
the runtime candidate bindings and the frozen source-truth ledger.  Those owners were retired with the old chain.
The hand-pushed lane reads a profile asset when a step runs and writes no receipt that binds its bytes, so no asset
key has a binding surface.  A lane step that starts to bind asset bytes in a receipt adds its surface here, derived
from that step's own definition, and the write rules apply to it again.
"""

from __future__ import annotations

from .persona_facts import AssetBindingSurface


def asset_binding_surfaces(asset_key: str) -> tuple[AssetBindingSurface, ...]:
    """The receipts that bind `asset_key`'s bytes: none (see the module text)."""
    return ()
