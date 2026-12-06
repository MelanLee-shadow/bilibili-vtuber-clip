"""The provider's JSON-object response format, defined once.

structured_output.openai_format (every other CPA transport) and the manual lane's CPA client both send this object as the
Responses `text.format`.  It lives in a module of its own because the lane may not import structured_output, whose
retry helpers reach the old pipeline (tests/manual_lane/import_boundary.json).
"""
from __future__ import annotations

from .base.response_format import JSON_OBJECT as JSON_OBJECT, guard_json_object as guard_json_object
