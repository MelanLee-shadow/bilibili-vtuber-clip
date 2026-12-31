"""Step 6 title: title checks and the publish gate, then the step body that picks the title and renders
the cover.

Split out of stage_impl.py (TASK-13); stage_impl re-exports every name, so callers and tests keep
`stage_impl.<name>`.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from src.autoslice.channel_envelope import EnvelopeError, HOST_NAMES, parse_talk_title, render_talk_title
from src.autoslice.title_policy import TitlePolicyError, gate_section

from .. import cover_layout_rotation
from . import channel, collab_guests, cover_claim, cover_guests, cover_kept, cover_rewind, cover_scope, cover_layout_feedback
from .input_guard import InputUnreadable
from .publication_id import publication_cid
from . import (title_batch_lock, cover_import, gates, graph_context, judge_reuse, name_match, normalize, parallel, text_overlap,
               title_acceptance, title_authority, title_history, title_names, cover_blind_read,
               peer_clips, title_fresh, title_pair, title_pair_judge, title_understanding, title_verdicts, title_writer, writing_canon)
from .cover_redo import ClipRetryBudget, RetryBudget
from .runner import Ctx, StepOutcome
from .config import participant_names, placeholder_as_person, unknown_participant
from .speaker_v8 import GUEST_LABEL, HOST
from .srt_text import SrtCue, _json_from_text, parse_srt
from .title_blind_read import BlindReadItem
from .step6_cover_round import CoverFrame
from .step6_cover import (
    COVER_FACE_BOX,
    COVER_PERSON_FALLBACK,
    COVER_RETRIES,
    cover_line,
    cover_layout_table,
    CoverRenderResult,
    _cover_brief,
    _compilation_context,
    _pick_cover_frame,
    chosen_action,
    _rect_overlap,
    _render_cover,
    blur_boxes,
    cover_plan,
    cover_vision_calls,
)
from .step_io import (CpaVisionUnavailable, _ask_cpa, _clip, _cpa_ok, _fail, _local, _log, judge_run_fallback, json_asker, linked_session, merge_judge_fallbacks)

if TYPE_CHECKING:
    from .state import CpaEvent
    from .step6_cover_types import CoverBrief
    from .subtitle_track import TrackCue

# ----- step 6: title and cover (CPA picks the title; the cover is rendered from CPA's lines) ------


TITLE_MAX_REGEN = 2                              # regeneration rounds after the first candidate round
JUDGED_PER_ROUND = 3     # candidates of a round sent to the judges in turn (owner-taste order) before the round is rewritten
# The deterministic checks that veto a candidate: what a machine can decide and no title may break (banned words, the
# envelope, quotations, name spellings, the publish gate, a repeat of a published title or of a batch's scene opener, a
# speaker label written as a name).  How the title is written is the writer's (references/writer-prompt.md): on 11-23/24, of 440
# candidates, the checks that tried to read it mechanically threw out 113 on the writer's own swap test, 37 on a first
# person and 44 on a batch opener (1621740: both candidates on the line the owner then asked for opened with a guest's
# name, as another clip's title did).
TITLE_RULES = ("banned", "prefix", "on_stage_known", "named", "involved_named", "prefix_names", "quotes",
               "canonical_names", "publish_gate", "published_duplicate", "batch_opener", "label_as_name",
               "name_quote_frame", "owner_refused_moment")
OPENER = 3      # a title's first characters after the prefix; two clips of one batch do not open alike (11-23: 8 of 10 「游戏里…」)


class TitleChecks(TypedDict):
    ok: bool
    reasons: list[str]
    failed: list[str]
    score: int


class JudgeRun(title_authority.JudgeVerdict):
    call_id: str
    model: NotRequired[str | None]
    fallback_from: NotRequired[str]


class TitleJudge(TypedDict):
    overall: str                               # the title's verdict: the fact judge on the title, then the pair judge
    fail_reasons: list[str]
    runs: list[JudgeRun]                       # the fact judge (skill 八.3); each run carries its cover verdict
    # the fact judge on the cover lines, apart from the title; absent on a receipt under an imported cover (its own text)
    cover: NotRequired[title_authority.JudgeVerdict]
    authorities: list[title_authority.SourceRecord]
    fallback_models: NotRequired[list[str]]
    owner_reading_error: NotRequired[str]
    exaggeration_support: NotRequired[str]     # the line the fact judge was shown with the title ("" = none)
    pair: NotRequired[dict[str, object]]       # the pair item on the exact words judged (title_pair_judge; moved to the receipt's own field)


class TitleCandidate(TypedDict, total=False):
    title: str
    title_body: str
    sells: str                                 # what the pair sells (writer-prompt.md 输出: 事／状态／两样都有)
    pairing: str                               # how its title and cover text divide the work (the writer's own)
    why: str                                   # why someone who has not seen the clip would click
    landing: int                               # which landing of the clip it is written on (title_mainline.md's number)
    on_stage: list[str]
    involved: list[str]                        # the other people the title is misread without, as the title writes them
    punchline: str
    checks: TitleChecks
    round: int
    accepted: bool
    judge: TitleJudge
    name_fixes: list[title_names.NameFix]      # case-only spellings of a formal name, corrected
    prefix_repeat: bool                        # a partner named in the prefix is named again in the body
    blind_read: BlindReadItem                  # zero-context blind-read record of its cover (cover_blind_read)
    owner_approved: bool                       # its body is the one the owner wrote for this clip (title_verdicts)
    owner_pair: bool                           # he wrote its cover text too: taken as it is, no writer, no judge
    prior_accepted: bool                       # an earlier accepted title (title/accepted.json) entered in round 0
    prior_title: str                           # the receipt's original title string before canon/case normalization
    prior_cover: list[str]                     # cover lines saved on the receipt (empty if absent)
    support: str                               # the line the writer says backs a qualified name (a prior one: its receipt's)
    cover_mode: str
    cover_lines: list[str]


class TitleAnswer(TypedDict, total=False):
    candidates: list[TitleCandidate]
    order: list[int]                           # the writer's own order, most likely to please the owner first


class TitleRound(TypedDict):
    call_id: str
    parsed: TitleAnswer
    candidates: list[TitleCandidate]
    order: list[int]                     # the candidates in the order they are tried (title_writer.on_layer_first)
    coverage: LandingCoverage            # how its candidates fall on the clip's landings


class LandingCoverage(TypedDict):
    """How a round's candidates fall on the clip's landings (title_understanding: 1-based, as title_mainline.md numbers
    them).  On 11-23/24 the moment the selection pointed at was written by 0 of 8 to 0 of 48 candidates (the channel's request), so this is counted, not left to the prompt."""
    counts: list[int]           # candidates on landing 1, 2, ...
    stray: list[int]            # candidates (0-based) whose `landing` names none of them
    picked: list[int]           # the landings the selection pointed at (`picked`)
    layers: list[int | None]    # each landing's 看点 layer (title_understanding.layer_of; None = it names none)


def landing_coverage(candidates: Sequence[TitleCandidate], landings: Sequence[title_understanding.Landing]) -> LandingCoverage:
    counts, stray = [0] * len(landings), []
    for i, cand in enumerate(candidates):
        if cand.get("prior_accepted"):
            continue
        n = cand.get("landing")
        if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(landings):
            counts[n - 1] += 1
        else:
            stray.append(i)
    picked = [k for k, landing in enumerate(landings, 1) if landing.get("picked")]
    return {"counts": counts, "stray": stray, "picked": picked,
            "layers": [title_understanding.layer_of(landing) for landing in landings]}


def coverage_feedback(coverage: LandingCoverage) -> list[str]:
    """What the rewrite is told of candidates whose landing names none of the clip's."""
    return (["候选 " + "、".join(str(i + 1) for i in coverage["stray"])
             + f" 的 landing 不是 1 到 {len(coverage['counts'])} 里的一处落点"] if coverage["stray"] else [])


def coverage_process_line(coverage: LandingCoverage, judged: Sequence[TitleCandidate], round_no: int) -> str:
    """The PROCESS line of a round's landings: the candidates on each, and whether one on a picked landing was judged."""
    picked = set(coverage["picked"])
    each = "、".join(f"{k}{'〔选片点出〕' if k in picked else ''}×{n}" for k, n in enumerate(coverage["counts"], 1))
    sent = [c.get("landing") for c in judged]
    tail = ("；送判官的没有一条在选片点出的落点上" if picked and sent and not picked.intersection(sent) else "")
    notes = coverage_feedback(coverage)
    return (f"落点覆盖（第 {round_no + 1} 轮）：{each}；送判官的落点 {sent or '无'}{tail}"
            + ("；" + "；".join(notes) if notes else ""))


def publish_gate_violations(raw_title: str) -> list[str]:
    """The publish gate, called (not copied) for a talk title the way the upload path calls it: the title policy with
    its length gate (publish_title_policy_violations), the talk envelope's partner check (talk_envelope_violations,
    the title-only call candidate_title_policy_violations makes), and the canonical envelope the upload re-renders
    (canonicalize_publish_title, compared as final_human_review compares it).  The raw title is passed unstripped, as
    the upload passes the manifest title.  The candidate-surface check needs the candidate id, which step 6 does not
    have: it stays at step 8 and is recorded in PROCESS.  A gate that cannot judge the title blocks it, with its reason."""
    from src.autoslice.channel_envelope import talk_envelope_violations
    from src.autoslice.title_policy import (
        canonicalize_publish_title,
        publish_title_length_violations,
        publish_title_policy_violations,
    )

    codes: list[str] = []
    try:
        codes.extend(publish_title_policy_violations(raw_title, lane="talk"))
        codes.extend(c for c in publish_title_length_violations(raw_title, lane="talk") if c not in codes)
        codes.extend(c for c in talk_envelope_violations(raw_title.strip()) if c not in codes)
        if canonicalize_publish_title(raw_title, lane="talk") != raw_title.strip():
            codes.append("publish_title_not_canonical")
    except Exception as exc:  # noqa: BLE001 - the gate could not judge the title: it blocks, with the reason
        codes.append(f"publish_gate_error:{type(exc).__name__}")
    return codes


SELF_REPORT = ("on_stage_known",)     # rules on the writer's own account of its candidate


def opener(title: str) -> str:
    """The first OPENER letters of a title's body (after 【…】); "" when it is shorter."""
    envelope = parse_talk_title(title)
    letters = text_overlap.letters(envelope.body if envelope is not None else title)
    return letters[:OPENER] if len(letters) >= OPENER else ""


def batch_alike(title: str, names: Sequence[str], batch: Sequence[str]) -> list[str]:
    """The batch's titles `title` opens like (the batch_opener rule); none when it opens with a person's name."""
    return [] if _opens_with_name(title, names) else [t for t in batch if opener(t) and opener(t) == opener(title)]


def _opens_with_name(title: str, names: Sequence[str]) -> bool:
    """The title's body starts with a person's name: a participant's (whole, or its Chinese part, the short form titles
    use) or the host's.  Two clips of a batch may both open with who speaks or is spoken to."""
    envelope = parse_talk_title(title)
    body = (envelope.body if envelope is not None else title).lstrip("“「『\"")
    short = [m.group() for n in names if (m := re.match(r"[一-鿿]{2,}", n))]
    return body.startswith((*names, *short, *HOST_NAMES))


NAME_QUOTE_SPEECH_VERBS = frozenset("说问答回喊讲骂吼嚷")     # the lead-in's last character, when it is one of these
NAME_QUOTE_SPEECH_WORDS = ("回复", "表示", "吐槽", "直言", "说道")   # or its ending, when it is one of these
NAME_QUOTE_NOUNS = ("小说", "传说", "学说", "解说", "来回")          # words that end like a speech verb and are not one
NAME_QUOTE_DISTANCE = 4
NAME_QUOTE_EMPHASIS_MAX = 4
NAME_QUOTE_REASON = ("不用「名字加引号」署名框；把名字写进她自己的话里：称呼对方，或用她的口吻转述；"
                     "别人那句非原样不可时加引号、不署名")


def _name_quote_frame(body: str, names: Sequence[str], subtitles: str, aliases: Sequence[str]) -> bool:
    """A name followed by a long quote, directly or after a short speech-verb lead-in."""
    openings: dict[int, int | None] = {}
    stack: list[tuple[str, int]] = []
    pairs = {"“": "”", '"': '"', "「": "」", "『": "』"}
    for index, char in enumerate(body):
        if stack and char == stack[-1][0]:
            _, opening = stack.pop()
            openings[opening] = index
        elif char in pairs:
            openings[index] = None
            stack.append((pairs[char], index))
    profile = channel.profile()
    spoken = re.findall(r"\[([^\[\]\n]{1,24})\]", subtitles)      # the speakers the subtitles name, session-listed or not
    forms = {str(n).strip() for n in (*names, *aliases, *spoken, *HOST_NAMES, *profile.self_reference_aliases,
                                      *profile.speaker_identity_aliases, *SPEAKER_LABELS, "队友") if str(n).strip()}
    forms.update(m.group() for n in tuple(forms) if (m := re.match(r"[\u4e00-\u9fff]{2,}", n)))
    anchors = {n.casefold() for n in forms}
    for row in name_match.table_rows():
        spellings = (row["name"], *row["aliases"])
        if any(s.casefold() in anchors for s in spellings):
            forms.update(spellings)
    anchors = {n.casefold() for n in forms}
    entries = title_names.canonical_names(subtitles, forms).entries
    for entry in entries:
        spellings = (entry.canonical, *entry.others)
        if any(s.casefold() in anchors for s in spellings):
            forms.update(spellings)
    forms.update(m.group() for n in tuple(forms) if (m := re.match(r"[\u4e00-\u9fff]{2,}", n)))
    for name in forms:
        before, after = title_names._ascii_edges(name)
        for match in re.finditer(before + re.escape(name) + after, body, re.IGNORECASE):
            found = next((i for i in sorted(openings) if i >= match.end()), None)
            if found is None:
                continue
            lead = "".join(char for char in body[match.end():found] if not char.isspace())
            if (not lead or (len(lead) <= NAME_QUOTE_DISTANCE
                             and (lead[-1] in NAME_QUOTE_SPEECH_VERBS or lead.endswith(NAME_QUOTE_SPEECH_WORDS))
                             and not lead.endswith(NAME_QUOTE_NOUNS)
                             and not any(unicodedata.category(char)[0] in {"P", "S"} for char in lead))):
                closing = openings[found]
                if (closing is not None
                        and sum(not char.isspace() for char in body[found + 1:closing]) <= NAME_QUOTE_EMPHASIS_MAX):
                    continue
                return True
    return False


def _participant_aliases(ctx: Ctx) -> list[str]:
    return [str(alias).strip() for group in ctx.session.get("participants") or []
            for alias in group if str(alias).strip()]


def title_checks(cand: TitleCandidate, names: Sequence[str], subtitles: str, *,
                 envelope_error: str = "", published: tuple[str, ...] = (), batch: Sequence[str] = (),
                 non_formal: Sequence[title_names.NonFormal] = (), formal: Sequence[str] = (),
                 self_report: bool = True, name_aliases: Sequence[str] = (), cid: str = "") -> TitleChecks:
    """The deterministic checks on one candidate (TITLE_RULES).  Each rule it breaks is named once in `reasons`;
    `score` counts the rules the candidate passes (len(TITLE_RULES) is perfect).  `subtitles` is the final SRT with
    the speaker labels where there are any: quoted words are checked against it by the repo's checker
    (title_quote_check; skill section 8 items 1-2: what that person said, verbatim or cut down).
    `non_formal` are the non-formal spellings of a name found in the body (title_names); `formal` the formal names the
    clip's subtitles mention.  `batch`: the titles the other clips of this batch already have
    (title_history.recent_titles).  `self_report=False` leaves out the rules on the writer's own account of its
    candidate (SELF_REPORT): a title written without one (the review's) is judged by the skill's judge instead.  With
    the clip's `cid`, a title on a moment the owner refused as such fails (title_verdicts.refused_lines, as the cover)."""
    from src.autoslice.title_quote_check import check_title_quotes

    title = str(cand.get("title", "")).strip()
    failed: dict[str, str] = {}
    if title_history.duplicate_title(title, published):
        failed["published_duplicate"] = "标题与已发标题重复，请依据本片字幕重写"
    if leaked := label_as_name(title, subtitles):
        failed["label_as_name"] = LABEL_REASON.format(leaked)
    if alike := batch_alike(title, names, batch):
        failed["batch_opener"] = (f"开头「{opener(title)}」和本批已起的「{alike[0]}」一样；同一批的片各用各的开头和句式，"
                                  "从本片最好笑的那一下起句")
    banned = gates.title_banned(title)
    if banned:
        failed["banned"] = "禁词：" + ",".join(banned)
    envelope = parse_talk_title(title)
    if _name_quote_frame(envelope.body if envelope is not None else title, names, subtitles, name_aliases):
        failed["name_quote_frame"] = NAME_QUOTE_REASON
    if cid and (refused := title_verdicts.refused_lines(cid, [envelope.body if envelope else title], subtitles, names, "标题")):
        failed["owner_refused_moment"] = "；".join(refused)
    if envelope is None:
        failed["prefix"] = f"前缀不是【{channel.HOST}】或【{channel.HOST}×出场者】"
    on_stage = [str(x).strip() for x in (cand.get("on_stage") or []) if str(x).strip()]
    unknown = [n for n in on_stage if n not in names]
    if not on_stage:
        failed["on_stage_known"] = "on_stage 为空，未列出出场参与者"
    elif unknown:
        failed["on_stage_known"] = "出场者不在参与者名单：" + "、".join(unknown)
    not_named = [n for n in on_stage if n not in title]
    if not_named:
        failed["named"] = "标题未点名出场者：" + "、".join(not_named)
    involved = [str(x).strip() for x in (cand.get("involved") or []) if str(x).strip()]
    # a person the writer says the title is misread without, when the clip knows a name for them (a participant or a
    # formal name its subtitles mention): 「另一位通话同伴」 names nobody and is not checked here
    left_out = [n for n in dict.fromkeys(involved) if n not in HOST_NAMES
                and any(n in known or known in n for known in (*names, *formal)) and not title_names.named_in(n, title)]
    if left_out:
        failed["involved_named"] = "标题里没有这个人的名字，少了会读歪：" + "、".join(left_out)
    partners = tuple(dict.fromkeys(n for n in on_stage if n not in HOST_NAMES))
    if (envelope_error or (envelope is None and partners)
            or (envelope is not None and set(envelope.partners) != set(partners))):
        failed["prefix_names"] = f"前缀未写出场者或与出场名单不一致（应为【{channel.HOST}×…】）"
        if envelope_error:
            failed["prefix_names"] += "：" + envelope_error
    # a guest line labelled 连线 / 未具名嘉宾 is nobody's in particular: two short names or 队友 may stand before it
    quotes = check_title_quotes(title, subtitles, unidentified=(GUEST_LABEL, UNNAMED), people=names)
    if quotes["status"] != "PASS":
        failed["quotes"] = "引号核对未过：" + ",".join(quotes["reason_codes"])
    if non_formal:
        failed["canonical_names"] = "名字写法不是正式写法：" + "；".join(
            f"{n['written']} 应写成 {n['formal']}" for n in non_formal)
    publish = publish_gate_violations(str(cand.get("title", "")))   # the same gate as step 8, raw codes into reasons
    if not self_report:
        failed = {k: v for k, v in failed.items() if k not in SELF_REPORT}
    reasons: list[str] = []
    failed_keys: list[str] = []
    for key in TITLE_RULES:
        if key == "publish_gate":
            if publish:
                reasons.extend(publish)
                failed_keys.append(key)
        elif key in failed:
            reasons.append(failed[key])
            failed_keys.append(key)
    return {"ok": not failed_keys, "reasons": reasons, "failed": failed_keys,
            "score": len(TITLE_RULES) - len(failed_keys)}


ONLINE_RECHECK = ("quotes", "label_as_name", "name_quote_frame")  # objections recorded; the online title stays
TITLE_RECEIPT_HINT = ("lane_publish.py metadata-plan / metadata-run / metadata-verify-live（第 90 步；改后登记表改绑这条稿件），"
                      "再 manual_lane redo --from 8 重建修订依据")


def online_title_breaks(ctx: Ctx, names: Sequence[str], online: str) -> list[str]:
    """Why the published title a revision would keep is wrong on the revision's subtitles and speakers: the rules that
    read the subtitles (ONLINE_RECHECK); [] when it still holds.  Owner 11-23 (U467), after the speakers of three collab
    clips were redone from his labels: 「所以这个标题可能需要重起，你去看一眼」 — 625460's title quoted a line the labels gave
    to two people, and the revision had kept it without looking.  No judge is asked: the cover the title was published
    with is not this round's, and the subtitles' facts are what ONLINE_RECHECK reads.  What this finds does not replace
    the title: the revision keeps it and records these reasons with it (title_acceptance "online_kept"); only the owner
    gives a published manuscript another title (title_owner_verdicts approved / retitle)."""
    _track, _lines, srt_text = title_inputs(ctx, names)
    checks = title_checks(cast(TitleCandidate, {"title": online, "on_stage": list(names)}), names, srt_text,
                          self_report=False, name_aliases=_participant_aliases(ctx))
    why, at = {}, 0
    for key in (k for k in TITLE_RULES if k in checks["failed"]):     # reasons are in rule order; the gate gives several
        width = len(publish_gate_violations(online)) if key == "publish_gate" else 1
        why[key] = "；".join(checks["reasons"][at:at + width])
        at += width
    return [why[k] for k in ONLINE_RECHECK if k in why]


def checks_on(ctx: Ctx, title: str) -> TitleChecks:
    """Step 6's checks on a whole title written after step 6 (the review's rewrite): the same `title_checks`, on the
    chosen candidate's reading of the story (on_stage, involved, swap, punchline person) with the new title, against
    this batch's and the published titles.  11-23: the review rewrote 443680's title to open like another clip of the
    batch (「游戏里…」) and to put a guest's proposal in the host's mouth, past checks it only partly repeated."""
    names = participant_names(ctx.session)
    track, _lines, srt_text = title_inputs(ctx, names)
    path = ctx.clip_dir / "title/candidates.json"
    chosen = (json.loads(path.read_text(encoding="utf-8")).get("chosen") or {}) if path.exists() else {}
    envelope = parse_talk_title(title)
    cand = cast(TitleCandidate, {**chosen, "title": title})
    if not chosen.get("on_stage"):      # no candidate of step 6 (an owner's title): the prefix says who is on stage
        cand["on_stage"] = [HOST, *(envelope.partners if envelope is not None else ())]
    history = title_history.recent_titles(ctx.state.path, ctx.clip_dir, str(ctx.state.data["clip"].get("cid") or ""),
                                          ctx=ctx)
    formal = title_names.canonical_names(title_authority.subtitle_text(track), names)
    cid = str(ctx.state.data["clip"].get("cid") or "")
    title_verdicts.required()     # the refused-moment check rests on it: an unreadable asset stops the step
    return title_checks(cand, names, srt_text, published=history.published_titles, batch=history.batch,
                        non_formal=formal.non_formal(envelope.body if envelope is not None else title),
                        formal=[e.canonical for e in formal.entries], self_report=False,
                        name_aliases=_participant_aliases(ctx), cid=cid)


def _feedback_text(candidates: Sequence[TitleCandidate], coverage: LandingCoverage | None = None) -> str:
    lines = ["上一轮候选没有一条通过自检和验收，请针对下面的原因重写（编辑方法不变）：",
             *(coverage_feedback(coverage) if coverage else [])]
    for i, cand in enumerate(candidates, 1):
        reasons = list(cand["checks"]["reasons"])
        judge = cand.get("judge") or cast(TitleJudge, {})
        if judge and (j_reasons := judged_whole(judge)):
            reasons.append("判官：" + "；".join(j_reasons) + title_pair.pair_fail_note(judge))
        lines.append(f"候选 {i}（{cand.get('title', '')}）：" + ("；".join(reasons) if reasons else "通过"))
        if isinstance(br := cand.get("blind_read"), Mapping) and br.get("verdict") in {"REJECT", "DOWNRANK"}:
            tag = "看不懂（淘汰）" if br.get("verdict") == "REJECT" else "全剧透无悬念（降权）"
            why = str(br.get("why") or "").strip()
            lines.append(f"零上下文路人盲读：{tag}{' — ' + why if why else ''}")
        lines += cover_blind_read.feedback_lines(cand)
    return "\n".join(lines)


def _title_body(title: str) -> str:
    envelope = parse_talk_title(title)
    return envelope.body if envelope is not None else title


def _fact_premise(ctx: Ctx) -> tuple[list[str], str]:
    """Known session participants and verified background passed into Fact Judge v2 as given premises."""
    session = ctx.session if isinstance(ctx.session, Mapping) else {}
    names = participant_names(session)
    parts: list[str] = []
    if date := str(session.get("recording_date") or "").strip():
        parts.append(f"录播日期：{date}")
    alias_notes: list[str] = []
    for group in session.get("participants") or []:
        if not group:
            continue
        canon = str(group[0]).strip()
        if not canon or unknown_participant(canon):
            continue
        aliases = [str(a).strip() for a in group[1:] if str(a).strip() and str(a).strip() != canon]
        if aliases:
            alias_notes.append(f"{canon}（别名：{'/'.join(aliases)}）")
    if alias_notes:
        parts.append("人物称呼对应：" + "；".join(alias_notes))
    shared = [
        "与".join(str(x).strip() for x in pair if str(x).strip())
        for pair in (session.get("shared_path") or [])
        if isinstance(pair, Sequence) and not isinstance(pair, (str, bytes))
    ]
    shared = [s for s in shared if s]
    if shared:
        parts.append("共用声路（同屋同麦出声）：" + "；".join(shared))
    for key, label in (("session_title", "直播间/场次标题"), ("stream_title", "直播间/场次标题"),
                       ("topic", "场次主题"), ("background", "场次背景"), ("premise", "已知前提")):
        val = session.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(f"{label}：{val.strip()}")
    if getattr(ctx, "clip_dir", None) is not None:
        if comp := _compilation_context(ctx).strip():
            parts.append(comp)
        from . import chat_window, subtitle_track
        if (ctx.clip_dir / "subs/final.srt").is_file():
            if ra := chat_window.read_aloud_block(ctx.clip_dir, subtitle_track.read_track(ctx.clip_dir)):
                parts.append(ra)
    return names, "\n".join(parts)


def _majority_passed(verdicts: Sequence[Mapping[str, object]]) -> bool:
    """Strictly more than half of `verdicts` say PASS (1/1 first-pass PASS, 2/2 legacy, or 2/3 review majority)."""
    return sum(1 for r in verdicts if r.get("overall") == "PASS") * 2 > len(verdicts)


def title_judge(ctx: Ctx, call_id: str, track_lines: str, title: str, cover_lines: Sequence[str],
                cpa_calls: list[CpaEvent], *, exaggeration_support: str = "", pair: bool = False) -> TitleJudge | StepOutcome:
    """The skill's acceptance judges, the one interface every title that goes out passes (step 6's pick, the review's
    rewrite, a re-judge under a newer skill):
    - the fact judge v2 (section 八 item 3, references/judge-prompt.md): receives known session participants/premises,
      outputs 6-field JSON with `*_hit_rule == "none"` forced to PASS; run 1 PASS passes directly, and only when run 1
      FAILs (title or cover) are runs 2 and 3 dispatched in parallel for a 2/3 majority vote;
    - with `pair`, the pair judge (section 五 题封成对, references/pair-judge-prompt.md) once the fact judge passes
      (title_pair_judge.attach).

    `overall` is the title's verdict.  `cover` is the fact judge's verdict on the cover lines, apart: step 6 rewrites a
    cover text that fails and keeps the title.  Returns the verdict (each run, the authority hashes, the
    `exaggeration_support` the fact judge was shown: a re-judge of a receipt's title takes it from
    title_acceptance.support_of_receipt), or the failed outcome when CPA cannot be reached."""
    participants, premise = _fact_premise(ctx)
    prompt, _sources = title_authority.judge_prompt(track_lines, title, cover_lines,
                                                   participants=participants, premise=premise, exaggeration_support=exaggeration_support)
    cid = publication_cid(str(ctx.state.data["clip"]["cid"]))   # the owner's own words on this manuscript: taken as given
    owner_words = next((clip["owner_comment"].strip() for clip in title_verdicts.required().clips if clip["cid"] == cid), "")
    if owner_words:
        prompt += "\n\n=== 本片频道主原话（仅供明确表达的意图读法）===\n" + owner_words
    Ask = tuple[str, str, int, Callable[[object], title_authority.JudgeVerdict]]
    asks: list[Ask] = [(f"{call_id}-{run}", prompt, run, title_authority.judge_verdict)
                       for run in range(1, title_authority.JUDGE_RUNS + 1)]
    observed: dict[str, CpaEvent] = {}
    observed_lock = threading.Lock()

    def dispatch(a: Ask) -> CpaEvent:
        try:
            record = judge_reuse.request(ctx, a, _ask_cpa)
        except Exception as exc:
            with observed_lock:
                observed[a[0]] = {"call_id": a[0], "rc": 1, "purpose": "title-judge",
                                  "stderr_tail": f"{type(exc).__name__}: {exc}"[:800]}
            raise
        with observed_lock:
            observed[a[0]] = record
        return record

    runs: list[JudgeRun] = []
    fallback_models: list[str] = []

    def ask_all(batch: Sequence[Ask]) -> StepOutcome | None:
        try:
            records = parallel.run(batch, dispatch, provider="cpa")
        finally:
            cpa_calls.extend(_log(observed[a[0]]) for a in batch if a[0] in observed and not observed[a[0]].get("_judge_input_reused"))
        for (run_id, _prompt, _run, verdict), record in zip(batch, records, strict=True):
            if not _cpa_ok(record):
                return _fail("CPA_CALL_FAILED", record.get("stderr_tail", ""), cpa=cpa_calls)
            try:     # an answer that cannot be read as the judge's verdict is no conclusion: never a FAIL (60-title)
                judged = verdict(_json_from_text(record["response_text"]))
            except (ValueError, title_authority.UnreadableVerdict) as exc:
                return _fail("CPA_CALL_FAILED", f"{run_id}: 回包读不成判官的结论（{exc}），不记成过也不记成不过", cpa=cpa_calls)
            runs.append(cast(JudgeRun, {**judged, **judge_run_fallback(run_id, record, fallback_models)}))
        return None

    if failed_call := ask_all(asks):
        return failed_call
    if runs[0]["overall"] != "PASS" or cast(title_authority.FactVerdict, runs[0])["cover"]["overall"] != "PASS":
        if failed_call := ask_all([(f"{call_id}-{run}", prompt, run, title_authority.judge_verdict)
                                   for run in range(title_authority.JUDGE_RUNS + 1, title_authority.JUDGE_REVIEW_RUNS + 1)]):
            return failed_call
    failed = [] if _majority_passed(runs) else [r for r in runs if r["overall"] != "PASS"]
    cover_runs = [cast(title_authority.FactVerdict, r)["cover"] for r in runs]
    cover_ok = _majority_passed(cover_runs)
    cover_reasons = [] if cover_ok else list(dict.fromkeys(x for c in cover_runs if c["overall"] != "PASS" for x in c["fail_reasons"]))
    out: TitleJudge = {"overall": "FAIL" if failed else "PASS",
                       "fail_reasons": list(dict.fromkeys(x for r in failed for x in r["fail_reasons"])),
                       "runs": runs, "cover": {"overall": "PASS" if cover_ok else "FAIL", "fail_reasons": cover_reasons},
                       "authorities": title_authority.judge_authorities(),     # the skill and both judges' prompts
                       "exaggeration_support": exaggeration_support.strip()}
    if fallback_models:
        out["fallback_models"] = fallback_models
    if pair and (failed_pair := title_pair_judge.attach(ctx, cast("dict[str, Any]", out), call_id, track_lines, title,
                                                        cover_lines, cpa_calls)):
        return failed_pair
    return out


def cover_lines_on_cover(ctx: Ctx) -> list[str] | None:
    """The cover lines a title is judged with after step 6 (title_current, the review's rewrite): title/candidates.json's,
    or None under an imported cover, which brings its own text (cover_import)."""
    if cover_import.imported_cover(ctx) is not None:
        return None
    path = ctx.clip_dir / "title/candidates.json"
    return [str(x) for x in (json.loads(path.read_text(encoding="utf-8")).get("cover_lines") or [])] if path.exists() else []


def with_cover_of(judged: TitleJudge, cover: Sequence[str] | None) -> TitleJudge:
    """`judged` as the receipt records it: without a verdict on cover lines no cover shows (`cover` None: imported)."""
    return judged if cover is not None else cast(TitleJudge, {k: v for k, v in judged.items() if k != "cover"})


def judged_whole(judged: TitleJudge) -> list[str]:
    """Reasons a title or its cover text failed the judge ([] when both pass)."""
    cover = judged.get("cover")
    return [*((judged["fail_reasons"] or ["标题未通过判官"]) if judged["overall"] != "PASS" else []),
            *("封面字：" + x for x in ((cover.get("fail_reasons") or (["未通过判官"] if cover.get("overall") != "PASS" else [])) if cover else []))]


def title_inputs(ctx: Ctx, names: Sequence[str]) -> tuple[list[TrackCue], str, str]:
    """Final cues with speaker labels as numbered lines and SRT for quote checks."""
    from . import subtitle_track
    from .guest_identity import saved_lines

    from . import voice_kind
    track = subtitle_track.read_track(ctx.clip_dir)
    rename = title_authority.speaker_names(names, host=HOST, guest_label=GUEST_LABEL)
    if voice_kind.solo_played_media_for_title(ctx, track):
        rename[GUEST_LABEL] = voice_kind.PLAYED_MEDIA_LABEL
    elif unnamed_guests(ctx, track):
        rename[GUEST_LABEL] = UNNAMED
    known = saved_lines(ctx)      # guest lines told apart (guest_identity): labelled with her name
    labelled = [cast("TrackCue", {**c, "speaker": known[i]}) if i in known else c for i, c in enumerate(track, 1)]
    return track, title_authority.numbered_lines(labelled, rename), title_authority.speaker_srt(labelled, rename)


def _cover_words(ctx: Ctx, track: Sequence[TrackCue], names: Sequence[str], words: Sequence[str]) -> list[str]:
    from .guest_identity import saved_lines

    return cover_guests.attributed_lines(track, saved_lines(ctx), words, names, host_label=HOST)


def title_current(ctx: Ctx, cpa_calls: list[CpaEvent], *, frame_only: bool = False) -> StepOutcome | str:
    """The title that goes out, judged by the skill as it is now: when its receipt's judges read another version
    (title_acceptance.stale), the fact judge is asked again on the same title, the subtitles and the cover lines.
    Passing rewrites the receipt with the new verdict, same writer; failing stops with NOT_ACCEPTED (redo from step 6).
    A published title a revision keeps is not judged (title_acceptance UNJUDGED).  Returns that failure, or
    the PROCESS line ("" when the receipt was already the current skill's).  Step 8 and step 10 call it before a
    package is built and before anything is sent.  A made upload plan permits only the mechanical frame recheck."""
    kept = title_acceptance.accepted(ctx.clip_dir)
    frame_objection: list[str] = []
    owner_frame_note = ""
    if kept and kept.get("by") in {"step6", "review", "reviewer", "owner", "online", "online_kept"}:
        names = participant_names(ctx.session)
        try:        # the subtitles add the speakers they name to the frame check's names: unreadable stops the step
            _track, _lines, srt_text = title_inputs(ctx, names)
        except OSError as exc:
            raise InputUnreadable("本片字幕（标题写法检查的名字）", exc) from exc
        title = str(kept["title"])
        checks = title_checks(cast(TitleCandidate, {"title": title, "on_stage": names}), names, srt_text,
                              self_report=False, name_aliases=_participant_aliases(ctx))
        if "name_quote_frame" in checks["failed"]:
            frame_objection = [NAME_QUOTE_REASON]
            owner = kept["by"] == "owner"
            approved = title_verdicts.required().approved(str(ctx.state.data["clip"].get("cid") or ""))
            envelope = parse_talk_title(title)
            owner = owner or bool(approved and envelope and normalize.canon_text(envelope.body.strip())[0]
                                  == normalize.canon_text(approved["title_body"].strip())[0])   # step 6 canons the owner's body
            if owner:
                owner_frame_note = f"频道主定题触发写法检查，照样保留：{NAME_QUOTE_REASON}"
                frame_objection = []
                if kept["by"] == "owner":
                    return owner_frame_note
            elif kept["by"] in {"step6", "review", "reviewer"}:
                return _fail(title_acceptance.NOT_ACCEPTED, f"标题「{title}」未通过写法检查：{NAME_QUOTE_REASON}；从第 6 步重做",
                             cpa=cpa_calls)
    if frame_only:
        receipt = None
    else:
        current = title_authority.judge_authorities()
        receipt = title_acceptance.stale(ctx.clip_dir, current)
    if receipt is None:
        if frame_objection and kept and NAME_QUOTE_REASON not in cast("Sequence[str]", kept.get("objections") or ()):
            objections = [*cast("Sequence[str]", kept.get("objections") or ()), *frame_objection]
            title_acceptance.write(ctx.clip_dir, title, "online_kept", cast("Mapping[str, object] | None", kept.get("judge")),
                                   objections=objections,
                                   cover_lines=cast("Sequence[str] | None", kept.get("cover_lines")),
                                   involved=cast("Sequence[str] | None", kept.get("involved")),
                                   retitle_evidence=cast("str | None", kept.get("retitle_evidence")))
            return f"沿用的线上标题触发写法检查，照样沿用；异议记进 {title_acceptance.RECEIPT}：{NAME_QUOTE_REASON}"
        return owner_frame_note
    title, by = str(receipt.get("title") or "").strip(), str(receipt["by"])
    judge = receipt.get("judge")
    old = judge.get("authorities") if isinstance(judge, dict) else None
    versions = (" / ".join(str(a.get("sha256", ""))[:8] for a in (old if isinstance(old, list) else [])
                           if isinstance(a, Mapping)) or "没有记录") + " → " + " / ".join(str(a["sha256"])[:8] for a in current)
    _track, lines, _srt = title_inputs(ctx, participant_names(ctx.session))
    cover = cover_lines_on_cover(ctx)
    judged = title_judge(ctx, "current-title-judge", lines, title, cover or [], cpa_calls, pair=bool(cover),
                         exaggeration_support=title_acceptance.support_of_receipt(receipt, title))
    if isinstance(judged, StepOutcome):
        judged.note += f"；{owner_frame_note}" if owner_frame_note else ""
        return judged
    judged = with_cover_of(judged, cover)
    kept_cover = cover if (cover and isinstance(judged.get("cover"), dict) and judged["cover"].get("overall") == "PASS") else None
    involved = cast("Sequence[str] | None", receipt.get("involved"))
    retitle_evidence = cast("str | None", receipt.get("retitle_evidence"))
    if why := judged_whole(judged):
        return _fail(title_acceptance.NOT_ACCEPTED,
                     f"标题「{title}」是按另一版标题技能判过的（{versions}），按现行技能重判不过："
                     + "；".join(why)[:300] + "；从第 6 步重做"
                     + (f"；{owner_frame_note}" if owner_frame_note else ""), cpa=cpa_calls)
    if frame_objection:
        title_acceptance.write(ctx.clip_dir, title, "online_kept", judged, objections=frame_objection, cover_lines=kept_cover, involved=involved, retitle_evidence=retitle_evidence)
        return f"沿用的线上标题触发写法检查，照样沿用；异议记进 {title_acceptance.RECEIPT}：{NAME_QUOTE_REASON}"
    title_acceptance.write(ctx.clip_dir, title, by, judged, cover_lines=kept_cover, involved=involved,
                           retitle_evidence=retitle_evidence,
                           reviewer=cast("str | None", receipt.get("reviewer")),
                           review_reason=cast("str | None", receipt.get("review_reason")))
    return (f"标题是按另一版标题技能判过的（{versions}），按现行技能重判，判官都过：{title}"
            + (f"；{owner_frame_note}" if owner_frame_note else ""))


UNNAMED, PLAYED_MEDIA_TAG = "未具名嘉宾", "播放声源"
SPEAKER_LABELS = (GUEST_LABEL, UNNAMED, PLAYED_MEDIA_TAG)   # speaker tags, never names


LABEL_REASON = "「{}」是说话人标签，不是名字；写字幕里叫出的名字，认不出就写“队友”这类泛称或不写"


def label_as_name(text: str, subtitles: str) -> str:
    """The speaker label `text` writes as if it were a word of the clip: one of SPEAKER_LABELS that the subtitles'
    lines never say (their [speaker] tags aside).  Title, cover text and the review's title fix all go out under it."""
    said = re.sub(r"^\[[^\]]+\]\s*", "", subtitles, flags=re.M)
    return next((w for w in SPEAKER_LABELS if w in text and w not in said), "")


def unnamed_guests(ctx: Ctx, track: Sequence[TrackCue]) -> bool:
    """True when other speakers are live participants with no known name (never played media voices)."""
    from . import voice_kind
    if len(participant_names(ctx.session, visual=True)) > len(participant_names(ctx.session)):
        return True
    return (not [n for n in participant_names(ctx.session) if n != HOST]
            and any(c.get("speaker") == GUEST_LABEL for c in track) and not voice_kind.is_played_media(ctx))


def _speaker_note(track: Sequence[TrackCue], names: Sequence[str], *, anonymous: bool = False, played_media: bool = False) -> str:
    if not any(c.get("speaker") for c in track):
        return "字幕没有说话人标签：判断不了是谁说的，就不写说话人。"
    if played_media:
        return "每句前的 [说话人] 来自 speaker.srt（已核对）；[播放声源] 是片中播放的歌曲、视频对白、录音或游戏台词（不是连线嘉宾）。"
    if anonymous:
        return "每句前的 [说话人] 来自 speaker.srt（已核对）；[未具名嘉宾] 是身份未知的说话角色。"
    guest = title_authority.speaker_names(names, host=HOST, guest_label=GUEST_LABEL).get(GUEST_LABEL)
    others = [n for n in names if n != HOST]
    if guest:
        tail = f"；本场连线只有一位，标作 [{guest}]。"
    elif len(others) >= 2:
        tail = (f"；标着 [{'] / ['.join(others)}] 的句子已按识别器的说话人分组和对话证据定到那位嘉宾，可以写成她说的；"
                f"[{GUEST_LABEL}] 是本场连线的{'、'.join(others)}中认不出是哪位的一句：正文可以点名本场连线的人，"
                "这样的句子只有字幕里叫出名字时才写成那个人说的。")
    else:
        tail = f"；[{GUEST_LABEL}] 是{channel.HOST}以外的连线方。"
    return "每句前的 [说话人] 来自 speaker.srt（已核对），引语归属以它为准" + tail


def _host_stop(ctx: Ctx, understanding: title_understanding.Understanding, track: Sequence[TrackCue], *,
               owner_chose: bool, cpa_calls: list[CpaEvent]) -> StepOutcome | None:
    """The stop of a clip the reading finds is not about the host (title_understanding.not_about_host: NOT_ABOUT_HOST,
    or NO_HOST_LINES when step 4 labelled none of its lines hers), or None.  Clips the owner asked for go on: he chose
    its title or said its draw (`owner_chose`), or it was seated for his mark in the chat (clip_init.owner_marked).  So
    does the revision of a published clip (`revised_from`): it is already out and whether it stays is the owner's call,
    not this reading's (agent's choice, 11-24)."""
    from .clip_init import owner_marked

    if owner_chose or isinstance(ctx.state.data.get("revised_from"), dict):
        return None
    found = title_understanding.not_about_host(understanding, [c.get("speaker") for c in track])
    if found is None or owner_marked(ctx.state.data["clip"]):
        return None
    reason, note = found
    return _fail(reason, note, cpa=cpa_calls, process=[note])


def _owner_pair_round(ctx: Ctx, names: Sequence[str], srt_text: str, body: str, cover_text: str,
                      history: title_history.TitleHistory, formal: title_names.CanonicalNames, cid: str,
                      understanding: title_understanding.Understanding) -> TitleRound:
    """The round of a clip whose title and cover text the owner wrote himself: his pair is its one candidate, accepted
    as he wrote it (the cover text one whole sentence, one line: how it breaks is the cover image's).  No writer is
    asked and no judge: the checks still run and are recorded (a broken one shows in PROCESS, as for his title alone)."""
    partners = [n for n in names if n not in HOST_NAMES]
    envelope_error = ""
    try:
        title = render_talk_title(body, partners)
    except EnvelopeError as exc:
        title, envelope_error = body, str(exc)
    cand: TitleCandidate = {"title": title, "title_body": body, "on_stage": list(names), "cover_lines": [cover_text],
                            "cover_mode": title_pair.mode_of([cover_text]), "owner_approved": True, "owner_pair": True,
                            "round": 0, "accepted": True}
    cand["checks"] = title_checks(cand, names, srt_text, envelope_error=envelope_error,
                                  published=history.published_titles, batch=history.batch,
                                  non_formal=formal.non_formal(body), formal=[e.canonical for e in formal.entries],
                                  name_aliases=_participant_aliases(ctx), cid=cid)
    candidates = [cand]
    return {"call_id": "owner", "parsed": {"candidates": [], "order": []}, "candidates": candidates, "order": [0],
            "coverage": landing_coverage(candidates, understanding["merged"]["landings"])}


def _title_rounds(ctx: Ctx, names: Sequence[str], cpa_calls: list[CpaEvent], *,
                  avoid_title: str = "", fresh_attempt: int = 0, fresh_request: str = "",
                  prior_notes: list[str] | None = None
                  ) -> tuple[list[TitleRound], title_authority.EditorialMethod, title_history.TitleHistory,
                             title_understanding.Understanding, title_verdicts.OwnerVerdicts,
                             graph_context.GraphRecord] | StepOutcome:
    """Round 0 is the first candidate round; then up to TITLE_MAX_REGEN regenerations with the failed checks and the
    judges' reasons as feedback, until a candidate passes.  The writer's prompt is title_writer.writer_prompt.  When a
    valid earlier acceptance receipt exists and no fresh title was asked (and neither an owner-approved title nor a
    published revision governs), that earlier title enters round 0 as one more candidate (`prior_accepted=True`) and
    goes through the exact same checks and judges.  In each round the candidates that pass the deterministic checks go
    to the judges (title_judge: the fact judge, then the pair judge) one after another (any passing `prior_accepted`
    candidate first, then generated candidates in the writer's order, the higher 看点 layer first, at most
    JUDGED_PER_ROUND of them); a judged PASS ends the rounds.

    The owner's own words (title_verdicts.approved): when he wrote the title and the cover text both, they are the one
    candidate, taken as they are (no writer, no judge: `owner_pair`); when he wrote only the title, the writer is told
    so and writes cover texts for it, and every candidate carries his title."""
    notes = prior_notes if prior_notes is not None else []
    want_fresh = fresh_attempt > 0 or bool(fresh_request)
    loaded = title_acceptance.load_receipt(ctx.clip_dir)
    if want_fresh and not avoid_title and loaded.receipt is not None:
        avoid_title = str(loaded.receipt["title"]).strip()
    try:
        cid = str(ctx.state.data["clip"].get("cid") or "")
        method = title_authority.load_title_editorial_method()
        verdicts = title_verdicts.load_verdicts()
        gate_text = gate_section()
    except (title_authority.AuthorityError, TitlePolicyError) as exc:
        return _fail("TITLE_AUTHORITY_MISSING", str(exc), cpa=cpa_calls, process=notes)
    approved = verdicts.approved(cid)
    track, lines, srt_text = title_inputs(ctx, names)
    calls_before = len(cpa_calls)
    graph = graph_context.for_clip(ctx, track)      # the one background read (the tags and the review take the same)
    understanding_or_fail = title_understanding.understand(ctx, lines, cpa_calls, graph=graph,
                                                           peers=peer_clips.titles(ctx.clip_dir))
    if isinstance(understanding_or_fail, StepOutcome):
        return StepOutcome(understanding_or_fail.ok, reason=understanding_or_fail.reason,
                           note=understanding_or_fail.note, cpa=understanding_or_fail.cpa,
                           process=[*notes, *understanding_or_fail.process])
    understanding = understanding_or_fail
    retitle = verdicts.retitle(cid)
    if stop := _host_stop(ctx, understanding, track, owner_chose=bool(approved or retitle), cpa_calls=cpa_calls):
        return StepOutcome(stop.ok, reason=stop.reason, note=stop.note, cpa=stop.cpa, process=[*notes, *stop.process])
    revises = isinstance(ctx.state.data.get("revised_from"), dict)
    prior_receipt: dict[str, object] | None = None
    if loaded.status == "corrupt":
        notes.append(f"已显式要求重新起标题（原过判记录已损坏：{loaded.error}），重新生成候选" if want_fresh
                     else f"原有过判记录损坏（{loaded.error}），不作为候选加入，正常生成候选")
    elif loaded.status == "unaccepted":
        if not want_fresh:
            notes.append(f"原有过判记录未通过验收（{loaded.error}），不作为候选加入，正常生成候选")
    elif loaded.status == "ok" and loaded.receipt is not None:
        if want_fresh:
            notes.append("已显式要求重新起标题，不沿用原有过判标题")
        elif approved or (revises and not retitle) or loaded.receipt.get("by") == "online_kept":
            prior_receipt = None
        elif retitle and loaded.receipt.get("retitle_evidence") != retitle["evidence"]:
            notes.append(f"频道主要求换标题（原话：{retitle['evidence']}），不沿用原有过判标题「{loaded.receipt['title']}」")
        elif loaded.receipt.get("pair_rules") != title_acceptance.PAIR_RULES and loaded.receipt.get("by") not in ("owner", "reviewer"):
            notes.append(f"原有过判标题「{loaded.receipt['title']}」不是按现行题封成对规则写的，连标题一起重写")
        else:
            prior_receipt = loaded.receipt
    if retitle and not approved:   # he said what the clip's draw is: titles are written from it
        understanding["merged"]["main_line"] = retitle["main_line"]
        understanding["merged"]["landings"] = title_understanding.owner_landing(retitle["punchline"])
        understanding["merged"]["punchline"] = retitle["punchline"]
    formal = title_names.canonical_names(title_authority.subtitle_text(track), names)
    mainline = title_understanding.writer_background(ctx, understanding, formal.prompt_text(), track, graph)
    approved_body = approved["title_body"] if approved else ""
    history = title_history.recent_titles(ctx.state.path, ctx.clip_dir, str(ctx.state.data["clip"].get("cid") or ""), ctx=ctx)
    known_canon = [c for c in writing_canon.load(ctx.clip_dir) if c["where"] in writing_canon.KNOWN_WHERE]
    forbid_old = title_pair.forbid_prior_title(want_fresh, fresh_request)
    sent_back = cover_rewind.words_sent_back(ctx)
    fresh_base = ""
    if want_fresh:
        if forbid_old and avoid_title:
            fresh_base = (
                "## 本次重起标题要求\n"
                f"已显式要求为本片重新起新标题：不得重复或沿用旧标题「{_title_body(avoid_title)}」"
                f"（完整标题「{avoid_title}」），请换新的切入或表达写出新候选。"
            )
        elif not sent_back:
            fresh_base = "## 本次重起标题要求\n已显式要求为本片重新起新标题，请写出新的标题候选。"
    if sent_back:     # the last pair came back (review, layout or step 6's checks)
        fresh_base += (("\n\n" if fresh_base else "") + "## 上一版题封被退回的原因（标题和封面字作为一对重写，都要避开）\n"
                       + "\n".join(f"- {why}" for why in sent_back))
    rounds: list[TitleRound] = []
    feedback = ""
    anonymous = unnamed_guests(ctx, track)
    speaker_note = _speaker_note(track, names, anonymous=anonymous)
    labels: list[str] = []
    if anonymous and len(participant_names(ctx.session, visual=True)) == len(participant_names(ctx.session)):
        speaker_note += (f"[{UNNAMED}] 是声纹听出的别人，不知道是谁：标题、前缀、封面都不要把这个标签当名字写；"
                         "字幕里叫出了对方的名字才写那个名字，认不出就写“队友”这类泛称或不写。")
    elif anonymous:
        labels = [str(g[0]).strip() for g in ctx.session.get("participants") or [] if g and unknown_participant(str(g[0]))]
        speaker_note += ("「连线」是身份未知的说话人标签，不是账号名；前缀和封面署名不要写它，on_stage 只写已知正式名。"
                         if all(n == "连线" for n in labels) else
                         "身份未知的说话人标签不是账号名；前缀和封面署名不要写标签，on_stage 只写已知正式名。")
    if approved and approved.get("cover_text"):     # he wrote the pair: it is the one candidate, as he wrote it
        return ([_owner_pair_round(ctx, names, srt_text, approved_body, approved["cover_text"], history, formal, cid,
                                   understanding)],
                method, history, understanding, verdicts, graph.record())
    inputs = title_writer.inputs_block(participants=names, speaker_note=speaker_note,
                                       compilation_context=_compilation_context(ctx))
    owner_pairs = verdicts.owner_pairs(cid)
    decided = title_writer.decided_block(approved_body) if approved else ""
    for round_no in range(TITLE_MAX_REGEN + 1):
        call_id = "title" if round_no == 0 else f"title-regen-{round_no}"
        fresh_block = ""
        if fresh_base:
            tag_parts = [f"请求 {fresh_request}" if fresh_request else "",
                         f"第 {fresh_attempt} 次尝试" if fresh_attempt > 0 else "",
                         f"第 {round_no + 1} 轮"]
            fresh_block = f"{fresh_base}\n（{' · '.join(p for p in tag_parts if p)}）"
        full_prompt = title_writer.writer_prompt(
            subtitles=lines, writer=method.writer, gates=gate_text, owner_pairs=owner_pairs, inputs=inputs,
            history=history.prompt(), mainline=mainline,
            retry=[fresh_block, feedback], decided=decided)
        record = _ask_cpa(ctx, call_id, full_prompt, purpose="title", json_object=True)
        cpa_calls.append(_log(record))
        if not _cpa_ok(record):
            return _fail("CPA_CALL_FAILED", record.get("stderr_tail", ""), cpa=cpa_calls, process=notes)
        try:
            parsed = _json_from_text(record["response_text"])
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):   # not the object the title prompt asks for (a bare list happened, TASK-11)
            return _fail("CPA_RESPONSE_UNPARSEABLE", record["file"], cpa=[*cpa_calls[:-1], record], process=notes)
        parsed_answer = cast(TitleAnswer, parsed)
        try:
            candidates = title_writer.read_answer(parsed_answer, decided=approved_body)
        except ValueError as exc:
            return _fail("CPA_RESPONSE_UNPARSEABLE", f"{record['file']}: {exc}",
                         cpa=[*cpa_calls[:-1], record], process=notes)
        if approved:      # the title is his: each pair carries it, whatever the writer put there
            for cand in candidates:
                cand["owner_approved"] = True
        if round_no == 0 and prior_receipt is not None:
            prior_title = str(prior_receipt["title"]).strip()
            raw_cover = prior_receipt.get("cover_lines")
            prior_cover = [cover_line(x) for x in raw_cover if isinstance(x, str) and x.strip()] if isinstance(raw_cover, list) else []
            raw_involved = prior_receipt.get("involved")
            prior_involved = [x.strip() for x in raw_involved if isinstance(x, str) and x.strip()] if isinstance(raw_involved, list) else []
            prior_mode = prior_receipt.get("cover_mode")
            if prior_mode not in ("giant", "blocks") and (cands_file := ctx.clip_dir / "title/candidates.json").is_file():
                try:
                    old_cands = json.loads(cands_file.read_text(encoding="utf-8"))
                    if isinstance(old_cands, dict):
                        m = old_cands.get("cover_mode") or (old_cands.get("chosen") or {}).get("cover_mode")
                        if m in ("giant", "blocks"):
                            prior_mode = m
                        else:
                            for old_c in old_cands.get("candidates") or []:
                                if isinstance(old_c, dict) and old_c.get("accepted") and old_c.get("cover_mode") in ("giant", "blocks"):
                                    prior_mode = old_c.get("cover_mode")
                                    break
                except (OSError, ValueError):
                    pass
            prior_cand: TitleCandidate = {
                "title": prior_title,
                "prior_accepted": True,
                "prior_title": prior_title,
                "support": title_acceptance.support_of_receipt(prior_receipt, prior_title),
                "prior_cover": _cover_words(ctx, track, names, prior_cover),
            }
            if prior_mode in ("giant", "blocks"):
                prior_cand["cover_mode"] = str(prior_mode)
            if prior_involved:
                prior_cand["involved"] = prior_involved
            candidates.append(prior_cand)
        written_order = title_writer.answer_order(parsed_answer, candidates, decided=approved_body)
        cover: list[str] = []          # the answer has no cover text of its own: each pair carries its own
        title_pair.prepare_candidates_cover(cast("Sequence[dict[str, object]]", candidates),
                                            lambda raw: _cover_words(ctx, track, names, [cover_line(x) for x in raw]))
        if attached := writer_cover_for_prior(candidates, written_order):
            notes.append(attached)

        def _eval_cand(cand: TitleCandidate, cand_idx: int) -> StepOutcome | None:
            value = cand["title_body"] if "title_body" in cand else cand["title"]
            raw_stage = cand.get("on_stage")
            title, name_fixes = (value, []) if approved else formal.fix_case(normalize.canon_text(value)[0])
            envelope_error = ""
            if "title_body" in cand:
                on_stage = list(dict.fromkeys(name.strip() for name in (raw_stage or []) if name.strip()))
                if on_stage and all(name in names for name in on_stage):
                    try:
                        title = render_talk_title(title, [name for name in on_stage if name not in HOST_NAMES])
                    except EnvelopeError as exc:
                        envelope_error = str(exc)
            cand["title"] = title
            envelope = parse_talk_title(title)
            if cand.get("prior_accepted"):
                cand["on_stage"] = [HOST, *(envelope.partners if envelope is not None else ())]
            body = envelope.body if envelope is not None else title
            cand["name_fixes"] = name_fixes
            cand["prefix_repeat"] = envelope is not None and title_names.prefix_repeat(envelope.partners, body)
            cand["checks"] = title_checks(cand, names, srt_text, envelope_error=envelope_error,
                                          published=history.published_titles, batch=history.batch,
                                          non_formal=formal.non_formal(body), formal=[e.canonical for e in formal.entries],
                                          name_aliases=_participant_aliases(ctx), cid=cid)
            title_pair.apply_for_ctx(cast("dict", cand), cover, names, ctx, track, owned=bool(approved))
            if cand.get("prior_accepted") and (dup_fail := _check_post_canon_duplicate(
                    ctx, cand, round_no, cand_idx, history.published_titles, known_canon, cpa_calls, notes)):
                return dup_fail
            if cand.get("prior_accepted") and verdicts.rejected_body(cid, lambda t: _body_match_keys(t, formal), cand["title"]):
                cand["checks"]["ok"] = False
                cand["checks"]["failed"].append("owner_rejected")
                cand["checks"]["reasons"].append("该标题已被频道主判差（否决），请换其他切入重起")
                cand["checks"]["score"] -= 1
            if (not approved and forbid_old and avoid_title
                    and _body_match_keys(cand["title"], formal).intersection(_body_match_keys(avoid_title, formal))):
                cand["checks"]["ok"] = False
                cand["checks"]["failed"].append("fresh_title_requested")
                cand["checks"]["reasons"].append("已显式要求重新起标题（a new title was asked），不能重复旧标题")
                cand["checks"]["score"] -= 1
            if anonymous:
                fake = (any(unknown_participant(n) for n in (cand.get("on_stage") or [])) or bool(
                    envelope and any(unknown_participant(n) for n in envelope.partners)) or
                    placeholder_as_person(ctx.session, cand["title"]))
                if fake:
                    cand["checks"]["ok"] = False
                    cand["checks"]["failed"].append("placeholder_identity")
                    cand["checks"]["reasons"].append(
                        "连线是身份未知的角色标签，不能作为合作账号或封面署名" if all(n == "连线" for n in labels)
                        else "身份未知是角色标签，不能作为合作账号或封面署名")
                    cand["checks"]["score"] -= 1
            cand["round"] = round_no
            cand["accepted"] = False
            return None

        for cand_idx, cand in enumerate(candidates):
            if eval_fail := _eval_cand(cand, cand_idx):
                return eval_fail
        # The selected pair still has to pass the cover checks in _settled_cover_text before it gets a receipt.
        coverage = landing_coverage(candidates, understanding["merged"]["landings"])
        order = title_writer.on_layer_first(written_order, candidates, coverage)
        rounds.append({"call_id": call_id, "parsed": parsed_answer, "candidates": candidates, "order": order,
                       "coverage": coverage})
        any_blind_ok = any(
            not candidates[i].get("prior_accepted") and candidates[i]["checks"]["ok"]
            and (candidates[i].get("blind_read") or {}).get("verdict") != "REJECT"
            for i in order
        )
        for k, cand, mark_pair in title_pair.iter_round_tries(
                candidates, order, approved=bool(approved), any_blind_ok=any_blind_ok,
                limit=JUDGED_PER_ROUND, fallback_cover=cover):
            if not approved and not cand.get("prior_accepted"):
                if not cover_blind_read.check_pair_lazy(
                        ctx, round_no=round_no, try_k=k, cand=cand, fallback_cover=cover,
                        cpa_calls=cpa_calls, notes=notes):
                    mark_pair(None)
                    continue
            cand_cover = title_pair.cand_cover_lines(cand, cover)
            judged = title_judge(ctx, f"title-judge-r{round_no}" + (f"c{k + 1}" if k else ""), lines, cand["title"],
                                 cand_cover, cpa_calls, exaggeration_support=title_authority.support_of(cand), pair=True)
            if isinstance(judged, StepOutcome):
                return StepOutcome(judged.ok, reason=judged.reason, note=judged.note, cpa=judged.cpa,
                                   process=[*notes, *judged.process])
            cand["judge"], cand["accepted"] = judged, not judged_whole(judged)
            mark_pair(cand["judge"])
            if cand["accepted"]:
                break
        if any(c.get("accepted") for c in candidates):
            break
        feedback = _feedback_text(candidates, coverage)
    notes.append(title_writer.chain_calls_line(title_writer.chain_call_counts(cpa_calls[calls_before:])))
    return rounds, method, history, understanding, verdicts, graph.record()


def _choose_title(rounds: Sequence[TitleRound]) -> tuple[TitleCandidate | None, bool]:
    """Each round's candidates in its order (the writer's, the higher 看点 layer first); the first
    accepted one (preferring an accepted `prior_accepted` candidate after the `owner_approved` and hard-veto filters),
    else the best (forced): the checks' score, a judged candidate before an unjudged one, the earlier in that order
    before the later.  Returns (chosen or None when there is no candidate, forced)."""
    ordered: list[TitleCandidate] = []
    for rnd in rounds:
        ordered += [rnd["candidates"][i] for i in rnd["order"]]
    if any(c.get("owner_approved") for c in ordered):      # the owner's pick is never replaced by another title
        ordered = [c for c in ordered if c.get("owner_approved")]
    ordered = [c for c in ordered if c.get("owner_approved") or not _HARD_VETO_RULES.intersection(c["checks"]["failed"])]
    if not ordered:        # his own title is his call, whatever an earlier title it now matches
        return None, True
    accepted = [c for c in ordered if c.get("accepted")]
    if accepted:
        prior = [c for c in accepted if c.get("prior_accepted")]
        return (prior[0] if prior else accepted[0]), False
    return max(ordered, key=lambda c: (c["checks"]["score"], "judge" in c)), True


def _cover_lines_shape_ok(lines: Sequence[str]) -> bool:
    return 1 <= len(lines) <= 3 and all(lines)


def writer_cover_for_prior(candidates: Sequence[TitleCandidate], order: Sequence[int]) -> str:
    """A kept accepted title whose receipt stored no cover lines takes the cover lines of the pair the writer put first
    this round, and is judged with them -- the pair judge reads them as one pair with the kept title (687120, 11-28:
    without them the kept title was chosen with no cover and the cover text written anew from 「缺少封面字」).  Returns
    the PROCESS line, or "" when nothing was attached."""
    prior = next((c for c in candidates if c.get("prior_accepted")), None)
    first = next((candidates[i] for i in order if not candidates[i].get("prior_accepted")), None)
    lines = list(first.get("cover_lines") or ()) if first is not None else []
    if prior is None or prior.get("prior_cover") or not _cover_lines_shape_ok(lines):
        return ""
    prior["prior_cover"] = lines
    return f"沿用的标题「{prior['title']}」没有存下封面字：用这一轮写手排第一的那一对的封面字（{' / '.join(lines)}），和沿用的标题一起判"


def _cover_regions(boxes: Mapping[str, list[list[int]] | None] | None) -> tuple[list[list[int]], list[list[int]]]:
    """The regions to blur (danmaku, avoiding people and faces) and the other people's boxes to keep."""
    danmaku = boxes.get("danmaku") if boxes else None
    person = boxes.get("person") if boxes else None
    guests = boxes.get("guest") if boxes else None
    faces = boxes.get("face") if boxes else None
    blur = blur_boxes(danmaku, list(person or []) + list(guests or []), COVER_FACE_BOX, faces)
    keep = [b for b in (guests or []) if not any(_rect_overlap(b, h) for h in COVER_PERSON_FALLBACK)]   # the other people only
    return blur, keep


def _shortened_cover(ctx: Ctx, cover: CoverRenderResult, cover_lines: list[str],
                     render: Callable[[list[str]], CoverRenderResult], cpa_calls: list[CpaEvent],
                     process: list[str], budget: RetryBudget | None = None) -> tuple[CoverRenderResult, list[str]]:
    """Compatibility entry to the shared composition and text feedback loop."""
    if not getattr(ctx, "_cover_layout_intent", None):
        ctx._cover_layout_intent = cover_layout_feedback.prepare(ctx, participant_names(ctx.session, visual=True))
    title_path = ctx.clip_dir / "title/title.txt"
    title = title_path.read_text(encoding="utf-8").strip() if title_path.exists() else ""
    return cover_layout_feedback.settle(ctx, cover, cover_lines, render, cpa_calls, process,
                                        budget or RetryBudget(COVER_RETRIES), title=title)


def _short_for_many(ctx: Ctx, title: str, cover_lines: list[str], names: Sequence[str],
                    process: list[str]) -> bool:
    """`wordy` of a cover of three or more equal people (plan T7; owner 11-02, U158: 两人地位同等，最好两个人
    同样大小, so no one big and two small panels): the template table's preferred `punch_floor_px` is reported;
    a rendering refusal can send the words back for a bounded rewrite."""
    table = cover_layout_rotation.load_table(cover_layout_table())
    limit, least = int(table["short_punch_chars"]), int(table["short_punch_chars_people_min"])
    people = 1 + len(cover_guests.roster(ctx, names, None, cover_lines, title=title)["needed_on_cover"])
    if people < least or len(cover_lines[-1]) <= limit:
        return False
    process.append(f"{people} 人封面：笑点行 {len(cover_lines[-1])} 字，超过 {limit} 字；渲染拒绝时按构图容量回写，"
                   f"按样板表的 punch_floor_px（{table['punch_floor_px']}px）起算")
    return True


def cover_text_problems(ctx: Ctx, lines: Sequence[str], subtitles: str) -> list[str]:
    """What the checks on the cover lines alone find wrong: a speaker label written as a name, an unknown participant's placeholder written as a person, a line on a moment the
    owner refused as such (title_verdicts.refused_lines, the same definition the titles are checked by)."""
    out: list[str] = []
    if leaked := next(filter(None, (label_as_name(line, subtitles) for line in lines)), ""):
        out.append(LABEL_REASON.format(leaked))
    if any(placeholder_as_person(ctx.session, line) for line in lines):
        out.append("身份未知的说话人标签不是人名，不能写进封面字")
    out += title_verdicts.refused_lines(str(ctx.state.data["clip"]["cid"]), lines, subtitles, participant_names(ctx.session), "封面字")
    return out


def _cover_lines_problem(value: object) -> str:
    lines = value.get("cover_lines") if isinstance(value, dict) else None
    return "" if isinstance(lines, list) and _cover_lines_shape_ok([cover_line(x) for x in lines]) else "cover_lines must be 1 to 3 non-empty lines"


def _mend_problem(base: Sequence[str] = ()) -> Callable[[object], str]:
    """Format gate on a mended cover text (cover_text_fix.md): 1–3 non-empty beats.
    Changing line count, adjusting both lines together, or overlapping the title is allowed so fixes never deadlock
    on COVER_TEXT_SHAPE."""
    def problem(value: object) -> str:
        if found := _cover_lines_problem(value):
            return found
        new = [cover_line(x) for x in cast("dict[str, list[object]]", value)["cover_lines"]]
        if base and not judge_reuse.changed(list(base), new):
            return "未改：原文「" + " / ".join(base) + "」"
        return ""
    return problem


def _settled_cover_text(ctx: Ctx, names: Sequence[str], title: str, cover_lines: list[str], chosen: TitleCandidate,
                        chosen_round: TitleRound, cpa_calls: list[CpaEvent], process: list[str], *,
                        kept_online: bool, base_judge: TitleJudge | None = None) -> tuple[list[str], TitleJudge] | StepOutcome:
    """Check the chosen cover text, with title/candidates.json and the judge's record following the
    cover lines that go out."""
    judge = base_judge if base_judge is not None else (chosen.get("judge") or cast(TitleJudge, {}))
    if cover_import.imported_cover(ctx) is not None:
        return cover_lines, with_cover_of(judge, None)
    chosen_judge = chosen.get("judge")
    verdict = (chosen_judge.get("cover") if chosen_judge else None) or title_authority.JudgeVerdict(overall="PASS", fail_reasons=[])
    try:
        from .cover_text_repair import accepted_cover_text
        fixed = accepted_cover_text(ctx, names, title, cover_lines, verdict, cpa_calls, process,
                                     [] if (kept_online or chosen.get("prior_accepted")) else title_pair.other_landing(chosen, chosen_round), read_spoiler=not kept_online)
    except writing_canon.WritingCanonFailed as exc:
        return writing_canon.failed(exc, cpa_calls, process)
    if isinstance(fixed, StepOutcome):
        return fixed
    if not judge:
        return fixed[0], judge
    fb = merge_judge_fallbacks(judge, {"fallback_models": fixed[2]})
    return fixed[0], cast(TitleJudge, {**judge, "cover": fixed[1], **({"fallback_models": fb} if fb else {})})


def _title_goes_out(ctx: Ctx, names: Sequence[str], title: str, cover_lines: list[str], chosen: TitleCandidate,
                    chosen_round: TitleRound, cpa_calls: list[CpaEvent], process: list[str], *,
                    forced: bool, online_judge: TitleJudge | None, kept: bool,
                    objections: Sequence[str], retitle_evidence: str | None = None) -> list[str] | StepOutcome:
    """The end of step 6's title half for the title that goes out: its cover lines settled (_settled_cover_text), then
    title/title.txt and its acceptance receipt (title_acceptance) — a published title a revision keeps (`kept`;
    `online_judge` is its verdict, `objections` what the recheck and the judges have against it: `online_kept`), the
    owner's own title that no judge passed, or step 6's pick with the judges' verdict.  Returns the cover lines, or the
    failed outcome."""
    if chosen.get("owner_pair"):        # his own pair: as he wrote it, no judge
        title_batch_lock.claim(ctx, names, title, cpa=cpa_calls, process=process, check=False)
        title_acceptance.write(ctx.clip_dir, title, "owner", None, cover_lines=cover_lines,
                               involved=[], cover_mode=title_pair.mode_of(cover_lines))
        process.append(f"封面文字（频道主亲写）：{' / '.join(cover_lines)}")
        return cover_lines
    settled = _settled_cover_text(ctx, names, title, cover_lines, chosen, chosen_round, cpa_calls, process,
                                  kept_online=kept, base_judge=online_judge)
    if isinstance(settled, StepOutcome):
        return settled
    cover_lines, judge = settled
    if not (kept or chosen.get("prior_accepted") or chosen.get("owner_approved") or cover_import.imported_cover(ctx)) \
            and title_pair.cover_repeats_title(title, cover_lines, names):
        return _fail(title_pair.STOP, title_pair.REASON, cpa=cpa_calls, process=[*process, title_pair.REASON])
    prior_receipt = title_acceptance.load_receipt(ctx.clip_dir).receipt or {}
    title_batch_lock.claim(ctx, names, title, cpa=cpa_calls, process=process, check=not (kept or forced or chosen.get("owner_approved")))
    involved = [str(x).strip() for x in (chosen.get("involved") or []) if isinstance(x, str) and x.strip()]
    saved_cover = (list(cover_lines)
                   if (cover_import.imported_cover(ctx) is None and _cover_lines_shape_ok(cover_lines)
                       and isinstance(judge, Mapping) and isinstance(judge.get("cover"), Mapping)
                       and judge["cover"].get("overall") == "PASS")
                   else None)
    sealed = (None, judge) if (kept or forced) else title_pair_judge.sealed(ctx, names, title, saved_cover or cover_lines, judge,
                                                                          cpa_calls, process)
    if isinstance(sealed, StepOutcome):
        return sealed
    pair, judge = cast("tuple[dict[str, Any] | None, TitleJudge]", sealed)
    out_mode = title_pair.mode_of(saved_cover) if saved_cover else None
    if kept:
        written_judge = judge if online_judge is not None else None
        title_acceptance.write(ctx.clip_dir, title, "online_kept" if objections else "online",
                               written_judge, objections=objections,
                               cover_lines=saved_cover if written_judge is not None else None,
                               cover_mode=out_mode if written_judge is not None else None)
    elif forced:
        title_acceptance.write(ctx.clip_dir, title, "owner" if chosen.get("owner_approved") else "step6", None,
                               involved=involved)
    elif chosen.get("prior_accepted") and prior_receipt.get("by") == "reviewer" and prior_receipt.get("title") == title:
        title_acceptance.write(ctx.clip_dir, title, "reviewer", judge, cover_lines=saved_cover, involved=involved,
                               retitle_evidence=retitle_evidence, reviewer=cast("str", prior_receipt.get("reviewer")),
                               review_reason=cast("str", prior_receipt.get("review_reason")), pair=pair, cover_mode=out_mode)
    else:
        title_acceptance.write(ctx.clip_dir, title, "step6", judge,
                               cover_lines=saved_cover, involved=involved, retitle_evidence=retitle_evidence,
                               pair=pair, cover_mode=out_mode)
    if not _cover_lines_shape_ok(cover_lines) and cover_import.imported_cover(ctx) is None:      # an imported cover brings its own lines
        return _fail("COVER_LINES_INVALID", f"cover_lines={cover_lines}", cpa=cpa_calls)
    process.append(f"封面文字（CPA）：{' / '.join(cover_lines)}")
    return cover_lines


_HARD_VETO_RULES = frozenset({"placeholder_identity", "published_duplicate", "owner_rejected", "owner_refused_moment",
                              "fresh_title_requested"})
_MISSING_COVER_REASON = "缺少封面字：按本片标题和字幕写 1–3 行封面字"


def _body_match_keys(text: str, formal: title_names.CanonicalNames) -> set[str]:
    body = _title_body(text).strip()
    canon = normalize.canon_text(body)[0]
    fixed = formal.fix_case(canon)[0]
    return {canon.casefold(), writing_canon.canonical_form(fixed).casefold()}


def _check_post_canon_duplicate(ctx: Ctx, cand: TitleCandidate, round_no: int, cand_idx: int,
                                published: tuple[str, ...], known_canon: Sequence[writing_canon.Conclusion],
                                cpa_calls: list[CpaEvent], process: Sequence[str]) -> StepOutcome | None:
    """If rewriting `cand['title']` under writing_canon would duplicate a published title, resolve that title's canon
    verdicts (zero CPA calls when already decided or case-only) and mark `published_duplicate` when the settled title
    still collides."""
    if "published_duplicate" in cand["checks"]["failed"]:
        return None
    raw = str(cand.get("title", "")).strip()
    if not raw or not writing_canon.find(raw):
        return None
    if not title_history.duplicate_title(writing_canon.canonical_form(raw), published):
        return None
    try:
        resolved = writing_canon.resolve(
            ctx, [writing_canon.Unit(writing_canon.TITLE, None, raw)],
            call_id=f"writing-canon-dup-r{round_no}c{cand_idx}", known=known_canon)
    except writing_canon.WritingCanonFailed as exc:
        return writing_canon.failed(exc, cpa_calls, process)
    cpa_calls.extend(resolved.cpa)
    settled = resolved.texts[0]
    if title_history.duplicate_title(settled, published):
        cand["checks"]["ok"] = False
        cand["checks"]["failed"].append("published_duplicate")
        cand["checks"]["reasons"].append(f"标题经规范写法（{raw} → {settled}）后与已发标题重复，请依据本片字幕重写")
        cand["checks"]["score"] -= 1
    return None


def _prior_not_kept_note(prior_cand: TitleCandidate) -> str:
    reasons = list(prior_cand["checks"]["reasons"])
    judge = prior_cand.get("judge")
    if isinstance(judge, Mapping) and judge.get("overall") == "FAIL":
        reasons.extend(str(x) for x in (judge.get("fail_reasons") or []))
    why = "；".join(reasons) if reasons else "未通过验收"
    return f"原有过判标题「{prior_cand['title']}」未沿用：{why}"


def pick_title(ctx: Ctx) -> tuple[str, list[str], list[str], list[CpaEvent], Path] | StepOutcome:
    """_pick_title with the batch's title lock held only where the title is claimed (title_batch_lock): the clips of one
    batch each see the titles the others wrote, 11-23: ten clips reached step 6 together, each saw only the batch's old
    titles, and ten titles opened 「游戏里」.  A pick that now opens like a title written meanwhile is made again with the
    lock held."""
    if (rewound := cover_layout_feedback.rewind_title(ctx)) is not None:
        return rewound
    try:
        return _pick_title(ctx)
    except title_batch_lock.OpenerClash as clash:
        with title_batch_lock.held(ctx):
            again = _pick_title(ctx)
        cpa, process = (again.cpa, again.process) if isinstance(again, StepOutcome) else (again[3], again[2])
        cpa[:0], process[:0] = clash.cpa, clash.process
        return again

@judge_reuse.scoped()
def _pick_title(ctx: Ctx) -> tuple[str, list[str], list[str], list[CpaEvent], Path] | StepOutcome:
    """Step 6's title half: candidates from the authorities (plus any valid earlier accepted title in round 0 unless
    a fresh title was asked via `redo --fresh-title`), the checks, the judge, the choice; writes title/candidates.json
    (with the authorities' hashes), title/title.txt and title/accepted.json.  Returns (title, cover lines, process
    lines, CPA calls, candidates path), or the failed outcome."""
    names = participant_names(ctx.session)
    cpa_calls: list[CpaEvent] = []
    want_fresh, avoid_title, fresh_attempt, fresh_request = title_fresh.fresh_title_request(ctx)
    prior_notes: list[str] = []
    result = _title_rounds(ctx, names, cpa_calls, avoid_title=avoid_title,
                           fresh_attempt=fresh_attempt, fresh_request=fresh_request, prior_notes=prior_notes)
    if isinstance(result, StepOutcome):
        return result
    rounds, method, history, understanding, verdicts, graph_record = result
    chain_calls = title_writer.chain_call_counts(cpa_calls)     # the rounds' calls only: nothing else has asked yet
    cid = str(ctx.state.data["clip"].get("cid") or "")
    approved = verdicts.approved(cid)
    authorities = [*(s.as_dict() for s in method.sources), verdicts.source.as_dict()]
    chosen, forced = _choose_title(rounds)
    if chosen is None:
        return _fail("TITLE_NO_CANDIDATE", "CPA returned no title candidates", cpa=cpa_calls, process=prior_notes)
    chosen_round = rounds[chosen["round"]]
    cover_lines = title_pair.cand_cover_lines(chosen)
    if not chosen.get("owner_pair"):        # his own cover text goes as he wrote it; a model's line is shown as cover_line makes it
        cover_lines = [cover_line(x) for x in cover_lines]
    try:
        title, cover_lines, canon_line = writing_canon.settle_title_cover(
            ctx, str(chosen["title"]).strip(), cover_lines, cpa_calls, owner_title=bool(approved),
            owner_cover=bool(chosen.get("owner_pair")))
    except writing_canon.WritingCanonFailed as exc:
        return writing_canon.failed(exc, cpa_calls, prior_notes)
    from .revise_run import title_online      # that module reaches the steps through trim_run: imported when used

    retitle = verdicts.retitle(cid)
    revises = isinstance(ctx.state.data.get("revised_from"), dict)
    edited = (title_history.edited_title(ctx, publication_cid(str(ctx.state.data["clip"].get("cid") or ctx.clip_dir.name)))
              if revises and not (approved or retitle) else None)
    online = None if approved or retitle else title_online(ctx.clip_dir, ctx.state, edited)   # a revision keeps the title online
    if not online and not chosen.get("owner_approved") and title != str(chosen["title"]).strip():
        track, _lines, _srt = title_inputs(ctx, names)
        formal = title_names.canonical_names(title_authority.subtitle_text(track), names)
        post_reasons: list[str] = []
        post_checks = title_checks(cast(TitleCandidate, {**chosen, "title": title}), names, _srt,
                                   self_report=False, name_aliases=_participant_aliases(ctx))
        if "name_quote_frame" in post_checks["failed"]:
            post_reasons.append(NAME_QUOTE_REASON)
        if chosen.get("prior_accepted") and title_history.duplicate_title(title, history.published_titles):
            post_reasons.append(f"标题经规范写法（{chosen['title']} → {title}）后与已发标题重复")
        if chosen.get("prior_accepted") and verdicts.rejected_body(cid, lambda t: _body_match_keys(t, formal), title):
            post_reasons.append(f"标题经规范写法（{chosen['title']} → {title}）后命中频道主否决标题")
        if (not approved and title_pair.forbid_prior_title(want_fresh, fresh_request) and avoid_title
                and _body_match_keys(title, formal).intersection(_body_match_keys(avoid_title, formal))):
            post_reasons.append(f"标题经规范写法（{chosen['title']} → {title}）后仍与要求替换的旧标题重复")
        if chosen.get("prior_accepted") and unnamed_guests(ctx, track) and placeholder_as_person(ctx.session, title):
            post_reasons.append("标题经规范写法后仍包含身份未知占位标签")
        if post_reasons:
            return _fail(title_acceptance.NOT_ACCEPTED, "；".join(post_reasons),
                         cpa=cpa_calls, process=[*prior_notes, canon_line, *post_reasons])
    stale: list[str] = []
    if online:
        stale = online_title_breaks(ctx, names, online)
    # what the judges have against the published title is recorded with it (title_acceptance "online_kept"), not acted
    # on: a published manuscript changes its title only by the owner's word (approved / retitle above)
    pick = title
    title = online or title
    cands_path = _local(ctx, "title/candidates.json")
    cands_path.write_text(json.dumps({
        "candidates": [dict(c) for rnd in rounds for c in rnd["candidates"]],
        "rounds": [rnd["call_id"] for rnd in rounds], "chosen": chosen, "forced": forced,
        "order": [rnd["order"] for rnd in rounds],
        "coverage": [rnd["coverage"] for rnd in rounds],
        "authorities": authorities,
        "chain_calls": chain_calls,
        "understanding": understanding, "owner_approved_title": approved,
        "title_history": {"published": history.published_titles, "published_names": history.published,
                          "batch": history.batch, "notes": history.notes},
        **title_pair.chosen_cover_fields(cover_lines, title_pair.cand_cover_mode(chosen))}, ensure_ascii=False, indent=2), encoding="utf-8")
    judge = chosen.get("judge") or cast(TitleJudge, {})
    stops = forced and not online and not chosen.get("owner_approved")     # skill 八.4: no title is chosen by score
    prior_cand = next((c for c in rounds[0]["candidates"] if c.get("prior_accepted")), None) if rounds else None
    prior_outcome_notes: list[str] = []
    if prior_cand is not None and not online:
        if not stops and chosen.get("prior_accepted"):
            prior_outcome_notes.append(f"沿用原有过判标题：{title}")
            orig_prior = prior_cand.get("prior_title")
            if isinstance(orig_prior, str) and orig_prior and title != orig_prior:
                prior_outcome_notes.append(f"沿用标题经规范化/正名修正：{orig_prior} → {title}")
        else:
            prior_outcome_notes.append(_prior_not_kept_note(prior_cand))
    process = [*prior_notes, *prior_outcome_notes,
               f"标题候选：{len(rounds)} 轮，共 {sum(len(r['candidates']) for r in rounds)} 个；"
               + ("没有采用（没有一条过两位判官）；自检得分最高的一条：" if stops else "采用：")
               + f"{title}（自检 {chosen['checks']['score']}/{len(TITLE_RULES)}，判官 {judge.get('overall', '未判')}）"
               + ("：" + "；".join([*chosen["checks"]["reasons"], *(judge.get("fail_reasons") or ["未送判官"])])[:600]
                  if stops else ""),
               "标题提示词读取的权威：" + "；".join(f"{s['name']} {s['sha256'][:12]}" for s in authorities)]
    process.append(canon_line)
    if online:
        process.append(f"修订沿用线上标题：{online}（已发布稿件的修订不改题；改题走改题回执，本轮候选只用来定封面字）")
    if stale:
        process.append("线上标题按本轮字幕重查或重判不过，照样沿用（频道主没给新题、也没要求换题），异议记进 "
                       f"{title_acceptance.RECEIPT}：" + "；".join(stale) + f"；要换题由频道主裁定（他定了新题再走 {TITLE_RECEIPT_HINT}），本轮选出的是：{pick}")
    elif retitle and not approved:
        process.append(f"频道主要求换标题（原话：{retitle['evidence']}），修订不沿用线上标题，用本轮选出的标题；"
                       f"标题与封面字按他说的看点写（笑点：{retitle['punchline']}），不按模型自己读出的主线")
    process.append(title_understanding.process_line(understanding))
    process.append(graph_context.process_line(graph_record))
    process.extend(coverage_process_line(rnd["coverage"], [c for c in rnd["candidates"] if "judge" in c], n)
                   for n, rnd in enumerate(rounds))
    process.extend(history.notes)
    if approved:
        process.append(f"频道主选定标题正文：{approved['title_body']}（原话：{approved['evidence']}）")
    if forced and chosen.get("owner_approved"):
        process.append("频道主选定的标题未过检查：" + "；".join([*chosen["checks"]["reasons"],
                                                       *(judge.get("fail_reasons") or ["未送判官"])])
                       + "（仍采用它，行政亲审前请处理）")
    elif forced and online:
        process.append("本轮候选没有一条过两位判官，沿用线上标题" + ("（重判不过，异议见上）" if stale else "（已重判通过）")
                       + "；本轮候选只用来定封面字")
    if stops:
        return _fail(title_acceptance.NOT_ACCEPTED, f"{len(rounds)} 轮候选没有一条过两位判官（事实、成对），不按得分硬选："
                     + "；".join([*chosen["checks"]["reasons"], *(judge.get("fail_reasons") or ["未送判官"])])[:600],
                     cpa=cpa_calls, process=process)
    going_out = _title_goes_out(ctx, names, title, cover_lines, chosen, chosen_round, cpa_calls, process,
                                forced=forced, online_judge=None, kept=bool(online), objections=stale,
                                retitle_evidence=retitle["evidence"] if (retitle and not approved) else None)
    if isinstance(going_out, StepOutcome):
        return going_out
    if want_fresh:
        title_fresh.clear_fresh_title_flag(ctx)
    cover_rewind.words_written(ctx)
    return title, going_out, process, cpa_calls, cands_path


def _name_guests(ctx: Ctx) -> tuple[list[str], list[CpaEvent]]:
    """collab_guests on this clip: (the guests it added to the session, its CPA call)."""
    calls: list[CpaEvent] = []
    try:
        return collab_guests.name_guests(ctx, json_asker(ctx, calls)), calls
    except collab_guests.GuestsUnknown as exc:
        exc.calls = calls      # type: ignore[attr-defined]  # the failed call's record goes with the failed step
        raise


# what step 6 asks to be made again when the session gained a guest: the speakers, the burn that shows them, and this
# step itself (the asking step is in its own list, as the review's are: its record would else be reused as done)
REWIND_SPEAKER = ("speaker", "burn", "title_cover")


def _voice_decided(ctx: Ctx) -> bool:
    """Step 4 told this clip's speakers apart by the voice, for the number of people the session had then (its linked
    route, or the route of a session that named no guest: step4_speaker.GUESTS_HEARD_MODE).  Not so when the speakers
    were imported, or the others are a watched video's voices read from the picture: the people count is not in those."""
    from .step4_speaker import GUESTS_HEARD_MODE

    path = ctx.clip_dir / "speaker/decision.json"
    mode = str(json.loads(path.read_text(encoding="utf-8")).get("mode") or "") if path.exists() else ""
    return mode == GUESTS_HEARD_MODE or mode.startswith("linked_v8")


def _identify_guests(ctx: Ctx) -> tuple[dict[int, str], list[CpaEvent]]:
    """guest_identity on this clip: ({line: guest}, its CPA call)."""
    from . import guest_identity, subtitle_track

    calls: list[CpaEvent] = []
    return guest_identity.identify(ctx, subtitle_track.read_track(ctx.clip_dir), json_asker(ctx, calls)), calls


def _identity_process(ctx: Ctx, identified: Mapping[int, str], *, asked: bool) -> str:
    """The PROCESS line of guest_identity: how many guest lines were named, and by which evidence."""
    from . import guest_identity

    saved = json.loads((ctx.clip_dir / guest_identity.PATH).read_text(encoding="utf-8")) \
        if (ctx.clip_dir / guest_identity.PATH).exists() else {}
    owner = len(saved.get("owner") or {})
    voice_only = len(set(saved.get("voice") or {}) - set(saved.get("owner") or {}))
    how = [f"频道主标注 {owner} 句"] if owner else []
    how += [f"声纹 {voice_only} 句"] if voice_only else []
    if saved.get("failed"):
        how.append("识别器分组＋对话证据：调用失败，没用上")
    elif saved.get("answer") is not None:
        how.append("识别器分组＋对话证据" + ("" if asked else "（沿用上次的回答）"))
    return f"嘉宾是谁：{len(identified)} 句连线定到具体的人（{'；'.join([*how, 'guest_identity.json'])}）"


def step6_title_cover(ctx: Ctx) -> StepOutcome:
    """Step 6; the batch's cover lock is held only while a composition and style are chosen and claimed (cover_claim)."""
    final_srt = (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    cues = parse_srt(final_srt)
    before_multi = linked_session(ctx.session)
    try:
        guests, guest_calls = _name_guests(ctx)
    except collab_guests.GuestsUnknown as exc:
        return _fail("CPA_CALL_FAILED", str(exc), cpa=getattr(exc, "calls", []))
    after_multi = linked_session(ctx.session)
    multi_changed = before_multi != after_multi
    if (guests or multi_changed) and _voice_decided(ctx):
        # step 4 told the speakers apart for fewer people (or a solo/callin regime) than the session now has:
        # its host threshold, arrival groups, presence regime and guest lines belong to the old state, so rewind.
        reason_note = (
            f"本场连线补进 {'、'.join(guests)}，重跑说话人"
            if guests
            else ("本场确认为开放集多人联动，重跑说话人" if after_multi else "本场连线状态更正，重跑说话人")
        )
        changed_for_line = guests if guests else [collab_guests.MULTI_STATE_CHANGED]
        return StepOutcome(True, rewind=REWIND_SPEAKER, cpa=guest_calls, note=reason_note,
                           process=[collab_guests.process_line(ctx, changed_for_line),
                                    "第 4 步是按更正之前的场次状态分的说话人，回到第 4 步按现在的状态重分，再做标题与封面"])
    identified, identity_calls = _identify_guests(ctx)
    guest_calls += identity_calls
    names = participant_names(ctx.session, visual=True)
    if cover_import.imported_cover(ctx) is None:
        with cover_batch_lock(ctx):     # read history, choose the composition the writer writes for, claim it (cover_claim)
            ctx._cover_layout_intent = cover_layout_feedback.prepare(ctx, names)
            cover_claim.claim_current(ctx, cover_claim.recent_styles(ctx))
        origin = ctx.state.data.get("revised_from")
        if not cover_layout_feedback.current(ctx._cover_layout_intent) and (not isinstance(origin, dict) or origin.get("fresh_cover")):
            note = "RECENT_REPEAT_FORCED：没有未近期使用的构图；停止封面制作"
            return _fail("COVER_LAYOUTS_EXHAUSTED", note, cpa=guest_calls, process=[note])
    picked = pick_title(ctx)
    if isinstance(picked, StepOutcome):
        return picked
    title, cover_lines, process, cpa_calls, cands_path = picked
    cpa_calls[:0] = guest_calls
    if guests:
        process.insert(0, collab_guests.process_line(ctx, guests))
    if identified or identity_calls:
        process.insert(0, _identity_process(ctx, identified, asked=bool(identity_calls)))
    if (imported := cover_import.imported_cover(ctx)) is not None:      # the decided cover: nothing is drawn or looked at
        return cover_import.adopt(ctx, imported, title=title, process=process, cpa=cpa_calls)
    if (kept := cover_import.published_cover(ctx, title)) is not None:     # a subtitle revision keeps the published cover
        return cover_import.adopt(ctx, kept, title=title, process=process, cpa=cpa_calls)
    title_path = ctx.clip_dir / "title/title.txt"
    clip = _clip(ctx)
    cut_len = (clip["end_ms"] - clip["start_ms"]) / 1000
    wordy = _short_for_many(ctx, title, cover_lines, names, process)
    brief = _cover_brief(ctx, cues, title, cover_lines, names)
    cpa_calls.append(brief.pop("_cpa"))
    if brief.get("_failed"):
        return _fail(brief["_failed"], brief.get("_detail", ""), cpa=cpa_calls, process=process)
    # the frame is picked outside the cover lock: the lock covers only the composition's read and claim (cover_claim)
    frame_started = time.monotonic()
    try:
        frame_t, frame_note, boxes = _pick_cover_frame(ctx, cues, cover_lines, cut_len, mood=brief.get("mood", ""))
    except CpaVisionUnavailable as exc:
        cpa_calls.extend(cover_vision_calls(ctx, 1)[0])
        failed = _fail("CPA_CALL_FAILED", str(exc), cpa=cpa_calls, process=process)
        failed.products["title"] = str(title_path)
        return failed
    frame_s = time.monotonic() - frame_started
    process.append(f"封面帧：{frame_note}（{frame_s:.1f}s）")
    vision, vision_line = cover_vision_calls(ctx, 1)
    cpa_calls.extend(vision)
    process.append(vision_line)
    blur, keep = _cover_regions(boxes)
    process.append(f"界面取景避让区域（不局部打码）：{(boxes or {}).get('danmaku') or []}")
    return _cover_held(ctx, cues, cover_lines, brief, names, title, title_path, cands_path,
                       frame_t, frame_s, blur, keep, boxes, cpa_calls, process, wordy=wordy)


@contextlib.contextmanager
def cover_batch_lock(ctx: Ctx) -> Iterator[None]:
    """Serialize the standard on-host task family; standalone task locations keep their batch lock."""
    import fcntl

    if getattr(ctx, "_cover_batch_lock_owner", None) == threading.get_ident():
        yield
        return
    scope = cover_scope.for_context(ctx) or ctx.state.path.parent
    with open(scope / ".cover-batch.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        ctx._cover_batch_lock_owner = threading.get_ident()
        try:
            yield
        finally:
            del ctx._cover_batch_lock_owner


def _cover_held(ctx: Ctx, cues: Sequence[SrtCue], cover_lines: list[str], brief: CoverBrief, names: Sequence[str], title: str,
                title_path: Path, cands_path: Path, frame_t: float, frame_s: float, blur: list[list[int]], keep: list[list[int]],
                boxes: Mapping[str, list[list[int]] | None] | None, cpa_calls: list[CpaEvent], process: list[str], *,
                wordy: bool = False) -> StepOutcome:
    """step6_title_cover from the cover plan on: the history is read, the composition and style chosen and claimed under
    cover_batch_lock (cover_claim); the drawing runs outside it.  `wordy`: _short_for_many's."""
    with cover_batch_lock(ctx):      # the composition was chosen and claimed before the words were written
        plan = cover_plan(ctx, cover_lines, brief, names)
    claimed = [(cover_layout_feedback.current(ctx._cover_layout_intent) or {}).get("template_id")]
    plan["action_frame"] = chosen_action(ctx)
    plan["wordy"] = wordy
    process.append(plan["line"])
    frame = CoverFrame(ctx, frame_t, frame_s, blur, keep, boxes)     # the frame the renders are made on; the next one when every composition refuses it
    budget = ClipRetryBudget(ctx, COVER_RETRIES, fresh=True)  # shared with automatic cover rewinds
    from . import cover_fold

    cands_meta = json.loads(cands_path.read_text(encoding="utf-8")) if cands_path.is_file() else {}
    owner = bool((cands_meta.get("chosen") or {}).get("owner_pair"))
    if len(cover_lines) >= 3 and cands_meta.get("cover_mode") != "blocks":
        cands_meta["cover_mode"] = "blocks"
        cands_path.write_text(json.dumps(cands_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    fold = None
    if cover_fold.needed(cover_lines, owner=owner):
        cover_fold.prefer_side(ctx._cover_layout_intent)
        fold = cover_fold.Fold(cover_fold.groups_of(cover_lines, owner=owner), owner)
    elif cands_meta.get("cover_mode") == "blocks" and getattr(ctx, "_cover_layout_intent", None):
        cover_layout_feedback.prefer_blocks_framing(ctx._cover_layout_intent)

    def render(lines: list[str]) -> CoverRenderResult:
        template = cover_layout_feedback.current(ctx._cover_layout_intent)
        if template is None:
            return CoverRenderResult(False, reason="COVER_LAYOUTS_EXHAUSTED", note="RECENT_REPEAT_FORCED：没有未近期使用的构图")
        if template["template_id"] != claimed[-1]:
            with cover_batch_lock(ctx):      # a fallback composition is claimed under the lock too
                claimed.append(cover_claim.claim_current(ctx, plan["rotation"]["recent_style_ids"]))
        plan["layout_target"] = template["template_id"]
        intent = ctx._cover_layout_intent
        plan.update(layout_accept_soft=bool(intent.get("accept_soft")), locate_missing_guest_faces=bool(intent.get("locate_missing_guest_faces")))
        must_blocks = fold is None and (cands_meta.get("cover_mode") == "blocks" or len(lines) >= 3)
        stage_lines = title_pair.stage_lines_for_blocks(lines, template.get("applies") or {}) if must_blocks else lines
        plan["full_cover_lines"] = list(lines) if must_blocks else None

        def draw() -> CoverRenderResult:
            return _render_cover(ctx, cues, stage_lines, frame.t, blur=frame.blur, keep=frame.keep, plan=plan, boxes=frame.boxes,
                                 title=title, names=names, frame_s=frame.s, budget=budget)

        if fold is None:
            return draw()
        return fold.render(ctx, plan, cpa_calls, process, draw)

    first_try = render(cover_lines)
    try:
        cover, cover_lines = cover_layout_feedback.settle_frames(ctx, first_try, cover_lines, render, cpa_calls, process, budget, title=title, frame=frame)
    except writing_canon.WritingCanonFailed as exc:
        return writing_canon.failed(exc, cpa_calls, process)
    if not owner and cover.reason == cover_layout_feedback.WORDS_DO_NOT_FIT:     # the writer writes the pair again, knowing the room
        return cover_rewind.request(ctx, cover.note, by="title_cover", cpa=cpa_calls, process=process,
                                    words=[f"封面字放不下：{cover.note}；按这个容量把标题和封面字作为一对重写"])
    if not cover.ok:
        cover_kept.release(ctx, cover.reason)   # a verdict on this frame: the next run picks afresh (a send-back keeps again)
        return StepOutcome(False, reason=cover.reason, cpa=cpa_calls, note=cover.note, process=process,
                           products={"title": str(title_path)})
    cands = json.loads(cands_path.read_text(encoding="utf-8"))
    cands["cover_lines"] = cover_lines
    # 70-cover: method=skill.candidates says what was actually done; a route that generated no image says so and
    # carries no generation receipt
    route = cover.products["route"]
    cands["cover_route"] = dict(route, frame_s=route.get("frame_s", frame.t), brief=brief)
    with cover_batch_lock(ctx):
        cover_scope.note(ctx, cands["cover_route"])
    cands_path.write_text(json.dumps(cands, ensure_ascii=False, indent=2), encoding="utf-8")
    return StepOutcome(True, products={"title": str(title_path), "candidates": str(cands_path),
                                       "cover": cover.products["cover"], "choose": cover.products["choose"]},
                       cpa=cpa_calls, note=f"采用标题 {title}；封面 {cands['cover_route']['chosen']['route']}"
                       + ("；封面素材被否决或漏了嘉宾（上线前停下，见 PROCESS 与 choose.json material_flag）" if route.get("material_flag") else ""),
                       process=process)
