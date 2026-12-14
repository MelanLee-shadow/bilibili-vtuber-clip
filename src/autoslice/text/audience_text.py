"""Reject development disclosures at actual audience-text consumers."""

from ..base.contract_rejection import ContractRejection
from collections.abc import Iterable
import re

from . import listen_marks
from .subtitle_acceptability_policy import load_policy


# One line that is a single bracketed note and nothing else: （笑）, （含糊不清）, （嘟囔）, （）.  The brackets hold no
# words she said, so on a subtitle it is an editor's note, not speech.  Only round and corner brackets: square
# brackets also carry a quoted danmaku emote ([兔兔岛_睡觉]), which is read text.
_NOTE_ONLY = re.compile(r'^[（(【][^（）()【】]*[）)】]$')
_TRAILING = ' \t　。.!！?？,，、…~～'


def _note_only(line: str) -> bool:
    return bool(_NOTE_ONLY.match(line.strip(_TRAILING)))


def assert_audience_text(text: str, *, surface: str):
    policy = load_policy()['disclosure']
    if surface not in policy['audience_surfaces']:
        raise ContractRejection('UNKNOWN_AUDIENCE_SURFACE')
    for pattern in policy['developer_marker_patterns']:
        # These ordinary spoken phrases can be verbatim dialogue. Only their
        # annotation form is a development disclosure, not the original speech.
        if pattern in {'听不清', '无法确定'}:
            pattern = r'[\[（(]\s*' + pattern + r'\s*[\]）)]'
        if re.search(pattern, text, re.I):
            raise ContractRejection('AUDIENCE_INTERNAL_DISCLOSURE_FORBIDDEN:' + surface)
    if surface == 'subtitle' and any(_note_only(line) for line in (text, *text.splitlines())):
        raise ContractRejection('AUDIENCE_BRACKET_NOTE_ONLY:' + surface)
    if surface == 'subtitle' and listen_marks.has(text):      # the listening step's marks, （？） 【唱】
        raise ContractRejection('AUDIENCE_LISTEN_MARK:' + surface)
    return text


def assert_subtitle_cues(texts: Iterable[str]) -> None:
    """Every cue text of one subtitle file passes the audience check; the first that does not is refused, naming its
    number (1-based, the order given) and its text.  The one door for a whole subtitle file: the manual lane's final
    write and its package guard both come through here."""
    for number, text in enumerate(texts, 1):
        try:
            assert_audience_text(text, surface='subtitle')
        except ContractRejection as exc:
            raise ContractRejection(exc.reason_code, f'字幕第 {number} 句「{text}」：{exc.reason_code}') from exc
