"""The deliberate-refusal exception of the local input/evidence contracts, as an import-light leaf.

review_errors re-exports it; modules that only need to raise it import it from here instead of
through the review taxonomy, whose lazy imports reach the whole review stack.
"""
from __future__ import annotations

from .base.contract_rejection import ContractRejection as ContractRejection
