"""Representation equality for evidence, never an authorization predicate.

Only producer-owned bags may reorder. All members (including duplicates), source
bindings, ordered source arrays and normative prompt text remain significant.
Raw request/response digests continue to verify the original stored bytes.
"""
from __future__ import annotations


from .prompt_material_hash import _json, prompt_material_view
from .prompt_material_hash import canonical_materials as canonical_materials
from .prompt_material_hash import prompt_material_sha256 as prompt_material_sha256


def same_prompt_materials(left, right):
    return left == right or _json(prompt_material_view(left)) == _json(prompt_material_view(right))
