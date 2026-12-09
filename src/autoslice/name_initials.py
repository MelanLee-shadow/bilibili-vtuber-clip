"""A circle name that is not the person's own name: where it is written down, and the mechanical sign that ties it to a name.

Owner 2010-05-22, after the lane and the crawler both failed to place 「香蕉牛奶」: 香蕉牛奶是咲间妮娜的圈内昵称，取自名字拼音首字母 xjnn；这类昵称新闻爬虫应当查得到.  Two things were missing, and both are here for the lane's lookup
(manual_lane/circle_context.py) and the crawler (clip_name_identity.py) alike:

- where to look: the circle's encyclopedias list a streamer's other names under 别名.  "<name> <host>" and "<name> 虚拟主播"
  find the everyday meaning of the words (a drink); `ALIAS_QUERY` finds the page whose list of names holds it.
- the sign: a nickname made this way has the pinyin first letters of the name it stands for (咲间妮娜 → xjnn → 香蕉牛奶).
  `letters` gives them; `signs` finds, in a search result, the letters written out or a name of the same length with the
  same letters; `same_letters` finds such names among names already known.  A sign is a lead for the reader of the
  results, never the answer: many names share four letters.
- `written` finds the name in a text under another spelling of the same sound: the page of 謝兒 lists 謝寶, the clip
  writes 谢宝 (the first member that was not used to design this, and it failed on an exact comparison).  No converter
  between the two scripts is installed; the pinyin is the same, and a name's other spellings of one sound are one name.
- `listed` is the search both use: the alias query; asked once more when no result shows the sign (the router rotates
  its engines, and one of three answered without the page on the day this was written); and a result that shows the
  sign but whose snippet does not hold the name has its page opened and the text around the name put in the snippet
  (an encyclopedia page begins with navigation; the list of names is further down).
"""

from __future__ import annotations

from .text.name_initials import PASSAGE_CHARS as PASSAGE_CHARS, letters as letters, signs as signs, same_letters as same_letters, written as written, passage as passage, listed as listed  # noqa: F401
