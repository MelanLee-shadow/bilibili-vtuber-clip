"""Step 10's numbers and the authorization words, from lane_rules.json `upload` (see its `_doc`).

The authorization the upload tool wants (who authorized, in which words) is not typed per clip: it is the channel owner's rule,
written once in lane_rules.json.  A value that is not filled in stops step 10 before any command (UPLOAD_RULES_UNSET), so a
checkout with the placeholders can never publish."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
from typing import Any

from .adapters import _timeout_limits
from .lane_rules import rules

RULES_UNSET = "UPLOAD_RULES_UNSET"
COMMAND_TIMEOUT_S = 1800


class UploadRulesUnset(RuntimeError):
    """A value step 10 needs is missing or empty in lane_rules.json `upload`; the message names which."""


@dataclass(frozen=True)
class Authorization:
    """One upload's authorization: who, in which words, and where the words come from.  A standing rule has its `rule_date`; the
    words typed for one upload (`run --upload --quote`) have none and say so in `source`."""
    by: str
    quote: str
    rule_date: str | None
    source: str

    def record(self) -> dict[str, str | None]:
        return {"by": self.by, "quote": self.quote, "rule_date": self.rule_date, "source": self.source}


HAND_SOURCE = "run --upload --quote"


@dataclass(frozen=True)
class UploadRules:
    first_publication: Authorization
    revision: Authorization
    poll_interval_s: float
    max_polls: int
    quota_retry_after_s: float
    recheck_max_age_s: float
    recheck_max_seconds: float
    upload_tool: tuple[str, ...]        # scripts/<first> and its leading arguments: the upload tool step 10 sends commands to
    audit_tool: tuple[str, ...]         # the same for the package audit (it is given `<package> --json` after these)


def basis(rules: UploadRules, *, first: bool, quote: str | None) -> Authorization:
    """The one definition of which authorization an upload, a same-BV replacement or a cover swap records and sends to the tool:
    the words typed for this upload when there are some, otherwise the channel owner's standing rule for the route (first
    publication, or revision).  An unattended run passes no words; a hand run always has them (runner.check_upload_request)."""
    standing = rules.first_publication if first else rules.revision
    if quote is None:
        return standing
    return Authorization(by=standing.by, quote=quote.strip(), rule_date=None, source=HAND_SOURCE)


def _text(doc: Mapping[str, Any], *path: str) -> str:
    value: Any = doc
    for key in path:
        value = value.get(key) if isinstance(value, Mapping) else None
    if not isinstance(value, str) or not value.strip():
        raise UploadRulesUnset(f"lane_rules.json upload.{'.'.join(path)} 未填（授权人、授权原话、规则日期都由规则给出，不在每条片上手填）")
    return value.strip()


def _number(doc: Mapping[str, Any], *path: str) -> float:
    value: Any = doc
    for key in path:
        value = value.get(key) if isinstance(value, Mapping) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise UploadRulesUnset(f"lane_rules.json upload.{'.'.join(path)} 不是非负数：{value!r}")
    return float(value)


def load() -> UploadRules:
    try:
        doc: Mapping[str, Any] = rules("upload")
    except KeyError as exc:
        raise UploadRulesUnset("lane_rules.json 没有 upload 一节") from exc
    by = _text(doc, "authorization", "authorized_by")

    def authorization(kind: str) -> Authorization:
        return Authorization(by=by, quote=_text(doc, "authorization", kind, "quote"),
                             rule_date=_text(doc, "authorization", kind, "rule_date"),
                             source=f"lane_rules.json upload.authorization.{kind}")

    def tool(name: str) -> tuple[str, ...]:
        value = (doc.get("tools") or {}).get(name) if isinstance(doc.get("tools"), Mapping) else None
        if not (isinstance(value, list) and value and all(isinstance(v, str) and v.strip() for v in value)
                and value[0].endswith(".py") and "/" not in value[0]):
            raise UploadRulesUnset(f"lane_rules.json upload.tools.{name} 应是 [\"<scripts 下的脚本>.py\", 参数…]：{value!r}")
        return tuple(value)

    polls = int(_number(doc, "wait", "max_polls"))
    if polls < 1:
        raise UploadRulesUnset("lane_rules.json upload.wait.max_polls 至少为 1")
    max_seconds = _number(doc, "recheck_max_seconds")
    _, grace, root_budget = _timeout_limits(COMMAND_TIMEOUT_S)
    if not math.isfinite(max_seconds) or max_seconds <= 0 or max_seconds > root_budget - 2 * grace:
        raise UploadRulesUnset("lane_rules.json upload.recheck_max_seconds 必须大于 0，并为命令超时和回执留出余量")
    return UploadRules(first_publication=authorization("first_publication"), revision=authorization("revision"),
                       poll_interval_s=_number(doc, "wait", "poll_interval_s"), max_polls=polls,
                       quota_retry_after_s=_number(doc, "quota", "retry_after_s"),
                       recheck_max_age_s=_number(doc, "recheck_max_age_s"), recheck_max_seconds=max_seconds, upload_tool=tool("upload"), audit_tool=tool("audit"))
