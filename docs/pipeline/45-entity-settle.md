# 45 代词定案：每个他/她/它指谁，字形由代码按出处定

## 本步要求

执行者先读本节：一条一行，括号里是编号，公开规则原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 表里有规范形的词必写规范形，靠机械替换保证，不靠模型。
2. 表外的专名，同一对象的近音写法都算对。
3. CP/组合名由成员名的字拼成，按成员的字写（安晚+李豆沙=晚豆沙），不写成同音常用词；已知 CP 名进知识图作规范形，字幕、标题、标签共用（U602）。
4. 同指异称各保留；新词只进表。
5. 代词按知识图；细则只在频道规则。
6. 人名性别、指代、专名写法、听不清而未定的，各代理不猜，只记问题；同样的问题汇总，片末统一查证（知识图、搜索、全片语境）定案，按逐处指代机械替换，新知识入图（U645）。
7. 亲友及性别不明的群体写「她」「她们」，男女混合写「他们」（U242、U438、U651）。
8. 模型新建的对象，名字能在本片录制的弹幕文件里找到（作为发送者）的就是观众，以该文件为类出处，和别的有出处的类一样定案；找不到的保留原字（U718）。
9. 多人共用的外号（一个字面确定地指好几个人）每条「外号→人」都是已审定的关系，图里不把这几个人并成一个（`Graph.shared_nicknames`）；用的时候按本片语境选人（本场参与者、同句或前后句提到的人，`nickname_pick.py`），选不出来照写外号字面，不展开成本名，不拦片；组合称呼拆成两个已知名字。「候选」只留给程序定不了指谁的外号（公开规则12-11）。
10. 识别器写的字改成图里的名字，要这一句普通识别器（不含带热词的 MAI）写的字与名字近音（不要求同音），不是就退回；第 3 步收尾 `name_consistency.resolve` 经 `name_sound.py` 的 `gate_table_changes` 把关，记 `sound_mismatch`（公开规则12-11）。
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
（`entity_settle.decide`，一份定义，名词定案复用）：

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
  挖空遮蔽机制与第 8 步 `ENTITY_UNSETTLED` 硬门禁**仅适用于同音代词（他/她/它/TA）**；专有名词的跨句与跨遍写法统一留在第 3 步收尾的明文 `name_consistency`（摊开全片原句、各家识别读法、弹幕与词表对照统一，不遮蔽原字、不阻塞第 8 步）。

其余 open 在 `questions` 和 PROCESS 行里，进片末问题清单。门不再逐个核对终稿里的代词字形。

## 历史归档：名词涂黑实验与退场说明（已由第 3 步明文 `name_consistency` 接管）

依据，频道的要求
现行规则（REQUIREMENTS §6 writing 行）：人名性别、指代、专名写法、听不清未定时，各代理不猜，记下问题、同问汇总，片末统一查证（知识图/搜索/全片语境）定案，按逐处指代机械替换，新知入图（U645）。

做法是上面代词那一套的同一批部件，机制只写差别（`noun_settle.py`，接在代词定案之后、写法规范之前）：

1. **沿途代理不猜、记问题**：第 3 步裁决代理对拿不准写法或所指的人名、作品名、圈内词，照常写出最可能的读法，同时在答案里加
   `noun_questions: [{text, kind, why, affects_meaning}]`（`decided_doubt` 带进 `doubts.json`；其他步骤用 `noun_settle.ask` 追加 `subs/noun_questions.json`）。
   `text` 必须逐字出现在该行终稿里，`kind` 属于 person/work/term/other，`affects_meaning` 必须是布尔，不合格的记进记录的 `rejected` 并进 PROCESS 行，不静默丢。
   多遍投票（`playbook_vote.merge`）：各遍的 `noun_questions` 取并集，按位置（行号）和原字去重；问题不参与投票，定稿仍在片末。
   别的遍问的写法不在该行终稿里，是那一遍对终稿另写的同一处的听法，不静默丢：
   该行只有一个同种类的、写法在终稿里的问题时，并进它的 `candidates`（给模型看的图谱节点按候选写法一起找），它声明的 `affects_meaning=true` 也算；
   否则原样留着，由 `collect` 记进 `rejected`（「不是所问句子的原文」）并进 PROCESS 行。
2. **代码找全、同问汇总**：问题之外再收两个代码可枚举的来源——`name_consistency.json` 里 CPA 定不下的组（`undecided`）和 `doubts.json` 的
   `vote_conflicts`。同一写法合并成一个对象，处在 `final.srt` 里逐字精确查找（有「在哪句问的」的只在那句里找），较长写法先占位，重叠的丢后到的。
3. **遮蔽，模型只答是什么**：每处换成 `〔n001〕`；模型每处答 `node`（给它看的图谱节点之一，并带 `cite`＝它依据的该节点名字或别名原文，代码核对 `cite` 确是该节点的名字或别名，没写或不在其中一律按 `not_noun`，行政 2026-12-05；
   提示词另写明「普通词义已经能解释这一句的，答 `not_noun`」）、`name`（图里没有、由代码去查的完整名字）、
   `not_noun`、`unknown`。模型不写替换字。给它看的节点＝本片点到的节点、问到的写法在图里的节点、以及读音（模糊键）相近的节点；
   另附片内原文里读音相近的写法作线索（线索不是证据）。
4. **代码按出处定写法**，出处分两级（行政 2026-12-05）。**能单独定稿**：图谱（accepted；字形取 `names.subtitle`，没有取 `display`，再过 `canonical_form`）、
   已观察事实（`knowledge_observe.fact(听到的写法, "writing")`）、**片内原文**（SC 原文＝`danmaku/lines.json` 里 `type=sc`，连同这条 SC 的发送者名＝`sender`（直播间随 SC 显示的名字，`ref` 记 `sc@…s:sender`；0_290910「谢谢叹七的SC」谢的是以「叹十七」发的 SC）；她念出来的记录＝`doubts.json` 的 `read_aloud`；
   画面上的字＝`subs/prelisten-screen/receipt.json` 的 `evidence`）、检索（`entity_lookup.rows_of`，引文逐字在行里、含这个名字、行有可打开的链接）。
   **只能佐证**：录制的弹幕（`danmaku/lines.json` 里普通行）——弹幕常把名字写错，它和已有出处写法一致时记进 `source.corroborated`，单独存在时保留原字、`danmaku_only`。
   图里 `Graph.find` 比上多个不同的对象（`alias_groups` 算一个）是 `ambiguous`；候选节点（未 accepted）不是出处。
   **读音门**：新写法与听到的写法逐音节原音相同（`name_match.raw_pinyin`，声调可以不同；字母部分同字母）才改。n/l、zh/z、an/ang 一类模糊音（`name_match.sound_key` 相等而原音不同）
   只有该**对象**（不是该写法）在本片被另一个出处独立证实才放行，`source.fuzzy` 记是哪一种：SC 原文、她念出来的记录、画面上的字（都不能是给出这个写法的那一条）、
   是本场联动嘉宾、本片别处已由原音定下同一对象（`alias_of` 连起来的节点是同一个对象，名字不同也算）、或这个对象的图谱名字被写在没有人问的地方（`graph_text`）；
   没有独立证据的（例：「摸摸」→「礼墨」）不改，`sound_mismatch`。主播在自己的每一场都在，她「在场」不算独立证实（「你姐」不因此成「李姐」），嘉宾在场才算。
   l/n 后的 ü 与 i 也是一类模糊音（`name_match` 的模糊键：lü/li、nü/ni；0_290910「小绿」是主播自称「小李」，邻句「小李不想努力了」证实同一对象）。
   **简称**（`_short_form`）：出处里的名字比听到的长，而听到的写法正是该名字的首字加其后按序的字（「叹七」之于「叹十七」），不是普通词——读音门按音节比会拒，
   但这也不改字：说出来的长短归复听，出处只证实这几个字的写法，状态 `confirmed`、`source.short_of` 记全名，入图观察记全名。
   **别名同音与常用词**（行政 2026-12-05，两次裁定）：节点自己的字形读音对不上时，答案 `cite` 的别名若同时满足两条才写那个别名（过 `canonical_form`），`_by_alias`：① 它是这个 accepted 节点登记过、带出处的别名（代码核对）；
   ② 听到的写法与它同音（同一个读音门：逐音节原音相同直接过；只是模糊音相同的，和节点主名一样要该对象在本片被独立证实才写，名词测量 2026-12-06「小绿→小李」）。节点主名逐音节同音的直通路径一样要过下面这道判定（「周一→轴伊」不再直通）。
   **听到的写法是不是普通词，由代码判**（`noun_common.is_common`，两份现有数据取并集，不加依赖）：(a) `acoustic_pinyin.phrase_words`（拼音库短语词典）里有它或它是某个短语的一部分（「理解」「道是」）；
   (b) 已发片字幕语料里作为普通文字出现过（`assets/manual_lane/published_subtitle_corpus.v1.json`，不问那处指谁；昵称本身是登记别名，靠自己的字形放行，不会被误杀）。写进去的图谱字形本身在短语词典里也算（`source.common` 记 heard/spelling）。
   命中任一份：只认**被引字形本身**在片内出现过才放行（`noun_common.seen`：本片字幕里没被问的位置、SC、读出的记录、屏幕、弹幕；`source.seen` 记在哪），同一实体的其他名字（主名、别的别名）、
   主播被 SC 证实都不算；没有则不改，`common_word`。两份都没命中的才只靠提示词，改了字的位置在 PROCESS 记一行「未判常用词」（`source.unjudged`）。
   语料是干净数据，来源跟着生产者走：`reports/publication-evidence-*/BV*/final.srt`（出版证据里每条已发片的终稿字幕）和出版登记（`publication_registry.v1.json`）里 `published` / `released_for_upload` 的候选的
   `assets/lidousha/**/<id>.reviewed.srt`；`scripts/build_published_subtitle_corpus.py --write` 导出连续汉字串（两字以上、无时间/说话人/编号），`--check` 与测试核对资产能由来源重新生成、一致。
   语料只覆盖仓库里有的终稿，OCI3 生产目录里更多的终稿要只读拉回后才进得来；公开库导出器剥掉这份资产、脚本和测试（来源私有），缺资产时只剩短语词典。实测「理解→李姐」「道是→导师」「周一→轴伊」即使主播被 SC 证实、答案带 `cite` 也被拒。
   所以检索不能把名词换成另一个实体。
5. **只改记录的位置**：`entity_pronoun.rewrite` 证明其余逐字不变；新字放不进显示行（`no_fit`）、没有出处（`no_source`）、模型答 `unknown`、查询失败（`lookup_failed`）：
   保留原字，状态 `open`，原因记在每处的 `kept`。
6. **新知入图（§6）**：用片内原文或检索新认出、且图谱里没有的名字，经现有入口 `knowledge_observe.add_observed`（片后观察 `after_run` 用的同一个）
   写成 `entity` 行，带出处（`evidence.ref`、引文）和本片见证；听到的写法→定稿写法另存一条 `fact`（`attr=writing`），是下一片的「已观察事实」。
   运行时不写已定稿的图谱，审核者提交。
7. **记录与门**：记录写在 `subs/entity_settle.json` 的 `nouns` 键（`status`、`objects`、`bindings`、`changes`、`questions`、`rejected`、`calls`），
   PROCESS 行「名词定案」。门见上节：`nouns` 键必须有；`nouns.status` 不是 `settled`、或有 open 且 `affects_meaning` 的名词，以 `ENTITY_UNSETTLED` 拦下；
   调用失败以 `ENTITY_SETTLE_SUSPENDED` 停下。

### 三处接入（行政 2026-12-05，`noun_recheck.py`、`noun_review.py`）

- **第 4 步帧读数作出处，只读不写**：名词在第 3 步定案，那时第 4 步还没读画面帧（`stages.py` 顺序 3→4，第 3 步不读 `speaker/*-readings.json`），
  所以第 3 步用不上。第 4 步成功之后（`stages.py` 里 `noun_recheck.with_recheck` 包在第 4 步外面），对仍 `open` 且原因是缺出处的名词（`no_source`、`danmaku_only`、
  `lookup_failed`、`sound_mismatch`、`unknown`）做一次**不调模型**的复核。读的文件和字段：`speaker/screen-readings.json`、`speaker/cue-readings.json`
  （`step4_other_voices.read_frames` 写的）的 `frames[]`，只取**已解出**的帧（`ok` 为真且不是 `step4_other_voices.is_unresolved`），文字取 `video_subtitle` 和每个
  `subtitle_regions[].text`；`look-*-readings.json`（代理自由文本）不读，也不改 `spatial_reading.py`。帧上写着听到的原写法＝原样确认；有且只有一种读音相同的不同写法＝改成它
  （听到的写法本身就是图谱里已有的名字时不换，算冲突；模糊音要另一个出处，同上）；两种写法、或没有＝不动。只改记录的位置（位置被写法表挪动时按原字重新找，
  数量对不上就不动），同步改 `subs/final.srt`、`speaker/speaker.srt`、`speaker/persons.json` 里的文字拷贝和 `writing_canon.json` 里该句的 `sentence`，
  更新 `nouns` 记录（`rechecked: "frame"`、`recheck`），新名入观察名；第 8 步门读的是复核后的记录。
- **「别处已确认」按实体认**：见上「读音门」，`noun_settle._entity` / `_independent`。
- **第 9 步复核新写的名词**：`settle_review.settle_edits` 在写法规范、代词之后调 `noun_review.settle_edits`，**只看复核改过的句子**，不调模型。对比新旧句，
  在改动处找：① 复核改写了第 3 步记录过的名词位置（含已定、原样确认、open）；② 与图谱人物/作品名重叠，或与它读音完全相同而写法不同的新写的字。判定按出处：图谱名（`confirmed`）→ 本片
  原文含它（`confirmed`）→ 只对①：与唯一一个对象的某个名字原音相同则**改写成**该对象的字形（`settled`，同样的读音门）→ 否则 open：图谱里不止一个不同的对象＝`ambiguous`；
  ①无出处＝`no_source`，影响意思取决于当初提问者的声明；②无出处＝`unknown`。open 是否拦用同一个 `affects_meaning`。记录在 `nouns.review`，被复核取代的旧绑定记 `superseded`；门读两处。
  **复核自报**（行政 2026-12-05）：复核在它原有的那一次调用里，对自己写下或改动、又不是图谱名的人名、作品名、圈内词，在 `fixes.subtitles[]` 那一条里加 `noun_questions`
  （`text`、`kind`、`why`、`affects_meaning`，和第 3 步是同一个定义，`noun_settle._bad` 同一份校验；提示词 `review.md` 写明是同一套）。`review_owner.subtitle_edits` 把它带在改后的 cue 上，
  `noun_review` 用上面同一套机械定案（图谱名、片内原文、对被改写的位置按原音改成图谱字形），定不下的 open，是否拦按共用的 `affects_meaning`（自报的声明算）；格式不合的记进该条 `rejected`。
  **机械兜底，只记不拦**：复核改过的句子里，新出现、原稿整片都没有、不在常用词典（`noun_common.in_phrase_dict`）里、也没有自报、不与已查的位置重叠的连续汉字片段，在 PROCESS（复审记录的 `skipped`）里记一行「未自报新词」。
  词典很薄（「朋友」「老师」都不在），所以以「原稿整片没有」兜底；这一行不拦、不调模型。

遗留成员：字母写法的「未定专名」与 `near_names` 检测提示（仍只进 PROCESS）。测试 `tests/manual_lane/test_noun_settle.py`、`test_noun_recheck_review.py`。

## 代码与测试

**调用记账**：片末定案发出的每一次模型调用（代词定案、性别查证、名词定案、名词查证检索，以及以后加的）都只走 `entity_settle.ask`，记录进当前 `recording()` 的同一份列表，
`Settled.cpa`、记录的 `calls`、第 3 步的 `outcome.cpa`、成本汇总因此是同一份；在 `recording()` 之外发调用直接报错，不静默丢记录。守卫：`tests/manual_lane/test_settle_calls_recorded.py`（到达 CPA 客户端的调用数＝`outcome.cpa` 条数）。

`entity_pronoun.py`（找、遮、写、常识混合类别表）、`entity_settle.py`（定案、记录、门）、`entity_lookup.py`（主动查）、`noun_settle.py`（名词）、`noun_common.py`（常用词判定）、`noun_recheck.py`、`noun_review.py`、`settle_review.py`、
`principles_markers.py`；用途 `entity-settle` 登记在 `lane_rules.json` 的 `effort.purposes` 与 `veto.purposes`。
守卫：`tests/manual_lane/test_entity_pronoun.py`、`test_entity_settle.py`、`test_entity_lookup.py`、`test_entity_lookup_asks_the_question.py`（查证问问题本身）、`test_entity_settle_readings.py`（念读句标出发送者）、`test_entity_group_source.py`（群体类别出处）、
`tests/test_principles_marker_exit.py`、`test_package_guards.py`（`ENTITY_UNSETTLED`）；`test_pronoun_rule_authority.py`
禁止提示词或代码里出现第二份代词规则。
