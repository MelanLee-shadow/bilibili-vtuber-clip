# 60 的一部分：读片背景（梗义与同时段弹幕）

标题链每一次读片——精简链的 `title-read-1`，长链的 `title-read-1`、`title-read-2` 和 `title-merge`——都拿到同一份背景，
由 `title_understanding.reading_background` 一处构造，两条链不各写一份，也没有第二个入口读弹幕或读图。

## 要求原文

- 「百合/关系(含她CP及圈内梗义(以知识图为准))/好看游戏/有趣reaction是看点」（需求 §5；频道的要求）
- 「弹幕最密是高概率看点信号非充要(U474/U483)」（§5）
- 「圈内知识……由爬虫/search router自动收成带出处实体关系图(做片补……),各处读图(U323)」（§5）
- 「先读懂主线,贴最大看点」「标题链靠写细的流程而非贵模型」（§3）；「环境事实/概念与能力只许一份定义/接口,各处复用」（§12）
- 频道主（676820，已发标题落在「导师」）：「感觉标题起的不好，明明把O看成0是一个更有趣的看点」；确认「0就是受」。

## 背景的三部分（`background_block`）

1. **知识图的梗义**：`graph_context.read` 取字幕里出现的词命中的实体，另加弹幕命中的圈内词（`kind=term`）；一跳背景与实体自己的摘要
   进提示。梗义只放知识图（共享层 `assets/manual_lane/knowledge/nodes.jsonl` 的 `term:0/1` 等），提示词、规则文档和代码里不再写一份。
   只由数字和符号组成的写法（「0」）按整词匹配、不在更长的数里（10、2020、0.4）命中（`graph_context._spelled`）。
2. **同一时段的录制弹幕**（`chat_window.reading_block`）：读 `danmaku/lines.json`（第 3 步按片内时钟写的弹幕，`chat_window.rows` 一处读），
   转成选片用的 `danmaku_evidence.DanmakuItem`，按选片的 `discover_select.counted` 去掉平台口令、打 call 和主播名应援，
   再用选片给模型的同一个 `burst_hint_lines`（刷得最多的几句带条数，表情也算；其余去重按时间排）照整个片段出一行。
   片前的弹幕不算本片；SC 不是弹幕。条数上限 `CHAT_SAMPLES`（防呆：不让一条弹幕很多的片灌满提示，不是模型限制）。
3. **同场他人已发标题**（精简链，至多 12 条）。

## 边界

- 弹幕是看点线索，不是充分也不是必要条件，也不是字幕。弹幕只用来说明「这一下为什么是看点」；`landings` 的 `quote` 只抄字幕原话，
  要用弹幕的话只写进 `why` 并写明是弹幕说的（提示里带这句话）。主播与嘉宾的口播引语在标题和封面里仍只核成品字幕（`title_checks` 的 `quotes`
  对照成品字幕；写手提示词不带整窗弹幕）；但 V4.6.2/4.6.8 起封面允许写 `SC：台词` / `弹幕：台词`，由 `src/autoslice/manual_lane/title_pair.py` 的 `cover_chat_quote_problem` 对照当场 `danmaku/lines.json` / `chat.json` 核验主播开口前确有观众发过该句。
- 某落点的梗义落到她的人设看点（百合、关系、CP）上，按第一层算：这是看点分层规则的应用，落在分层与提示词的现有入口，不另立判断，不加拦截门。

## 强制层

`src/autoslice/manual_lane/title_understanding.py`（`reading_background`）、`chat_window.py`、`graph_context.py`；
测试 `tests/manual_lane/test_title_read_context.py`（每个读片调用的提示词都带同一份背景；写手不带弹幕；题封引用只认字幕）。
