"""The blocks appended to the content-tag prompt after the profile's template (scripts/suggest_upload_tags.llm_content_tags)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

def editorial_research_prompt_block(research: Mapping[str, object] | None) -> str:
    if not research:
        return ""
    return (
        "\n普通标题/tag 编辑方法回执（仅约束候选比较和适用范围，不是事实或标签清单）：\n"
        + json.dumps(dict(research), ensure_ascii=False, sort_keys=True)
        + "\n最终字幕和当前标题是事实 authority。请据适用范围与 inapplicable_reason 记录取舍；"
        "不要把研究建议词或 profile 资产名机械加入 tags，不要读取未部署 reports。\n"
    )


def source_entity_prompt_block(candidates: list[dict[str, object]]) -> str:
    if not candidates:
        return ""
    return (
        "\n已由当前最终字幕与 entity authority 核实的专名候选（只可逐项选择，不可改写、补全或猜音）：\n"
        + json.dumps(candidates, ensure_ascii=False, sort_keys=True)
        + "\n对每个候选在 entity_decisions 中给出 action=INCLUDE 或 EXCLUDE、content_role、why 和逐字 evidence。"
        "content_role 请区分 primary_content、necessary_context、incidental_mention；"
        "作者/作品只要是当前正文有意义的作品或主题检索入口，primary_content 或 necessary_context 都可 INCLUDE；"
        "不要求作者必须展开传记，也不要求它是理解故事不可缺的条件，但必须说明它与本片主题/作品分享的关系；"
        "只有偶然提及、旁逸玩笑或与当前内容入口无关的名字才 EXCLUDE。"
        "作品若是本片核心对象或必要背景可 INCLUDE；已存在于原标签的作品仍只记录取舍，不重复添加。"
        "普通 tags 仍禁止输出人名/作品名，专名决定必须放在 entity_decisions。\n"
    )


# What a tag is (PUB-04, the channel's request).  The one place that says it: every channel's prompt gets it
# appended after the channel's template (llm_content_tags), so no template repeats it.
TAG_STANDARD = (
    "标签是很多视频共用的入口词：观众会搜、会点，别的视频也挂得上的现成叫法，包括题材、作品、玩法，"
    "以及圈内对这类看点、关系、属性的通用叫法。只有这一片才用得上的情节概括（谁把什么看成了什么、谁和谁怎样了、"
    "某句台词的缩写）是标题的事，不出成标签；想不出通用叫法就少出。"
)


def tag_standard_block() -> str:
    return "\n标签的标准（所有频道通用）：" + TAG_STANDARD + "\n"


def reading_prompt_block(reading: Mapping[str, object] | None) -> str:
    """What the title chain already read of this clip (step 6's `understanding`: main line, landings, who-is-who) and the knowledge
    graph's accepted lines for the words it names (`graph`, step7_tags.reading_for_tags), so a tag may rest on them as well as on a
    subtitle line: the title and the tags are made from the same reading.  Nothing is asked of a model here; the reading is the
    chain's own record."""
    if not reading:
        return ""
    body = {k: v for k, v in reading.items() if k not in ("graph", "peers")}
    graph = reading.get("graph")
    return (
        ("\n读片结果（标题链已按最终字幕读过全片，下面是它记下的主线、看点落点与词义；与标题同源）：\n"
         + json.dumps(body, ensure_ascii=False, sort_keys=True) + "\n" if body else "")
        + (f"\n{graph}\n" if graph else "")
        + peer_tags_block(reading.get("peers"))
        + "\n标题和标签联动：标签的理由可以引用字幕原句，也可以引用上面的看点落点、词义和知识图词条。"
        "看点属于哪类题材、踩的是哪个圈内梗或属性，就出那个梗或属性的通用叫法（字面不在字幕里的圈内说法，以读片词义和词条为准）；"
        "落点本身的情节不复述成标签。词条行末若带「标签写法」，本片看点踩中该词条时就用它列的写法出标签，列了几个都可以出；"
        "词条只是被提到、不是本片看点，就不出。读片和词条里没有写的梗、关系或词义不要自己补；落点（picked）是本片的主看点，"
        "旁支（side_topics）不自动成为主题。\n"
    )


def peer_tags_block(peers: Any) -> str:
    """The tags the same-genre peers' published clips of the clip's kind actually carry (manual_lane/peer_tag_candidates), as
    candidates for the one content call: the word, how many different uploaders use it, which group of peers it comes from.
    Only groups that found some are shown; a search that found none or failed is told in step 7's record, not here."""
    groups = [g for g in (peers or {}).get("groups", []) if g["candidates"]]
    if not groups:
        return ""
    rows = [f"- {g['name']}（{'、'.join(g['peers'])}）的「{'」「'.join(g['query_words'])}」类已发片：" + "、".join(f"{c['tag']}（{c['uploaders']} 位投稿者）" for c in g["candidates"])
            for g in groups]
    return (
        "\n同类同行已发片实际在用的标签（数字是用它的不同投稿者数）：\n" + "\n".join(rows)
        + "\n这些只是候选。本片的看点若不属于该类，整段不用看。属于该类时：看点本身的通用词和圈内词并存，圈内词不顶替看点词；"
        "候选贴不贴只按本片最终字幕和读片结果判断，同行常用不是理由，字幕和读片没有依据的不选；"
        "有依据、观众会搜的合格候选，不要因谨慎把内容位空着；不出任何主播的名字。\n"
    )
