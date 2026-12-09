"""One finding lifecycle, independent of provider/transport receipt statuses.

Legacy receipts are read at this boundary, never rewritten.  A lifecycle is a
derived routing view, not mutation or release authority: KEEP is revalidated
by the existing release predicate and EDIT still needs apply + whole review.
"""
from __future__ import annotations

from .review_errors import ContractRejection as ContractRejection

from enum import StrEnum


class State(StrEnum):
    AWAITING_EVIDENCE = "AWAITING_EVIDENCE"
    AWAITING_DECISION = "AWAITING_DECISION"
    AWAITING_TERMINAL = "AWAITING_TERMINAL"
    KEEP = "KEEP"
    EDIT_REVIEW = "EDIT_REVIEW"
    TRUE_BLOCK = "TRUE_BLOCK"
    CONTRACT_ERROR = "CONTRACT_ERROR"
    CALL_FAILURE = "CALL_FAILURE"


ENGINEERING_FAILURE = "FINAL_REVIEW_ENGINEERING_FAILURE"
REVIEW_PENDING = "FINAL_REVIEW_FINDING_REVIEW_PENDING"
EDIT_REQUIRED = "FINAL_REVIEW_EDIT_REVIEW_REQUIRED"
CONTENT_BLOCK = "FINAL_REVIEW_TRUE_CONTENT_BLOCK"
SCHEMA = "finding-lifecycle.v1"


class LifecycleError(ValueError):
    pass
