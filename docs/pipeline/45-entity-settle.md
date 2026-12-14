# 45 代词定案：每个他/她/它指谁，字形由代码按出处定

## 本步要求

执行者先读本节：一条一行，括号里是编号，频道主原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 表里有规范形的词必写规范形，靠机械替换保证，不靠模型。
2. 表外的专名，同一对象的近音写法都算对。
3. CP/组合名由成员名的字拼成，按成员的字写（安晚+李豆沙=晚豆沙），不写成同音常用词；已知 CP 名进知识图作规范形，字幕、标题、标签共用（U602）。
4. 同指异称各保留；新词只进表。
5. 代词按知识图；细则只在频道规则。
6. 人名性别与指代未定的，各代理不猜，片末挖空遮蔽统一查证（知识图、搜索、全片语境）定案并按逐处指代机械替换，新知识入图（U645）：现行片末挖空遮蔽定案仅处理**同音代词（`他/她/它/TA`）**的人名性别与指代；专有名词写法与听不清疑点统一由第 3 步收尾不遮蔽原字的明文 `name_consistency`（配合第 10 条 `name_sound.gate_table_changes` 近音把关）及疑点复听处理，不再走名词涂黑。
7. 亲友及性别不明的群体写「她」「她们」，男女混合写「他们」（U242、U438、U651）。
8. 模型新建的对象，名字能在本片录制的弹幕文件里找到（作为发送者）的就是观众，以该文件为类出处，和别的有出处的类一样定案；找不到的保留原字（U718）。
9. 多人共用的外号（一个字面确定地指好几个人）每条「外号→人」都是已审定的关系，图里不把这几个人并成一个（`Graph.shared_nicknames`）；用的时候按本片语境选人（本场参与者、同句或前后句提到的人，`nickname_pick.py`），选不出来照写外号字面，不展开成本名，不拦片；组合称呼拆成两个已知名字。「候选」只留给程序定不了指谁的外号（频道主）。
10. 识别器写的字改成图里的名字，要这一句普通识别器（不含带热词的 MAI）写的字与名字近音（不要求同音），不是就退回；第 3 步收尾 `name_consistency.resolve` 经 `name_sound.py` 的 `gate_table_changes` 把关，记 `sound_mismatch`（频道主）。
- 另见 20 步本步要求第 13 条（圈内知识入图；SUB-10、U323、U407、U448、U468、U504、U603、U631）
- 另见 40 步本步要求第 8 条（写法先听准再懂语义；U136、U317、U504、U564）

代词的写法规则只在 [`assets/lidousha/subtitle_correction_principles.md`](../../assets/lidousha/subtitle_correction_principles.md)
§六（读取点见 `step_io.PRONOUN_RULE`）；本页只写机制，不复制规则。依据：频道的要求、2026-10-16 弹幕/观众写他、2026-12-05「男女混合按中文习惯写他们，性别不明写她们」、行政 2026-12-05 两次裁定
（字形只在有出处时才改；类别只是模型猜的不改字）。
他/她/它读音相同，音频给不出性别，草稿里的那个字只是猜测，不是证据。

## 做什么

第 3 步（`step3_subtitles`）在字幕定稿后、写法规范（`writing_canon`）之前，对 `subs/final.srt` 做一次定案
（`entity_settle.settle_step3`）：

1. **代码找全**：`entity_pronoun.enumerate_pronouns` 列出每一处代词（单数、复数、字母写法 TA）。
2. **遮蔽**：每处换成 `〔p007〕`，模型看不到原字，也不写任何代词字。§六里的 `〔CLASS=token〕` 标记统一由
   `principles_markers.strip_markers` 去掉，任何读者拿到的提示词都不含标记。
3. **模型只答指谁**（purpose `entity-settle`，每片一次，提示词 `prompts/entity_settle.md`）：每个编号绑到已知对象
   （主播、联动嘉宾、图谱里的人）、新建对象（带类、名字、单复数/群体性质、片里明文的性别引文）或 `NOT_PRONOUN`。
   模型认为同样说得通的对象不止一个时写 `also`，泛指的词（「孩子」、任何一个说话的人）写 `generic`。
   给模型看的字幕标出谁的话：念弹幕或 SC 的句（`read_aloud_copy.read_records`，与第 3 步照抄念读用同一个 `reading` 判定，
   读 `danmaku/lines.json`）句末标〔念的是SC，发送者「…」〕或〔念的是弹幕〕；提示词写明这类句和「」里的话是别人写的，
   其中的「我」是写的人，念完谈论写的人的代词指那位发送者（观众里的一个人），不绑主播；一个具体的人不因某处是复数另建群体。
   模型新建的对象不直接采信：代码先用名字（和写法规范的规范形，`writing_canon.canonical_form`）去查图谱的名字和别名
   （`Graph.find`；用 accepted `alias_of` 连起来的节点算同一个人，`Graph.alias_groups`），恰好比上一个人就绑到这个人——
   表里已有他的对象（主播、嘉宾、已列出的图谱人物）就并进去，没有就成为带该节点的 NAMED 对象（图谱记了代词即为图谱证据，
   没有则进主动查）。一个名字比不上任何人或比上不同的几个人，仍是新对象（`bind_known`）；仍是新对象的，名字是弹幕文件发送者的（`chat_window.senders`：SC、礼物、舰长记录带发送者，普通弹幕不带；规范形之后逐字相同，不近似）改成 VIEWERS 类、以该文件为类出处（`viewers_from_chat`），其余保留模型的类。
4. **代码定字**：只有「这一处恰好绑到一个具体对象，且这个对象的性别有出处」才改字。
5. **只改记录的位置**：`entity_pronoun.rewrite` 保证遮蔽掉代词后，整片文字前后逐字相同。

## 性别从哪来（按优先级）

图谱（accepted 节点记了代词）＞ 已观察的事实（`knowledge_observe` 的 `fact` 行）＞ 检索（免费源，引文必须逐字在所引那行里）
＞ 片里明文（引文必须在所引句里）＞ 频道规则的类默认。类默认只在**类别本身有出处**时才算：主播和联动嘉宾（场次记录）、
图谱节点。模型自己给新对象选的类别没有出处，保留草稿字、标 open。`NAMED`（有名有姓）的频道规则是「先查证」，
查不到就是没有性别，保留草稿字、标 open，不写 TA。

有名有姓（`NAMED`）而图谱、已观察事实、片里明文都没给性别的对象（图谱里有节点但没记代词的人，模型新建的 NAMED 对象，都算），
一律由 `entity_lookup` 主动查，不看模型有没有标 `needs_lookup`；对象的名字依次试，最多 3 个，第一个查到的算：先读已观察的事实，再拿问题本身
（「名字 性别」，`ATTR_QUERY`，每条结果留 600 字）问 Search Router，并走 `work_lookup.lookup`（图谱主题、
Bangumi、zhwiki、百科、B站站内搜索、Search Router 免费检索），问题本身的行排在前面，同一链接只留一行，模型读这些行后答性别。
`work_lookup.lookup` 回答的是「这个名字是什么」，第一层有行提到名字就停；只靠它，同名条目或只说身份不说性别的条目会在问到 Search Router 之前截住查证
（12-05 礼墨Sumi／礼墨／礼墨墨三次都是这样）。Search Router 这一问失败，又没查到，记查询失败，不记没查到。引文必须逐字在所引行里，
出处必须是能打开的链接（zhwiki、Bangumi 行由标题、编号推出页面，没有链接的行不用）。查到的写成带出处的 `fact` 行
（带节点号 `of`），供审核者提交进图谱；运行时不写已定稿的图谱。查不到记 open。

## 群体：一份定义，三类写法

一群人写哪个字只看这个群体属于哪一类，类的默认字只在 §六 的标记里：模型对每个新对象给 `group`（`single` 单个、
`same_gender` 一群同性别的人、`mixed` 男女都有——弹幕、观众群体算这一种、`unknown` 一群人而性别不明），代码用
`entity_pronoun.default_for` 取默认：`mixed` 取 `MIXED` 标记的字（任何人物类；THING 不算），`unknown` 取 `UNKNOWN` 标记的字，但只在类自己不给性别时
（ANON、FICTIVE、NAMED 查不到）且「性别不明」有出处（见下）；VIEWERS、FRIEND、COLLAB 等自带默认的类，性别不明的群体仍按类。群体不写 TA们，TA 只给单个人。
这样写的字依据记为 `group_rule`。群体由什么人组成是模型对片子的读法，所以**写群体字的每一处，群体类别都要有核得出的出处**：`mixed` 和 `unknown` 一样必须写
`group_reason`（落在对象记录里，片末统一查证能读到），二选一：`clip`（句号加该句里逐字出现的原话，答案合约核逐字）或
`common`（常识类别，如家长、一家人、观众；联动主播按已知身份）；形式不对算答案不合约，重问。代码再核三件事
（`entity_settle.decide`）：

1. **理由命中常识混合类别就是 `mixed`**：类别表在 §六 的 `〔MIXEDOF=…〕` 标记里（`entity_pronoun.mixed_kinds`：家人、家长、父母、
   夫妻、情侣、观众……），理由的原话或类别名含其中一个，即使模型判的是 `unknown` 也按 `mixed` 写他们（「每一家人」「家人的那个锁」）；
   对象记 `group_note` 说明。
2. **没有理由的群体不改字**：`mixed` 没有理由先按 `unknown`；`unknown` 没有理由则无出处，基础记 `no_source`，保留原字、标 open
   （`kept=no_source`），PROCESS 行披露。类自带性别的群体（VIEWERS、FRIEND、COLLAB 等）仍按类默认，不走这条。
3. **有名有姓的群体先查证再谈「性别不明」**：`NAMED` 群体只有查证过且没查到（`looked_up == not_found`）才写 `UNKNOWN` 的字；
   没查或查询失败同样 `no_source`，保留原字。查到整组同性别就是该性别。

联动群体判成 `mixed` 且理由成立才写混合的字，压过联动主播的类默认；缺理由就落到 `unknown`，联动类仍按自己的默认。
查证（`entity_lookup`）查到整组「男女混合」时，理由记为 `search`（出处加引文）。
同类的另一处读者读同一节：写字幕的代理和复审（`step_io.PRONOUN_RULE`）。标题检查（`title_authority` 的 `pronouns`）只判「看不出指谁」，不判字形，不接这份定义。

## 保留草稿字并标 open 的情形（原因记在每处的 `kept`）

`guessed_class` 类别只是模型猜的；`no_source` 群体的性别构成没有能核对的出处（见上）；`no_gender` 有名有姓但没查到性别；`ambiguous` 模型给了 `also`；`generic` 泛指；
`group` 单复数与群体对不上（单数代词指向群体对象，或复数代词指向性别不明的单个对象）；`conflict` 同一级证据互相矛盾。
open 写进 PROCESS 行和记录里的 `questions`（`gender` 按对象、`binding` 按处），留给以后补图谱；只有「影响意思」的 open 才拦发布（见下面的门）。

## 记录

`subs/entity_settle.json`：每个对象（类、类出处、证据、基础）、每处代词一条绑定（原字、新字、对象、状态、
改字的 `source` 或保留的 `kept`）、改动、问题清单、模型调用。每一处改字都有出处；没有出处的改动是 0。
人定的代词不再定案（TASK-107）：导入记录 `decided_by == "owner"` 的推送里，主人改过的那些句子（`owner_edited`，没记录就是全部）
保持原字，记录的 `human` 列出这些句号。其余一律照常定案：没有 `decided_by` 的导入（机器出的推送，含从机器成片剪出的 verbatim 片）、
主人推送里他没改的句子，都和本地生成的片一样过一遍。区分只用导入记录已有的字段，没有新造。

## 失败

- 调用失败：第 3 步以 `ENTITY_SETTLE_SUSPENDED` 停下并带着失败的调用，`auto_run.provider_failed` 读作「等通道」，下轮重跑，
  不算卡住；记录写 `suspended`，什么也不写进字幕。挂起的唯一落点是 `entity_settle.suspended`。
- 新字放不进显示行（TA 比她长一个字）：`ENTITY_SETTLE_FAILED`，同样挂起记录、不写、不截断。

## 第 9 步复核之后

复核改写的句子若含代词，`settle_review.settle_edits`（一个调用先做写法规范，再做代词）把整片按复核后的样子再过一次
`settle`，只取被改写句子的结果；它们的绑定记入记录的 `review`。复核自己写的字是草稿，所以仍 open 的代词保留复核的选择。
调用失败或放不进，保留复核原样、写进 skipped 并在记录里记 `review_failed`，由第 8 步的检查拦下。

## 第 8 步门：`ENTITY_UNSETTLED`

`package_guards.check` 读 `entity_settle.unsettled`，以 `ENTITY_UNSETTLED` 停下并说明原因，两类：

- **定案没跑成**：记录的 `status` 不是 `settled`（调用失败被挂起、放不进显示行）、第 9 步复核后的定案失败（`review_failed`），
  或第 3 步根本没写记录而终稿含代词。
- **代词 open 且影响意思**：每处代词绑定带 `affects_meaning`，门读它。「影响意思」指代词所绑定的对象不明（`ambiguous` 或 `group`）。同一对象的没查到性别、泛指、没有出处的类别默认不拦。
  挖空遮蔽机制与第 8 步 `ENTITY_UNSETTLED` 硬门禁**仅适用于同音代词（他/她/它/TA）**，现行生产不生成也不检查 `nouns` 键；专有名词的跨句与跨遍写法统一留在第 3 步收尾的明文 `name_consistency`（摊开全片原句、各家识别读法、弹幕与词表对照统一，不遮蔽原字、不阻塞第 8 步）。

其余 open 在 `questions` 和 PROCESS 行里，进片末问题清单。门不再逐个核对终稿里的代词字形。

## 专名不涂黑与历史退场归档

同音代词原字不携带声学区分信息，遮蔽为 `〔p007〕` 能消除前序草稿偏见；而普通名词与专名的识别草稿保留着关键音节线索。2026-12-05～12-10 曾短期试验把未决名词也遮蔽为 `〔n001〕` 交片末纯文本模型定案，实测 6 条切片 0 处正向改字且误卡日常快读词与送礼观众名，已于 2026-12-10（`e3f5535f8`）全面退场并移除模块代码；完整实验经过与退场复盘归档于 [`../history/gen1-legacy-contracts.md`](../history/gen1-legacy-contracts.md)。现行生产中，专有名词的跨句与跨遍写法统一完全由第 3 步收尾不遮蔽原字的 `name_consistency.py` 配合 `name_sound.py`（`gate_table_changes` 普通识别器近音把关）执行。

## 代码与测试

**调用记账**：片末定案发出的每一次模型调用（代词指代定案、性别查证检索，以及以后加的）都只走 `entity_settle.ask`，记录进当前 `recording()` 的同一份列表，
`Settled.cpa`、记录的 `calls`、第 3 步的 `outcome.cpa`、成本汇总因此是同一份；在 `recording()` 之外发调用直接报错，不静默丢记录。守卫：`tests/manual_lane/test_settle_calls_recorded.py`（到达 CPA 客户端的调用数＝`outcome.cpa` 条数）。

- **现行生产模块**：`entity_pronoun.py`（找、遮、写、常识混合类别表）、`entity_settle.py`（代词定案、记录、第 8 步 `ENTITY_UNSETTLED` 门）、`entity_lookup.py`（主动查性别）、`settle_review.py`（第 9 步复核改写句的写法规范、代词与礼物名重定案）、`name_consistency.py`（第 3 步收尾不遮蔽原字的明文专名统一）、`name_sound.py`（`gate_table_changes` 普通识别器近音把关，守卫 `tests/manual_lane/test_near_sound_live_1211.py`）、`noun_common.py`（常用词判定，供误听自学习与动态热词共用）、`principles_markers.py`；用途 `entity-settle` 登记在 `lane_rules.json` 的 `effort.purposes` 与 `veto.purposes`。
- **现行代词守卫**：`tests/manual_lane/test_entity_pronoun.py`、`test_entity_settle.py`、`test_entity_lookup.py`、`test_entity_lookup_asks_the_question.py`（查证问问题本身）、`test_entity_settle_readings.py`（念读句标出发送者）、`test_entity_group_source.py`（群体类别出处）、`tests/test_principles_marker_exit.py`、`test_package_guards.py`（`ENTITY_UNSETTLED`）；`test_pronoun_rule_authority.py` 禁止提示词或代码里出现第二份代词规则。
