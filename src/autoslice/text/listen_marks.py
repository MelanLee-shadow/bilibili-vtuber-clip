"""The listening marks: the one definition of what the listening step writes into a line that is not her words.

The listening prompts (assets/manual_lane/prompts/listen_*.md) tell the model to mark a word it did not hear clearly with
（?） and a sung or hummed line with 【唱】 / 【哼唱】.  Such a mark is for the pipeline, never for the audience: a
subtitle holds none of them.  Two shapes, one pattern each, every width of bracket and question mark:

  UNSURE  （?） （？） (?) ( ? )    the word before it was not settled by listening
  NOTE    【…】                     a note in corner brackets: 【唱】, 【哼唱】

`strip` takes the marks out with their brackets; `has_unsure` says whether one of them was an UNSURE mark, i.e. whether
a word under it was never settled (a line that carried one goes back to be settled, it is not just cleaned up).

An empty bracket （） is not a listening mark: every one traced was a viewer's own writing in a danmaku or an SC, read
aloud and copied as written (a line read from a danmaku is written as the danmaku is written), so it is left alone.
This module imports nothing of the lane: the lane's entries and the audience check both come here."""

import re

UNSURE = r'[（(]\s*[?？]\s*[）)]'
NOTE = r'【[^【】]*】'

_UNSURE, _ANY = re.compile(UNSURE), re.compile('|'.join((UNSURE, NOTE)))


def has(text: str) -> bool:
    """Whether the text holds a listening mark of any shape."""
    return bool(_ANY.search(text))


def has_unsure(text: str) -> bool:
    """Whether the text holds an uncertainty mark (UNSURE): a word of it was never settled."""
    return bool(_UNSURE.search(text))


def strip(text: str) -> str:
    """The text without its listening marks (brackets included); the spaces a mark leaves behind are closed up."""
    return '\n'.join(_strip_line(line) for line in text.split('\n'))


def _strip_line(line: str) -> str:
    if not _ANY.search(line):
        return line
    return re.sub(r'[ \t　]{2,}', ' ', _ANY.sub('', line)).strip(' \t　')
