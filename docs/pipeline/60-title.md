# 60 标题

## 本步要求

执行者先读本节：一条一行，括号里是编号，公开规则原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 题封以 公开规则的高播放调研与同场他人切片为准，兼学传播学和现成 skill（Hemingway 等）；先学透再出，可推倒、按同行重建；封面字单独写、不截标题；写法看同行有没有（U537）；所学及他认可的写进 lidousha-title-cover skill 供流水线读、行政按它审，不自评。
2. 学他与同行的偏好替他选；他要选时给精选候选（盲评只请他挑最好的，中差不强求，U594）；他选的不是最优时，不逐字当真值（U74）。
3. 一条标题人称一致；联动片的「我」必须看得出是谁（不必是她的视角，U467）；他讨厌的风格归纳后毙，不按体裁一刀切（U442、U443）。
4. 他夸某种写法不等于只认它：不立唯一样板或硬规则，判官只拦毛病，免得别的写法出不来（U589）。
5. 写法判官退场，只留代码检查（机械项改成代码）与事实核对；换后读每片的调用数与 公开规则的改稿数，变差就回退（U673、U687）。
6. 标题他明说的即终稿，原样发（U63）。
7. 先读懂主线、贴最大看点；他讲的看点可用、化用或另起（U342、U343、U345）；标题与封面字被误解或看不懂就是大错（U510、U518）；前缀写全名，正文里人名非必需，已有的、分不清的不写（可用短名），不用名字加引号框（U262）。
8. 标题不必含原话，可夸张但不造假，可化用梗，可用剪辑者评价（U539）；留悬念、不说全前因（封面字同理，不揭结尾反转、谜底、真实目的，这是判断项、不是硬拦，U622）；按题材（撒娇、感悟、怪叫等）各有写法，不止「反常」一种（U81）；引号内须逐字（U101、TTL-03）；无引号句尾挂引号去引他人的话多数差，但她自述在前、引号里是对方原话对此的当场评价并成反差的好，所以不默认禁止，免得一律拦死（U577）。
9. 事实判官只防 5 类真欺诈，不审查封面两行并置引起的脑补。
10. 标题正文（不含前缀）不超过 49 字，整条不超过 80 字（U64）。
11. 看点可以是全片呈现的特质，概括后夸张，不必讲具体事件；可隐去少许真实信息留出模糊印象；可学喜剧抖包袱（预期违背、惊讶）（U685）。这是允许不是要求；刻意加夸张手法的实验已被 12-07 盲选否决（U725）。
12. 上线的那份文本须先用真片在已部署版上重放，并标出它与 公开规则认可的标题是否落在同一看点（U702）。
13. 标题和封面字是一对，一起读、写、判：读片定配合（互相解释／各自成立）和两半各落在哪几句（`title_understanding`）；写手一次写出一对并在 `pair` 标明分工；封面字每一行都能从标题删字得到就退回重写，三轮后仍是就停、不封存（`title_pair`）；写法判官的 `pair` 项判分工和顺序；分块一步只排版；旧标题回执不是现行成对规则（`PAIR_RULES`）写的，重做时连封面字一起重写。
- 另见 20 步本步要求第 8 条（选片联动标题自决；U442、U445）
- 另见 40 步本步要求第 13 条（机械规则脚本生成；H8）

`persona.md` 是已审核台账的标题/封面投影，只能显式 promote 更新；事实审核与入口见
[41 人设事实审核](41-semantic-repair.md#终审字幕之后的人设事实审核)，在途处理见 [80](80-package-delivery.md#资产写入先查绑定面)。

本文件是标题步骤的分步权威。非歌切的方法接入
agent-toolkit 里的 `lidousha-title-cover` skill（公开树随带它的脚本，见 `skills/title-cover/`）
第三、四节（落点怎么找、标题怎么写）；接入规格（授权范围）不随仓分发。
assets/lidousha/title_style.md 是 prompt 内的接入说明，不另立规则。
普通自动标题的运行时投影由同一抽取器生成并随部署携带；唯一可编辑源是上述 skill。
改 skill 正文或示例后，在仓库根目录重新生成并提交投影：

```bash
python3 scripts/build_title_editorial_method.py --skill-root ~/Project/agent-toolkit/skills/lidousha-title-cover
```

投影内的示例只供学习写法，完整最终字幕是本片唯一事实来源；候选数、长度、前缀和禁词
由代码及频道配置给出。投影缺失或损坏时报错，不退回不含方法的旧提示词。

## 非歌切：先列候选再选择

普通自动标题只以完整最终 SRT 作事实输入，不重听、不重跑 ASR，不从旧标题、
selection_hook、选片摘要或历史研究补事实。有对齐的 speaker SRT 时核对引语归属。
按 `title_policy.py` 的 `_TITLE_MIN_CANDIDATES` / `_TITLE_MAX_CANDIDATES` 列候选再选一条（manual_lane 写 `LANE_CANDIDATES` 条：
读片定出的每处落点至少两条，见下面“读片与落点”；`involved` 里本片认得名字的人须写进标题；排序先量调研三项
named/voice/setup，未过排后，居首未过重写）；标题不要求含原话，加引号的话须是那个人在最终字幕里说过的话：逐字，或删过字、
把同一说话人相邻几句（`title_quote_check.CONDENSED_WINDOW` 句之内）并成一句；不许添字、换字、拼不同说话人的话
（`find_condensed`；频道的要求），也不许删掉一个分句里的否定词而留着它
后面的字（`_drops_negation`：「我不是说你是猪」剪成「我是猪」、「我没有把自己变绿」剪成「把自己变绿」；逐字截取同样查），引号成对；
引号前写着的名字（全名、短名「礼墨」、两个短名、「队友」）要和那句字幕的说话人对上（`_speakers_named`：一个名字对的是
认不出是哪位的嘉宾标签也不过，两个短名或「队友」可以）；
声明的原话（`quote`）若非空必须出现在标题中，否则报 `TITLE_DECLARED_QUOTE_MISSING`。以 cue/time/speaker/字幕 SHA 留下核对结果。
最终自动标题经事实修复或缓存恢复后也必须重验引语；缺完整最终字幕或引语不能匹配即阻断。
普通 skill 路线的正文长度与写法建议直接读上述 skill 第四节，不另给一套建议区间；
正文长度上限（不含前缀）见 `assets/lidousha/title_policy.json` 的 `max_length`；`min_length` 仍量整条
（前缀不应计入这个 49 字的上限）；整条含前缀另受同文件
`platform_max_length`（B 站投稿标题上限）约束，违规码 `publish_title_platform_length_exceeded`。一个中心梗、真实情绪、
粉丝视角和 B 站人物正名优先，不强制三拍、不拼成长摘要。现实、游戏、过去转述、
假设与关系边界仍按最终字幕核对。强制层为 channel_envelope.py、title_policy.py 与 title_cover_quotes.py。人工正文、已发布冻结标题与歌切的独立授权范围保持。

## 共享发布标题门

- 普通 source-fact 每个完整审查 pass 在后续 publish/record/prepared 写入前保存原请求/
 响应，重启只在 title/hook、完整最终 SRT、speaker/context/scorecard、当前源绑定和
 provider/model 一致时复用，并重新执行 parser、有界修复和人工标题权限判断。完整
 REPAIR 引发的权限 BLOCK 也保留观察；运输失败、缺回包和解析不完整不永久缓存为内容结论。
 完整 staged 观察可在正式名称安装前恢复；损坏、绑定漂移或不同回包歧义拒绝且保留原件。
 强制层为 `source_fact_review.py` 与 `completed_review_checkpoint.py`，缓存不签发质量或上传权限。
 明确逐哈希绑定旧普通封面回执续跑时，先重验该回执全部原始依赖与输出，再按当前
 原始 title/hook、完整 SRT、媒体/烧录、源/上下文/说话人/scorecard 重验其完整事实审查。
 验证成功才复用原正式审查（含失败重试历史）；源边界绑定全同、仅措辞不同
 时保留原边界记录。实质变化继续阻断，封面仍重验完整当前 editorial 输入。
- 人工标题与自动标题都必须经过
 `title_policy.canonicalize_publish_title` 和
 `title_policy.publish_title_policy_violations`。同一门由
 `src/autoslice/manual_lane/step6_title.py` 与 `src/autoslice/finished_media_review/checks.py` 各自调用；任何入口
 不能靠 `title_llm_call=None` 或手工 JSON 绕过。
- 公开规则手定标题拥有**正文 authority**：正文逐字保留，不送 LLM 改写，也不套自动标题的
 selection-hook/机器味重写；它无权绕过频道 archive envelope。talk 前缀是
 profile 的标题前缀（默认 profile：`【李豆沙】`）或 CP/双主播写法 `【李豆沙×对方】`（全角 `×` U+00D7，李豆沙在前，对方非空、
 不含 `【】×`、两端无空白、不重复、不是李豆沙本人，可多段 `×`；频道的要求）。`【对方×李豆沙】`、`【李豆沙×】`、半角 `x`/带空格的 `×`、
 重复或自指、无前缀都记 `talk_title_prefix_missing`。
- 联动嘉宾的名字（`collab_guests.py`；11-23：场次没写嘉宾、第 4 步声纹听出了别人，十条标题全写成「游戏队友…」，
 挑选判它缺「点名」；11-24：安晚awa 人在礼墨Sumi 家、用礼墨的直播出声，当天名单只认出礼墨Sumi，听出别人的八条片场次都少一人）：
 当天名单按直播日存 `knowledge/collab-guests-<日期>.json`，同一天各片共用，由下面几路证据一起定；已证实嘉宾只加不减（首次获证实时记入 `confirmed`），未获证实的候选不在名单上（无 `confirmed` 的旧记录首次读取或原片 `revise` 前按规则迁移，从未获证实的候选移出）。
 场次的人是手写的（`participants.json`）就不动它。
 - 什么时候看：场次没写嘉宾、本片又听出别人时。第 4 步分说话人之前先看一次（声纹听到别人、画面上又不是在看视频：
 `step4_speaker._name_guests`），认出了人这条片就按联动片分说话人（人数、主播门槛按名单；到达时间证据见 [manual-lane-supervision](manual-lane-supervision.md) 第 4 步）；
 第 6 步开头再看一次，这时本片已有说话人标签。本片场次里的嘉宾是之前从当天名单取的（`guest_evidence`）也照样再看，
 名单有增减时同步更新本片场次。
 - 弹幕与动态的判断（一天问一次 CPA）：整场弹幕（第 3 步的 `danmaku/session.json`）里知识图人物的写法被 ≥5 条弹幕
 提到的作候选，判断谁这场在连线、谁只是被提到，并逐字引弹幕；引文不是点名她的弹幕原句就不算。它认的人只作为待证实候选
 （`chat_guests`），不单凭弹幕聊到就直接进确认名单：须有动态或直播间标题与主播的关联（`dynamics.linked`），或下面三路实体证据中至少一路成立
 （声纹在包含本片在内的至少 1 条片达到 `voice_min_chunks` 即算证实，使真联动首片不被当成单人场），才进入确认名单；
 未证实的候选留在当天记录中待后续切片证实，不写进任何切片的场次。
 一个名字只出现在另一个词连说两遍的接缝上不算提到（「晚安晚安」不是「安晚」，`text_overlap.stands`；11-24 给 CPA 看的
 11 条“提到安晚”的弹幕里 4 条是这个）。
 动态也是证据（频道的要求）：同一次判断前，
 在主机现场读主播和登记表（`streamer_registry_sources` reviewed_accounts）各账号的 B 站动态首页，直播日前后一天
 （北京时间）发的动态一并给 CPA；这些账号即使弹幕几乎没提也作候选。两人这几天都写、以前都没写过的词（女大矿工/
 矿工，不是晚安）或写到主播名字，作为“和主播动态有关”的线索给 CPA；只因动态被列入的人，须至少一条引文出自她
 自己含这种线索的动态才收（11-18 实测有电脑、小播这类巧合共词，所以线索只可证实已被判断点名的人，不单独或配合其它路为未点名者定人）。读不到的账号记在当天记录的
 `dynamics.unread`。
 - 各片自己带来的三路证据（不调模型；每条听出别人的片把自己的这一份记进当天记录的 `clips`，被修订或剪除取代的片不计）：
 声纹——分类器自己的嘉宾类在本片约 1.2 秒分段上的把握段数；字幕——主播一句点了某人的名、紧接着有嘉宾句的次数；
 同场他人切片——第 0 步确认是本场的他人视频，标题【】里同时有主播和她。别人的声音是被看视频的片（第 4 步走看视频那条路）
 只记同场他人切片这一路：视频里的声音和主播嘴里的名字不是连线的人。未被弹幕判断点名的人，须这三路里有 `routes_needed`（两）路成立才进确认名单
 （各路的线和 11 月回放数字在 lane_rules `collab_guests`）。声纹分类器是封闭类（不认识的嘉宾、被看的视频、主播唱歌
 都会落进某个嘉宾类），所以声纹单独不定人，而且当天其余证据认出的人里有分类器不认识的，这一路当天不算。
 弹幕判断说“不在连线”、这三路却补进来的人，记在当天记录 `added` 的 `judge_said_not` 里，不悄悄丢掉。
 - 写进本片：确认名单与本片场次的差异（新增确认嘉宾写入 `participants`，失效或未获证实的候选从 `participants` 移出；`guest_evidence` 记来源和每人凭哪几路），之后题封、
 标签、复审都按当前名单走。第 6 步同步增减、而第 4 步是按之前的人数靠声纹分的说话人时，回到第 4 步重分
 （连同烧录），再做标题封面；说话人是导入的、或别人的声音是被看视频的，不回退。
 - 名单后来有增减、而某条片已按旧名单做过：`run --refresh-guests` 开跑前，对场次嘉宾取自当天名单的片，先把它现有产物里的
 三路证据记进当天记录并按现行规则重算（不问模型），再看它的场次是不是与当天确认名单不一致（`collab_guests.behind`/`lacking`）；不一致就按
 `redo --from speaker` 同样的规则忘掉说话人及之后各步、把当前确认名单写回场次再重做。无人值守每轮都带这个开关，而且除了没做完的片，
 还把复审已做完、没上线、没被扣下的这种片都看一遍（发布暂停时它们算做完了，原本不会被跑到；11-24 的六条就是这样）：
 先让它们都把证据记进当天记录，再挑出不一致的重做（`auto_run.pending` 的 `lagging`）。所以认出新人或剔除未证实候选之前就做完的一天会自己更正。
 被人扣下（`upload/HOLD`）的片不跑也不重做，要重做就对它单独跑 `run --refresh-guests`。与当天名单不一致的片到第 10 步不发
 （`UPLOAD_GUESTS_BEHIND`，提示先 `run --refresh-guests`），人手动 `run --upload` 也一样。已上传或成片包已上线的片拒绝重做、
 原样留下并在输出里说明，它们的片号记在当天记录 `added` 的 `published_without` 或 `removed` 的 `published_with`，改不改由频道主定。
 已证实嘉宾只加不减：某人首次获证实即记入当天记录的 `confirmed`，后续切片重算、被取代或同稿 `revise` 都不再将她移出；仅无 `confirmed` 的旧记录在首次读取时迁移，从未获证实的候选移出名单（若曾在 `chat_guests` 中则留在候选状态）。
 - 两位嘉宾共用一路声音（同屋、用同一个直播出声）记成当天的一条事实：第 4 步有到达时间证据的片里，一条嘉宾声路上
 两位名单内嘉宾的声纹把握段都够多（少的一位 ≥3 段且占该路 ≥20%），当天有两条片如此，就记进当天记录的 `shared_path`
 并写进各片 session 的 `shared_path`（名字列表的列表，如 `[["礼墨Sumi", "安晚awa"]]`），给把“一路声音”当“一个人”用的
 步骤读。11-23 三人各一路的 18 条嘉宾声路都不成立，11-24 计入的 7 条都成立。
 多位嘉宾时 `[连线]` 是其中一位、
 分不出是谁：正文可点名本场连线的人，某句话只有字幕叫出名字才写成那人说的。说话人标签（`连线`、`未具名嘉宾`）
 本身不进标题、封面字和复审改的标题（`label_as_name`：字幕正文没说过这个词就不过）。
- 知识图分层合并（`combined_knowledge_graph.load_layers`、`graph_context.load`）：按权威顺序依次加载共享层（`assets/manual_lane/knowledge`）、频道仓库层和运行时候选层，跨层出现相同节点或边 id 时保留高层条目原样、遮蔽低层副本并在状态详情与 PROCESS 中记出被遮蔽的 id，低层指向该 id 的边仍落到保留的高层节点上，单层重复 id、悬空端点、格式错误及无 `alias_of` 的多已认可同名冲突仍报错。`graph_context.background` 先按已认可上限筛选已认可条目、再按独立线索上限（`CLUES_PER_ENTITY`/`CLUES_PER_CLIP`）附加候选线索，使候选不挤占已认可额度或改变 `covers`（`session_work` 认出的流点名节点另列在 `STREAM_HEAD` 下，不占此上限）；非 `accepted` 候选只可作为带未核实标识的线索，不得在 `alias_groups` 中并入身份、不得使 `covers` 成立或跳过检索、`references` 候选线索只读取候选材料且不提供规范 `wording`（与已核查 `references` 分键传入，`context/references.json` 的字幕缓存以 `schema_version` 与 `draft_sha256` 精确匹配并单独存本稿结果，版本或底稿不符时全部重算、不跨稿按词复用），也不得在 `collab_guests.streamers`、`cover_guests.named_not_present` 等读取人物的入口里用作人物、嘉宾或被提到的人。
- 联动有两位以上具名嘉宾时，第 4 步标完说话人就跑 `guest_identity.py` 定每句 `[连线]` 是哪位（U115；频道的要求）：识别器（MOSS、MAI）分出的匿名说话人组 + 一次 CPA 找证据句（被点名后接话、自称、说自己的事；
 不按口吻猜），引文须逐字在那一句里，「被点名后接话」还须前三句里有她的名字或写法；一组的证据都指同一人，且该识别器分出的组不比场上人数少、声纹没把组里的句子判给别人，这组才是她；
 其余连线句跟 MOSS 组走（MOSS 无组才看 MAI），两家指向不同就不定。结果存 `title/guest_identity.json`，`title_inputs`
 把这些句标成她的名字，标题可以写成她说的、引语核对按它查。第 4 步把逐句结果写成 `speaker/persons.json`，第 5 步烧录按它给嘉宾上她自己的颜色（频道的要求，见 [manual-lane-supervision](manual-lane-supervision.md) 第 5 步），第 6 步再跑时输入相同、沿用同一份记录，所以字幕颜色和标题封面写的是同一个人；这一问调用失败时第 4 步停。
 频道主自己标过说话人的片（`import-subtitles --decided-by owner`，推送带 `speaker/speakers.json`：标注页 apply
 写出的逐句人名；以及说话人真值库里他这一天最新版本中本片家族的句，导入没盖到的句用它，和本场样本同一读法
 `guest_identity.state_owner_rows`，见 [manual-lane-supervision](manual-lane-supervision.md)「说话人真值与本场样本」）先用他的标注：他标了名字的连线句就是那人，盖过证据句和分组；他的名字也给所在的组定名，补他没标的句；
 只有还剩没名字的连线句才问 CPA（U467：标题里的「我」要让观众分得清是谁；11-24 625460 他标了「哦，勾到了」是礼墨，
 流水线只留下“连线”，标题只好写“队友”）。场次每位参与者都是声纹分类器自己的类时，分类器对嘉宾的分辨也用上
 （`voiceprint_lines`，A12）：一句连线的分段主播概率够低、某位嘉宾占嘉宾部分够高、句子够长且大半被分段听到，就定成她
 （阈值在 lane_rules `guest_voiceprint`；按他 11-23 三条片的逐句人名回放，定名 20/62 句全对，留一片交叉 26/27 对）；
 它盖过证据句和分组，但不给组定名；他的标注仍盖过它，他的标注和声纹合起来盖全连线句时不问 CPA。
- 主线围绕主播（`title_understanding.not_about_host`）：选片要「围绕李豆沙」（频道的要求），但第 2 步还没有说话人标签，看不出谁在说，所以由第 6 步读片时判：两份阅读和合并各给 `host_role`——
 `主角`（主线是她自己的事；她看别人的视频、动画边看边反应，她的反应就是主线，也算主角：reaction 片照常可选可发，
 频道的要求）、`参与`（主线是她和别人的来回，她是其中一方，
 别人围着她闹也算；「联动肯定是必切」，这样的联动片照常出题）、`旁观`（主线是别人自己的事或别人之间的事，她只插一两句、
 接一句别人的求助；只读她的句子看不出这段在讲什么）。按说话人标签和字幕判，不按选片理由；分不清参与还是旁观时判参与。
 合并定为旁观、且至少一份阅读也是旁观时，第 6 步不写标题就停（`NOT_ABOUT_HOST`，PROCESS 写明她在主线里的位置和理由），
 这条不发；不再烧三轮标题停在 `TITLE_NOT_ACCEPTED`，也不会因为判官漏判而发出去（11-23 625460：19 句里她 3 句，主线是
 礼墨Sumi抢石头崩溃）。PROCESS 里带她的句数（第 4 步标成她的句数／总句数）。它依赖第 4 步分人：11-24 标定时，她的句子
 全被标成连线（一句 [李豆沙] 都没有）的 850930、1627860 两遍都判旁观——所以一句都没标成她时停成 `NO_HOST_LINES`，
 意思是先查第 4 步的说话人，不是对内容下结论。不判这一项的（`step6_title._host_stop`）：频道主定过标题或说过看点
 （`title_owner_verdicts` 的 approved/retitle）；频道主在弹幕里「标记」要切的那段（选片文件里带 `owner_mark`，
 `clip_init.owner_marked`）；已发片的修订（`revised_from`：片已经在线，撤不撤是 公开规则的事，不归这次阅读；这一条是
 接管会话 11-24 的裁定）。停下的片当天的席位不让给别的候选（联动不占席位，撒娇占席位的这种情况还没处理）。所有调用都
 有回答，`auto_run` 把它当本片自己的停（同 `TITLE_NOT_ACCEPTED`：连停 `STUCK_AFTER` 轮后列为 stuck），不当成等模型。
- 标题链（`lane_rules.json` `title_pipeline.chain`，`lane_rules.title_chain`；缺省 `full`，其他值报错）：2026-12-06 起为 `lean`
 （频道的要求：现行 18、精简不带写法判官 20、精简带短判官 23，按事先定的规则取不带判官的；写法判官退出，
 代码检查与事实判官保留）。`lean` 五步：① 读片一遍（`title_understanding.understand_lean`，`title-read-1`，档位同合并），
 字幕前先给读片背景（[60-title-reading.md](60-title-reading.md)）和同场他人已发标题（`collab_guests.peer_video_titles`，至多 12 条），每处落点标看点档 `layer`
 （`prompts/title_read_layer.md`；非正整数当没标）；不读第二遍、不合并、不查圈内语境（`circle_context.empty`）。
 ② 写手一次答完（`prompts/title_lean_writer.md`：字幕在最前，接 `title.md`，再接润色原则与挑选规则的原文切片
 `title_polish.polish_rules`、`title_pick.pick_rules`）：候选、每条的 `polished_title_body`、封面字三档 `cover_lines_tiers`（只记录）、
 替频道主排好的 `pick_order`/`picks`；润色经 `_offer_polishes` 入候选（与 `title-polish` 调用同一入口），排序经
 `title_pick.rank_round(writer_pick=…)`，不再单独调用；写手没排到的候选排最后、记「还可以」并写明。③ 盲读照旧。
 ④ 判官顺序看点档优先（`on_layer_first`：档次、再选片点出、再口味；有落点没标档时同 `on_picked_landing_first`），
 只问事实判官（`title_judge` 的 `writing` 缺省随链；`title_acceptance.writing_required`：lean 下回执没有写法判官记录也算完整）。
 ⑤ 每片的调用次数按用途写进 PROCESS（「标题链（lean）调用 N 次：…」）和 candidates.json 的 `chain`、`chain_calls`。
 下面写的两份阅读加合并、圈内语境、润色与挑选调用、写法判官，是 `chain=full` 时的做法；落点、覆盖、机械检查、事实判官和封面字两条链相同。
- 读片与落点（`title_understanding.py`；频道的要求）：
 写标题前两份独立阅读加一次合并，定出主线和**一组落点**（`landings`，至多 `LANDINGS_MAX` 处；回答列得更多时按它排的先后留前几处，没列进的写进合并的 `conflicts`，不当格式错误重问），不是一处笑点：选片点出的
 每一下各算一处（`picked`），再加读者自己找到的最反常的一两句；排先后按看点分层，同一层里选片点出的在前（标题封面落在最高一层的看点上，这条不变）；岔话题只留和主线无关的。选片写下的东西由 `clip_init` 存进任务状态——`hook`、最细的那段理由
 （`selection_reason`＝选片记录的 `candidate_quality.reason`）、`peaks`（选片条目带了才存）；裁短的后继片沿用原片的；
 存这两项之前建的状态从它的选片文件读那段理由（`clip_init.selection_notes`）。读片、合并、写标题三处提示词都带这几样
 （只用来定是哪几下，事实仍以字幕为准），也都带 skill 第三节原文（投影的 `hooks`；频道的方法没有第三节时为空）。
 写标题的提示词列出这组落点，每条候选在 `landing` 里写它落在第几处。11-23、11-24 两场：只定一处笑点时，被归进“岔话题”的
 那几下（其中有选片点出的）几十条候选里一条没写到，频道主选的 8 句里 5 句在里面。每轮机械地数落点
 （`step6_title.landing_coverage`，记进 candidates.json 的 `coverage` 和 PROCESS）：标〔选片点出〕的落点一条候选也没写的，
 这一轮不送判官、带着缺哪处重写（最后一轮照常送判）；送判官的顺序里，写在选片点出那几处的候选排在前面，各自内部仍按口味
 （`on_picked_landing_first`）；某处不足两条、`landing` 序号不在范围内的写进重写反馈和 PROCESS，不否决候选。
- 纯 Gemini 三段式美感标题链（`lane_rules.json` `title_pipeline`，强制层 `step6_title.py`、`title_pick.py`、`step_io.py`、`assets/manual_lane/prompts/title*.md`）：
 1. **Step 6A 多样初稿（`title.md`）**：先抓主看点，再找不同视角、节奏和取舍。七类同行母型是启发，不是穷尽集合或每片配额；每处落点仍至少写两条实质不同的初稿。保留必要前提、清楚的说话人和圈内常用词，避免空泛总结与无因果拼装。
 2. **Step 6B 语感润色（`title_polish.md`，purpose `title-polish`，模型档位读 `lane_rules.json`）**：润色是备选，不原位替换初稿。通过同一套确定性检查且有实质文字变化的润色稿追加到候选池，以 `polish_of` 指回本轮原稿；初稿保留，原稿的 `polish.alternative` 指向备选。相同成稿只留一份，新增的润色版不重复计入落点探索数量。未改、无效或调用失败都保留原稿；机械检查通过不证明润色更好。
 3. **Step 6C 零上下文 V圈观众盲读 + 整体排序**：盲读只见前缀与标题，不传字幕，辨认真实可读性问题；`REJECT` 沿用现有反馈重写流程。`DOWNRANK` 只向排序说明可能说尽看点，不自动排到所有 PASS 之后。排序见完整字幕、用户真实反馈和盲读意见，按落点与整体表达选择，原稿/润色稿地位相同，输入用 `同稿组` 标识两版的共同来源，提示排序器在有限复核机会中比较每组最有力的一版与其他独立表达；代码不按组重排或淘汰。`research_fail`、`editor_tail` 留作诊断，不重排模型给出的顺序，也不经 `predicted_bad` 变成否决；整体预测“差”仍进入现有重写流程，确定性错误和事实/写法复核继续生效。历史 `filtered` 字段保留兼容，现值为 0。
 4. **纯 Gemini 配置开关**：`lane_rules.json` `title_pipeline.pure_gemini=true`（已开启）或环境变量 `MANUAL_LANE_TITLE_PURE_GEMINI=1` 时，整条标题链（`title-read`/`title-merge`/`title-context`/`title`/`title-polish`/`title-blind-read`/`title-pick`/`title-judge`）按 `title_pipeline.gemini_models` 纯走 Gemini（`gemini-4-neon` + `gemini-4-hydrogen`），不依赖 `gpt-6.2-sol` 或 Claude。
- 确定性检查只否决机器判得了的（`step6_title.TITLE_RULES`）：禁词、前缀与出场名单、引语、名字写法、发布门、和已发标题重复、
 说话人标签当名字、本批场景词开头撞车（以人名开头的不算：`_opens_with_name`）、`involved` 里本片认得名字的人没写进标题
 （「另一位通话同伴」这类泛称不查）。写法归写法判官：换主播自检、笑点自报、引号外她的名字与“我”并存、联动里的“我”指谁，
 不再由机械检查否决（两场 440 条候选里换主播自检否决 113 条、“我”分不清是谁 37 条、人称混用 6 条、开头撞车 44 条；11-24
 1621740 写到「我有多难过吗」的两条候选都因和同批另一条一样以嘉宾名字开头被否决，没送排序）。
- 标题正文不用「名字“原话”」署名框（`title_checks.name_quote_frame`）：已知主播称呼、出场者及其已知别名和短名、字幕里标出的说话人、
 说话人占位标签或「队友」后直接跟 `“`、`"`、`「`、`『` 开引号，或只隔至多 `NAME_QUOTE_DISTANCE`（4）个
 非空白字符的引导词；引导词不含标点或符号，须以 `NAME_QUOTE_SPEECH_VERBS` 中的说话动词字或 `NAME_QUOTE_SPEECH_WORDS` 中的词结尾，且不得以
 `NAME_QUOTE_NOUNS` 中的名词结尾。名字、引导词和引号之间允许空白。引号内至多
 `NAME_QUOTE_EMPHASIS_MAX`（4）个非空白字符时，无论后面是什么都不算署名框。
 名字匹配不嵌入更长的英数字词。标点隔开的引语、句中词语的引号、直接称呼不因此被拦。把名字写进主播自己的话里，
 称呼对方或用她的口吻转述；别人那句非原样不可时，整条纯粹由那一句构成且内容明确冲她说时加引号、不署名；无引号主句后尾挂他人引号的，由写法判官按下文四种毛病判。第 6 步和复审共用该检查及重写反馈；
 频道主亲定标题（收据署名或与本片裁定中选定的正文按规范写法相同）与修订沿用的线上标题记录检查结果，不以此换题或拒收；
 裁定读不到时按收据署名判断并记原因。打包和发出前也对既有普通、复审和审稿人收据重验。
 第 6 步重跑按既有候选及频道主裁定选择；沿用的候选与审稿人回执同题时保留审稿人及理由。
 第 10 步未发出时，即使已有发布计划或因锁忙未发出的运行记录也重验此机械检查；已有计划不重新判其他写法。
 发出前核对收据写的就是封存包里要上传的那条标题，再检查这条标题。
 复审不得替换频道主或审稿人定题，其不同的替换建议记为异议；同一标题带不带原前缀都不记异议。
 复审读取频道主裁定失败时记明原因，按未定题继续，其余写法和事实门仍然生效。
- 两位判官（skill 第八节第 3、4 条）：第 6 步每轮按频道主口味排好序，过了机械自检的候选依次交两位判官，一轮最多
 3 条（`JUDGED_PER_ROUND`；选片点出的落点上的先送；排第一的预测“差”就整轮重写，不判）：事实判官 v2（`references/judge-prompt.md`，传入本场参与者与已核实场次已知前提，只拦 5 类真欺诈红线、废除封面两行并置因果脑补审查与 `NEEDS_OUTSIDE_INFO`，输出 6 字段极简 JSON，代码强制 `*_hit_rule == "none"` 即算 `PASS`；标题里的夸张叫法按 skill `references/exaggeration-boundary.md` 的五条判（投影 `exaggeration` 进写手和判官提示）：写手在候选里写 `exaggeration_support`（字幕里支撑它的那句），`title_judge(exaggeration_support=…)` 只当线索附给事实判官、存进回执（重判读 `support_of_receipt`），判官以最终字幕为准，看得到才放行；**首遍 PASS 直接放行，仅首遍 FAIL 时补跑第 2、3 遍取 2/3 多数决**）和
 写法判官（`references/quality-judge-prompt.md`，规则就是 skill 第四节原文，两遍；两遍结论不一样时加判第三遍，取多数：
 `title_acceptance.writing_passed`；结论由 `quality_verdict` 按各项
 重算；哪些收尾算数、哪些写法直接毙掉，按本频道模板 JSON 行列出的算（`quality_shape`），
 判官漏判否决项算不过；模板「建议项：」一行列出的项（李豆沙：named、setup、mishap）不过只记作建议（`advice`），不否决，漏判时注明没判，写进判定记录、交下一轮写手。判官自己写 FAIL 但只有建议项不过时仍过；没有任何项不过时写 FAIL 仍不过。模板在构建投影和发出任何判官请求前检查，「建议项」须用全角冒号。这一行只给代码读，发给判官前删掉（`quality_model_text`）；一轮里仍是第一条两位判官都过的就停，不为建议多判，已判过且都过的几条里建议少的先（`_choose_title`）；没有这一行的模板四项都否决。每个频道的模板按它自己的第四节写：李豆沙与公开模板频道均允许她的话、别人对她说的话、以及基于片内事实的极短剪辑者/粉丝冷面点睛 `material` 收尾（U539），）。「前无引号句 + 尾挂引号引他人话」（`banned.trailing_other_quote`）结构本身不算毛病：写法判官只在引号那句只是否认、纠正或复述前一句，不是对前一句的当场回应，读不出那是另一个人在接她的话（联动里认不出是哪位嘉宾不算），或看懂反差要的前提标题里没有时命中，否决这一条候选；没有这些毛病的照常参评，按落点和口味比。这条规则只拦毛病，不立样板：写手和润色提示词不推荐这种写法、不拿频道主夸过的那条当示例；改这项判据要拿频道主评过的全部标题回测，这种结构里他评好的大多要过、评差的大多要拦，其他结构里他评好的通过率不得下降（U577、U586、U587、U589、U590；频道的要求）。频道主对本片明确表达的意图读法作为事实判官的已知前提；
 说话人、原话、数字、先后和事件仍以字幕核对。判官输入只带本稿件及其修订对应的频道主原话，不传其他片的裁定。
 事实判官把标题和封面字分开判（`title_overall`、`cover_overall`；各查各的真欺诈红线，标题单独读就有的毛病归标题那边判，换一版封面字消不掉的毛病不记在封面字上）：标题首遍过（或 2/3 多数决过）、写法过，标题就采用；封面字没过（或写了说话人标签、身份未知的占位名，或落在频道主否掉的那一下上：本片在 `title_owner_verdicts` 里判差、且他否的是这一下本身（`refused: moment`，原话摘进 `refused_evidence`，如 897000「这句话根本不是笑点啊」）的标题，连同它和字幕连着 4 个字以上相同的那几句及其前后各一句，就是那一下；封面字去掉人名后有一半以上的字按顺序出现在那里、其中至少 3 个连着，又比落在他认可、选定的标题所在那几句更像，就算落在那里，改写了也算（897000：「你刚刚还在抓矿耶」「豆沙：谁在抓？」）；标题用同一个判定 `title_verdicts.refused_lines`（`title_checks` 的 `owner_refused_moment`，硬否决，复审改题同样查）。他只批评写法的（`refused: writing`：写得不好、没理解好、看不懂；676950：这个选题不错，但写法还要再好一点）不否这一下，作为本片的写法反馈交写手和润色（`writing_feedback`，`prompts/title_owner_writing.md`）；判差条目都要标这两类之一，缺了读不进来）只改封面字——
 写手写的封面字是标准（skill 第五节），后面的步骤按指出原因修改：提示词引导优先局部修正（`prompts/cover_text_fix.md`），
 格式门只查 1–2 行非空且每行不超过上限，允许同时调整两行、增减行数或与标题局部重叠以避免 `COVER_TEXT_SHAPE` 死锁；每次都从同一组字改起、
 带上已找到的全部理由，机械检查和事实判官再看，至多 `COVER_TEXT_FIXES` 次，仍不过停 `COVER_TEXT_NOT_ACCEPTED`；一轮候选共用一组封面字（按写手推荐的那条写），
 采用的标题落在另一处落点（`_other_landing`）或没有封面字时，按标题这一下照第五节另写（`prompts/cover_text_write.md`，允许与标题局部重叠），
 另写的字之后同样只改指出的一处；沿用的过判标题没存封面字时，带上这一轮写手的封面字一起判（`writer_cover_for_prior`，11-28 687120 曾因此按“缺少封面字”整句重写）。
 写手先收到所定构图容量；渲染拒绝时即使没超过通用行上限，也把原因与容量交给同一 `cover_text_fix.md` 局部改短或换行，细节和共享预算见 70-cover；均不否决当轮标题（11-24 178410 两轮 16 条因封面字多一字全灭；298620 榜首因封面字事实不过被刷）。复审改题与打包前重判时标题和封面字都过才算过（`judged_whole`）。封面字和标题一样把缺口留给片子，不说穿结尾才揭晓的反转、谜底或答案（skill 第四节 “标题不要把前因全说出来，否则就没有可看的了”说的是标题，U608 行政 2026-12-03 解释封面字同理；skill 第五节）：机械检查和事实判官都过后，`cover_spoiler.Reading` 用 `prompts/cover_spoiler_read.md`（`cover-spoiler-read`，Hydrogen）对照字幕读一次；判为说穿就带着说穿的字回 `cover_text_fix.md`，与其他原因共用 `COVER_TEXT_FIXES`；改写用完仍说穿、或判读没答复，只记 PROCESS、照常往下走，不停片（判断项，不是 §12 硬底线）；修订沿用的已发布封面不重读（926880：「演绿茶约萱师傅？/其实是拿下由菜！」）。复审明确更换封面字后，若形状、字数、字幕事实或判官不过，带全部具体原因和复审 `review_md` 里讲封面的那几句（`review_cover.review_asked`，改短后仍要做到复审改字的目的）回到同一 `cover_text_fix.md` 和 `_mend_problem`，每次从复审原字改起，最多 `COVER_TEXT_FIXES`（2）次；每轮只取一次回答，格式不过也算一轮并把具体原因带给下一轮，额度不足的既有模型回退规则不变。重渲字号低于下限也如此，细节见 70-cover。仍不过停 `REVIEW_COVER_NOT_APPLIED`，标题和封面不能分开采用；复审未更换封面、导入封面和已发布修订的既有规则不变。三轮都不过停在第 6 步（`TITLE_NOT_ACCEPTED`），不按
 自检得分硬选一条（频道的要求——
 11-23 那批联动标题只过了事实判官，其中两条一个判官都没过，是按得分硬选出去的）。频道主自己定的标题不受判官否决。判官的回包读不成它的结论（不是 JSON、闭合但不合法、缺 `title_overall`/`cover_overall` 或合法的 `title_hit_rule`/`cover_hit_rule`、写法判官回包不是对象或对象里没有任何规定判项）时没有结论：不记成过，也不记成不过，第 6 步按判官调用没答复停下（`CPA_CALL_FAILED`，原因写明读不成），不烧题轮、不是 `TITLE_NOT_ACCEPTED`（`step6_title.title_judge`、`title_authority.UnreadableVerdict`）。
 第 9 步复审改写的标题同样要过写法判官；修订沿用的线上标题也交写法判官判，但不过不换题（见下文修订片一段）。凡写 `title/title.txt` 的地方同时写
 `title/accepted.json`（谁定的：`step6`/`online`/`online_kept`/`review`/`reviewer`/`owner`，判官结论）；第 8 步打包前核对它：没有、标题和
 记录里的不是同一条、或两位判官没都过，就拒收（`title_acceptance.py`；`online_kept` 是重查或重判不过、照样沿用的线上
 标题，不看判官结论，记录里须写着异议），以后新加的写标题的路径漏了判官也会停在这里。
 记录里写着判官读的技能文件哈希；第 8 步打包前和第 10 步发出任何东西之前，哈希和现行技能不一样，就按现行技能把
 同一条标题再判一遍（沿用的线上标题只再判写法；`online_kept` 与 `owner` 不再判），两位都过才往下走并改写记录，不过就停（`TITLE_NOT_ACCEPTED`，
 从第 6 步重做）；沿用的线上标题本身重判不过不停，记录改成 `online_kept` 带上异议，照样沿用（封面字不过仍从第 6 步重做）（`step6_title.title_current`；判官模型与额度回退见 [41](41-semantic-repair.md)）。标题要合的是发出去那一刻的技能（我 11-24 的裁定：316670、673640
 在技能 230a913 上线后只从第 9 步重做，带着按上一版判过的标题走到了打包）。
- 第 6 步重跑时，若存在有效的既有过判记录（`title/accepted.json`，记录原题及 `involved`、`cover_lines` 等候选元数据；`redo` 删除旧 `title/candidates.json` 前若有效旧回执缺 `involved`，仅在第 6 步状态为 `DONE`、回执来源为 `step6` 且 `title/title.txt` 与回执标题一致时先迁入 `chosen.involved`，任一条件不满足时不迁入并在重做摘要与 `PROCESS.md` 记明）且未显式要求重起标题（唯一入口为 `redo --fresh-title`，持久记入状态并附原题、唯一请求标识与尝试计数，由第 6 步消费并在产出标题后清除；已发布修订拒绝 `--fresh-title`；或尚未满足的 `retitle` 要求；无旧回执的普通片、已发布修订与频道主选定标题保持原路径不变），则将该既有过判标题作为第 0 轮的一条候选（`prior_accepted`）一并进入现有生成链路：按完全相同的规范写法、确定性自检、硬否决（`published_duplicate`、`placeholder_identity`、`owner_rejected`，其中新增的频道主历史差评否决与规范化后查重仅作用于注入的 `prior_accepted` 候选）与两位判官验收，并由既有封面字链路核对或补写封面字（回执缺封面字时不捏造）；因原题在其采用时已过口味排序与落点要求，注入的 `prior_accepted` 候选不参与本轮口味重排，也不受本轮落点覆盖重写门约束。选定阶段在既有 `owner_approved` 筛选与硬否决之后，优先采用通过验收的 `prior_accepted` 候选；未通过时按正常候选选定，并在 `PROCESS.md` 写明未沿用原因。显式要求重起标题时，既有标题不入候选、每轮生成提示词均点名不得重复旧题并带本次重起的唯一请求/尝试与轮次标识（保证每轮、每次重试及跨次重起都不命中旧缓存），并对重复旧题施加硬否决。`title/accepted.json` 缺失时静默；存在但形态不合法（含嵌套 `judge` / `judge.cover` 缺字段或类型错误）时不加候选、不崩溃，并在 `PROCESS.md` 记明错误原因。强制层：`title_acceptance.py`、`step6_title.py`、`stage_package.py`、`redo.py`、`cli.py`。
- 第 9 步复审改写的标题过第 6 步同一套 `title_checks`（`step6_title.checks_on`：本批开头、引语、点名、
 名字写法、已发重复、发布门），只免去候选自述那一项（`SELF_REPORT`：on_stage 自报），
 故事由两位技能判官判；复审只写了正文、没带前缀时沿用本片现有前缀再送检；没过就保留第 6 步的标题（11-23：443680 复审改出「游戏里提议用炸弹取暖…」，撞本批开头，
 还把连线方的提议写成像她提的）。
- 人工审稿可对未发布片执行 `manual_lane retitle --task-dir T --cid C --title TITLE --by WHO --reason WHY [--on-media-host]`：
 正文自动沿用现有前缀，完整标题照常检查；经复审改题的禁词、发布门、第 6 步检查及带现有封面字的两位判官通过后才写标题与
 `reviewer` 回执，记录审稿人和理由。持有同一片运行锁，频道主已定题或已发布的稿件拒绝；已发布稿件的审稿人改题加 `--published`，按 [90-publish](90-publish.md) 核验原稿和线上读回。
 必须先完成第 6 步且封面文件和非空封面字齐全；导入封面的实际文字同样须通过事实判官。判官使用本片普通目录及
 `retitle-` 开头的调用标识；锁内拒绝只记录本次尝试及调用。未取得运行锁时只追加 PROCESS，不与持锁进程争写状态。
 通过后在写回执和标题前重读状态，若已被取代则拒绝并在最新状态记录尝试；否则先原子替换回执，再原子替换标题，
 并再次重读最新状态，忘掉标签、包和旧复审；下一次 `run` 重建并重新复审。
 若两次替换之间中断，回执与标题不一致会被第 8 步阻止；若标题替换后、状态保存前中断，旧步骤状态可能仍在，
 此时不能依靠回执不一致检查发现。中断后应以同一标题、审稿人和理由重跑 `retitle` 完成改题与回退，之后再 `run`。
 强杀时尚未记录的判官调用可能缺失，不能据此断言其未发生。
- 前缀与简介相关主播行是同一个机械信封，只在 `channel_envelope.py` 定义一次（频道的要求）：`render_talk_title_prefix`
 从结构化对方元组生成，`parse_talk_title` 还原同一元组，只接受 render 的值域；
 `title_policy`、`title_cover_quotes`、封面默认字与事实复审的前缀检查都读它。
 模型和人只写正文：自动标题的 prompt 不让写前缀，脚本按结构化对方重渲染，丢弃模型写的前缀。manual 生成支路用 `title_body` 明确表示正文，按本场 `participants` 核对 `on_stage`，
 由同一渲染器在自检与判官前生成完整标题；正文原有的括号文字保留。旧候选的 `title` 是完整标题，
 直接检查不重渲，解析出的对方须与去重后的出场名单一致，顺序不限；
 同时给出两字段的候选拒绝，原始模型回包保留。引号外她的名字与“我”并存（公开规则11-20）、联动里的“我”指谁（有的地方用一个“我”，观众不知道这是联动里的谁）由写法判官按 skill 第四节判
 （模板的 `person_switch`、`pronouns`、`setup`），说话人写错由事实判官判；她自己的话里叫自己名字、句子里点了对方
 名字让“我”只能是她，机械检查分不出来，不再由它否决。
 修订片沿用线上标题前，先重查（`ONLINE_RECHECK`：引语、标签当名字、名字加引号署名框），
 都过了再交写法判官（U471：897000 的修订沿用了「挖矿找不到暂停决定退出，…玩爽了」；11-23：625460
 按他的标注重做说话人后，线上标题引的一句是两个人说的，修订照旧沿用了）。不过也照样沿用线上标题，不自动换题：
 修订只换视频，频道主没给新题、也没要求换题；不过的各条连同本轮选出的标题记进 `title/accepted.json`
 （`online_kept`）和第 6 步过程，交频道主看：`status` 在片的那一行标出有几条、`status --cid` 逐条列出，第 10 步过程以【注意·不拦】列出并写进 `upload/online.json` 的 `title_objections`（`title_acceptance.objections`）。频道主可裁定换题；审稿人改已发布标题须走 [90-publish](90-publish.md) 的入口，且不能覆盖频道主已选定的标题（`step6_title._pick_title`、`online_title_breaks`）。
 自动链路的对方只来自 `session_relation_ledger` → StoryContract 中 CONFIRMED 的
 非主播参与者（CLAIMED/UNKNOWN/CONFLICTED 不入信封）；人工/reaction 标题已写的前缀即交付方
 的声明，否则补 `【李豆沙】`。每个对方必须能在 profile `streamer_registry_sources` 的
 `reviewed_accounts` 解析到 canonical 与主页，供简介渲染链接（skill「简介附对方空间链接」），
 否则记 `talk_partner_unresolved`。`reviewed_accounts` 的 `historical_events` 可为空列表，表示
 只核实身份（mid、账号名、主页）、不断言任何关系的合作方，实时联动嘉宾据此登记；非空时每条
 事件仍须是观看回放且不得声称实时联动，且按 as_of 过滤；空事件记录自核实日期起才纳入（as_of 不早于 `verified_at` 日期，发布门不带 as_of 即当前日期），不回填更早的录播；自动标题前缀不等于结构化对方时记
 `talk_title_partners_mismatch`。前者在 producer、package auditor 与 upload 共用的候选标题门阻断，后者在 staging 与 prepared recovery 的候选门阻断。song 统一成精确目录式；
 talk 的 `max_length` 只量 `accepted_talk_title_prefix` 之后的正文，`min_length` 仍量整条；song 是固定目录式，
 仍按整条量同一对边界；两者整条都不得超过 `platform_max_length`，并验外层空白与括号/引号栈。长度判定只在
 `title_policy.publish_title_length_violations` 一处，其余消费者调 `talk_title_length_ok`。已发布标题不因
 口径变更重判。
- `assets/lidousha/manual_title_overrides.v1.json` 存正文，不存一条可免检的“最终发布标题”。
- 单个候选若只有**公共生成文案**中的逐字专名裁决，而没有整份字幕/说话人的完整人工复审，
 只能使用
 `assets/lidousha/candidate_public_text_surface_authorities/<candidate>.public-text-surface-authority.v1.json`。
 它必须绑定 candidate、exact selected interval、带 padding 的 clip-context source pieces、source
 SHA、clip-context SHA、原 selection hook、被替换的机器标题，以及用户只授权的 exact
 substitution；冻结标题只能是该机器标题的最小字节替换，不得记成整题 公开规则手定标题。
 authority 仅约束 selection hook/title/cover/publication 的生成公共词面，不得修改或暗示已复审
 subtitle/speaker，不得解除 publication registry hold，也不得授权上传。title、封面 rendered
 lines、publish draft 与 package/current audit 必须消费并重验同一 authority/consumption；任一
 source/context/surface/receipt 漂移即阻断。`AUTOSLICE_HUMAN_TRUTH_MODE=withheld` 时 loader、
 prompt、staging、fingerprint 都不得读取或泄露该 authority，非法 truth mode 则 fail closed。
- 手定标题的 source-fact 门发现事实错误时仍默认 fail closed。例外只能是
 `assets/lidousha/manual_title_repair_authorities/` 中的单 candidate authority：它必须同时
 绑定原 title/hook、阻断该次修复的 source-fact receipt SHA、精确修正后的 title/hook 与用户
 授权原话/时间；任一不符即继续阻断。消费 receipt 必须随 publish staging 和 source-fact
 receipt 落入产物，不能成为通配的 CPA 改标题权。
- CPA 只对人工标题提出了**未获授权的改写**时，可用
 `assets/lidousha/authorities/<candidate>.manual-title-keep-authority.v1.json` 做一次候选级
 KEEP adjudication。它必须封存完整 FAILED receipt、原 title/hook、最终字幕、当次裁决使用的
 clip-context prompt、scorecard、speaker/entity evidence、公开规则的原题批准与发布授权；消费后写
 `PASS_WITH_RECORDED_DISSENT`，保留模型异议而不重掷 provider。任一 current bytes/hash/surface
 漂移都继续阻断，不能把这条门当成“人工标题永远正确”。fresh ASR 重建出的 clip-context
 只作为 diagnostic 另记 SHA；它不得替换、伪装或否决已经封存并绑定原 FAILED receipt 的裁决
 prompt。
- `auto_123655_1613_1676` 的 operator exact title/source-fact projection 只可消费
 `assets/lidousha/authorities/auto_123655_1613_1676.operator-exact-title-source-fact-authority.v1.json`。
 它逐字绑定 公开规则的 Claude JSONL 身份、line、时间和原话，及 exact title；并重放当前 SRT、
 final-review、chat、boundary、source media、StoryContract/context/scorecard 与完整 FAILED
 source-fact receipt。它只产生 `OPERATOR_EXACT_TITLE_WITH_RECORDED_SOURCE_FACT_DISSENT`：
 CPA 已支持的 `final_selection_hook` 是唯一 final hook；公开规则只裁定 exact title，
 `provider_pass_claim=false`，完整 CPA FAILED/REPAIR 回执仍保留，绝不可写成 provider PASS。
 此 authority 不授权字幕、媒体、边界、封面或上传；任一候选/标题/sidecar/hash 漂移都必须在
 provider 或封面调用前阻断。
- 已完整人审字幕但 source-fact provider 只返回不可用形状时，只有 deploy-sealed
 `deterministic-text-narrowing.v1` 才可把候选的旧人工 title/hook 收窄为封存的唯一新 surface。
 authority 必须保存原 FAILED attempt、逐字渲染计划、字幕/entity/uniform-host/source 区间与
 公开规则/Pro 证据；runtime 重建 transcript/scorecard/entity，并从 Git/deploy-sealed 独立资产重放
 原裁决 prompt 后才可确定性消费，且不得再调 provider。fresh ASR context 只另记 diagnostic SHA，
 不进入裁决 identity。当前唯一 50-codepoint 标题例外也只删除该 candidate、该 exact title/hook/receipt 的
 `publish_title_length_out_of_bounds`；2026-10-31 起正文口径下该标题（45 字正文）已不触发该码，例外保留但不再必需；
 其他标题规则与其他候选仍按 `assets/lidousha/title_policy.json` 的长度边界 fail closed。
- 已发布 same-BV 的媒体恢复不得裸抄旧 record 的 `title`，也不得靠操作员逐条补几个可选
 evidence 参数。唯一入口是 deployable
 `assets/lidousha/recovery_publication_authority.v1.json`：它把 exact recovery 集合中的每个
 candidate 同时绑定到原 BVID/AID/CID、已验证 public receipt SHA 与标题模式。planner 必须
 用显式 asset SHA 一次解析**完整队列**，缺任一 candidate 即拒绝；生成的
 `recovery-same-bv-publication-authority.v1` 随 queue→spec→record→publish draft→review
 manifest→authorized manifest→repair plan 全链传递。`verified_public_exact` 逐字保留已
 合规的公开标题；`reviewer_manual_override` 则要求 registry 中的旧公开正文与现有 公开规则手定
 正文完全相等，再统一补当前频道前缀。历史 `authorized-upload-public-verify.v2` receipt
 保留作 registry 的生成/本地复核证据；production 只依赖受管部署的 hash-bound asset，不
 依赖默认不部署的 `reports/`。任一 asset、身份、模式、标题或 surface 漂移都阻断。
- 若 Creator/public 的 BVID/AID/CID/标题已一致，唯一问题是 exact section
 episode title 仍为历史旧值，可以生成明示披露该唯一差异的
 `recovery-publication-identity.v1 / VERIFIED_TITLE_AND_TARGET_IDENTITY`
 作为已发稿修复的身份/标题证据；它不冒充完整发布验收，也不发生写操作。
 `repair-plan` 仍须现场重验单 P 和 exact section 身份，并由 one-shot
 `SECTION_TITLE_SYNC` 在换片成功后闭环这个已披露差异。

## 歌切标题（铁律，维护者定）

- 格式固定（默认 profile 示例）：`【李豆沙】豆沙歌，《歌名》`。《歌名》前后**不加任何字**——禁止 `｜副标题`、hook 尾巴（"《宝贝》哄你睡觉"式）、"直播间唱"衬词。
- 《歌名》用边界/LRC 验证过的 canonical 歌名，不用 ASR 拼写。
- 主要强制层：
  1. profile 模板 schema 校验：`src/autoslice/channel_profile.py`（`song_plain_template` 必须恰为 `song_prefix + 《{song_title}》`，违规模板加载即报错）；
  2. 上述共享 publication choke point、package audit 与 uploader 复验。

## 谈话标题

- 普通生成读取完整最终 SRT，并在每次 title attempt 保存 `input_binding`，将候选比较绑定到
  candidate、字幕字节、标题输入、故事与研究适用输入。若返回比较表，必须恰好一个
  `SELECTED`，且与 JSON `title`、`editorial_choice.selected` 一致；不一致沿原有 bounded
  title retry 拒绝。完整请求与原始响应、原候选和原模型选择留在 `title_generation_attempts`；
  普通 consumer 重放原件 hash，并拒绝旧 candidate/SRT attempt 冒充当前输入。后续事实修复后的
  最终题另记 `title_selection`，不能把旧比较表冒称最终选择。输入绑定不证明编辑质量。

- SRT-scoped 普通 title attempt 在明确的非 secret provider/model/effort 身份下，先将完整
  request 与已收到的原始 response 保存到私有 `.normal-text-generations`，再走原 JSON
  解析、候选比较、bounded retry 与事实修复。按实际 prompt、attempt、provider 身份和
  SRT 字节回读，本地 canonical CPA 命令还绑定真实请求脚本字节；publish/record 保存
  失败或同输入再入不重复派发。完整但格式/策略拒绝的
  response 也保留并重新进入原拒绝/重试逻辑，不能把生成缓存当 review PASS。缺明确身份
  或无最终 SRT 时保留原调用行为；未完整返回的模糊网络失败不承诺 exactly-once。

- 权威：`assets/lidousha/title_style.md`（结构谱系、词库、违禁词）+ `assets/lidousha/title_policy.json`（违禁词/长度的确定性门，`title_policy.py` 加载）。
- 核心原则：标题呈现主播在具体事件中的真实表现，兼顾人物辨识与陌生读者理解；
- 自动标题除共享门外，还受违禁词与 source-fact 语义复审约束；selection hook 提供完整的选片
  语境和研究消费入口，不再要求标题逐字保留其第一分句或固定文字锚点。标题可选择后续反应/反转
  作为主钩子，但必须通过同一事件、说话人/关系与事实模态的 CPA 复审；失败可做有界重写。
  人工正文不自动重写，但结构/长度不合规仍 fail closed 并要求修正文档 authority。
- 普通 producer 若没有本片的 source-specific research projection，normal consumer 仍从已部署的
  profile `title_style`/`upload_tag_policy` 资产读取通用 `editorial-research-consumption.v1` 方法，
  并把既有 `record.selection_scorecard` 记录为其中 `candidate_projection.status=INAPPLICABLE` 的
  缺口说明；receipt 必须带 version、asset/source hash、适用范围和 `inapplicable_reason`。这表示
  本片候选研究层缺失，不表示通用标题/tag 方法不可用；不得把未部署 reports 当作输入。
- 普通标题在 `assets/lidousha/title_policy.json` 中的长度范围（上限只算正文、不含前缀）是共享发布边界，不是固定字数目标；三拍只是可选结构。normal consumer
  必须优先选当前最终字幕和同片语境真实兑现的一个清楚触发点或反应，只有在每一段都增加事实
  或笑点时才保留更长叙事，不得为了三拍完整或固定字数补写铺垫。
- 通用编辑方法的 receipt 必须投影既有 `research-source-consumption.v2` 与
  `research-editorial-applications.v1` 的路径、版本和 SHA，以及适用边界；它说明方法如何被
  消费，不把只读报告目录变成 production 输入。当前片没有 hash-bound source-specific
  application 时，`candidate_projection` 明确记 `INAPPLICABLE`。
- 自动生成优先一个中心梗，补充理解必需的语境/真实反应即可；三拍是可选结构，不是摘要
  检查清单。`build_automatic_talk_title_prompt` 与 `title_style.md` 同步表达这一取舍，不能
  把事实审查或字数合格当成标题风格已经被用户接受；不因此改动手定标题或绕过事实门。
- 自动标题还要先过中文通顺门：陌生读者单独阅读时，主语、指代、转折和引语边界必须成立，
  不能把几段各自真实的短引语用逗号/问号并排后让读者自行拼接语法。引号、问句和口语省略
  仍可按原话自然保留，也不强制书面语或三拍结构；`source_fact_review` 在事实均有来源但
  文案结构不通时应 REPAIR 连接/重排现有事实。该通顺门只由自动标题/自动编辑审查调用
  `review_and_repair_source_facts(..., enforce_automatic_title_style=True)` 时启用；baseline 或
  精确手定标题沿用 `False`/默认值，仍检查事实、模态、角色、条件和因果，但不因纯句法风格偏好
  改写手定文案。例：把“【李豆沙】玩自己的语音，怎么“我讨厌你”还
  “不许讨厌我”？”改为“【李豆沙】玩自己的语音：我讨厌你，但你不许讨厌我”。
- 以回看或评论旧素材的当前反应为主体时，标题要区分被观看的原片事件和本次主播的当前回应、立场、
  重新解释或结论：原片事件可作必要语境，但不能被写成当前新发生；一次清晰的当前反应或收口即可成为
  标题钩子，不要求原片 inset、多个画面或重复升级。完整、有来源的转述/叙事型故事若自身有具体落点，
  可以直接围绕被转述事件起标题，保留真实主语、过去时间或假设模态，不强求当前观看反应或现实现在发生。
  主语、时间和模态以来源事实为准，建议/假设/将来保持原模态；
  游戏/作品/虚构角色的情节、作品内关系或 CP 设想不自动证明主播/现实人物已经发生的经历或现实恋爱关系，
  确有来源的主播转述、当场 VTuber 互动、虚拟表演或 3D 动作仍可按实际语境描述，但游戏角色、CP 设想或
  虚拟身体动作不自动升级为主播/现实人物的现实经历、现实身体或恋爱事实。
- 朗读台词与主播自身反应须分别核对叙事主体。第一人称句或 uniform_host 显示样式
  不证明该想法属于主播；`source_fact_review` 联合审查邻近 cue 的角色指代与朗读/评论转换。
  标题借用作品角色的关系、对白或经历时，标题本身须保留理解必需的游戏/作品限定；
  钩子已经说明游戏、没有直接把主角写成主播，或写了“上帝视角”都不能代替这个限定。
  审查从陌生读者只见投稿标题的实际理解出发；单纯主播反应不机械补场景词。
  尚无完整画面归属接线时，不得把文字门通过宣称为自动视觉归属完成。
- profile 中即使某个 canonical entity 只有一个 confusable group，也必须进入 producer 与
  `term_authority` 的共享实体上下文；不得因默认过滤 singleton 而让 `南天` 一类已登记误听
  在 transcript、hook、source-fact 与标题之间互相自证。登记只提供待裁决的 canonical/
  surface 关系，仍须由音频/人工 authority 判定：`南町nightin` 等合法复合面保留，普通
  false-positive 不机械替换；无法裁决时应阻断而不是生成自洽的错误标题。
- 自动 talk 标题 prompt 必须从**完整最终 SRT**（不是 600 字节选）扫描 profile
  `important_content_ips`，以「内容提及的重要 IP」字段携带 canonical 名、命中次数与表面证据，
  publish draft/staging 同步保存该 signal。它只供选材：内容中心时自然使用，偶然一提时可省略；
  不加入 required entity、不机械改标题、不因标题未出现该 IP 而报错。歌切目录式标题不接此信号。
- selection hook 属于生成摘要而非源字幕。恢复源 hash 导致旧 session-relation authority
  暂不可用时，如果最终 CPA/词表链已经在整片字幕中稳定落下登记规范专名，hook 内对应的
  **未登记**误听面可继承该 expected-value 证据机械规范化；普通短语 false-positive 必须
  保留，两个已登记专名冲突仍交 CPA，不能借字幕中任意出现一次就互换。
- **受话人归属判项（F12，受骗片标题案纠错）**：source-fact 复审此前只验
  “这话说过没有”，不验“对谁说”，于是「李豆沙刚被劝别再受骗」这种把连线主持对上一位选手
  说的话安到主角头上的 hook 能整条通过。现在 `review_and_repair_source_facts` 额外接收一份
  **带说话人标签的最终转写**（`speaker-final.srt` 经 sha 绑定 + 与最终字幕逐条对齐才采用），判官必须对文案里每个「主角被 X / 主角对 X 说 Y」类归属断言
  产出 `SUPPORTED / WRONG_ADDRESSEE / UNVERIFIABLE`。缺该键即形状无效；
  `WRONG_ADDRESSEE` 与 `status=KEEP` 互斥（fail-closed 打回，判官必须给出去掉错归属的完整
  两份文案，走既有 REPAIR 复审环）；SUPPORTED/WRONG_ADDRESSEE 必须逐字引用
  `speaker_transcript:` 行。确定性反证：断言主语是主角（文案未点名连线）却只引用了**主角
  首次发言之前的连线台词**时，SUPPORTED 一律不成立。没有可信说话人标签（uniform_host 场、
  产物缺失或漂移）时只允许 `UNVERIFIABLE`，回执以
  `addressee_attribution_mode=unverifiable_no_speaker_transcript` 披露，**不拦发**。
  `SCHEMA_VERSION` 不变——它是已落盘回执的相等性锚。
- recovery publication authority 是“修媒体时固定原 BV 身份与复用哪种已审标题来源”，不是
  自动标题。两种模式都不调用标题 LLM，且仍须通过 StoryContract 与共享发布标题门；staging
  分别写 `recovery_verified_same_bv_public_title / RESOLVED_RECOVERY_PUBLIC` 或
  `reviewer_manual_override / RESOLVED_MANUAL`。
- `（）()/【】[]/《》/“”/‘’` 必须按栈正确成对；多余右符号、交叉闭合或缺右符号均记
  `unbalanced_title_marks`，并在任何封面调用前否决。

## 封面嵌字与标题的关系

- 封面文字按 [70-cover.md](70-cover.md) 的短梗字/歌切/显式全文合同选择；投稿标题与封面
 文案是不同字段。旧“封面必须等于完整标题去前缀”已被后来的短梗字要求取代，不能因
 投稿标题是 公开规则手定就恢复该旧默认。
