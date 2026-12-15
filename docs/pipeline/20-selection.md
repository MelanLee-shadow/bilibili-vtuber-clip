# 20 候选召回与选题

> **公开版使用提示**　本页也记录维护和历史流程。以下文件未随公开版提供，相关命令仅供参考。
> `cpa_semantic_qa_llm.py`

## 本步要求

执行者先读本节：一条一行，括号里是编号，频道主原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 选题先查他人同场的切片；同一时刻已有人切的，必须出新意（U76、U222）。
2. 选题围绕李豆沙、有趣、语义。
3. 基础质量只判能不能看；过了之后按独立看点分排序（用往期播放拟合，排除粉丝量与活动等外因，U526），不手加减（SEL-01-03、H47）；日上限不是配额，只做高分的（U397、U417）。
4. 选题维度和看点按同场他人的片来改，剪在最关键的那一下；弹幕最密只是高概率的看点信号，不是充要条件（U474、U483）。
5. 频道主标记处、联动、撒娇必切；撒娇计入每日 5 条（U366）。
6. 百合、关系（含她的 CP）、好看的游戏、有趣的 reaction 都是看点，一片可有多个（U529、U533）；表态不是必需；接嘉宾的话要留够前一句（U40、U457）；他台粉丝引流与本人看点分开估（U314、U408、U412）。
7. 每片记录表现数据。
8. 选片与标题联动由流水线自行决定（U442、U445）。
9. 撒娇可单切，也可把同场零散段剪成合集，留下必需语境（U184、U222）；标签照同类同行（枝堇、瑞娅）加「撒娇」「养」等（U406、U634）。
10. 离题的、无人接的事务话与答谢宜剪；主线由自己判断，不信标题（U347、U352）；答谢若引出互动、成了看点或围绕礼物/SC，则留。
11. 普查结论要落到本人（H58、SEL-14）。
12. 人设做片时补完，并随频道主所述改；外观等事实要有入口（H59）。
13. 圈内知识（昵称归属、联动对象、CP 名及其成员（U603）、百合作品及角色，成类收，网上查得到的须自查，含 B 站站内搜，U468、U504、U631）由爬虫和 search router 自动收成带出处的实体关系图（做片时补，收前 9 个月到后 6 个月，标时效，U407、U448），各处读图（U323），失败要报（SUB-10）。
14. 标题换了，标签在同一次按新题和读片看点重出（U699）。
15. 百合、关系（含她的 CP 及圈内梗的含义，以知识图为准）是看点（U688）。
- 另见 30 步本步要求第 1 条（剪须连画面；U258、U278）
- 另见 90 步本步要求第 4、9 条（不比发布时机、查重；U474、U69）

本文件是选题步骤的**分步权威**。metric 细则的强权威是
`assets/lidousha/slice_selection_metric.md`（当前 v11）。模型只给档位和 cue 证据；
`src/autoslice/selection_scorecard.py` 负责 Tier 准入、固定算术、绝对分校准与最终排序，
禁止用 confidence 代替价值分。可执行校准资产是
`assets/lidousha/selection_score_calibration.v1.json`；profile 未注册、资产漂移、锚点越界
或锚点顺序颠倒都必须 fail closed，不能只在 prompt 里写“应该大约多少分”。
Tier 与固定权重是频道编辑偏好，不能声称经过播放效果或因果校准。普通召回在既有
hook/quality reason 中说明受众、具体事件和题目兑现，避免同一个关系关键词重复支撑多个
强项；具体非关系事件也须比较，落点不按推进步数衡量。沿用既有字段、算术和锚点。
喜剧/情绪落点区分普通收口与构成主事件主要看点的兑现，不要求搞笑，也不因有结尾自动给强档。
自足性按没看这场直播、但认识这些主播和圈内梗的观众评估主事件必需背景（圈内都知道的人和梗不算缺背景），逐句声源未知另留证据缺口；未知若实际改变主体或含义则说明具体影响。
`production_disposition` 与内容 ADMIT 表示值得制作，不能替代最终媒体 READY；现有 reason 保留待验问题，
正常后续 gate 分别验长度、边界、字幕、声源与成片。此澄清不改权重、准入数值、冻结卡或发布门。
候选必须先由最终 resolved start/end 生成稳定 `candidate_id`，再以该 ID 查校准锚点；
禁止拿临时召回 ID 校准后再改名，否则同一内容会在重跑时随机失去 reviewed anchor。

对以回看/评论旧素材的当前反应为主体的候选，要把被观看的原片事件和本次候选的当前内容分开：原片
事件只是语境，不自动算新的发展；主播在候选窗内的独特回应、立场、重新解释、选择或结论才是当前 payoff。
一次清晰回应或收口即可成立，不要求事件计数、原片插入或重复升级。完整、有来源的转述/叙事型候选若
自身有片内具体落点，可以直接以被转述事件作为 payoff，按真实主语、过去时间或假设模态描述，不强求
当前观看反应或现实现在发生。hook 与 quality reason 仍须保持来源事实的主语、时间和模态；建议/假设/将来
保持原模态，游戏/作品/虚构角色的情节、作品内关系或 CP
设想不自动证明主播/现实人物已经发生的经历或现实恋爱关系；确有来源的主播转述、当场 VTuber 互动、
虚拟表演或 3D 动作仍可按实际语境描述，但游戏角色、CP 设想或虚拟身体动作不自动升级为主播/现实人物的
现实经历、现实身体或恋爱事实。

## 链路

普通新 talk 切片的有效内容必须严格超过 60 秒，仍以完整故事和主播—观众互动为选片单位。
不只截最短笑点，也不拼入无关内容或用片头/静音凑时长。相关内容不够时，
留作待选素材，另选新片；不追溯改写已完成作品。

选片理由按 metric 的人物事件要求填写现有 hook 与 `candidate_quality.reason`：受众、
真实触发、人物反应、保留落点及日期期限。优先补足理解必需的关系与规则，不新增字段或
改写历史评分。关系/CP 只作为有条件的内容信号，必须与强个人观点、具体事件和游戏内容比较；
研究建议不扩大剪辑授权，当前只可删：无关 SC、临时离席、无关纯谢礼物、
中途岔开且与主线完全不沾边的话题段（如中途抽奖、处理直播间事务；频道的要求）。观众回应、回扣、有意义重复、停顿、和主线有关的
举例或岔题、本身是看点的段继续保留；其他更激进的删减须先获得用户同意。
片中第 3 步判为非讲话（唱歌、哼唱）而无字幕的 ≥20 秒段可删，歌归歌切；后文笑点须先听过它才留（11-16 裁定）。
主线由判定者读完整片自己定，不取选片理由或标题（频道的要求）：
主线是这段里一直在做的事（不看占时）；主线是互动搞笑时，顺弹幕聊到的别的话题也算。
片中剪除：`manual_lane` 的 `trim`（第 4 步后，提示词 `assets/manual_lane/prompts/trim.md`，两遍都提议才剪；模型与档位同 `boundary`，lane_rules `same_as`），
`run`、`auto` 默认开，`--no-trim` 关。字幕在原片上定好再剪，剪后片沿用、不重做（频道的要求）；念弹幕句与回应同留，发送时刻可剪。

1. 语义召回为主：`select_semantic_session_candidates`（`src/autoslice/semantic_candidate_selector.py`），关键词只兜底（频道主拍板）。
 - 单段超过 45 分钟时，必须按 30 分钟核心窗 + 前后各 2 分钟上下文重叠分别召回，再在整段范围按信心分去重排序；禁止把 2 小时字幕塞进一次调用后，把模型只返回前半场少数候选误当作整场无内容。
 - 每段候选池上限 12 是召回余量，不是交付配额；按下节的杂谈/游戏/事件场配额、
 scorecard 硬 Tier 与最低信心门筛选，不为凑数降门槛。杂谈 top-5 不套用到所有场。
 - 已选候选若被边界、说话人或字幕 authority 的确定性安全门拒绝，保留拒绝记录并从已排序 backlog 补位；仅 provider/运行时等可恢复故障占位等待。
 - 补位只适用于普通生产。`RECOVERY_REVIEW` 若绑定
 `talk-selection-contract.v1 / EXACT_CANDIDATE_SET_NO_BACKFILL`，候选集合本身就是
 人工 authority：任一条失败必须保留原槽位为失败，不得从 backlog 偷换成另一条。
 - profile `upload_tag_policy.v2 / important_content_ips` 是高显著 IP/节目专名白名单；语义
 召回 prompt 从完整 cue 文本确定性列出命中的 canonical 名，首项为「战斗吧歌姬」。它只
 是 `audience_salience` / hook 选材信号，不自动授予 Tier/分数、不要求 hook 机械插词；
 偶然提及可忽略，最终 scorecard 仍由候选窗内证据和固定代码复算。
2. 弹幕证据分两层。第一层是弹幕突发区。依据 2026-11-25：选片时应当看弹幕最密的时段，那里很可能就是高光；但弹幕最密既不是充分条件也不是必要条件，只是一个有效的、高概率的筛选信号（很好的素材弹幕也不一定多）；2026-10-20：统计弹幕数量要排除歌切（歌切的弹幕会明显变多，唱歌时出现的弹幕高点不算）；弹幕的高光时刻是很有潜力的选题时刻
 - **怎么算**（`danmaku_evidence.session_density` / `find_session_bursts`，手推线 `discover_select.recall_segment`）：每半分钟数一次弹幕，和**这一场直播自己**比
 （先备齐当天全部录像、再逐段召回）。门槛是这场的基线——当天所有备好的录像里有弹幕的半分钟条数的中位数——的 3 倍（`SESSION_BURST_FACTOR`），
 但不高于这场最密的第 8 个半分钟（`SESSION_DENSEST_HALF_MINUTES`：本来就热闹的场只按倍数几乎一个不剩，11-24 基线 10、门槛 30 时三个半小时只有 2 个），
 且至少 6 条；到门槛的半分钟是突发区，相邻的连成一个。不跟本段录像比（一段从头热到尾的录像就没有突发区），也不用各场共用的绝对条数。
 不计的弹幕：平台代发的（录像原始消息 info[0][9] 非 0：节奏风暴、天选口令），打 call、唱歌欢呼和主播名应援（`chat_is_cheer`）；礼物、进场
 不是弹幕，本来不在录像弹幕文件里。
 - **给模型什么**（`burst_hint_lines`）：全部突发区，按时间编号 B1、B2…，时间写成字幕时间轴的分:秒；写出条数和这场的基线、这一段刷得最多的
 几句和条数（表情也算），以及从突发区开始到结束后一分钟里最长的 10 条（去掉纯表情和刷屏、去重，按时间排）——说破梗、解释笑点的弹幕比
 那一刻晚到。提示词告诉模型：这是高概率的线索，不一定是高光；好片的弹幕也不一定多；让弹幕刷起来的那句话常在突发区开始前一分钟以内。
 - **每个突发区都要有交代**（`_settle_clues`），以模型的话为准、用时间核对：模型说它不在任何候选里（`selected` 为 false）并写明这段弹幕在刷什么、
 为什么不是切片（礼物、抽奖、打卡刷屏；歌回合唱应援；刷的东西和她这时说的话无关；已在别的候选里）的，记不选（`NOT_SELECTED`），
 时间上挨着的候选也不算落着它；模型说它在某条候选里、或没提它的，要有候选在时间上落着它（候选和突发区重叠，或候选结束在突发区开始前
 一分钟以内——观众的反应晚 5–60 秒到）才记入选（`IN_CANDIDATE`），否则记没交代（`UNANSWERED`）。召回没交代的，对每个这样的突发区再问一次
 （`_reask_clues`：给突发区前三分钟到后一分钟的字幕、只给这一个突发区）：新给出的、落在突发区里的候选并入候选池，它的交代也记下。
 这一问模型没答上来（调用失败、回答里没有候选）的，只这个突发区等下一轮再问，当天记 `BURST_REASK_FAILED` 保持未完成，这段录像召回到的候选照常排座。
 问了两遍仍没交代的、或前后没有字幕无从问的，记这段录像失败（`BURSTS_UNACCOUNTED`，运行结果和 `status` 里点名），不静默放过；再问也不会变，
 所以它不让当天停在未完成（未完成的天录像永远不回收）。交代记在 `recall.json` 的 `bursts`（每个：时段、条数、基线、门槛、给模型的那一行、
 `IN_CANDIDATE`/`NOT_SELECTED`/`UNANSWERED`、模型的 `selected` 和理由、重问情况 `reask`）和账本里；每条候选记它落着的入选突发区（`bursts`）。
 - **排座加分只管排序**：落在突发区里的候选排座时内容分另加资产 `burst_points`（`core_draws.burst_points`；按已发片播放拟合，分值、依据和它有多不稳写在资产里）；
 它不算内容分，不帮候选过 `min_content`，没落在突发区的候选不扣分。
 - **每场报漏斗**（`discover_select.clue_funnel` / `burst_swaps`，账本当天 `selection.bursts`、`selection.burst_swaps`，`status` 每天下面列出）：
 每个突发区走到哪一步——模型不选（附理由）、没交代、提名了但候选没过门（附落选原因）、过门没入座（`QUOTA_FULL` 等）、入座、成片；
 几条候选落着同一个突发区时按走得最远的那条算。再把当天不加突发区分重排一遍，写出加分让谁进了座、换下了谁；没换就写没有。
 - **影子两路只记下**（`session_shadow_density` / `shadow_bursts`，账本每段录像的 `shadow_bursts`）：门槛规则同上，只换数法——
 `users` 数人（同一位观众半分钟里只算一次，录像弹幕 `p` 的第 7 项），`laughs` 只数笑的弹幕（`danmaku_evidence.LAUGH`）。每个记时段、条数、
 和主路突发区重不重叠、时间上落着哪条候选。不给模型、不进排座；词表和规则 2026-11-25 冻结（这组笑的词是看过 11-24 21:33 之后定的），
 只在之后的场次上评估：主路没有的影子突发区每场多几分钟要看、其中有几个后来是他认可的片或同行切走的时刻。评估之前不改提示词和排座。
 - **第二层**是语义召回另从当前 segment 的 XML 在每个 cue/shard 窗内构造的有界 `request/question → reaction`
 互动链。后者只允许明确提问、动作要求或长文本重复开启链，reaction 不能独立充当
 trigger；打 call、唱歌欢呼和主播名应援不得仅凭重复量制造选题。证据必须携带
 `algorithm_id + policy/source/evidence SHA-256`，并受链数、反应组数和文本长度硬帽；
 XML 缺失或不可解析必须在 diagnostics 明示，不能退回“前三条弹幕样本”后自称完整。
2b. 同场外片覆盖（选题输入，不是分数）。依据 已经有很多人做了切片，这条片可能和别人重复；原则上只要能切出新意，也可以切
 - 外片清单每条只含 BV、标题、发布时间、时长和来源视角（本场画面 / 他人直播间 / 混合）。**不含播放量、点赞、粉丝数**；热度不进入 Tier、分数或配额。
 - 外片信息只能来自公开检索（不登录、不下载他人视频），规则见 [90-publish.md](90-publish.md)「发布准入」。手推线第 0 步机械执行（`gates.coverage_gate`）：一条他人切片含我方除不足 3 句、不足 30 秒外的全部句子（句子在它的对齐段内，或逐句对上字，二者取其一，见 90-publish「发布准入」），即为已覆盖且无更完整弧线，停在 `COVERED_BY_EXTERNAL_CLIP`。外片清单尚未注入召回 prompt。
 - 窗口已被外片覆盖时，候选必须写出一类新意才能做，否则 `differentiation` 只写 ORDINARY、`production_disposition` 写 RESERVE。新意只认三类：
 - `MORE_COMPLETE_ARC`：外片删去或没有的铺垫、回扣或收尾（约 30 秒以上，或 3 句以上完整句）；
 - `LDS_CENTERED_ANGLE`：外片是他人视角，本窗以李豆沙本人的反应或立场为主线；
 - `DIFFERENT_PAYOFF`：同一事件兑现了不同的包袱。
 - 字幕更准、说话人分色、封面或标题更好，都不算新意。
 - 窗口未被覆盖时本条不加不减。覆盖结论只用于选题判断；上传前的字符级查重仍以 90-publish 为准。
2c. 读懂原始转写（手推线，`manual_lane/discover_aids.py`）。选片读的是还没有人纠过名字的整段转写：11-23「南町」写成「难听难听」、
 11-24「李豆沙不需要了」写成「理论上不需要了」，两处同行切走的时刻都因此读不出来。提问里加一块只供读懂的线索，全部来自频道
 资产：转写或弹幕点到的知识图人物及其别名；这些人名在转写里的同音异写（拼音相同、字不同）；误听表（`mishearing_pairs.json`）
 里误听面出现在本段转写的条目。它们不改字幕，字幕仍由第 3 步定。
2d. 开头悬空由规则查（`semantic_candidate_selector.opens_dangling`）：候选第一句以承接词开头（但是、然后、所以…），或指回片外的话
 （刚刚、刚才、你说的…），就连同起点前 3 分钟的字幕另问一次“这件事从哪一句开始”，把起点前移到触发点；前移后超过谈话时长
 上限、或前面找不到起因的保持原样，结果都记在 `diagnostics.dangling_openings`。模型自己填的 `context_trigger_cue` 照旧有效。
2e. 看点线索（`manual_lane/discover_beats.py`）。频道 `core_draws.json` 有 `beats` 时，按 `lane_rules.json` 的 `discover` 窗口规则，
 用 `assets/manual_lane/prompts/discover_beats.md` 在原始转写中逐窗找可单独转述的来回，核对原话和现场反应，合并并按强弱分排名。
 `beats.json` 按转写、弹幕、录像、配置及提示词的输入指纹复用（指纹只含检测的输入，`beat_recall_limit` 不在其中）。窗口回答拒收则重问，
 用尽次数仍不可用时记 `BEAT_DETECTION_FAILED`，该录像下轮续跑。
 看点线索只补漏，不改原召回：原召回那一问（含弹幕突发区）的提示词与有没有 `beats` 配置、检测出几处无关。`recall.json` 的 `inputs` 只含原召回的
 输入（源文件、弹幕、字幕），不含任何看点的东西，所以看点资产、提示词、检测规则的改动不让已有召回作废或重做。原候选池（含突发区补问并入的候选）
 记在 `base_candidate_ids`（原召回做完时的候选 id 序列；读回没有它的旧召回时，补记为读回时的候选 id 序列），之后只会往池里追加，不删、不改序。
 一份召回（读回的或新做的）里还没有 `beats` 时，才做看点这一层，并在顶层记 `beats_fp`（做这次看点时的检测指纹）；已有 `beats` 的不重做，
 即使现在的指纹与 `beats_fp` 不同——改检测只对之后新做的召回生效，`beat_recall_limit` 同理。
 原召回和突发区补问做完后（`_offer_beats`），每处看点与候选池比时间：与任一候选重叠的算被原候选盖住（`beats_held`，内容记在 `beats_covered`，
 编号 H，并记到盖住它的候选的 `beats` 字段）；没盖住的按检测排名取前 `discover.beat_recall_limit` 处（`beats_beyond_limit` 记超出没问的处数），
 按时间编号 K，沿用 `_reask_clues` 逐条另问：给看点前三分钟到后一分钟的字幕、只给这一条（`max_candidates=3`），新给出的、与看点时间重叠的候选
 并入池尾，它的交代（`IN_CANDIDATE`/`NOT_SELECTED`/`UNANSWERED`、模型的 `selected` 和理由、`reask`）记在 `recall.json` 的 `beats`。
 逐条按编号（录像时间）顺序问；问每一条之前先看池里（含本轮前面几问刚并入的）有没有候选盖住它，有就记 `IN_CANDIDATE`、`reask` 记
 `COVERED_BY_EARLIER_ASK`，不发请求。弹幕突发区的补问是同一段循环，同样适用。
 另问没答上来（调用失败）的，只这一条等下一轮再问，当天记 `BEAT_REASK_FAILED`；问了仍没交代的记 `BEATS_UNACCOUNTED`。
 同样输入再跑读回 `recall.json`，不发请求。
 候选须含看点及理解所需的前因，谈话的有效内容仍须超过一分钟。账本与 `status` 每日报漏斗：找到、原候选已盖住、另问、进候选、模型不选、没交代、超出上限没问。
 线索只参与提名，看点标签、内容分、`burst_points`、两道门和席位规则照常。
3. CPA 观众视角审查：每个候选过 `scripts/cpa_semantic_qa_llm.py`；语境不全且有可用建议时先按建议扩窗并重审，仍不全且可继续扩时重复，无法再扩仍 BLOCK，保留回包。
4. 候选是内容锚点不是最终边界；边界由 [30-boundary.md](30-boundary.md) 决定。

## 同日场级配额

- 配额按候选的**源 segment 场**记账，不按 recording session 日期桶直接合并。
 `segment-scene-context.v1` 把源文件 stat、录制 metadata/XML 标题和 ffprobe
 `width/height/orientation` 耐久化到 state；缓存输入指纹漂移时重探，UNKNOWN 也在后续
 tick 重试但本 tick 仍按杂谈。事件场必须同时命中
 3D/生日/周年类标题语境且为横屏，竖屏永远是杂谈场；标题、探针缺失/不可读或方向
 unknown 都 fail closed 到杂谈场，不得静默放宽。
- 普通生产在 exact contract 短路之后，互斥范围优先级为
 `RESOLVED game > event > talk`；范围只决定记账身份，**不自带放宽数字**。
 唯一配额数字 authority 是 `assets/lidousha/talk_quota_policy_authority.v1.json`，按
 `(recording_date, scope)` 精确匹配，不能用最近日期、另一场特批或历史全局常量。
- 当前资产的缺省为 5 条、无额外席；已登记的 2026-08-07 game 为 10 条/第 6 席起 85，
 2026-08-08 event 为 15 条/第 6 席起 85，同日 talk 仍独立 5 条。具体数字以更新的
 资产为准。无条目的游戏/事件日也回落缺省 5 条。
- 每天至多5条（频道主），上限不是配额：每席的内容分过频道看点资产的线（11-16、11-18，见下节）；特批日期/范围才放宽。
 未经另行授权，不能用同日多场或场景分类自动叠出多个 5 条。
 `TalkQuotaPolicy.scope_key` 按录制日期记账；没有日期特批的 event 与 talk 共享普通日额度。
 同一特批范围的多个 session 也共享该范围额度。合法旧准入回执按相同日期与 lane 识别，
 不重写历史回执；已交付、已预留和新准入都进入实际额度消费。
- 旧“游戏一律 20、事件一律 15”已过时，8/8 的 20/85 旧裁定不覆盖其较晚 15/85 条目。
- 频道主标记：`profiles/<id>/owner_marks.json` 所列账号的标记弹幕，覆盖该时刻的候选
 不看分数、置信度、配额直接入座、不占 5 席；未召回到则按前后字幕再召回，仍无则报错。

场次联动关系的现行 authority 是
`src/autoslice/session_relation_authority.py` +
`assets/lidousha/session_relation_ledger.v1.json`：它以日期/官方源 SHA/参与者绑定关系，
同时进入 selection、clip-context、StoryContract 与封面参与者门。开发旁路或历史报告中的
`NO_TRIGGER` 只表示该旁路没有触发，**不等于非联动**，也不能覆盖 ledger 的 `CONFIRMED`。

## 质量门与内容排序（按播放量拟合）

基础质量决定能不能看，看点决定好不好看，看点是一个单独的分；11-17：跟熟人的关系当然是看点，所以联动必切；撒娇也计入每日 5 条；CP 指她本人和别人（多为礼墨Sumi）的 CP。
- 基础质量门只判过不过、不给分：谈话、置信度、打分卡准入 ADMIT。必切看点（`must_cut`：联动、撒娇）过此门即做；联动不占席位，对人撒娇（`takes_seat`）占席位、排同日其他候选前，超席位按看点分取；与已做片重叠不再做。
  不占席位的必切没有每日上限，`status` 每天单列当天不占席、占席的必切条数和主人标记条数（`ledger_lines`）。
  联动必切的范围（接管会话 11-24 的裁定，资产 `must_cut_when`）：只有「她和同事之间出了事、她是当事人」的段必切、不占席位——他说必切时讲的是
  关系。联动场里的游戏过程、她只是参与的段和别的候选一样过线、排队、占席位（他 11-24 对三条已发的联动游戏片：不知道这个切片为什么会被切出来、笑点在哪；看不出这个片跟李豆沙有什么关系；不知道这个主题是什么）。
  选片时还没有第 4 步的说话人，角色是模型读转写和声纹标记判的（见下节）；第 6 步读片判出主线是别人自己的事（她只是旁观）仍然停
  （`NOT_ABOUT_HOST`，见 [60-title](60-title.md) “主线围绕主播”），这一条优先于必切（依据 频道的要求）。
- 普通席位另需内容分＝看点分（封顶）＋受众兴趣档×每档分 ≥ 资产 `min_content`（有效分不算）；Tier 3 放最后，按内容分排（落在弹幕突发区里的另加 `burst_points`，见链路 2；只管排序、不管过线），同分看有效分。
  看点分是“或门”：任一看点够强就够分，不要求样样都有（频道的要求）。
- 看点、分值、拟合依据在 `assets/<profile>/core_draws.json`（`manual_lane/core_draws.py` 召回后一次标）；关系类含他台引流，按 `clip_performance.py` 的实测拆开后重拟合，新分值须在时间留出片上不差于现行才换。
  带 `host_only` 的看点（她本人出事故）标的时候必须写明出事的是谁，不是她就不给（11-23 一条片把嘉宾电脑卡了标成“她电脑无响应”，排到了当天第 2）。

### 两道门、事件类型与她的角色（频道资产 `core_draws.json` 的 `stories`、`roles`；没有这两项的频道照旧）

依据 频道的要求。
标看点的同一次调用（读候选的整段字幕，一行一句带编号）给每条候选再标三样：
- **这件事的类型**（`story`）：人对人／她本人出事或情绪很激动／圈内延续的梗有了新的一下／其他完整的事（游戏过程、日常、和观众的一般互动）。
  队友之间互相攻击、互坑算人对人，起因是大家一起弄错了规则或模式也一样（11-23 20:11 的一个召回窗口按旧定义 4 问 4 次标成“集体误会玩法”）。
- **她的角色**（`role`）：当事人（看点是她说的、冲着她说的，或说的就是她，窗内有她的反应）／参与（几个人一起做一件事，看点不落在哪一个人
  身上）／旁观（看点在别人身上），并抄一句她的原话作证。当事人要写出把这件事钉在她身上的那一句（`pin`：看点那一句就是声纹标〔她〕的句子、有人叫她、说的是她的人设或
  身份、或她自己说起自己遇到的事；没有声纹标记时不能用第一种），写不出、或那一句不在候选里的，按资产 role 的 `unpinned` 记成参与。
  反过来，模型标了参与、而它自己给的第一处 `peaks` 正是声纹标〔她〕的句子、且模型按内容给这一句写的说话人（`who`）也是她（频道 profile
  里她的名字）时，代码按资产 role 的 `heard_from` 改记当事人，`pin` 记那一句（11-23 20:11：第一处看点是她的「我们是团队」「我们不是敌人啊」，
  模型仍标参与）。两样都要：声纹单独会把嘉宾听成她（11-24 礼墨和安晚共用的那一路，28% 的段被判成主播）。代码改过角色的，标签里 `labelled` 留模型原值。
- **问几遍**：一段录像里有候选标了带条件的看点（联动的 `must_cut_when`、`points_when`）时，这条候选进不进座只看一次类型和角色的判断：
  同一版标签重问，11-23 20:11 在 15 次回答里有 1 次标成“其他完整的事”，联动分整份没有，片子就不做。所以这时同一个问题共问资产 `votes`
  次（现为 3），类型和角色取中间那个（3 次即至少两次给的那个），看点和“看得懂”按过半数定，原话、`pin`、`peaks` 用给出这个类型和角色的
  那一次；每次的类型、角色、看点、看得懂都留在标签的 `votes` 里（`core_draws._combine`）。没有这类看点的录像只问一次。
  多问几遍只防随机翻转；同一个窗口每次都标错的是定义没说清，改定义（见上条“类型”）。
- **不合格的回答不算回答**：选片各问的请求带 JSON 模式（`json_object`，Antigravity 无）；读不成 JSON 的回答（字符串里的引号没转义等）和 `core_draws.parse` 拒收的回答（看点里写了不是看点的键、类型或角色不在资产的定义里、缺候选或重复候选等）不进缓存，同一个问题当场再问（`discover._ask_in`，一轮至多 `CPA_TEXT_TRIES` 次）；问满仍不合格，这段录像这一轮记 `SELECT_FAILED`，下一轮接着问，不再向主机要它已经给过、被拒过的那几份回答。不替模型改回答：11-25 回放里模型把故事类型的键 `gag` 写进了看点（97 次里 7 次），去掉它就是替模型定这一条的看点，所以重问。
  - 这一步还没有说话人：11-23 三人联机那场，模型把嘉宾的「一个破石头到底有什么好吵的」当成她的话，把她只说了两句闲话的 21:41 标成当事人。
    所以标签调用之前，先用主播声纹（第 4 步用的同一个 v8 分类器）把这段录像
    所有谈话候选的每一句读一遍，提问里每行标〔她〕（主播概率 ≥ `speaker_v8.V8_MID_MIN_CONF`）、〔别人〕（≤ `GUEST_MAX_HOST_PROB`）或不标
    （`manual_lane/discover_voices.py`）；读过的同一批句子不再读。频道没有声纹工作区时不标，原因记在
    `recall.json` 的 `voiceprint`；有工作区而这次没读出来（`VOICEPRINT_FAILED`）时这段录像这一轮记失败、不打标签，下一轮再来——标签按资产
    版本存，一旦不带标记打完就不会再问。声纹听的是录像的混音，会把嘉宾听成她（见上），所以单凭标记不改角色；两位嘉宾是否共用一路
    （collab_guests 的 `shared_path`）要到第 4 步才知道，选片这一步读不到。
- **最关键的那一下**（`peaks`，1–3 处）：每处 `{quote 原话, who 说话人或空, at_ms 录像里的时刻, why 一句话}`，写在候选记录上（键名 `peaks`），
  第 6 步的落点从它出（频道的要求）。指不到候选内字幕的一处不记。

排座（`discover_select.seat_day`）：
- **两道门只判过不过**。围绕她：角色是旁观（别人自己的事，她只在旁边）的不做（`NOT_ABOUT_HOST`）；这是评分卡上“围绕本人”（centrality）
  之外再加的一道，评分卡照旧打这一维（频道的要求）。看得懂：没看这场直播、但认识这些主播和梗的
  圈内观众只看这一段看不懂的不做（`NOT_UNDERSTOOD`）；前因在片内就算看得懂，圈内都知道的人和梗不用解释。事情讲得完整只是这道门的一部分，
  不再是值得选的理由；有这道门的频道，评分卡进第一层也不再要求自足性 ≥3（准入 v5）；没有 `stories` 的频道新卡仍是 v4，自足性 ≥3 是它
  唯一的可读性门（`selection_scorecard.channel_has_follow_gate`）。类型是“其他完整的事”而找不到最关键那一下的不做（`NO_PEAK`）。
  - **看不懂的先往前接前因**（`manual_lane/discover_lead_in.py`，提示词 `assets/manual_lane/prompts/discover_lead_in.md`）：每段录像半小时、
    分开选，召回自己的悬空回接只在本段录像里往前挪。11-24 她对偶像谈恋爱的表态从 22:30 那段末尾讲到 23:00 那段，23:00 那条候选完整召回
    三遍都判看不懂、被刷掉；那件事是 22:57 起的（「如果你知道李豆沙的前推…而是直接告诉你她怀孕了」），比候选早约五分钟。所以当天各段
    选完后，对判成看不懂的谈话候选问一次模型：给它片前的字幕，往前到“从那里接起整条片也不超过 10 分钟”为止（`_lookback_ms`；只给三分钟时
    这条仍答看不懂。候选离本段开头比这近、上一段录像的话又一直说到本段开头〔两段之间空不过 2 分钟〕时，接上一段的末尾），以及片内字幕，
    答这件事从片前哪一句开始（取最晚那句）、接上以后看不看得懂。看得懂的，片子从那一句起（每段录像一截，`lead_in`），标签记看得懂、原来缺什么留在 `missing_before`；排座把它和这几截当成一组
    （`topic_members`），做片时按直播先后剪接成一条（同下面「同场同话题归并」的剪接，片号加 `_m`）。接上以后仍看不懂、或接上以后超过
    10 分钟（`gates.CLIP_MAX_SECONDS`）的不接，照旧 `NOT_UNDERSTOOD`。结果存 `<当天目录>/lead_ins.json`、记进账本 `lead_ins`；回答不能用时
    当天不接、照常排座，模型没应答时当天这一轮不排座。
- **过了门照旧按内容分排**，类型和角色不排先后，只决定看点在哪些段上生效：联动的必切（`must_cut_when`，见上）和联动的 9.4 分
  （`points_when`）都只给“她是当事人的人对人、她本人出事、圈内梗有了新的一下”。几位主播一起在场、但看点不落在她身上的段（联动场里的
  游戏过程）不因为“联动”“完整”多拿分，和单人场的游戏过程一样凭受众兴趣档和别的看点过 `min_content`——这不是按题材禁选，好看的游戏
  照样过线。百合、直不直的分值照旧（频道的要求）。
- 提问里的受众是“没看这场直播、但认识这些主播和梗的圈内观众”；召回提示词带上这两道门和四类事件，四类不分先后（`core_draws.focus`）。
- 席位只由还能发出去的片占着：片进了终态（定义只在 `terminal.seat_end`）当轮让出席位，当天按同一排序、同一日上限从排队的候选补上。

## 候选状态与人工点选

### 人工推进的候选表（没有跑自动召回时）

- 阶段表（开场、判定表、联动收尾等）只用于导航，**不得作为排除理由**。
- 候选表必须覆盖本场每个弹幕突发区（链路 2 第一层的同一算法：`danmaku_evidence.find_session_bursts`，门槛 `session_density`，计数口径 `discover_select.counted`）：每个窗口要么落在某个候选内，要么在表末「未选窗口」写一行，列出窗口、一句内容和依据的现行规则（文件与原句）。指不到现行规则原句的排除理由无效。
- 「话题互不重叠」只能用于同分时的取舍，不得在评分前剔除同类高分窗口；同场同质压低只走 `fatigue_penalty`。
- 每条候选写出手算七维与 Tier，并标明「外片覆盖 / 新意类别」（见链路 2b）。

- `picks`、`pending_talk`、`talk_backlog`、拒绝记录必须互斥投影；一个 candidate
 只能处于 `CURRENT`、`PENDING`、`PENDING_COVER`、`FAILURE`、`MISSING` 或
 `OUTSIDE_EXACT_CONTRACT` 之一。已经成为 `CURRENT + COMPLIANT` 成品或终态拒绝的
 candidate 不得再次出现在“当前候补”。
 `not_selected` 是历史 prose，不是状态 authority，也不得参与补位。
- 每次拒绝必须保留 `failure_stage + rejection_reason + failure_evidence`；报告把它放在
 “候选门禁拒绝”，不能混进成品表只显示一个无解释的 `candidate_rejected`。
- 已标记 `selected_repair=true` 的字幕 authority 修复项若在
 `chat_authority_finalization` 被补位成 `candidate_rejected`，不能永久失联：只有字幕
 authority 专属 fingerprint（text pipeline、source truth、chat proposal、glossary 资产）
 发生变化时才自动恢复原候选，并可越过旧 lifetime 计数获得一次新代码尝试；无相关变化、
 普通拒绝或手写伪状态仍不得复活。
- 用户点名候补不篡改分数：追加 `USER_SELECTION_OVERRIDE`，记录原始 scorecard、
 baseline rank、实际 slot、被越过的基线候选与人工 authority。用户说外部已有重复但
 没有 BV 时，可直接 `SUPPRESSED_BY_USER`，但重复 claim 只能是
 `USER_ASSERTED_UNVERIFIED`，不得伪装成已验证站外重复。
- 用户指出某候选可能与已发布稿同题时，必须使用 deploy-sealed、candidate-scoped 的
 published-topic review authority 绑定候选与已发布 registry 行、两边 hook/scorecard、
 BVID 和公开标题。它只能把候选移入 `HUMAN_TOPIC_DEDUP_REVIEW`，不得自动宣称重复、
 改分、删除或授权上传；任一绑定漂移时保持 stale review hold，不能静默放行。
 若频道主已完成同题人工审阅并决定继续生产，必须另有 deploy-sealed、candidate-scoped 的
 `published-topic-dedup-resolution.v1`，同时绑定原 authority 的 raw bytes/self-seal 和同一
 候选/已发稿/registry/public-title 事实；它只能解除该候选的 selection hold，且
 `upload_authorized=false`。resolution、原 authority 或任一当前绑定漂移时仍保持 stale hold；
 新投稿仍须单独通过当前 package audit、联合 QC 与 authorized-upload manifest。
 若人工判断后，候选又经 `semantic-evidence-scorecard-refresh-receipt.v1 / REFRESHED`
 合法更新 scorecard，旧 v1 resolution 保留作原始判断证据，不得改写；另加同候选的
 `published-topic-dedup-resolution.v2`，把旧 authority scorecard 与当前 scorecard 通过该
 refresh receipt 的 self-seal、old→new、候选窗口/路径、BCUT/XML/弹幕证据、provider
 contract 和完整 input-provenance SHA 严格串起。v2 只准该候选恢复生产；receipt、hook、
 窗口、日期、scene、源证据、authority、registry/BVID/public-title 任一漂移都继续 sticky
 stale，且 `upload_authorized=false` 不变。
## 同事件合并

- **持续同一问题、后段回应依赖前段前提的窗口合并为一条连续事件**，保留中间互动和有效重复。不能按标题核心裁短、拆分同一连续互动，或用不同 `event_key` 绕过合并及 300 秒上限。
- 同一次召回里，同词、同人物或相邻时间本身不说明是同一事件。后段若自身重建前提、回应和收口，照常各自召回；独立性须有片内内容证据，不由不同 `event_key` 自动证明。
 各自召回不等于各做一条：同一晚讲同一件事的几条候选在全部录像选完后归成一条，见下面「同场同话题归并」。
- 普通召回由 `build_semantic_recall_prompt` 指导上述判断；`select_semantic_session_candidates` 的确定性 merge pass 按相同 kind/event_key 合并完整连续窗口，再排序及执行时长门。它不按主题词或实体相似度自动合并。重评分/refresh 只更新已冻结候选的 scorecard，不改变 hook、边界或事件身份，不借此次口径重写历史候选。
- 合并后的标题按合并主题起，不是拼接两个子标题。
- **同场同话题归并**（手推线，`manual_lane/discover_topics.py`，提示词 `assets/manual_lane/prompts/discover_topics.md`）。每段录像是分开选的，
 后一段的模型没见过前一段：11-24 22:41 和 23:03 各选了一条“谁是谁的宠物”，后一条接着前一条的结论说，两条各占一席，当天另有三条谈话片
 没席位。频道的要求
 - 当天各段都选完后问一次模型（每条候选给选片理由和最关键的那几句，不给整段字幕：给了整段字幕，模型会把只顺带提到那个梗的片也并进来）：
 哪几条的看点是同一件事——后一条接着前一条的那个说法往下说，或同一个说法在这一晚又来了一遍（怎么认“说法”见下条）。同一段对话顺着聊到的
 下一件事、只是同一个背景、同一种情况又发生一次、出现同一个人、同一类情绪或同一个游戏都不算，拿不准不归。代码只查形状（成员是候选、一条至多属一组、一组至少两条）。结果存
 `<当天目录>/topics.json`，记进账本。
 - 归不归看两条的看点是不是同一个说法——选片理由和最关键的几句合起来，对某人、某段关系、某件事下的那个结论、定性或称呼（宠物那两条
 关键句字面不同：「那你晕吧」「那我们就是普通网友」，说的都是“谁是谁的宠物”）：后一条接着前一条的那个说法往下推，或把它又说了一遍。只是同一个背景
 （同一个游戏模式、同一个误会、同一类话题）、看点各说各的，是两件事（回放里 11-23 20:11「我们是团队」和 20:36「这个世界就是很险恶」
 这样两条频道主各选了标题的片，旧提示词三遍有两遍并成一条）。同一种情况又发生了一次（又一回合、又一次互相攻击、又一次被提醒同一条规则），
 每次有自己的经过和落点，也是两件事；“又说了一遍”只指同一个说法本身被再拿出来。只看关键句第一句、不看说法时，存档候选重标三遍都没把
 宠物两条归到一起。
 - 一组只占一个席位：组里排座最靠前的一条（频道主标记 ＞ 不占席位的必切 ＞ 占席位的必切 ＞ 排名）代表全组，过了两道门的其余成员记
 `SAME_TOPIC` 不另做。代表没入座（席位满、与已做片重叠）时，它退出这一组、当天重排一遍，由下一个成员代表——成员不会跟着一个没入座的
 代表一起没了。
 - 代表入座后，全组按直播先后用同场主题合集的机制剪接成一条（`discover._build_joined` → `compilation.compile_session`，选段直接用各成员的
 起止句，不再问模型），片号是代表的片号加 `_m`。时长：合集规则本身不设段数和总时长上限，但一条片最长 10 分钟
 （`gates.CLIP_MAX_SECONDS`）这条照旧——成员按排座先后加入，加进去会超过 10 分钟的那条不并也不另做（这件事已经有片了），原因记在落选
 记录里；归并后的时长记在账本的 `built` 里。边界步骤不对它执行。各成员的 `peaks` 换算到拼接后的时钟写进它的候选记录。成员的录像不在同一个目录时不剪接，这条当天记失败。
 - 已经做成的归并片在账本里列出它收了哪几条（`covers`），这些候选和它们的时段都不再入座。
 - 归并的回答不能用（解析不了、成员不合法）时当天不归并、照常排座，账本 `topics.status` 写明；模型没应答时当天这一轮不排座，下一轮再问。
- 合并成片的发布身份与它已消费的源候选必须分别记账。发布对账在验证包内的完整
 父子内容映射后，保存 `content_coverage`；被完整覆盖的旧候选投影为
 `covered_by_publication`，保留原 ID、包和历史，指向原 BV，不再进入
 `ready_unpublished_candidate_ids`，也不增加一个公开视频。现行实现入口为
 `publication_content_coverage.py`、`publication_state_projection.py` 和
 `publication_registry.py`。只有已实现且验真的内容映射适配器能产生该结论；当前
 支持 T06 的精确双父候选拼接。缺映射、字节漂移或仅标题相似不得伪造覆盖完成。
 不同 ID/边界的新召回仍按本步的源区间与 published-topic review 规则核对，不能从
 “旧候选号没有命中”推导是新内容。消费方必须读取当前 runtime registry overlay，
 不能拿只含旧 committed 行的快照选下一条。报表把覆盖源候选与公开视频分开计数；
 原 BV 的纯封面修改只有在 CID 不变并重验旧内容证明时才继承覆盖，不能丢失或扩张它。

## 同场主题合集（manual_lane）

一场直播里零散的同主题片段（例如撒娇），单个都撑不起一条完整的切片，可以剪成一条主题合集（维护者 U184）；
判断全归 CPA（U191）。各自撑得起、但讲同一件事的几条候选由选片自动并成一条，走的是同一套剪接（上节「同场同话题归并」）。
人工入口是 `manual_lane compile`（用法见
[manual-lane-supervision](manual-lane-supervision.md)），代码在
`src/autoslice/manual_lane/compilation.py`，选段提示词是 `assets/manual_lane/prompts/compilation_select.md`。

- **选段**：每场一次 CPA 调用，输入是该场各段录像的完整字幕（段号、cue 号）和主题（参数）。CPA 回答这一场
  成不成合集；成的话给有序的 `{segment, start_cue, end_cue, why}` 列表和一句 hook。不成合集是正常答案，
  不换题凑数；换另一场重试由操作者决定，不是本步的自动回退。
- **口径**（写在提示词里，不在代码里）：观众只看这一条时每段都看得懂，触发、反应、必要语境留下；各段要有同一个
  主题；不设段数、总时长上下限；不跨场；片段顺序由 CPA 定，不必按录像先后。
- **代码只查机械项**：cue 号存在、起点不晚于终点、能解析、成合集时 hook 非空；无配额和语义门。同录像共用 cue 的几段
  并到首段处只剪一次；其余不合格的不缓存，带原因重问一次，仍错才报错。
- **切点**：每段按首尾 cue 的边界，前留 0.12 s、后留 0.35 s（参考手工合集的切法），且不越过到相邻 cue 的空隙中点。
- **拼接**：各段用生产的精确重编码裁切，再用 `producer_source_media._concat_piece_command`（视频保留、音频逐段解码）
  拼成一个虚拟来源（FLV，放在工作目录 `sources/`）。清单 `clips/<cid>/compilation.json` 记每段真实录像名、
  源起止、拼接后时钟上的起止（实测时长）。虚拟来源之后按一段普通录像处理：对它跑 BCUT 作为原始字幕，
  各录像弹幕按清单重映射到拼接后时钟，生成一条 `input_pool` 记录交给不改动的 `init` 和 `run`。
- **不足 60 秒的必切片**：第 1 步定下的故事仍不足 60 秒的必切片进合集队列，当晚同题材凑够两段、超过 60 秒时按直播先后
  用这套剪接自动成片（规则见 [30-boundary](30-boundary.md)「不足 60 秒的必切片」）。
- **边界步骤（1）不对合集执行**：边界审查是为单个连续故事的起止和 60 s–10 min 设计的，会把合集裁成别的范围，
  所以有 `compilation.json` 时整条拼接片就是候选，并在 `boundary/decision.json` 写明原因。
- **标题与封面**：第 6 步把清单的主题、hook 和逐段选段理由传给 CPA，提示标题和封面字表达整条合集的共同主题；第 9 步复审也收到同一段合集说明。
- **真实来源不丢**：查重（步骤 0）的 `source_intervals` 与成片包 member 的 `source.pieces` 都按清单逐段写真实
  录像和区间（member 每段另带 `recording`、`recording_start_ms`、`recording_end_ms`）；没有 `compilation.json`
  的普通候选与此前完全一致。合集不自动把被收录的源候选标为 `covered_by_publication`（见上节，没有已验真的
  内容映射适配器就不记）。

## metric 硬维度（详见 metric 资产）

- Tier 1 先过共同实质内容门：`candidate_quality` 必须给出 STRONG watchability、DISTINCTIVE
  differentiation、PRODUCTION disposition、非空 reason 和候选窗内 cue 证据，并且
  `audience_salience>=2`、`comedic_payoff>=3`；有 `stories` 的频道（准入 v5）不再要求 `self_contained>=3`，看不看得懂是上面
  「两道门」里一道过不过的门，其他频道（v4）仍要 `self_contained>=3`。payoff 可以是明确观点、
  拒绝、关系变化、故事/游戏结果或完整表演收束，不要求每条都搞笑；缺质量或证据越窗不得晋级。
- 关系/CP/GL 入 Tier 1 仍需 `relationship_interaction>=3` 与至少两个关系链 cue；
  `personal_stance`/`generic_event` 共同门通过且 `lidousha_centrality>=3` 或
  `stance_intensity>=3`、有至少一个真实定位 cue 时可入 Tier 1；单次鲜明观点/拒绝即可兑现。
  撒娇、卖萌、可爱回应本身清楚自足时，`audience_driven_performance` / `cute_performance`
  凭至少一个窗内 cue 可入 Tier 1，无须关系链、反差、渐进升级或 `comedic_payoff=4`；
  单人观看作品的 reaction 不因形式排除。泛 generic、弱 CP 不靠关键词或高分格式晋级。
- 新评分卡携带 `selection-scorecard-admission.v5`；无 policy 的历史卡与 v2/v3/v4 卡按原准入规则验证，
  保持原字节、原 Tier、分数和冻结 receipt。评分卡自己的排序仍按 `(Tier, -effective_score, -confidence, CID)`，
  不静默把旧卡重算成 v5；只有新召回或明确 rescore 产生 v5 卡。
- 七维权重固定为 25/20/15/15/10/10/5；先验收 Tier 证据，再按有效分排序，最后才以 confidence 破同分。
- 有效分 = 固定七维 raw score − uncertainty penalty − same-session fatigue penalty。
  多样性只能在同一 Tier 内参与，不能让低 Tier 候选跨层超车。
- 围绕本人（含态度/立场/情绪，不只名字梗）；观点强度与受众兴趣（百合/GL）是硬维度；高语义分不许因 niche 压低。
- 报告必须同时显示 Tier 与有效分；缺 scorecard 的旧候选只能作为显式“未量化”候补，不能挤掉有效的 Tier 1/2。
- scorecard 的 cue 证据必须落在候选窗内；模型只填 0–4 档和证据，固定代码复算
  `raw_score`、罚分与 Tier 准入。任何手改后的算术不一致都使 scorecard 无效。
- `VALID` 仍只代表七维字段、证据形状和固定算术可复算，不等于当前制作资格。新的 semantic
  Talk scorecard 还要带 candidate-scoped `candidate_quality`：用候选窗内证据说明
  `watchability`（STRONG/ORDINARY/THIN）、`differentiation`（DISTINCTIVE/ORDINARY/THIN）和
  `production_disposition`（PRODUCTION/RESERVE/HOLD）。普通库存、同质态度或只有普通反差的
  候选保留原 Tier/有效分并停在 `talk_backlog`；缺少这项判断也必须复核后才能占新制作席位。
  这不是第八个维度，不改变七维权重、Tier 排序或历史 scorecard 字节；历史无当前策略字段的
  已验卡继续按原准入事实工作，7/22 anchors 不受影响。
- 校准资产内固定了一组量尺 canary 候选，各自锁定期望 Tier 与有效分区间，并锁定
  相互间的分数排序；这些 canary 只用于验证评分器未漂移，不构成 recovery
  allowlist；exact 集合只能来自当前 v7 plan 的 selection contract。

### 频道普查线索

profile 可选资产 `channel_census_config` 声明受众兴趣及 metric 段落索引，
`selection_census_clues` 指向生成的 `channel-census-clues.v1` 线索集。普查沿用评分卡
维度，窗口只评除 `self_contained` 外的六维粗档；未测维度保持未测。旧标签折算的每档
和线索都标 `LEGACY_LABEL_PROXY`，不能当作按新合同重新标注。

线索只回答去哪找、怎样辨认，由 `channel_census.py` 的类型、指令词 lint 和无数字渲染
约束；不承载权重、加扣分、排除、配额或 Tier。语义召回把生成线索块放在 metric 块之后，
单候选重评分不读取。缺失、schema/内容无效或频道不符时不插入任何字符，diagnostics
明确写 `census_clues_status=ABSENT/INVALID/PROFILE_MISMATCH`；有效为 `VALID`。
diagnostics 与新卡的 `semantic_recall_census_clues` 记录实际召回输入的 schema、census_id
和资产 SHA-256，不成为评分卡有效性门，不改历史卡或固定算术。一次覆盖召回复用同一份
资产字节快照，不能让分窗提示与新卡来源各自读取不同版本。

线索资产不加入广域、Song、阶段快照、包审计或封面绑定；profile validator 拒绝把它登记
进 `pipeline_fingerprint_files`。首次接线同时修改 profile、召回代码并删除 metric 手工线索节，
需要合在一次部署窗口内，Song/广域/封面检查点会各发生一次部署类漂移；此后只重新生成
独立线索资产不会改变这些指纹。生成入口若仍见旧手工节，必须以
`DUPLICATE_HANDWRITTEN_CLUE_SECTION` 拒写，避免同时注入两份线索。

## 修正 hook 后的独立 scorecard 重评分

- 人工 source fact/专名修正若改变了 `selection_hook` 的叙事事实，原
 scorecard 就是 stale；不得沿用旧分、手改算术字段，或只重跑标题/封面后将旧
 scorecard 宣称为 current。
- 先在 `assets/lidousha/authorities/` 放置唯一、candidate-scoped 且已提交/已部署
 验真的 `candidate-source-fact-rescore-authority.v1`。authority 必须 hash-bound 绑定
 original/corrected hook、stale scorecard、人工审定的整份最终 SRT 与 cue 数、
 源录像 identity/绝对区间及频道主权威原话。其 scope 只能允许 scorecard
 rescore；不得附带 provider 执行、runner state 修改或 publication manifest 权限。
- 后续 producer/record/StoryContract/publish staging 必须逐层保留并重算
 `source_fact_scorecard_rescore_provenance`；发现 scorecard 已变但缺少有效 receipt、
 authority 字节漂移或任一嵌入/独立 surface 不一致时必须在生产前拒绝。
