# 30 边界解析

## 本步要求

执行者先读本节：一条一行，括号里是编号，频道主原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 剪须连着画面，不许出现有声无字幕的片段（U258、U278）。
- 另见 20 步本步要求第 10 条（离题与答谢宜剪；U347、U352）

本文件是边界步骤的**分步权威**。

- 候选是内容锚点不是最终边界；最终起止由源语境证据 + 边界解析器决定（AGENTS.md 项目方向）。
- CURRENT 续审须将真实 `source_full_window` 审查通过普通 exact callback 的
  `source_boundary_review` 单独传入；旧字稿 audit 中的 `final_delivery` 审查只保留作历史，
  不能当作源录像证据。源区间与成片区间仍须通过同一严格换算和 endpoint 检查。
  原始完整源与已准备物理片段的时钟原点不同时，调用方核实际 piece provenance 后传入
  `source_boundary_timeline_offset_ms`：只将源见证的两个端点等量平移；补听、画面和当前
  字幕仍绑定物理片段时钟。不得手改原审查端点/hash，或分别指定两个端点改变区间长度。
- 普通 talk 的源语境文字准备沿用 [40-subtitle-text.md](40-subtitle-text.md) 的
  **BCUT 草稿 → CPA 完整文字校正 → 按疑点局部听证**。默认不得为扩窗自动增加整窗 AGY
  精听；显式 AGY 诊断与歌曲的独立 LRC 证明仍按各自契约执行。CPA 的完整编号文字回包
  由普通校正 parser 验证，时间轴由程序保留；漏行、重复编号或无效回包阻断，不把未审草稿
  或补填后的 provider 输出冒充已校正结果。此步只准备源语境，不授予最终字幕或边界 PASS。
- 媒体覆盖与转写覆盖分别核对。跨自然封口的 post-context 即使已有相邻录播媒体，也可能
  尚无转写；文字校正不能凭空产生该段草稿。复用已成功的前段 BCUT，只对尚未转写的
  相邻段取新草稿，保留每个父源、原始回执和实际时钟映射，再进入当前完整 source grid。
  stream-copy/concat 若归一化首包或带 keyframe pre-roll，必须以实际 PTS/解码映射校验；
  新派生媒体绑定自己的 SHA，不沿用原父源 SHA。名义录播 gap 不等于已证明的音视频 gap。
- 普通多 piece 的 padded 媒体必须逐段解码音频、按测得 piece 时长拼接，并保留视频 PTS，
  避免 AAC priming skip metadata 在 stream-copy concat 中丢失后产生整体偏移。
  `independent-decoded-audio-copyts.v1` 使用独立派生文件名，保留旧 padded 原件；
  旧版本 retained 多段媒体阻断接续，不能只改时钟标签或继承旧质量 PASS。
- `semantic_start/end` 对准真实语音起止读 `padded.fresh.srt`；候选 start 包含必要前置铺垫。
- 边界红旗 → quarantine（runner 规则），不许带伤交付。
- CPA 判官的 `context_expand_before/after_ms` 扩窗建议在本步消费（自动扩窗后重审）。
- CURRENT 字幕续接允许增大普通边界的后向搜索范围，但必须保留原内容锚点、交付下界、
  owner 集合及其有效范围，且实际取回的源媒体覆盖完整搜索范围和换题见证预留。新范围
  必须重新生成并校验 scope，再走正常源语义审查；旧字幕、源时钟和冻结合同保留为历史，
  旧边界 PASS 不覆盖新请求。不能缩小下界、改变 source clock/owner，或放宽 exact pin。
- 扩窗后的普通 CURRENT reader 可以消费既有 source-context executor 的独立 draft：必须
  绑定 job/result 的实际 SHA、同一候选、源文件 SHA 和 piece 起止时间。旧 source grid 和
  separation witness 保留为历史；新 draft 只补充源语境，不能取得最终字幕 authority 或
  继承旧边界 PASS。新完整 grid 必须进入真正的 source-full-window 审查，不能取了新媒体
  却继续只审旧短窗，也不能手改旧 witness 的 grid 来冒充扩窗验收。
- CURRENT 中经过正常 timing QA 的文字，可通过原始 resolver 输出的完整文件 SHA、
  action 的 before 区间、唯一 source cue、同一 cue_id 的最终 sanitized 区间与唯一当前
  projection row 做精确关联。读取完整源文本和当前 SRT，不拿 action 的截断文本当全文。
  关联只把当前文字作为提案送入新的源语义审查；重叠、近似时间或旧 ordinal 不足以认领。
  它不授予 CLEAN、不移动源语义终点，也不豁免已有的末句和交付覆盖检查。
- 若新的 source-full-window 审查把自然收尾推进到当前字幕末端之后，普通 resolver
  保留当前已修字幕和原投影，只从该真实源 grid 接入完整的后续 cue 作为草稿。
  接入必须绑定该审查的实际 grid、请求和推荐终点；跨过旧末端的未完整 cue 不得裁字拼接。
  新尾段记为 `SOURCE_EXTENSION_DRAFT / PENDING_FINAL_REVIEW`，源边界 PASS 不授予字幕
  交付权限；重剪后的完整当前字幕仍须走正常文字、音画和成片审查。
- 为保护开头音素而保留的 pre-roll 可以有声无字；若上一 cue 只因裁切重叠而露出
  `<=300ms` 的不可读字幕残片，保留音频但删除该闪字。该判断必须发生在最短可读时长
  延展之前；即使上游已把 cue 预裁到恰好从成片 `0ms` 开始，也按同一规则处理，不能把
  250ms 的上题尾巴延展成 1s 的醒目假开场。超过此阈值的实质内容不得靠这条规则吞掉。

## 四命题边界门

talk 成片的最终 end 必须同时成立：

1. 候选内容锚点全部覆盖，不能为求句尾提前删掉已选内容；
2. 句法完整，`cue end`、标点或静音都不能单独证明一句说完；
3. 故事/回答/包袱已经落地；
4. 结尾不吞下一话题：要么下一 cue 已被证明是下一条 SC、谢礼或另一话题，要么按下文
   [结尾候选比较](#结尾候选比较bnd-03)证明核心话题已说完、不吊胃口且结尾没有越过下一个
   新问题起点。两种证明都是 typed 回执，不能互相冒充。

笑点第一次出现不等于互动结束。后续观众反馈、主播接梗、二次回应、回扣和有意义的重复
仍属于同一互动，必须保留至自然收束；不能以“与标题关键词不直接相关”或“说过一遍”作为
提前结束的依据。看视频、念 SC 或读别人的话时，放完或念完之后主播对它的评价、联想、总结也是
她的二次回应，结尾收在这番回应（连同紧接着回扣它的一两句，她说的或视频讲解里接上它的都算）说完处；去看同一件事、
同一个梗的出处或后续仍是这段互动；之后视频讲到别的内容不算，不必等视频放完；转去不相干的视频、下一条 SC 或另一个问题才是新话题（11-10 851360：发布版收在她「千万里我追寻着你」的感慨
和讲解回扣它的「20多年跟着曹操…走过了坎坷曲折的道路」；12-05 试换 Neon 时三遍都收在感慨之前，这条把看视频时的二次回应写明，Sol 上同题复核）。普通新 talk 的最终有效内容须严格超过 60 秒；边界收紧后不足时不能放行，
也不能为了凑长度吞入下一话题（必切的片见下节[不足 60 秒的必切片](#不足-60-秒的必切片手推线)）。

selector 的相关语义证人只证明候选在进入边界步骤前已有自足故事承诺，不得把七维 metric
里的「喜剧/情绪落点」窄化成所有题材都必须有笑点。`self_contained>=3` 仍是硬门；
`comedic_payoff` 继续进入选片排序与回执诊断，但不参与边界 hard gate。边界 reviewer 自己的
四命题不能挽救一个 selector 已判断不自足的候选。

> **历史 gen1 兼容契约归档**：以下 `source-full-window` / `talk-boundary-endpoint-selection-contract.v3`（及后文 `talk-boundary-*` 双层边界回执）属第一代兼容契约；现行生产手推线第 1 步走 `src/autoslice/manual_lane/step_cut.py` 与 `trim.py`，背景总览见 [../history/gen1-legacy-contracts.md](../history/gen1-legacy-contracts.md)。

source-full-window 的 endpoint 选择使用
`talk-boundary-endpoint-selection-contract.v3`。reviewer 必须比较完整的
`recommendation_cue_indexes`，并逐项检查为上限之后保留的
`next_topic_witness_cue_indexes`，不能因为 selector 目标所承诺的内容已经讲完就立刻停在目标
cue。目标后若紧接同话题提问、回应或收尾互动，endpoint 必须推进到这段互动收束的完整 cue
（仍在推荐集合内、不越过下一个新问题起点）；不得把问句留在片尾或把回应切到片外。换题见证
不要求是推荐 cue 的紧邻下一句，只要它在 hash-bound 可见 cue 中位于 endpoint 之后、语义上
明确进入新 SC、谢礼、另一话题或直播阶段，并由 `evidence_cue_indexes` 实际引用即可。
`next_topic_separated` 必须如实：看不到 post-end 见证就是 false；这时能否结尾只由下节的
结尾候选比较决定，两者都不成立仍须 BLOCK。“进入尾声”等字面词只供 CPA 作上下文判断，
确定性代码不得靠关键词签发 PASS。契约版本进入 request SHA，因此旧 endpoint 语义回执不能在
v3 下静默重放（冻结 PASS 只能经既有 exact-interval 投影按旧换题见证路线复用）。

## 不足 60 秒的必切片（手推线）

60 秒这条线是频道定的，不是平台规则：2026-07-19 起 45 秒以下一律不做切片；2026-10-02
（回答一条只剩 13 秒的精简样片）只有 13 秒的片不需要太精简：要么不精简、按原来的长度发，要么在这个小切片里再加更多内容，让它超过 1 分钟；下限现在应当是 1 分钟，不再是 45 秒（SEL-07；代码 `manual_lane/gates.py` `CLIP_MIN_SECONDS`）

手推线第 1 步（`manual_lane/step_cut.py` `step1_boundary`，提示词 `assets/manual_lane/prompts/boundary.md`）：

- 第一问（`boundary.md`）只判完整故事，和原来一样看提议起止两边各 12 句的字幕，不提 60 秒；多给选片定下的关键句
  （候选的 `peaks`）。
- 最终采用切点是审查员接受或给出的有效修正切点，仅可为保留关键句（`peaks_kept`，见下条）而向两侧放宽。任何机械扩窗（保留关键句或短片扩展）若会把切点退回已被审查员 `REJECT` 的原提议，则绝不应用（短片扩展退回原被拒提议时保持扩展前故事边界并按短片流程处理，见下述 `boundary-extend`）。
- 被审查员判 `REJECT` 的原提议切点绝不原样采用：若答复给出正时长的有效修正起止则采用修正结果；否则在仍有未展示字幕的一侧或两侧严格扩窗，带否决理由（开头补前情、结尾移至允许窗口内完成的句尾或回退至上一完整句）重问一次（至多 `step_cut.BOUNDARY_MAX_RETRIES` 次）；若两侧均无更多可用字幕则跳过重问直接停步。预算用尽或无法扩窗仍无有效可采切点时停在第 1 步并记为 `BOUNDARY_NOT_ACCEPTED`；请求带 JSON 模式；读不成 JSON 对象的回包（引号没转义等）和不合格裁决（`verdict` 不在定义里，`step_cut._boundary_problem` 一处判定）一样不入缓存、当场重问（每次新 `reply_id` / 请求身份，记录 `.rejected-*`），至多 `CPA_TEXT_TRIES` 次，问满记 `CPA_CALL_FAILED`（这是该片自己的停步，不当作供应商故障：`outside_contract`，`auto_run.provider_failed` 不计）；每轮问满、跨 `auto_run.STUCK_AFTER` 轮仍如此则该片列为卡住，不再发请求。
- 关键句留在片内（四命题 1）。审查员的切点把关键句切到片外时，代码把切点放宽到包住它，记在
  `boundary/decision.json` 的 `peaks_kept`。11-25 826020：选片 209–257（92.8 秒）的落点「可以可以，当然可以啦」
  （257）被当成“选歌换题”切掉，只剩 50.75 秒，停在了这一步。
- 故事不到 60 秒时才问第二问（`boundary_extend.md`）：给故事前后各约 60 秒（至少各 12 句）的字幕，问紧挨着的两边有没有
  同一件事的真实互动（引出它的前因、追问、回应、回扣、接梗）；沉默、另一件事（新问题、新的游戏回合、另一条 SC、谢礼、
  选歌）不并，不凑时长。根对象合法但某一侧不是对象（非 `null`）时，仅记为该侧格式异常不并，不阻断短片流程。每一边要并，须给出新起止和新并进来那几句里把它和故事连起来的一句原话（`link`）；代码核对这句
  原话确实在新并的句子里、至少 4 个不同的字（笑声、语气词这类哪里都有的话不算），新起止落在给它看的字幕里并且是往外扩的（提示词另要求新起止落在句子边界）；
  有一样不满足，这一边不并。这道核对只保证一边最多并进给它看的那约 60 秒、并且摘得出一句实在的原话；“是不是同一件事”
  仍是模型的判断，答案原样记在 `decision.json` 的 `story`、`extend` 里备查。分两问是因为一问里同时说“不到 60 秒要扩”，回放里审查员把原本判为另一件事的内容也并了进来
  （11-23 429960 把它自己排除的游戏操作 163–171 拿回来，正好过 60 秒）。若扩展后的起止恰好退回已被 `REJECT` 的原提议，则不应用本次扩展，保留原故事边界继续按不足 60 秒处理。
- 仍不到 60 秒：普通候选判定不做（终态，`terminal.STOPS`）；必切候选（频道主标记或必切看点入座的，
  选片记录的 `seat_reason`）停在 `BOUNDARY_SHORT_QUEUED`，故事的起止写进 `boundary/decision.json` 的 `adopted` 与
  `short`，进合集队列。自动轮次不再重跑排队中的片，也不把它算作卡住。

合集队列（`manual_lane/short_queue.py`；discover 每轮最后对账本里的每一天做一次）：

- 当天选片已定局（账本里这天 COMPLETE 且 settled：录像都录完了，不是用 `--dates` 点名、录像还在长的那天），并且当天建过的片
  都定了边界（没有还没跑第 1 步的、没有停在 `BOUNDARY_NOT_ACCEPTED` 的、没有在等模型应答的；被人 hold 住的片不算）才成组，因为同一晚后面的片也可能短。
  已成组之后这天又补进录像、又出了同题材短片的，新片只和还没成组的短片一起算，不回到已做的合集。
- 只按本身是题材的必切看点分组（`core_draws.json` 里带 `compiles` 的看点，现在只有撒娇：撒娇和撒娇），必切入座的片按它入座时
  记下的必切看点（选片记录的 `must_cut`），频道主标记入座的片按标签现算（`core_draws.must_cut`），标签里有撒娇也一样算；组内按直播先后；按先后切成每条不超过 10 分钟的段落组，一组至少 2 段、
  合计严格超过 60 秒才做成合集。合集用同场主题合集的剪接（[20-selection](20-selection.md)「同场主题合集」，
  `discover._build_joined`）：段落就是各片第 1 步定下的故事，不再问模型，也不跑边界审查；题材是这个看点在频道资产
  `core_draws.json` 里的名字，片号是第一段的片号加 `_m`。成员片标 SUPERSEDED，指向合集。成员入座时各占过的席位不退回。
- 做不成的留在队列里，写进当天账本的 `short_queue`：`ALONE`（同题材当天只有这一段）、`TOO_SHORT`（合计不到 60 秒）、
  `NOT_A_THEME`（必切看点不是题材，如联动：它必切的条件是“她和同事之间出了事、她是当事人”，同一晚几段联动互动可以是
  吐槽队友、聊晚饭、互相告别，拼起来不是同一件事）、`NO_THEME`（只有频道主标记、标签里没有必切看点）；这几类都等人处理，
  `manual_lane status` 逐条列出。
- 依据：同场——合集的来由是“一场直播里零散的同主题片段”（U184），同场主题合集本身也不跨场；同题材——撒娇看点的定义
  （她撒娇、卖萌、求哄、黏着观众是主线）本身就是一个题材，撒娇合集的题材就是它；至少 2 段——一段就是这条短片本身；合计超过 60 秒、不超过
  10 分钟——就是一条片的时长线（`CLIP_MIN_SECONDS`、`CLIP_MAX_SECONDS`）；按直播先后——各段是各自完整的故事，
  按先后不会让后段的回扣跑到前段前面，和同场同话题归并一致。
- 不跨天成组：当天没有同题材的另一段，就留在队列里。跨天要多个录像目录一起剪接，也和切片讲究时效，最好在直播当天就出（2026-10-14）冲突，要不要跨天由频道主定。

## 结尾候选比较（BND-03）

这类情况不需要请示，故事更完整干净的直接占优；2026-10-21
话题还在延续时要分清楚：按当前结尾截止是不是好故事，继续延续会不会更好，这是需要比较的；如果还吊人胃口，继续延续到话题结束最好；通常把核心话题讲完就够了

“结尾后没有换题见证”不等于“不能结尾”。source-full-window reviewer 在推荐集合里找出句法
完整、核心话题（selection hook 的故事承诺）已说完的候选结尾，比较“截在这里是不是好故事”
与“延续到下一个候选是否更好”，并按以下判据选点：

- 核心话题已说完、没有悬念或没讲完的问答 → 可以作为结尾，不需要换话题见证；
- 还吊人胃口（问题问了没答、包袱没抖、故事讲到一半）→ 必须延续到话题结束，否则 BLOCK；
- 延续部分只是同话题的收束总结、感慨或落地 → 优先包含，选到总结末尾；
- 下一个新问题、新故事、新 SC 或谢礼开始的 cue 是自然换题点，结尾不能越过它。即使同属
  一个大话题（如都在聊学校），观众新提出、主播开始回答的另一个问题也算新问题。

结尾比较须提交完整结论、候选比较及下一问题的证据；未完成、吊胃口或越过下一问题均阻断。
旧形完整回包不产生比较证明，部分缺失不能放行；两种证明同时成立时以换题见证为准。

首轮 cap 未到 60 秒时，若 reviewer 引用了窗内开始、包含后更完整的同话题延续
（`same_topic_continues_after_target`，资格判定同下文有界重试），故事比较不放行，先走那一次
有界重试（BND-03：更完整的结尾占优）；到 60 秒 cap 后不再有重试，此时核心话题已说完且
不吊胃口的最佳窗内结尾直接放行，不因窗外仍有同话题内容而 BLOCK。比较只决定语义终点：
普通新 talk 有效时长须严格超过 60 秒、源覆盖与 witness reserve、owner set、时钟绑定、
endpoint binding 等检查一条不放宽。

普通 hash-bound 人工 end（`boundary_end_mode=semantic_lower_bound`，也包括未显式声明 mode
的普通 `given_end_ms`）只表示“人工已确认至少要保留到这里”的**下界**，不是可绕过语义门的
绝对截断点。它不得早于候选 `end_ms`，不得砍掉 content anchor，也不得覆盖一个更晚的语义
闭环建议。这里必须区分两种量：`semantic closure cue end` 是 reviewer 选择的句尾，
`delivery coverage lower bound` 是最终媒体至少覆盖到的位置。若 coverage lower bound
恰好落在该 closure cue 后固定 400ms 尾气内，可保留 reviewer 选择的 cue，并由
`adaptive_tail_cut` 生成尾气；不得为了满足媒体覆盖下界而吞进下一句。实际尾气若被下一
cue/VAD guard 钳到下界之前，仍以 `BOUNDARY_REQUIRED_OWNER_EXCLUDED` /
`BOUNDARY_DELIVERY_LOWER_BOUND_EXCLUDED` 阻断，不能靠理论 400ms 放行。

只有 candidate-bound、registry-SHA-bound 的 publication authority 明示
`boundary_end_mode=exact_source_pin` 时，`required_given_end_ms` 才是官方 source 时间轴上的
**精确最终媒体 end**，不是普通下界，也不签发语义 PASS。source-full-window reviewer 仍须使
上述四命题全部成立；由于 fresh ASR cue timing 可相对官方 source cue 漂移，exact scope 把
`[pin-400ms, pin]` 内的完整语义句尾、加上唯一**包含 pin 且越过 pin 不超过 600ms** 的收尾
cue（`pin_crossing_closure_cue`，AGY 合并收尾时的有界计时差）列为可选 recommendation，
禁止选择 pin 之后才开始的 cue，forward recommendation 固定为 0。resolver 必须 snap 到
reviewer 所选 fresh cue（跨界收尾时即该 cue 本身），再由 source pin 精确补足/钳短
disposable tail；最终媒体 end 必须等于 pin。落在 semantic closure 之后的
fresh-ASR 漂移 cue 不取得交付字幕所有权，下一话题仍只作 source witness；
`talk-boundary-final-endpoint-binding.v1` 同时绑定所选 closure cue 与 pin 后的 exact final
interval（跨界收尾时按 cue 含 pin 的确定性containment重算，不信任 review 自述）。
registry/candidate/mode/ms 任一不匹配、可选集合为空、reviewer 选择 pin 之后才开始的
cue、required owner 越过 pin、grid/index 漂移或最终
媒体不等于 pin，均 fail closed；不得把 exact pin 降级为普通下界，也不得用它绕过四命题。

自动选片的 `semantic_end_ms` 只是召回尾锚，不等于人工下界。没有 `given_end_ms` 时，
source-full-window CPA 可在最多 15 秒的 `semantic_tail_trim_cap_ms` 内向前回剪，但只能选
**最晚一个**同时满足四命题的 cue，并须显式确认 `content_anchor_covered=true`；后续 cue
必须能证明是新话题、未回答的新问题或不完整尾巴。manual lower bound、structured payoff、
required owner 与 exact pin 均不得被这条窄门跨过。唯一例外是 v2 reviewed baseline 的
终点帽：若去掉 structured-payoff **检测假设**后，按同一回剪帽计算出的交付下界以及
manual/required-owner 均不越过该终点，payoff 可钳制到 reviewed 终点并以
`structured_payoff_clamped_from_ms` 披露；回剪帽够不到、manual/owner 越界或没有 reviewed
终点帽时仍硬拦，普通首投的 payoff 保护不变。最终 scope 必须披露
`recommendation_backward_ms`，resolver 复算同一 SHA 后才可采用；final-delivery 层仍只审
实际成片最后 cue，不能在成片落地后凭文本结论偷偷再剪。

因用户只报告 1–2 个抽样问题而触发 same-BV **整片重跑**时，旧公开成片的 endpoint
不得被自动升级成 `exact_source_pin`。除非 维护者 明确说已逐帧/逐句审过该候选的精确终点，
旧公开 endpoint 只能登记为 `published_recall_anchor`，由 source-full-window 语义评审在
前 15 秒至后 repair cap 的范围内重新寻找完整 payoff/闭环；它不是人工下界，也不是精确
终点。只报告字幕、标题或封面问题不构成精确终点授权。若旧 endpoint 已落入未完成尾句或
下一话题，CPA 必须在有界窗口内回剪到当前故事最后一个四命题均成立的 cue；若它早于更晚的
structured payoff，则必须保留 payoff 并重审，不能用旧公开时长反向截断故事。

source review、resolver 与有界 retry 必须共同消费并逐字段、逐 SHA 绑定同一份
`talk-boundary-search-scope.v1`，禁止各自从旧 candidate end 重新推导 cap。scope 按
`boundary_end_mode` 分成两种，不能混用：

- `semantic_lower_bound`：人工下界与已确认 payoff 约束搜索，required owner 约束交付，
  搜索仍受同一绝对 ceiling 限制；纯静音尾垫只可桥接已证实的有界空隙。
- `published_recall_anchor`：旧公开终点只定位搜索，不成为交付下界或人工精确终点；
  回剪和必要 owner/payoff 仍按上文规则。
- `exact_source_pin`：`semantic_search_origin_ms=delivery_lower_bound_ms=pin`，
  `minimum_recommended_end_ms=pin-400ms`、`max_recommended_end_ms=pin`、
  `max_forward_ms=0`。reviewer 在该 400ms 窗内选择完整 closure；当 fresh-ASR 收尾 cue
  合并跨过 pin 时（官方 cue 与 AGY 计时源不同），唯一包含 pin 的那个 cue 若越过 pin 不超过
  600ms（`pin_crossing_closure_cue`），可作为语义收束证人被推荐，其生效推荐 end 记为 pin
  本身，最终媒体仍精确截止在 pin。越界超过 600ms、pin 之后才开始的 cue、required
  owner 越过 pin 都阻断。两类放宽都必须在 review 与 resolver 两侧由同一
  确定性函数重算并在 `recommendation_relaxations` 里留证；
- retry 的 source full window 至少覆盖
  `max_recommended_end_ms + witness_reserve_ms`，再按 piece 映射回绝对 source 时间。reserve
  只供 reviewer 观察终点后的下一话题，不能扩大合法推荐 endpoint。

scope 缺失、SHA 漂移、resolver 重算不一致、source window 没覆盖 reserve，或 owner 下界已经
越过绝对 ceiling，都必须 fail closed；不得用旧的 `semantic_target + 60s` 或
`candidate end + 90s` 近似替代。

structured chat payoff 按 owner scope 分类后冻结：普通候选只用仍属故事的有效值，
跨原尾锚的 read 仍受保护；已审 baseline、exact interval 或 exact pin 只把观测值作为
既有终点钳制的假设，不能越过人工/已审终点。reviewer 和 producer 共用冻结值，
重试按各次尝试留证，旧合同沿用其已绑定值。

调用 source reviewer 前必须先落
`talk-boundary-source-context-coverage.v1`，逐字绑定 scope SHA、实际/必需 local source
context end 与 deficit。覆盖不足时**不得调用 LLM 自证**，而是返回 typed
`retry_scope=source_witness_reserve` /
`BOUNDARY_SOURCE_WITNESS_RESERVE_INCOMPLETE`；runner 只允许一次 fresh source
重物化，endpoint cap 仍从当前 30 秒最多扩到 60 秒，并重新转录、重新生成 request/grid、
重新审查。首轮 piece post-context（PIECE_POST_MS=78s，人工下界超出 semantic end 的部分
逐候选加到 post pad 上）必须覆盖常见情况（origin=semantic end）下那一次 60 秒有界重试的需求：
重试 cap(60s)+reserve(15s)+固定 headroom(3s)。这样首轮一次通过，重试也不必放宽窗口，
同一 padded 续用首轮文字检查点、只按 60 秒 cap 重做边界；放宽后的新 padded 永远续不上
首轮检查点（行政 2026-10-21 方案 A）。短窗不省钱——它换来整窗重转录的 retry。未知 retry scope、scope 无效、源字节不足、已在 60 秒仍失败或第二次失败均终止，
不得空转、滚动 cap 或扩大到 120 秒。`recommended_end_cue_index=null` 应记
`BOUNDARY_RECOMMENDATION_MISSING`，不能冒充“给了一个越界推荐”。

source truth 的**修字作用域**与**边界所有权作用域**必须分开。所有命中 padded source
context 的 active truth 仍须正确应用。candidate recall/semantic start 与字幕 cue 起点允许
最多 500ms 的有界开场时间抖动，因此 immutable story scope 的 start 为
`max(padded_start, semantic_start_ms-500ms)`，end 仍为
`max(semantic_end_ms, given_end_ms)`；只有 source interval 完整落入这个 scope 的
`required=true` truth 才可取得 owner，并可把最终 start 拉回该完整 cue。普通
`story_content` truth 若完全位于更早 lead 或 post context，仍须修字和留证但不拥有本片
边界；开场跨界超过 500ms、任何尾部跨界或其他 scope straddle 都 fail closed，不能一半当
正文、一半当 context。经证据确认的下一话题文本可显式标为
`boundary_role=next_topic_witness`：它仍是
padded context 中必须正确落字的真值，可帮助证明换题，但不能把当前故事终点向后拖进下一条
SC，也不取得最终字幕 owner；与故事 scope 有任何重叠都 fail closed。

所有 talk 包——包括带人工 end 的恢复包——都必须通过**两层不同作用域的语义回执**，同时
通过确定性 cue/syntax 门与上述四命题。两层不能互相冒充，也不能把第一层的 cue ordinal
平移后当成最终成片证据。

1. `review_scope=source_full_window` 在 resolver 前运行。它消费当时完整的 source full-window
   cue grid，向推荐 endpoint 之后保留下一话题 cue，供 reviewer 直接证明
   `next_topic_separated`。request 与完整非空 cue grid 各自 hash-bound；resolver 只消费这份
   回执，并在 snap 后用 `talk-boundary-final-endpoint-binding.v1` 绑定 source 坐标中的推荐
   cue/ms、实际 `[final_start_ms, final_end_ms)`、closure 文本与 grid SHA。
2. resolver、裁切和 `_materialize_final_recut` 完成后，必须从**包内精确最终 SRT**重新解析
   delivery-local cue grid，再运行 `review_scope=final_delivery`。这一层必须按当前最终字幕
   重新判断 syntax/story，并把推荐 endpoint 绑定到 delivery 坐标（`final_start_ms=0`、
   `final_end_ms=成片内容时长`）的唯一最后 closure cue；它不能复用 source ordinal、request
   或 grid hash。

current-text continuation 还必须把 physical `closure_not_final_subtitle` 比较到经
`delivery-to-source-timeline-projection.v1` 按相同 source 起止毫秒唯一绑定的当前末 cue；缺失、
歧义、时序或文本 SHA 漂移均 fail closed。该 delivery 文本绑定不改写 source witness 的
`closure_sentence`/semantic endpoint，也不替代之后对精确最终 SRT 的 exact review。

final-delivery SRT 已经裁掉终点后的 cue，因此它只能通过 PASS 的
`talk-boundary-source-separation-witness.v1` 继承命题四的证明。该
witness 必须绑定 source review 的规范 SHA、request SHA、source cue-grid SHA、推荐 end 及
实际 source final interval；它不替代对最终 SRT 的 syntax/story 重审。witness 原样携带
source 所得的证明种类：换题见证保持旧形（无 `ending_proof_kind`），可让 delivery 最后一条
cue 证明 `next_topic_separated`；故事比较只追加 `ending_proof_kind=story_complete_ending`
与比较回执 SHA，此时 delivery reviewer 不得声称换题，而须按最终字幕重判
syntax/story/`core_topic_complete`/`leaves_audience_hanging` 并选最后一条 cue。种类必须由
`source_ending_proof_kind` 从 source review 重算一致，包审计逐项复核。source review 两种
证明都不成立、source interval 漂移、最终 reviewer 未选择 delivery 最后一条 cue，或任一
绑定不一致都拒发。

current continuation 可以把历史正常稿及其审查作为源时间坐标证据：若当前稿已发生
普通 typed 修复，必须从历史 SRT 实际字节逐笔重放已有修复链，重算每一步输入／输出
SHA 并验证全部 cue 时间不变。缺稿、链断裂、文字或时间漂移均拒绝恢复；旧审查的
PASS/BLOCK 不改写。坐标复用不代表当前文字或源边界通过，仍要完成当前普通审查。

current continuation 的 source-full-window 审查还要读到当前稿的文字变化：仅按投影后
完全相同的源起止时间、唯一源 cue 绑定，向 CPA 并列提供旧听写和当前文字。原源 cue/grid
不改写；当前稿作为待审文字证据进入 request SHA，不继承 CLEAN，也不自动签发句法 PASS。
无法唯一匹配的 current cue 不取得源证据资格。这样源换题见证继续完整保留，已做的字幕修复
也不会因 reviewer 只看到旧听写乱码而丢失；之后仍须审精确最终 SRT。

source 与 final-delivery reviewer 属于同一 CPA 模型族，因此连续调用的 PASS/BLOCK 不是两张
独立票。若 delivery-local reviewer 已完成重审却否定收束，而 source review 为 PASS，只有在
`correlated-source-boundary-projection.v1` 证明 source/delivery 的最终 interval、closure 文本
SHA、source review/request/grid SHA 全部一致，delivery 仍推荐唯一最后 cue、内容锚点已覆盖且
没有同话题继续/需要更多上下文时，才按信息更完整的 source PASS 确定性收敛。投影只沿用 source
所得的证明种类：故事比较的 source 投影为故事比较的 delivery 回执（`next_topic_separated`
保持 false）。无论 source 使用哪种证明，delivery 明说吊胃口、核心话题未说完或越过新问题
时都不投影；包验证器也保留这些否定结果。任一字幕字节、
终点或上下文状态变化都不能投影，仍按 delivery BLOCK 拒发。

两层回执的 cue grid 与坐标系本来就不同，**不得要求两层 cue-grid SHA 相等**。应分别验证：
`boundary_audit.boundary_semantic_review` 是 `source_full_window`，而
`boundary_audit.final_delivery_boundary_semantic_review` 与 StoryContract 中的
`boundary_semantic_review` 是同一份 `final_delivery` 回执。source grid、snap 或 interval
变化会使 source 回执及其下游 witness 失效；materialize 后 SRT 的任何字节/cue 变化会使
final-delivery 回执与 exact-final 放行回执失效，均须从相应层重新评审，不能只重绑 hash。

唯一窄例外是频道主优化①边界重放 + wsl 重产 BLOCK 实证所批准的
`talk-boundary-frozen-receipt-ref.v1`。该引用只能随
`subtitle_redelivery_baseline` 出现在 redelivery spec；loader 必须先核对 pristine
`record.json` 原始字节 SHA、candidate、冻结 source/final 两份 PASS 及其 source witness
互绑、两层 request/grid/scope/endpoint binding。request/grid 完全相等时可作普通精确缓存；
若 source fresh-ASR grid 漂移，则只有 v2 `exact_interval_replay=true`，且当前 baseline
原始字节 SHA、单一源录像 basename/SHA、绝对 source interval、selection hook/scorecard、
冻结终端 closure 文本/毫秒及最终 transcript/grid 全部与 pristine record 一致时，才可把
历史 PASS **verdict** 投影到当前 request。当前 grid 上的 recommendation/evidence ordinal、
scope 与 closure 仍须唯一通过现有确定性校验。source 层另允许一个更窄的 fresh-ASR owner
单调放宽：仅限普通 `semantic_lower_bound`、没有 manual/given-end、published recall 或
structured payoff，冻结 `delivery_lower_bound_ms` 确由旧 `required_owner_end_ms` 形成，
当前 owner 缺失或更早，并且变化只表现为 delivery/minimum floor 向前、backward allowance
按同一毫秒差扩大；scope 其余字段必须逐项相等，双方 scope 都须通过 canonical 重建校验，
不能只信自声明哈希。冻结 owner contract 还必须来自 record 的
`artifact_hashes.chat_authority_audit_sha256` 逐字节绑定文件；当前 contract 由本轮 owner freeze
现场传入。两份 contract 都须通过 schema/contract hash 校验、candidate owner-eligibility scope
相同、`deterministic_owner_set_sha256` 相同，且差集 owner kind 只能来自已列举的 per-attempt
story/chat ASR 类型；任何 `source_subtitle_truth` 消失都拒绝。该例外不回填历史 owner，最终
closure 仍须在当前 grid 唯一命中；新/更晚 owner、人工下界或任一无关 scope 漂移一律 fresh。
final-delivery 层不使用该放宽，scope 仍须精确相等。生成的是带
`frozen_decision_binding` 的 current-bound derived receipt，不冒充旧 LLM 审过当前 request。
final-delivery 层还必须逐原始字节命中冻结 `artifact_hashes.subtitle_sha256`，并保持 source
witness 的推荐 end/最终 interval 不漂。两层均在 `boundary_receipt_replay` 披露 frozen/current
request 与 grid SHA、record 路径/SHA、`llm_call_skipped=true`。任一字段、文件字节、终端
closure 或最终 SRT 不符即丢弃冻结件，走原 fresh reviewer；无 baseline/无引用的普通新产
不得读取该路径，行为与本例外上线前完全相同。

若 exact-final 的 CPA 在 AGY 无有效听音（`UNCERTAIN`）时仅靠文字闭集提出修改，普通 cue
仍按 CPA 结果处理；但它不得把已由 PASS 的 final-delivery 回执及 source-separation witness
共同绑定的最后 closure cue 改成新的文本。此时 `terminal-closure-mutation-guard.v1` 以
`BOUNDARY_SEMANTIC_INVARIANT` 保留 CURRENT 并披露提案，避免文字推断把完整收束改成残句后
形成确定性重试死循环。AGY 有效听音后由 CPA 作出的声学裁决不受这条保护影响，改字后仍须
重新通过 final-delivery 语义闭环。

两层 reviewer 的 `evidence_cue_indexes` 都必须是各自 hash-bound request 中实际展示的
`cues` 的非空子集；引用未展示行报 `BOUNDARY_EVIDENCE_CUES_INVALID`。source reviewer 声明
`next_topic_separated=true` 时，至少一条 evidence cue 必须在推荐 endpoint **之后**，否则报
`BOUNDARY_NEXT_TOPIC_WITNESS_MISSING`；final-delivery reviewer 仅在上述换题种类的 source
witness 完整 PASS 且推荐 delivery 最后一条 cue 时可没有片内 post-end cue。候选的 hash-bound
`clip_context_prompt` 按 [40-subtitle-text.md](40-subtitle-text.md) 的完整 18,000 字预算原样
展示，不能先截成 12,000 字；超预算或可见 cue 窗超限均 fail closed。

每一层 semantic PASS 都只对它实际推荐的 endpoint 有效，并各自需要 PASS 的
`talk-boundary-final-endpoint-binding.v1`。若 snap、repair 或 materialize 改变该层 endpoint，
旧 PASS 不能沿用；只能在原有 cap 内有界重审/重试，仍不一致则以
`BOUNDARY_SEMANTIC_ENDPOINT_CUE_MISMATCH` /
`BOUNDARY_SEMANTIC_ENDPOINT_MS_MISMATCH` 阻断。正常首轮 cap 为 30 秒；只有有界重试才可把
同一 spec 的 cap 提升到 60 秒，不能另开无上限扩窗。有界重试资格只看证据、不看措辞：
source reviewer 在推荐端点（窗内有效推荐，否则为目标）之后引用了窗内开始的同话题继续，且窗内
没有被证明的换题点时，不论 `story_closed` 写成 true 还是 false，都按
`retry_scope=same_topic_continues` 进入这一次有界重试；窗内推荐 cue 保持 BLOCK、不是 PASS 端点，
窗内已证明换题则按原路径判定。60 秒时既无换题见证、结尾候选比较也不成立（吊胃口、核心话题
未说完、越过新问题或回包不全）照旧 BLOCK；比较成立则按上文直接放行。

## 冻结的 required owner

只有完整落在上述 immutable story scope 的 `required=true` 字幕源真值，以及具备相应 typed
ownership contract 且同样完整落在该 scope 的已应用 story/chat 修复，才可在定边界前冻结进
`frozen-boundary-owner-contract.v1`，逐项绑定
`owner_kind + owner_id + local_windows + owner_scope_sha256`。已审 baseline 是最终字幕文字
恢复/验活权威，不是内容选择权威，绝不能因旧稿起止区间而取得 boundary owner、强迫新切点
保留旧尾巴。`required:false` source truth 只是 best-effort，partial/proxy chat support、
context-only verdict 与被拒 proposal 都不得取得 ownership；
其中整句 `exact_read` 还必须由 whole-line gate 明示 `owner_eligible=true`，缺失/False 即
拒绝。sender/gift/coreference/entity 等窄槽修复不借用该整句字段，而按各自 slot-scoped typed
contract 冻结。最终 boundary audit 必须原样携带同一 owner 列表，且每个窗口完全落在最终
`[start,end)` 内。

首轮还必须冻结 `owner_eligibility_scope`、`owner_set_sha256`、
`deterministic_owner_set_sha256` 与整个 `contract_sha256`。有界 source-witness retry 只能
扩大观察用 post-context，必须把首轮 token 原样带入并重新计算。跨尝试绑定的是**确定性
部分**：`owner_eligibility_scope.scope_sha256` 与 committed-truth owner 子集
（`source_subtitle_truth`，其身份与窗口只由 ledger 区间和 immutable scope 决定）；任一漂移
即报 `BOUNDARY_RETRY_OWNER_SET_DRIFT`，不得让扩窗后出现的相邻候选 truth/SC 反向加入
本片故事。story-chat 类 owner（exact_read/sender/gift/coreference/entity）由每次尝试的
fresh ASR 匹配派生，毫秒几何甚至行成员在重转录后合法抖动，因此**按尝试各自冻结、各自
足额执行**，不参与跨尝试哈希；retry 回执必须披露
`asr_derived_owner_binding=per_attempt` 与两轮各自的 owner_set 哈希。空 owner 集
（全新场次、无 ledger 真值、无已应用 story-chat 决定）是合法冻结结果，交付层按无 owner
下界处理，不得崩溃。

旧候选边界若排除了 required owner，唯一合法结果是扩展边界、重新通过语义闭环和确定性门，
或以 `BOUNDARY_REQUIRED_OWNER_EXCLUDED` 阻断；不得把该 owner 在裁切后降级成
`NOT_REQUIRED`、`OUTSIDE_DELIVERY` 或普通 superseded 项。边界扩展仍受原语义 search origin
和当前 spec 的 repair cap 约束；owner 下界本身不是把故事无限延长的授权，cap 内找不到干净
闭环就拒发。最终 audit 还必须分别记录并通过
`required_boundary_owner_verification` 与 `delivery_coverage_verification`；前者证明每个
owner window 在成片内，后者证明最终媒体 end 没有落在人工/结构化/owner 共同下界之前。

VAD 只描述物理连续性：通过 source/语义闭环后，“切点后仍有人声”只记非语义告警，
不得触发一直延到下一静音/下一 cue 的盲扩展；句法硬尾（如“因为”“跟第……”）仍阻断。

选择 scorecard 与边界 reviewer 当前都来自同一 CPA 默认模型族（gpt-6.2-sol），必须共享同一
`independence_group`，只算一个相关语义证人；“分开调用”不等于两票。

## Prepared recut 的源边界原点（2026-10-17）

恢复普通 prepared 审查时，先沿现有 media/source-chain 校验器验证实际 recut、padded、source pieces、原录制及其 provenance/hash；从已绑定的 final_recut interval 派生原点，并与原 source boundary endpoint 完整匹配。只将该原点传给 `source_boundary_timeline_offset_ms`，源边界两端同加一次；实际 recut 声学请求继续使用其自身时钟，不加片头或再次平移。未知来源、缺 provenance、源SHA/endpoint漂移继续BLOCK；时长相等不是来源证明。校验结果按 SOURCE_CLOCK_ONLY 保存，不给内容或发布PASS。
