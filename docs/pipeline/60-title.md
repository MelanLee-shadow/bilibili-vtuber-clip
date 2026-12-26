# 标题

第 6 步在字幕与说话人定稿后，只读取定稿字幕、已核实场次前提与[读片背景](60-title-reading.md)，成对生成标题与封面文案（`title_pair.py`），不再重听音频。

## 1. 成对写作与双判官筛选

- **编辑方法与频道风格**：通用母型、留白尺度与判官规则存放在 `assets/<id>/title_method/`，修改后运行 `AUTOSLICE_PROFILE=<id> .venv/bin/python scripts/build_title_editorial_method.py` 生成 `title_editorial_method.json`；频道专属用词与禁词在 `assets/<id>/title_style.md` 与 `title_policy.json` 配置。
- **原话与聊天记录核对**：带引号的句子由 `skills/title-cover/` 中的 `check_quotes.py` 按同一说话人相邻字幕做保序子序列与否定词核验；封面字不得与标题正文逐字完全相同（`cover_repeats_title`；有重合但不完全相同的放行，写手仍尽量把两边分开），标注 `SC：台词` 或 `弹幕：台词` 时必须能在主播开口前的当场聊天记录中找到原文。
- **双判官与盲读**：候选依次经过事实判官（核查说话人归属、否定反转、捏造事实与虚实语境混淆）、写法判官以及零上下文观众盲读排序，最后通过 `src/autoslice/title_policy.py` 的长度、前缀与违禁词发布门。

## 2. 修订标题

需要在不重剪视频的前提下更换候选标题，或为已发布稿件准备符合同一双判官门禁的新标题时，使用 `retitle` 与 `record-title-receipt` 子命令：

```bash
.venv/bin/python scripts/build_title_editorial_method.py --help
.venv/bin/python scripts/manual_lane.py retitle --help
.venv/bin/python scripts/manual_lane.py record-title-receipt --help
```

封面排版与选图规则见[封面](70-cover.md)，线上元数据更新见[发布与同 BV 修订](90-publish.md)。
