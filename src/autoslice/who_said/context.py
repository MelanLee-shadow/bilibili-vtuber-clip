"""The context: a reader goes through the whole transcript once and says, line by line, who says it and from what.

It sees only the words and the person cards, never the voice: its opinion is independent of the voice's, so the two can
be weighed against each other (`combine`) and each one's share can be measured.  The cues it may give are the ones a
person uses without hearing anything: a line naming its own speaker or telling their own story, a line calling someone
by name (then the caller is not the one called, and the one called often answers next), a question and its answer,
taking up what was just said or pressing on with a follow-up question (the one who just spoke is seldom the one
pressing), a line taking the opposite side of what someone has just said (most likely someone else), a person named in
the third person (most likely not her own line, though some people name themselves), how each person talks and what
they stand for (the cards).  These are general cues of who is talking (owner 2010-04-11); none of them settles a line
alone, and `combine` uses the reading only where the voice cannot tell the people apart.  Without such a cue the line
is 不确定: the reader is told not to guess."""

from __future__ import annotations

import json
from collections.abc import Sequence

from .types import Line, Opinion, Person

CUES = ("自称", "自述", "被叫", "叫别人", "问答", "接话", "追问", "立场", "第三人称", "口头禅", "人设", "无")
SURE = {"高": 0.9, "中": 0.6, "低": 0.3}
UNSURE = "不确定"

TEMPLATE = """下面是一段多人说话的录音的逐句文字稿。{setting}

可能说话的人（只会是这几位）：
{people}

文字稿每行是「序号 [起止秒] 文字」。文字来自语音识别，可能有错字；一句的起止也可能偏早偏晚，句首句尾偶尔带着别人的半句话。

请像一个熟悉这几个人的人那样，先通读全段，弄清楚在聊什么、谁在问谁、谁在讲自己的事，再逐句判断这句是谁说的。你听不到声音，只凭文字{card_hint}。可用的线索：
- 自称：句子里说出自己是谁（报自己的名字、昵称、自称）；
- 自述：说的是只有某一位才会说的、关于她自己的事（她刚做了什么、她的经历、她的东西）；
- 被叫：上一句叫了某人的名字或明确在问某人，这一句是那个人的回应；
- 叫别人：这一句叫了某人的名字——说这句的通常不是被叫的那个人（把被叫的人写进 not）；
- 问答、接话：问话和答话一般不是同一个人；接着上一句的话头往下说的，看接的是谁的话；
- 追问：接着别人刚说的话追问下去的，通常不是刚说完的那个人；
- 立场：和某人刚刚表的态相反的话，多半是另一个人说的（把刚表态的那位写进 not）；
- 第三人称：用第三人称说到某人的句子，多半不是她本人说的，但有人会用自己的名字称呼自己，所以这条只算倾向（写「中」或「低」）；
- 口头禅、人设：说话习惯、口头禅、立场、和别人的关系像谁{card_cue}。
注意：称呼和被称呼的关系要看清是谁叫谁。
没有线索、或者线索指向不止一个人的句子，speaker 写「不确定」，不要硬猜。sure 只在能指出原文里哪几个字证明是她时写「高」，有线索但不止一种解释写「中」，只是倾向写「低」。

文字稿：
{lines}

只输出一个 JSON 数组，每句一项、按序号排列，不要漏句：
[{{"n": 序号, "speaker": {names} 或 "不确定", "sure": "高" 或 "中" 或 "低", "cue": {cues}, "not": [这句不可能是谁说的，没有则空数组], "reason": "一句话依据，引用原文里的字"}}]"""


def _person_block(person: Person, cards: bool) -> str:
    aliases = [a for a in person.get("aliases") or [] if a != person["name"]]
    head = f"- {person['name']}" + (f"（也叫：{'、'.join(aliases)}）" if aliases else "")
    card = (person.get("card") or "").strip() if cards else ""
    return head + ("\n" + "\n".join(f"  {ln}" for ln in card.splitlines() if ln.strip()) if card else "")


def prompt(lines: Sequence[Line], people: Sequence[Person], *, setting: str = "", cards: bool = True) -> str:
    """The reading's prompt: the setting (one sentence from the caller: what kind of recording this is), the people
    with their cards (`cards` False: names and aliases only) and every line with its time."""
    has_cards = cards and any((p.get("card") or "").strip() for p in people)
    rows = "\n".join(f"{i} [{int(ln['start_ms']) / 1000:.1f}–{int(ln['end_ms']) / 1000:.1f}] {ln['text']}"
                     for i, ln in enumerate(lines, 1))
    return TEMPLATE.format(
        setting=setting.strip(), people="\n".join(_person_block(p, cards) for p in people), lines=rows,
        card_hint="和上面每个人的人物介绍" if has_cards else "", card_cue="（见人物介绍）" if has_cards else "",
        names=" 或 ".join(f'"{p["name"]}"' for p in people), cues=" 或 ".join(f'"{c}"' for c in CUES))


def _array(text: str) -> list[object]:
    a, b = text.find("["), text.rfind("]")
    if a < 0 or b <= a:
        raise ValueError("the context reading holds no JSON array")
    value = json.loads(text[a:b + 1])
    if not isinstance(value, list):
        raise ValueError("the context reading is not a JSON array")
    return value


def read(answer: str, lines: Sequence[Line], people: Sequence[Person]) -> list[Opinion]:
    """One Opinion per line from the reader's answer: `person` one of the people or None (不确定, an unknown name, a
    line the answer skips), `weight` SURE of its sure, `kind` its cue.  An answer that is no JSON array raises
    ValueError (the caller decides what a failed reading means)."""
    names = {p["name"]: p["name"] for p in people}
    for p in people:
        for alias in p.get("aliases") or []:
            names.setdefault(alias, p["name"])
    out: list[Opinion] = [{"person": None, "weight": 0.0, "kind": "无", "why": "阅读没有给这句"} for _ in lines]
    for row in _array(answer):
        if not isinstance(row, dict):
            continue
        try:
            n = int(row["n"])
        except (KeyError, TypeError, ValueError):
            continue
        if not 1 <= n <= len(lines):
            continue
        said = str(row.get("speaker") or "").strip()
        person = names.get(said)
        cue = str(row.get("cue") or "无").strip()
        ruled = [names[x] for x in row.get("not") or [] if isinstance(x, str) and x in names]
        op: Opinion = {"person": person, "weight": SURE.get(str(row.get("sure") or "").strip(), 0.0) if person else 0.0,
                       "kind": cue if cue in CUES else "无", "why": str(row.get("reason") or "").strip()}
        if ruled:
            op["not_people"] = sorted(set(ruled) - {person} if person else set(ruled))
        out[n - 1] = op
    return out
