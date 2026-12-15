历史内容见 `git log -p -- docs/pipeline/41-semantic-repair.md`。

> **公开版使用提示**　本页也记录维护和历史流程。以下文件未随公开版提供，相关命令仅供参考。
> `gemini_web_subscription.py`、`media_copy_provenance.py`

# 41 语义修复引擎（[40-subtitle-text.md](40-subtitle-text.md) 的核心子权威）

## 本步要求

执行者先读本节：一条一行，括号里是编号，频道主原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 疑点：任一可信来源（识别、听写、历史、往期成片与专名表、弹幕、整片审读、说话人矛盾）给出与现稿不同、可能影响意思且排除不了的读法，就是疑点（U57）。
2. 能维持现稿的只有频道主亲听，或两家以上独立听音来源一致（同厂家算一家；听写用 Hydrogen，U595；难句升级须抵费，U122、U306、U382、U389），其余只能提出疑点（QA-02、U59）。
3. 定字交 CPA 按全片上下文取最可能的读法，不默认留现稿（U108）。
4. 上下文也定不了、且影响意思，才拦（U58）。
5. 终审逐疑点并行收口，改字后只重审受影响的疑点（H29、QA-13）。
6. 终态四选一：保留现稿、采用候选、按语境拟合、定不下（H31）。
7. 证据按整场时间线找；存储的切分（分段、分块、缓存）不是查找边界（U255）。
8. 有听音证据且读法通顺即定，不另加开强模型做多遍盲听；复审改判同此（U698）。
9. 推翻已定的读法，须指出它在语境上错在哪；多一家识别结果一致不够（U700）。
- 另见 README 总则第 9 条（CPA 是代理；U44）
- 另见 40 步本步要求第 3、4、6、7、14、15、16、17、18 条（念读先查原文、念读逐字照抄、直播互动属语义、的地得语气词不纠、说话人只分两类、说话人定人依据、说话人能力须泛化、频道主标注为真值、副句与非人声不出字幕；U644、U229、U54、U459、H7）
- 另见 90 步本步要求第 1 条（疑点全解才发；B2、GOAL-03、SUB-18）

## 终审字幕之后的人设事实审核

`extract_persona_facts.py` 的终审字幕抽取与确定性筛选只产生提案和批量摘要；纠错记录只产生
有方向的源区间观察，不产生事实或通用别名。`persona_facts` 是只追加台账：状态改变追加修订，
旧修订和 suppression 列表必须保留原样前缀。任何进入 ACCEPTED 的决定只认频道主的
`HumanAuthorityEvidence`（原 thread/message id、时间戳、原始消息 SHA256、完整原话）。
行政准备摘要、转录原始回复；机器与行政不得代替频道主作出接受决定。

普通离线入口为 `scripts/apply_persona_review.py prepare --ledger ... --profile-id ...
--extraction-receipt ... --output-dir <新目录> --recorded-at <UTC>`，它输出绑定台账和抽取回执
SHA 的 `batch.json`、保留原提案编号的 `review-summary.md`，不写资产。将该页交频道主后，
保留原始回复 UTF-8 字节（含末尾换行）以及与之 SHA/全文严格相符的 authority JSON，运行
`apply_persona_review.py review --ledger ... --profile-id ... --batch-dir ... --authority ...
--raw-message ...`；默认只预览，确认转录与原话一致后加 `--apply` 追加写入。
操作者负责核原始消息确由频道主回复本批摘要；JSON 中自报频道主不能证明账号身份。
批次、摘要或台账发生变化就重出批次，不将旧回复自动用于新提案。

回复第一行支持 `全收`、`收除第 2、3 条`、`拒 2、3`、`缓 2`。全收只接受可审核项；
收除的项记 DEFERRED，其余接受；拒默认 `EVIDENCE_ONLY`，未点名项保持提案状态。
可另起一行 `改写 1：新的一句表述`（仅限被接受项），或
`rejection_scope 2：CLAIM|CLAIM_UNLESS_HUMAN_EVIDENCE|EVIDENCE_ONLY`（实际填写一个值，
仅限被拒项）。无效编号、含混语句、缺人工证据、非频道主来源的改写行均拒绝；把机器事实改写成“身份/形象”的行同样拒绝。
机器来源事实、人工或迁移来源的身份外形/编辑规则继续由 `persona_facts.py` 的类型和状态机约束。

接受事实不会立即改变标题、封面使用的 `persona.md`。它只由
`render_persona_projection(..., consumer="TITLE_COVER")` 派生，显式
`scripts/promote_persona_projection.py --profile-id ... --inflight-inventory ...` 默认 dry-run，
显示代码派生的绑定面、当前/目标 SHA、在途回执和阻塞。实际提升遵循
[80 的资产写入规则](80-package-delivery.md#资产写入先查绑定面)，不得直接手改投影。

## 字幕可接受判定顺序（频道主定稿）

依据 [PROCEDURE-FINAL](../consultations/2026-10-21-subtitle-acceptability/PROCEDURE-FINAL.md)
及 SUB-18/19/20/21/22；参数、C 档写法、披露面和无来源专名规则只读
`assets/lidousha/subtitle_acceptability_policy.v1.json`，由 `text/subtitle_acceptability_policy` 验证。
依次判定：清楚原音按原话（A，至少两路独立宽窗相符且无语境/refrain 冲突）；听不清但宽窗、
词时间、refrain、后文重述、整场/场次语境、词表或音素能定下读法，先在 B 档收口；这些证据
仍定不下，才比较候选的含义。C 尽量保留原文，只改到通顺；缩掉部分须完全听不清，留下的话与
交际作用不能说错。D 仅限写出的否定、指代、对象或立场会错且语境不能定下，拦下不发。
检验的是“写出来的话”有没有主张错误意思，不是少了多少字；物品/地点、句法角色/是不是词、
人设相关动作也属含义特征（定稿“案例核对后的补充”）。清楚的语气词、口吃、改口属于 A，不能以 C 润色。

人名用字或是否人名先查本片/整场/场次/词表；有来源按来源，无来源遵 保留现稿，给出最好的猜测，只记内部，不造名、不进 D。嘉宾专称来自场次，不入主播词表；本任务不搜网或分人。
同音写法由手动线已有字幕代理或复审按知识图/写法表及出处、念读原文、全片语境定，不等音频。

`UNRESOLVED_BY_AUDIO`、“无法依听音确定”等仅供内部审计；`text/audience_text` 在字幕、标题、封面、简介写出/渲染时拒绝此类披露，保留清楚说出的“听不清”等原话。字幕上这道检查（`assert_subtitle_cues`）在三处各跑：第 3 步写 `subs/final.srt` 时（拒绝则不写文件，步骤停）、第 5 步烧录入口、第 8 步打包前（`package_guards.check`）；整句只是一对括号里的注释（「（笑）」「（嘟囔）」）也拒绝，括号外有她说的话的行、她亲口说的「我听不清」不拒。

听音记号不上字幕：「（?）」（拿不准的词）、「【唱】」类角括号注两种，只在 `text/listen_marks` 定义一次，字幕上一律拒绝。听音读法变成字幕文字的每个入口（`manual_lane/listen_mark_entry`）先把记号连括号去掉（观众在弹幕里自己写的空括号「（）」不是听音记号，念弹幕照弹幕抄，不去不拒）：第 3 步写字幕前、第 9 步复审改字（`settle_review`）、导入稿；带「（?）」的词没有定下，该句按定不下且影响意思 hold，复审改字带「（?）」不采用，导入稿带「（?）」或原样导入带任何记号拒收。

### 终审无修改停轮的统一终裁（2026-10-21）

频道要求与日期：

- 字幕可接受标准定稿（2026-10-21，[PROCEDURE-FINAL](../consultations/2026-10-21-subtitle-acceptability/PROCEDURE-FINAL.md)）：B 档＝证据能定下读法就写概率最高的读法；C 档＝实在听不清、差异不影响意思时尽可能保留原文改通顺；只有 D 档拦下。
- SUB-18，2026-10-21：自相矛盾的证人只能提示可能有疑点（这里可能存在听不清的地方），不能让疑点继续成立，疑点的解决不靠这个证人；补听三次之后仍然可以继续听，条件是拿出更强的证据说明确有必要听，且再听的预期价值更高
- 2026-10-21：材料穷尽后不一定非得选一个，选项里可以增加，按语境拟合
- 2026-10-21：真正听不清、并且会让立场出错的，拦下不发；这样的情况估计极少，多数都能依整篇语境推断出来
- 2026-10-21：要解决模型回复格式不对的问题：现在的模型都能直接回复 JSON，勾选对应选项或填上对应字段即可
- 2026-10-22：一边生成的内容与另一边的检查规则对不上，这个问题已经反复出现无数次，必须抽象修复。
- COST-03，2026-10-16：以后如果还出现这种情况，订阅额度优先给研究（生产走API回退，费用与分层仍按需求文档COST-03及现有路线）。

零修改停轮保存并核验 `EXACT_FINAL_NO_MODIFICATION_STOP` proof 与本题通道材料；旧 proof 不冒充新目标级准入。
不把在途/失败当OBSERVED，
不清UNKNOWN或撤销原费用/占用。原planner的全音频穷尽proof继续按自身合同重验。

只调用现有 `semantic_terminal_adjudication.terminal_prompt/validate_terminal_answer/keep_from_terminal`，
缺通道时先由原听音 owner 补缺，终裁本身不规划补听；CURRENT / PROPOSED / CONTEXT_FIT / UNRESOLVABLE选项仍读策略表。
CURRENT与文字未变的CONTEXT_FIT按回答的显式 `keep_route` 分派：
`B_EVIDENCE_SUPPORTS_CURRENT` 以至少一条实际支持现稿的观察复用完整话语支持合同；
`C_MEANING_EQUIVALENT` 以完整句意等价证据进入原SUB-18/H保留；改字仍经既有editorial
typed mutation、清楚原音/可靠片段/事实守卫、apply/register/save，再回到普通循环重审整片。
循环继续的进展条件不变，原needs_audio=true的PROPOSED不因此直接获改字权。
内容只有确定性 `meaning_difference.classify_difference` 支持、写出的否定/指代/对象/立场会错且
语境定不下的UNRESOLVABLE（D），或硬性禁止，才拦下。无来源专名只差人名用字时保留现稿、
猜测只记内部，不判D。终裁原回包缺失/无效及其它G证据门仍按原契约拒绝，不能默认放行。

同一问题用G6 `same_audio_question`，同一次听音用G1 `same_hearing`。邻句、整片哈希、context摘要、
候选编辑跨度变化不改变同源同物理区间、同目标文字的已完成听音；保留原请求/raw，只记delta。
目标文字变了才另取当前文字对应的听音。候选变了时旧needs_audio门仍绑定原候选，不改签；
原门独立有效且已有OBSERVED听音时，保留原义务，由当前judge消费已有观察、重新裁当前候选。
无法重验的旧门完整保存供停轮终裁，不删除原观察或从缺失推断成功。

K04的COMPLETED规划回包不是COMPLETED提案；SHA不同先核实际阶段与原raw，不把OBSERVE规划当
CURRENT_SUPPORTED。已完成且同问题、同原文、绑定实际观察的CURRENT_SUPPORTED提案先按原账复用，
进入CURRENT-only闭集；它不直接解决疑点，K04保持，文本UNKNOWN按下述H104持久恢复规则处理，原账不清。

## 普通首判与独立取证的实际消费（2026-10-19）

日语目标的普通话盲拼音即使返回 OBSERVED，也不等于原语言词面已被听写。完整句审查
沿既有候选盲原语言 provider 取得独立 v2 观察，目标/宽窗/原生时钟与源身份仍须匹配；
已有匹配缓存由该 provider 的原合同复用，不把新候选或评分答案交给听写。原普通话回包
保持原样，原语言观察只作证据；错源、错时钟、错误语言及目标外疑点继续阻断。

## 目标跨度的音素拟合终结（2026-10-16）

非空局部替换须绑定当前稿、明确跨度和源时钟；重复词必须用原定位，文字或时钟漂移拒绝。
只替换目标跨度，
其余原字、标点和重复词保持原样。cue/音频实际时窗不是词时间，不用比例估计填造词时间。

此分支不变更声纹、字幕显示、预算、UNKNOWN 账目或发布权限；四例真实复验与整片验收仍由
共同候选的唯一执行 owner 完成，单个跨度应用绝不等于整句、整片或发布通过。

## 当前句意与编辑呈现口径（2026-10-16）

**所有字幕疑点都必须解决后才能发布；“披露放行”作废。** 解决办法按顺序：

1. 听音确认：对该处音频做实际听音裁决；
2. 语境与拼音（音素）拟合：用整片/邻句/源观察和拼音找到与音频相容的写法；
3. 只有前两步用尽、音频仍实在听不清时，才按语境写通顺，并在记录中标明这是语境推断；
4. 音频清楚之处必须写原话，不准编造，也不准把正确内容改错。

> 模型读取处：`assets/manual_lane/prompts/subtitle_adjudicate.md`（选字依据第 2、3 条、「听不清时可以根据语境拟合，但语境不能证明额外说了字」、「听得清的地方必须写原话」）。

- 代码：`src/autoslice/unresolved_findings_gate.py:lane_unresolved_findings_problem`——手工线包审计与上传入口共用：披露列表里任何未解决行都以 `POSTBURN_UNRESOLVED_FINDINGS` 阻断。测试 `tests/manual_lane/test_lane_publish.py::test_a_package_with_an_unresolved_subtitle_doubt_is_not_sent`、`tests/manual_lane/test_step10_upload_tool_contract.py::test_the_configured_upload_tool_refuses_an_unresolved_doubt_at_make_manifest`。

- 代码：`src/autoslice/finding_lifecycle.py:State`——疑点的审查进度（待取证、待裁决、待终裁；终态 KEEP / EDIT_REVIEW / TRUE_BLOCK / CONTRACT_ERROR / CALL_FAILURE）与 provider 回执状态分开；它只是路由视图，不授予改字或放行权。

混语提案不受单一普通话拼音相似度否决，仍须有真实语境依据，并进入原语言听写与 CPA 的正常验证路径；
提案本身不授予改字。SUB-26 的重复笑声不要求逐字听写才能支持整句实意词；独立迟疑音的外文 ASR
字形可以按声音写成“呃、啊、嗯”或省略。比较层只处理这些非语词形式，原观察不改；实意词、否定、
真实外语词以及嵌在词内的字母/音节继续受原音保护。
F2 的无实意声音有唯一定义（语气词/填充词读现行 acceptability policy，外文 ASR 字形读 `assets/lidousha/nonlexical_sound_surfaces.v1.json`），文字系统唯一定义在 `src/autoslice/text_scripts.py`；混语提名只检测非 equal 差异段，消费者各自保留原有证据与作用域门。

风险字段 `meaning_reversal` 保留兼容名称，但包括改变或破坏原意（含反转）：命题、施受关系、
指代、主题术语、否定和人物/声源归属的实质变化，或现文在上下文中失去可解释的句意。
无可靠替换、没有继续计划、听不清或没有严重影响证据，都不是现文正确的证据。合法口语、
口吃和未知专名不自动关键，但同样要走上面的解决顺序，不能按通顺偏好润色。

> 模型读取处：`assets/manual_lane/prompts/subtitle_adjudicate.md`（「同时判断 affects_meaning」一段）。

先前 `UNCERTAIN` 编辑、`OUTCOME_UNKNOWN`、原请求和计数仍保留，不冒称缺失音频已被消费。
其它必需证据的失败/未知仍按原门处理。实际产生的有权改字走正常 typed mutation、重新
当前整片审查及成品门，不能靠披露跳过；三条人工局部 source truth 不替代整片语义验收。

同一疑点可重构问题、定位、上下文或语言假设。累计三次未决后，后续真实调用须有具体
继续依据：前问题哪里可能错、下一问题、预期收益和如何核验；三次不是硬上限，也不按
模型票数选字。`semantic_retry_progress.py` 保存实际请求/回答及跨进程计数，缺历史 raw
不得伪造原件；同一未决计划不能换措辞盲重派。CPA 文本请求的 STARTED/ERROR/OUTCOME_UNKNOWN
原记录保持未知；按 H104，无法取得完整回答时允许同一逻辑请求有界跨续跑恢复，不再永久禁止重发。
恢复轮须保留旧未知及费用记录；相同逻辑请求的额度跨进程延续，竞争者不能双发，
完整答复须验原始绑定后复用，仍由原消费者验证 JSON/schema、内容及放行条件。见 `cpa_request_lifecycle.TextRequest`。
Idempotency-Key 用于关联同一发送输入的恢复，不能仅凭 header 或日志宣称服务端去重或免重复计费；
上游未验证的部分仍记可能重复计费。native 音频恢复不继承这项文本额度，原账户与精确许可另行保留。
按 SUB-20（频道主，10-21 重申）三次之后理由与预期价值须更强：实际新增区间、
来源语境或具体可区分字音及核验；`targeted_relisten.admit_plan` 复验物理目标、实际输入差异、争议字、
两种支持/排除结果与失败出口。无合格增益且材料已满足穷尽合同，走下述终裁；未知、失败及在途不冒充听过。

普通 pending 提名与 extra 优先去重须保留同一当前修复问题的合法计划；不同来源、
旧定位或冲突计划不借去重转移。仅整片其它字幕的SHA变化不使已失败计划重新有价值。
保存的原生宽窗先重验原消费请求及全部源/音频/答复文件，再以原始 artifact 引用进入
当前目标与旧稿到当前稿的独立范围校验；原单句回执不改绑。重试记录须在已验范围注入后
绑定实际材料。只有本目标已记录请求未消费的真实范围答复才可形成一次具体补充检查计划；
原始答复哈希仍须核验；同源/音频/provider/model仅换答复字节、包装、路径或其它字幕，
不能自动作为新范围重开计划。
数量变化后的源语恢复须先由普通消费者重验已有弹幕和语言修正记录，再在原始时间轴上
派生内存参照并重跑原语言守卫。语言修正须能从完整输入/输出、原裁决和注册写者重放；
缺失或漂移仍拒绝。独立听音原稿保持原样，旧跳过审计留在历史，重新保存的参照及效应
绑定须在冷恢复时再次核验，不能靠合并行数或继承旧状态放行。
成片恢复沿原 source 时钟重放这些 owner；由已验 source separation 投影核对故事内的
当前词面，故事外仅保留原写者与正确的边界归属，不要求补造通用 judge 字段。
`RetryNeedsPlan` 的零派发停止不证明现文无风险，不可披露放行；
它应记为本地续试控制及0新派发，不归为provider或JSON失败。疑点保留未决并继续有价值
的取证/修复，其它独立候选继续普通批处理。

若录制遗漏且画面/其他材料仍不能确定名称，但确已确认谢礼，可概括为“谢谢礼物”。
真正无法逐字分辨而含义可靠的局部，也允许忠实概括。必须单独保留可靠片段（包括前半句、
外语），不能因尾串、哼唱或重复次数不明搁置整句；不得补造身份、名称、金额、数量、承诺
或故事。整句含义不明则保留未决，不得披露放行。一般润色、翻译清楚的外语与改写可靠原话不属于此授权。

普通补听可消费最终 recut 的已验证来源链，仍绑定当前交付媒体与时钟；缺失、漂移、循环来源或错时钟在派发前拒绝。

- 代码：`src/autoslice/media_copy_provenance.py:replay_copy_binding`——重验独立媒体副本（`media-independent-copy-provenance.v1`）与原件、源时钟的绑定；缺证或残缺的既存副本不补签。

## 当前保守精简范围

精简没有删减率或最短时长目标；以完整故事和主播—观众互动为单位。自动删除暂时只允许：
与当前主题无关的读 SC、临时喝水/上厕所等离席话语、与主题无关的单纯谢礼物。
SC 身份要有真实源聊天证据，不能只信模型自称；缺少证据或语义判断不清时保留。
录播 XML 同时保存普通弹幕 `<d>` 与 SC `<sc>` 时，正常聊天入口必须读取 SC 的发送者、正文和录播相对时间。已有 JSONL SC 优先；缺少 JSONL SC 时使用同一份健康 XML 的 SC，并保留源 SHA、事件身份及切片时间映射。平台原文只补充候选和语境，不能代替实际口播范围的 CPA 裁决。
发送者昵称与消息正文分开传递；附近的真实事件须保留源 SHA、事件 ID 和时间。昵称仅是身份语境，不能因昵称匹配就证明整句致谢、照抄完整用户名或取得改字权。普通候选重建、语境收敛和最终闭集请求都须消费这份绑定。
这三类仍须明确没有承载铺垫、回答、反馈、接梗、回扣、收束或立场，并逐一比较删除前后。
观众反馈、二次回应和有意义的重复均保留；“已说过”“笑点已经出现”不构成删除理由。
自动删点限定在获准删除的原话时间范围，不顺带吞掉前后的停顿、表情和反应。
最后一段完整原话恰好结束于当前候选边界时，同样可以按这三类规则提出删除；
末段没有右侧保留字幕，不得捏造右侧衔接，也不能据此否决已获正常语义判定的无关谢礼物。
保留左侧停顿与互动，未观测的尾部时间不随删；末段不产生视频内跳点，post-pad 不得把
已删原话加回。仍须过完整原文对照的 whole-plan 否决器，并对实际新边界、当前字幕和
成片重新审查；旧 endpoint/PASS 不覆盖新片。
中途岔开、与主线完全不沾边的话题段（如中途抽奖）频道主 2026-11-14 已同意剪（U347；手推线 `trim`，见 20-selection）；其他一般无关插话、欢迎、停顿等更宽的删除策略暂不自动执行，须先提出具体策略并取得用户同意。
同主题窗口合并也保留中间内容，不能用自动 `merge_gap` 删除绕过三类范围。
已明确批准的历史剪点可复现；人工审定入口必须提供明确的批准来源，不能默认生成用户同意。
普通新 talk 有效内容严格超过 60 秒，自动删减保留现有 500ms 时长余量；不足时保持完整候选。
在尚未制作的新切片上验证这项能力，不把返修旧片或私有短梗样片当作新增产出。

> 模型读取处：`assets/manual_lane/prompts/trim.md`（致谢段与喝水等事务话的剪留规则）。

设计原则（源自交付事故复盘与业界调研）：

当前音频分工先读 [40](40-subtitle-text.md)：BCUT 常驻、音频证据可叠加、CPA 最终文字裁决，
普通 AGY 只用于局部窗口。下文点名 AGY、Gemini API 或 web 的条目同时描述已实现的
协议/兼容分支，不能据此把某个模型永久锁为唯一证人。既往实验不改变网页接入授权；
web 路线仍须保留真实来源、失败回退和费用边界，
不能凭开关存在认定它已获默认推广。

一般文字歧义先走 CPA 文字闭集裁决；只有 CPA 仍需局部听音，或具体修复合同明确要求声学
证据时才调用。未请求、不可达、调用失败与真实观察在回执中分别记载。文字阶段的显式
`needs_audio=false` 可沿已有 mutation audit 落字；旧链念读须经绑定整句的 CPA 判决，不能仅因检测像念读就照搬。
新单人路径的定字、分句与查证规则见 [40](40-subtitle-text.md)。

CPA 显式请求 `needs_audio=true` 时，PROPOSED 不能直接改字或经历史收敛升级为终局 mutation。
该字段是“还要不要补听”的规划信号；choice/status 已选 CURRENT/PROPOSED/CURRENT_SUPPORTED/CONTEXT_FIT
不算未决答案（`semantic_answer`），但不自动取得改字或整句放行权。普通链继续有价值的独立补听，
材料穷尽后转终裁，不因该字段永远维持未决；原字段与原请求保持原样。

已登记的固定字幕显示规则须进入 profile 的 `caption-display-canon` 并由现有最终词面
规范层消费。例如口播 superchat 显示 SC 是原词的约定缩写，不是证明听到了字母 S/C；
保留原音、发送者和时间窗，不能为这种显示规范复用或伪造另一词面的声学绑定。
当前稿的已应用 CPA 修复链跨越显示规范变化时，保留原 pass 和字节哈希；由登记规范
确定性重放一个单独的显示转换，核同一 cue 时间网格，并对新字节重新执行普通终审。
显示转换不计作 CPA 裁决、不继承旧 PASS，也不能承载规范之外的语义改字。
缺少可用配置与真实外部失败分别记录，不把它们写成已经听完或声学穷尽。
普通 CPA 命令失败须保留桥接实际最后一枪的 HTTP、curl 或空/无效补全诊断，
不能只留下 `LLM_COMMAND_FAILED`；这些脱敏诊断不改变裁决、重试或发布权限。

CPA 读过绑定宽窗后仍明确要求更多原音时，同一 source/audio/response 字节的缓存不算
新证据。恢复保留这些原观察，并向正常范围选择提供已听范围；原样选择同一范围会停止，
只有尚未进入该裁决的真实观察或不同完整语义范围才可继续补听。新增观察仍只作语义证据，
不能自行改字幕或继承旧判决。

完整原音块可包含首尾字幕外、相邻未声明字幕内侧的空白时间；原 sealed 请求和
音频窗口保留，不为了校验把它截短或重新补听。范围不能覆盖未声明的邻句，内部
字幕覆盖仍逐条核验。这是原音语境范围，不证明空白时间没有声音。

当前稿续审的普通读屏探针可消费已保存的原视觉回执。只在同媒体路径、同帧位置、
重新抽取的图像字节、问题、prompt SHA、provider 和当前模型全部相同时零调用复用。
回执逐字段原样返回，复用标记放在探针结果中；旧模型、问题或像素有变化时走正常调用。
这只省去重复 OCR，不继承文字裁决、声源或发布通过。

自不一致的 witness 无否决权；自相矛盾的证人只能提示疑点，却不能让疑点成立
落实为 `witness_self_consistency.assess_witness`：同源物理目标、同类窄窗证人，默认 ≥3 个不同有效读法，
拼音音节归一编辑距离 >0.34 的冲突对比例 ≥0.4 即 SELF_INCONSISTENT（阈值读表）。未知音素不制造矛盾，
缓存重复不增加读法。同问题/同次听分别只用 G6 `same_audio_question`、G1 `same_hearing`；源/目标不匹配不混组。
该类证人仍可提疑，但不构成实质冲突、不赋予跨度相容/清楚原音守卫否决权；prompt 明示
“该证人多次读法互相矛盾，可信度低”，收口依据其他证据，不能把其不稳定拼音冒充音素真值。
CPA 可返回 `UNRESOLVED` 或 `needs_audio=true`，按现有未决恢复继续，不能生成锁定文本
或继承通过；只有理由或包装变化而没有新证据时仍停止原样重试。

候选代词审查的 JSON 可解析但单行动作/字形绑定非法时，将实际失败响应与机器错误
交回 CPA 修正一次；原候选、全文语境与严格校验保持不变。遗漏/重复 occurrence、
provider 失败或第二次仍非法继续 BLOCK，不由代码猜字形。此单次协议恢复不构成
单片 CPA 总次数硬上限，原响应与恢复身份写入同一审查回执。

局部选字 CPA 同时读取当前频道资产中的代词书写规则和其 SHA；候选级代词审计只是
指代证据，不能替代规则原文。先判断实际指代，再按规则选他/她/它/TA；ASR 默认字形或
通用写作习惯不能覆盖项目规范。规则不证明原音存在某个音节，也不授权改成第一人称、
删字或补字。规则变化会改变实际 judge prompt/hash，旧裁决不作为新请求的缓存命中。

### 内层媒体声源证据的消费顺序（2026-09-24）

内层播放器字幕归属固定走：**未烧字源帧证据 → caption/SRT 时间与词面投影 → 独立声学
`source_media/host/overlap/unknown` 裁决 → 私有候选 → 现有文本 authority / final SRT / ASS
门**。不得把它接到封面 locator、package import 或 `uniform_host` 样式字段上绕过字幕链。

`source_media` 删除仍属于语义 mutation：caption-only、CAM++ 单说话人 `OTHER`、无字幕、
ASR 近似和屏内第一人称都没有单独删除权。尤其当前 CAM++ 整 cue 二分不能排除较轻的主播
同时跟读；没有独立 `overlap=ABSENT` 证明时必须 `unknown / KEEP`。合法回执还须绑定同一
源媒体 SHA、最终 SRT SHA、caption frame SHA 和精确 cue 时间窗；任一漂移 fail closed。

### 内嵌视频原片音轨的找回与对齐

当字幕来自播放器中的内嵌视频时，先依据真实来源 BVID/CID、下载回执和媒体 hash 确认
正确的最外层 watched source。更深一层的播放器视频只能作为独立参考，不能替代最外层
原件；画面上出现的 BVID 也不能单独证明当前音轨已绑定。来源身份、下载/解码回执和当前
外层媒体的绑定缺一时，维持 `unknown / KEEP`。

对身份已绑定的来源，使用当前外层原件和独立内层源的连续窗口做音频相关与画面对齐，记录
每份媒体 hash、时间偏移、outer/source 窗口、帧或画面证据以及相关峰、残差等误差。时间换算
只建立候选映射；相关性或画面一致性不足、窗口漂移或媒体 hash 改变时 fail closed，不把旧
映射或旧 PASS 继承到新输入。

最终声源交接若已有 candidate、当前媒体/SRT 和完整时窗一致的画面回执，应保留原回执，
由普通 scene prepare 重验帧、控件和 source descriptor，不再派发画面扫描；合法旧绑定才
重新观察当前画面，损坏绑定或帧保持 `unknown/KEEP`，不得借重新扫描绕过。

正常声学入口按已配置且去重的免费 Gemini 凭据顺序调用。某一路实际返回 HTTP 429 时，
本次 consumer 记住该路线已耗尽，才尝试下一条免费路线；不重跑耗尽路线。
全部免费路线都因 429 耗尽时，同一轮按 `gemini_backup_policy` 准入付费 key
（共享 quota fastpath；频道的要求）：无冷却期、默认无日上限
（可选 cap 环境变量照旧），每次付费调用派发前逐笔记账。
保存每次实际调用的非秘密 ordinal、状态和失败类别；503 等非配额失败直接保留，不触发付费。
付费也返回 429 时，共享声学 callbacks 停止本次 consumer 后续新调用，
其余窗口保存限流来源请求并保持 `unknown / KEEP`，不把失败逐 cue 重试。
已有成功证据与 CPA 裁决继续保留；这不增加单片 CPA 工程硬上限。

## 模型 JSON 回包的传输声明（用户决定，2026-10-21）

按 COST-04（2026-08-10）“需要调用 AGY→Gemini 这条链的，都复用同一种接口”与
COST-07（能机械化的不用推理模型、同一问题不重复请求），要 JSON 的调用必须在传输层声明；
提示词要求 JSON 与事后 `extract_json_object` 不能代替请求字段。

CPA 的 direct、command 与 SSH bridge 共用格式合同，视觉问题保留自然语言兼容；
传输格式见 `structured_output.openai_format`。
CPA JSON mode 仅按显式合同启用；无 schema 且 prompt 不含 JSON 时省略模式并记原因，不改 prompt。
见 `structured_output.current_contract`、`structured_output.guard_json_object`。
闭集 schema 必须保留 span 定位、已登记姓名决策等已有可选字段，不能只约束 choice 而丢掉证据。
开放式发现 finding 的完整验证仍由原审片员执行，传输声明 JSON mode。

Gemini 与 AGY 的 JSON 传输声明分别使用共享格式合同；三段音频原业务校验保留。
见 `structured_output.gemini_format`、`structured_output.agy_structured_args`。
终审媒体绑定的 Files 辅助源文件保持原字节与 JSON mode，不在本任务扩展 schema 参数或改动封存机制。
完整 SRT 转写/精修是明确的文本输出合同，继续使用文本模式；JSON 文件输出不能冒充已经受约束
的 stdout，原文件与业务 validator 仍须核验。
只有读取 stdout 原生事件 `result.structured_output` 的 AGY 调用启用这些参数；
读取 `screen_text.json`、`verdict.json`、`hearing.json`、歌词对齐文件或 `visual_songs.json`
的调用保留原文件合同，不启用输出 schema。三段音频保留其额外事件/角色校验，
共用 `parse_agy_stream` 提取原生载荷。
三段音频新派发使用 schema/stream-json，旧完成回包按原身份零调用重放；见 `agy_three_part_acoustic.build_three_part_callbacks`。

格式恢复只允许同模型、同原始 prompt 重发一次，两次调用仍是一份听音观察；
只对可恢复的格式错误执行，不借 key ladder 或其他模型替换非法回包，传输及其他失败仍走原路线。
不能证明单一模型的 command 不启用自动恢复；细节见 `structured_output.format_retry_call`。
结构声明不替代、删除或放宽任何既有字段/跨字段/来源/时间/证据校验，不改变 G 门或终裁选项。

Provider 字段依据：[OpenAI Responses](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses)、
[Gemini GenerationConfig](https://ai.google.dev/api/generate-content#v1beta.GenerationConfig)、
[Gemini Batch](https://ai.google.dev/gemini-api/docs/batch-api)。源码变更、离线测试和小金丝雀分别
记录，不能据此声称已部署或真实成片已验收。

## CPA 模型、推理档位与换模型兜底

CPA 文字与看图默认为 `gpt-6.2-sol`（频道的要求；探针 `gpt-6-luna`，`gpt-6-astra` 仅显式单次实验，旧 GPT-5 请求前拒绝）。各步保留原 effort（首轮/代词 `low`，裁定/生成 `medium`，复核/判官/复审 `high`）。

主模型走完自身各条通道（Antigravity → CPA）仍没答成时，统一由 `provider_failure_class.configured_fallback_model` 读取 `lane_rules.json` 的 `cpa.fallback_models` 与 `cpa.fallback_model` 决定有无下级模型：现行全线默认 `gpt-6.2-sol` 的 `cpa.fallback_model=""`（绝不切往 `gemini-4-neon`），遇到额度、余额或繁忙直接挂起续跑（见 [44](44-models.md)）；仅显式开启 Gemini 实验开关时才按 `Neon→Hydrogen→Sol` 同档/降价兜底（档位、输出上限按 `fallback_efforts`、`fallback_min_output_tokens`，双路皆败报 `CPA_FALLBACK_FAILED`）。回退记入 `PROCESS.md` 与 `cpa[]`；`title-judge` 与 `review` 允许回退并在 `title/accepted.json`、`REVIEW.md`、FMR `reviewer_id` 留痕，由 `status` 单列抽查。

答案是一个 JSON 对象的调用（第 9 步复审与聚焦复审、标题、封面字等；清单见 `tests/manual_lane/test_json_mode_members.py`）请求带 JSON 模式（`json_object`）；读不成 JSON 的回答不进缓存，同一问题当场再问，至多 `CPA_TEXT_TRIES` 次，问满记 `CPA_CALL_FAILED`，下一轮接着问；键后没写值的回答（`"cues":,`）连续两次即换后备模型，不问满（`cpa_ledger.LEFT_OUT_STREAK`）。

CPA 缓存按完整 prompt、实际作答模型与档位隔离，回退与主模型绝不互充，历史回执保留原身份；cache-only 重放的模型/档位漂移必须 miss，快车道计数包装须保留 `cpa_cache_identity` 与音频缓存探测。

## 显式原生整 cue 听证接入（2026-09-09）

原生预算回执与内容审计分开；实际派发、缓存命中和失败须按原合同留账，
回执不携带 raw 转写、不授予 mutation authority，也不能替代 foreign audit、CPA judge、exact-final 或 package gate。
见 `native_audio_budget_receipt.persist_native_audio_budget_receipt`。
`max_windows`、总 `max_audio_ms` 与同窗 attempt 数是历史工程压力目标，默认越过后继续
记录实际 dispatch；只有调用方明确绑定的真实用户费用/权限限制才可选择硬拒绝。显式 24 窗/180 秒
同样只是具体私有 spec 的压力配置，不能冒充用户预算；`MAX_WINDOW_MS` 的旧 20 秒数字
同样是工程压力目标，不是服务商技术上限，不得把 CPA 选择的完整语义块误报为几何越界。
真实单请求限制由对应 provider client 执行；MOSS 当前官方接口允许最长 60 分钟，
见其 [转写接口说明](https://platform.mosi.cn/en/docs/reference/transcriptions/)。
消费 `native-audio-budget.v2` 的连续性校验也必须保留 source/hash/event
完整性，但不能仅因这些软压力目标被跨过就把合法 append 判成坏回执。

该接口的实现/测试不等于MOSS/MAI已经通过默认推广。冻结音频的新CPA裁决不是新鲜ASR
速度测试；只覆盖半条BCUT cue的历史裁窗不能拿来替换整条字幕或按字符比例猜时间。

## 分层架构

```
检测层（谁发现错）       证据层（谁提供候选）         裁决/强制层
─────────────────       ─────────────────────         ─────────────
词表/弹幕/ledger      →  文字来源 + 局部声学证据    →  CPA 法官 → choke point
终审审片员 LLM       →  整片语境/指代/声学证据      →  CPA 法官 → mutation audit
漏听 recall 检查     →  候选与不可闻证据            →  CPA 法官 / fail closed
```

1. **检测≠裁决≠落地**，三层独立记账。历史教训：检测层可能全部命中而落地层仍全军覆没——事后审计必须能分清是哪层坏了（review-flags 的 `infra_unresolved` 字段就是这个用途）。
2. **CPA 是一般语义改字的最终裁决权，但保留期望值旁路**。AGY/ASR 是证人；普通文字证据
   只提候选。允许绕过 CPA 的三类是：频道主审定真值（operator truth）、纯机械规范化，以及显式
   `expected-value canon`。后者只允许“未登记近音误听面→glossary/roster 登记规范词”且须过
   拼音门；current/proposed 都是登记词面时触发专名平等守卫，自动退出旁路交 CPA。
3. **裁决分层**：
   - **T0 确定性旁路**：频道主审定真值（operator truth）/ 纯机械规范化 / expected-value canon——零模型。
     expected-value 每条保留 provenance、拼音门和 `registered_name_conflict=false` 收据。
   - **T0.5 同音候选**：glossary/roster 高先验且 current 未登记时可进 T0；两个登记词面冲突、
     其他 provenance 或越过拼音门的候选一律送 CPA。
   - **T1 见证近音**（旧 `witnessed_near_homophone_fix`）：`source_surface`、相似度和 typed
     orthography receipt 只提高候选可信度，不能直接改字；仍由 CPA 结合整片语境与指代选
     CURRENT/PROPOSED。raw glossary prose、同片 ASR recurrence、宽泛 context 只能召回。

   - 其他局部声学路线的接入/替换必须区分待测候选与已验收默认。BCUT span 重转写、
     MAI 或 Gemini 输出只能按真实来源进入候选闭集；不按模型名先验偏信，不以拼音距离
     单独裁定汉字，不因为增加一路就声称 AGY 已被替换。当前实际版本/验证差异见
     [要求核对报告](../reviews/2026-09-06-pipeline-requirements-reconciliation.md)。

4. **infra 失败不是裁决**：AGY 额度耗尽导致的 UNCERTAIN 不许偷换成 keep-current；已有完整文字闭集时必须继续交 CPA 纯文字裁决，只有 CPA 本身不可用、或候选本身必须由新的声学事实生成时，才以 `FINAL_REVIEW_ADJUDICATION_INFRA_UNRESOLVED` 拒绝带伤交付，runner 按 provider_transient 有界重试。correction discovery/routing 本身异常时，对 SRT 与 chat audit 必须原子回滚，保存 typed `AUDITOR_UNAVAILABLE` 原因、空 findings 与零 applied；后续 exact-final 空扫描不能洗白，只允许 `final_review_correction_discovery` 有界重试。若 CPA 返回非空 findings 但全部违反 finding schema，同一 discovery 最多追加一次 CPA schema-repair 复审；第二次 prompt 必须携带机器的逐行拒绝原因，要求每个怀疑要么补成有界 `proposed_full_cue`、要么撤回，仍无效才继续 fail closed，禁止把坏响应折叠成 CLEAN。`spoken_unit` 的小范围插入或删除只会产生完整 cue 闭集候选：须通过有界单段 diff、候选无关 AGY 见证、CPA 明确选中 `PROPOSED` 和 typed mutation receipt 才能落盘；整 cue 删除仍只走 `acoustic_drop_cue`。终审 transport 的内部模型链必须能在 caller 的外层 deadline 内完整耗尽：当前终审请求 GPT‑6 Sol，沿既有有界瞬态重试与400秒派发deadline，单次curl最长180秒、外层600秒；不得再配置成内部最坏 27 分钟、外层 5 分钟而必然被中途杀死的假 failover。
 exact-final 的 `carryover_persisted_count` 是允许的单项附加回执，不能掩盖原 provider transient。
 其他共享字段不一致或未知附加字段仍按 contract corruption fail closed。见 `talk_lane._final_review_failure_evidence`。
5. **生产音频默认 AGY，显式启用的候选盲拼音以 web 为首选；例外必须候选盲、hash-bound 且无裁决权**：纯文字模型调用（如 `/responses` 上的 `gpt-6.2-sol`）绝不接收音频；多模态 Gemini 音频听写则统一经 `agy_cli.py` 优先、`cpa_gemini_client.py` 原生 `generateContent` 内联音频后备（见 [README](README.md) 总则第 8 条）。candidate-aware 实体二选一仍只交 AGY；允许直连 Gemini API 的显式专线是：
 上文外语原声 span、`entity_audio_verifier.py` 的候选盲拼音 witness、exact-final 同一 target-marker
 几何的候选盲全文 transcript、上文普通 CPA 请求的候选盲完整语义块，以及
 [50-song-lane.md](50-song-lane.md) 中 AGY typed failure 后的完整音轨 + canonical LRC 观察。
 各条都必须保存 exact audio hash、模型/提示词和 provider failure provenance，并继续通过各自
 的后续门；Gemini 只有 evidence authority，不能落字或决定交付，CPA 保留文字/语义终裁。
 同一 producer run 内，AGY CLI 首次明确返回 `AGY_QUOTA_EXHAUSTED` 后必须打开 run-local
 熔断：后续候选盲拼音 witness 与 exact target transcript 不再逐 cue 重试 AGY，保留 `attempted=false` 的 typed provenance
 并直接进入既有 Gemini API 后备；candidate-aware 请求仍按原合同 fail closed。普通非零退出、
 timeout、无效回执、单次 429/rate-limit 都不得打开该熔断；下一 producer run 重新从 AGY 闭路开始。
 先复用身份完整匹配的 AGY 成功缓存；仍无证据但文字闭集已完整时，
 CPA 必须仅按文字语境继续选边；只有候选生成依赖尚未得到的声学事实时才写
 `provider_transient` 并由 runner 有界重试。纯文字终裁（`/responses`）只接收文字闭集、AGY/Gemini 听音观察文字（若有）和片级文字
 语境，保持最终选边权，绝不直接收音频。
6. **方言保真**：长沙话方言词（glossary「长沙话方言词保护」节）修复方向 = 方言原字 > 普通话意译 > 保留误听；通用中文纠错「归一到普通话」的默认方向在方言词上是反的。
7. **漏听 recall**：选片钩子/弹幕/SC 里的词表专名在字幕零出现 → 审片员漏听检查（prompt 规则7）→ 插入提案 → 声学仲裁（插入永远走 T3，不进 T1）。**已知盲区**：专名在片内它处出现过时零出现触发器不响，单句漏听无人怀疑，最终只能走频道主审定 ledger 钉子兜底。改成逐句怀疑会假阳性爆炸；候选方向是「称呼/接话/突击等强语境句位 + 专名句位模板」的窄触发，进欠账。
8. **长程呼应属于片级语境**：检测器和审片员必须看到整片 cue 链，显式枚举
 `earlier_claim → later_callback / parody / correction`。后文对前文原句的调侃可用于定位“这里
 在复述哪句话”，但同源 ASR 仍不是独立文字权威；具体词面必须由音频、source truth、
 画面角色名或结构化弹幕/SC 见证。日期、联动对象、当场游戏/活动/公告只作为 scoped
 候选上下文，禁止变成无条件全局替换。
9. **别名按 mention 裁决**：`南町 / nightin`、`大N / 小N / 南町nightin` 等相似音节
 不能做整窗“统一词面”。每一次 mention 都绑定自己的 source interval、required text 与
 forbidden tokens；窗口内另一处写对，不能替当前 mention 通过。所有 mention 独立隔离后，
 精确 cue 并集才同时拥有 mutation 与 owner projection；预先写对也走同一投影。两个 mention
 合并进一条 cue、任一 mention 无法唯一归因或父窗口另有未审词面时，必须在 mutation 前阻断。

11. **专名高先验与专名平等同时成立**：profile/glossary/roster 的规范词面可让未登记近音
    误听走 expected-value canon；profile 显式 `林墨 → 礼墨` 与 glossary 明列的三字以上
    单目标误听（如 `下斗里 → 沙豆李`）属于此类。两字常用词默认不进入无条件机械表，除非
    profile 对该精确对单独授权。若误听面以后也作为独立规范词面入表，registered-term guard
    会自动撤销旁路，交 CPA 判断。任何两个已登记专名/作品/
    梗词（如 kmx/乒乓球、恋青/恋死、梦限大/Mujica）都平等，禁止按频率互相覆盖。该 guard
    必须同时约束审片 finding 路由和所有 mutable stage 之后的最终机械重写；最终重写遇到
    双登记冲突时保留原字，写 `registered_name_conflict=true / CPA_REQUIRED` 收据。correction
    pass 必须在 protected-term 披露分支之前识别该收据，并把 CURRENT/PROPOSED 交声学见证和
    CPA 闭集裁决；“受保护”只能禁止机械覆盖，不能阻止 CPA 作出最终选择。
    候选盲声学证人只约束发音，不能取得同音字正字权威；因此当 correction 明载
    `orthography_authority=BLOCK`、拼音候选打平，且低置信证人的全部音节均 uncertain 时，晚期
    expected-value canon 若确定性地把 CPA `PROPOSED` 精确改回 profile canonical，终稿验证器
    不要求旧 CPA 词面继续存活。该退位只接受外层 CLEAN/PASS 的 `final-review-audit.v2`，其
    correction pass 可为全量 `APPLIED` 或因无关披露项而 `PARTIAL`，但目标 finding 必须已落字且
    内层 mutation audit 仍须全量 PASS；同时还须有
    `expected-value-surface-audit.v1` 的单次规则复算、hard→expected 输入 hash 链、最终 SRT 自身
    hash、同一 cue/不可变时窗与终稿 text/speaker 精确词面全部闭合，并写
    `expected-value-canon-entity-supersession.v1`；任一缺失或额外变化均 fail closed。
12. **晚期 source truth 只接受 operator 直改**：`subtitle_truth_ledger.v1.json` 的
    `source-subtitle-truth-governance.v2` 边界之后，每行必须有
    revision/state/evidence/authority/decision_authority；`VERIFIED_ACTIVE` 只允许
    `decision_authority=REVIEWER_OPERATOR_TRUTH`，否则拒绝加载。CPA/机器/结构化事件结论只能保持
    PROPOSED 候选，不得在 CPA 后面再覆盖字幕；旧错行必须 SUPERSEDED，不能原地改历史。
    对显式 VERIFIED_ACTIVE / REVIEWER_OPERATOR_TRUTH 的整句 replace_cue，若当前多条字幕完全
    位于审定区间，不能只因拼接文字“包含”审定句就报已满足。首尾多字须沿已有分句分配修复，
    不改时间；含无法对应的额外整条字幕时仍拒绝，不自行删句。跨审定边界的邻句、旧未声明
    operator 身份的条目及最终文字验证保持原规则，不将本规则推广为普通 ASR 的自动删词权。
    候选专属并行字幕/多轨投影不得绕开这条 lane：它可以保留旧 reviewed SRT 作为不可变前像，
    但必须在 output rows 与输出 SHA 封印前应用 hash-bound operator entity correction。专名正字来自
    频道主审定真值；“同一称呼在短窗里出现几遍”来自独立局部观察。修复只作用于绑定的 source row 和
    精确 span，不在词表或全局字符串层把所有近音表面替换为该专名。

## 两次审查不可合并

- correction pass 输出 `final-review-audit.v1`，用途是发现问题、决定是否需要同音修复或声学
  仲裁。它在 source truth、reviewed baseline 和全部 finalizer 之前/之中运行，因此不是发布证明。
  所有 mutation 先 staged；任一 discovery/routing 异常必须恢复输入 SRT 与原 audit，并输出
  `status=AUDITOR_UNAVAILABLE`、`release_gate=BLOCK`、typed reason、`findings=[]`、
  `applied_count=0`。

- provider 异常、JSON 不可解析、根结构错误、`findings` 缺失/null/非列表、返回项全部无效，
  都是“没有完成发现”，不是“没有发现问题”；必须 fail closed。package auditor 还会用包内
  最终 SRT 重验 v2 回执，禁止复用 correction pass 或上一轮 SRT 的回执。

## 模块指针

| 职责 | 模块 |
|---|---|
| 词表/专名权威 | `term_authority.py`、`assets/lidousha/glossary.txt`（含方言节）、`entity_confusables.json` |
| 声学证人/裁决 | `entity_audio_verifier.py`、`scripts/gemini_web_subscription.py`（复用已登录 consumer profile，不读写 cookies/storage，直接 CDP+临时 Xvfb 并保证子进程回收）、`acoustic_pinyin.py`、`acoustic_witness_protocol.py`；调用与权威见上文。 |
| 源真值 ledger | `subtitle_truth_ledger.v1.json`（频道主审定钉子，唯一不受 provider 故障影响的通道；已审定完整口播必须用 `replace_cue`，不能假设 ASR 仍保留待替换误词；整 cue 静音幻听用严格包含语义的 `drop_cue`，跨界即冲突停用；官方回放等替代源只能用 ledger 内显式 alias，且候选 piece 必须同时精确绑定替代源 SHA-256 与审定时间轴偏移，文件名相似不继承真值） |
| 梗词铁律 | `surface_canon.py`（直女→侄女等 hard canon） |

普通 word-choice CPA 会收到 `surface_canon.py` 的 profile-driven hard-meme 语义约束；
若实际 `PROPOSED` 或旧 typed carryover 带入被禁词面，mutation 一律 `NOT_APPLIED` 并保持
未解决，不能把规范词面改回被禁词面。该守卫不改变 CPA 的最终裁决权，也不引入调用次数上限。

## 预算分配铁律

**一切有界预算必须先收集、后排序、再消费——绝不按到达序先到先得。**按扫描/到达序截断会让低分噪声饿死高质量候选；按证据序消费也可能让晚到但更优的候选被早到的弱证据占掉末位名额，**静默出局、零审计痕迹**。修复：候选全量收集→同 cue 跨度去重（只留最高分）→按 (score, precision) 取前 N 送仲裁。诊断路径备忘：这类"该修没修"先查审计数组是否触帽（len==cap 即饥饿嫌疑），再复算 `_match_metrics` 对照发现门槛。

**弹幕时间模型**：事件时间戳＝发送时刻≠她看到的时刻——上屏渲染延迟随房间负载变化，可达十余秒量级。念读窗口的宽上界（90s）是这个物理事实的正确反映；排序永远按文本质量，不按时间贴近度（曾出现误绑发生在窗口上沿附近、靠音频正确否掉的情况——窗口宽度的代价由质量排序+声学仲裁兜住，别用收窗口来治）。

## 钉子纪律

维护者 指正=该句整体替换的锚，不是插入片段：钉子文本必须是**改正后的完整口播**（详见 principles §十三新增两条）。标题 authority 不属于本步骤；只读 [60-title.md](60-title.md)。

## 已知结构性欠账（按性价比排序，做前先读调研）

6. **本地可疑度粗筛缺失**：调研结论第一优先级（PPL/pycorrector 漏斗），把昂贵 LLM/音频调用集中到高可疑行。当前每片全量过审片员，成本可接受，暂缓。追加动机：重度乱码（garble）段需要先被粗筛点名，才轮得到带话题提示的音频重听。

8. **歌切歌词正文绕过词表链**（谈话歌名已由 F19 本地歌词语义门覆盖；歌切正文仍以 LRC 为
   歌词权威，影响面小，记录在案）。
9. **幻听插入词的全量自动发现仍未完成**：
   整句通顺但某词无声学证据。当前已能用 `acoustic_delete` / `acoustic_drop_cue` 对已发现
   项 fail closed 落地，并在最终 owner/SRT 门复验；尚欠的是覆盖所有 cue 的确定性发现器。
   候选方案仍是双源 ASR 差集 + 见证要求，插入词无双源支持则送声学仲裁。不得把“已有删除
   通道”误写成“所有幻听都会自动被发现”。

## 音频发现后的外语原文修复

外语召回不再依赖字幕文字中先出现假名或 Latin。普通字幕入口的整段音频发现与
语义不通检查见 [40](40-subtitle-text.md#音频语言发现与纯中文误识别)。发现阶段可读
当前字幕以定位语义问题，但语言必须听音判断；逐字 witness 不接收当前文字或候选。
确认后的中日/中英混说保持实际原语言与惯用字形，不翻译成中文。扫描与听写均无改字权，
仍由现有 foreign 闭集 CPA 选边并登记实际 owner；专名、昵称与源真值规则照旧。
对新发现候选不能用近似字符相似度免裁决：只有原音听写与现文规范化后完全相同才可
直接保留，差异送 CPA。单 cue 未决保留当前字节与原观察，进入 40 的当前内容风险
消费者；不得统一降成非关键或统一升级为关键，不撤回同片其他已完成的合法修复。


## 审查记录的存储与旧记录兼容

频道的要求。审查记录复用
`review_evidence_store.persist_review` 的内容寻址存储；冷消费重验原件和引用，
历史 inline 格式只读兼容，依赖漂移或写入失败不能当成功。严格 JSON 仍拒绝重复键和非有限数。

先校验原记录及材料，再按注册的原版本合同取得比较视图；未知、冲突或缺证仍拒收。
不得在 `load_review`、引用展开或持久化时改写旧字节，也不得用当前结果直接覆盖未验证的旧行。
pre-reanchor 行须先逐字段重放旧表示，再交当前 typed 链得到待审表示，不继承改字、KEEP 或发布权。
其他记录族的迁移须分别提供旧样本与合同依据。见 `review_evidence_store.persisted_view`。

模型只接收同句观察/语境和同次编号，不接收递归审计树；检查点按同一合同存取并冷读验证。
模型与清楚原音守卫读取相同的最终观察材料。见 `review_evidence_store.project_document`。
部署前回放同时检查每条疑点≤100KB、超过20KB的重复子树为0、单题终裁prompt≤30K字符，超标失败。
预检从同一份捕获字节核原文件SHA并展开引用，源输入同样支持新存储格式；所有回放阶段从
`--production-root`读取同一个recorder根。体积/合同错误、缺回包、空回放或旧码守卫不符时，
CLI必须非零退出；有效D档和待apply的typed结果保留内容阻挡状态，不冒充成片G通过。

S2的低分不确认NON_HOST，HOST仍需同源/时钟/profile及两条独立锚点；规则见40。

## 有证据的跨度收口与候选无关复听缓存

原改动跨度若仍得到任何有效听写音素支持，保留每路相容才收口的规则。仅当所有实际已完成、
有效且覆盖目标的观察都明确否定原跨度时，允许从至少一路真实听写音素支持的候选中按独立路线
支持最多的读法与CPA具体语境选取；并列须由已绑定的CPA明确选边。缺观察、未知、单纯缺字
不是全路否定；不制造无任何声学支持的候选。每个provider/model最多一票，同一路不同有效读法
全部保留但不重复加票。记录所有对比、支持分布、异议、原needs_audio及目标外独立疑点。

### prepared 恢复的完整观察消费（2026-10-20）

- 代码：`src/autoslice/completed_review_checkpoint.py:CompletedReviewCheckpoint`——prepared 边界审查只复用与当前输入、源时钟、owner 和 provider 全部匹配的完整观察，漂移须重审；复用的负面观察不是质量 PASS，也不授予改字权。测试 `tests/test_completed_review_checkpoint.py::test_stage_change_does_not_invalidate_unaffected_observation`。

候选代词旧发现须重验当前输入与回执；非法顶层回执不能靠嵌套副本绕过，复用发现不跳过当前整片审查。

念弹幕 CPA 的检测与闭集裁决、候选代词发现的首次回包（2026-10-20）同样走 `CompletedReviewCheckpoint`：同 stage、同 prompt 字节、同 provider routing/runtime 与 parser 的完整回包在 runtime root 复用，不再重买；没有 runtime root 或 provider 绑定时照常派发；检查点损坏按该次 provider 失败走既有失败路线（念弹幕为 witness→闭集）。代词发现只安装首次即通过协议校验的回包；同 prompt 的解析重试照常派发，修复后通过的回包不安装。只剩 raw 交换、无 lineage 声明的历史回包不经此入口，也不靠跨目录搜索补认。

历史上只有 CPA prompt/response/model 原件、没有对应完整观察或 typed 回执的请求，不按裸 prompt 建缓存、不补造 runtime/transport/parser 凭证、不重签旧裁决；其接入及 UNKNOWN 准入由 history 核心接口验收，原失败、费用与未知账不改写。

### 原判断的恢复消费与阶段身份（2026-10-17 phase-consumption）

实际判断历史在普通范围恢复之前提供完整快照，而不只在最外层返回时附加。后续候选未派发时，只能选择与当前文字、候选、物理目标、clip/source身份一致且未被合法后继取代的原始needs-audio判断作为取证义务；保存原request/raw，不在新请求摘要下重签旧gate。已验证的范围跨文字修订继续经过原adapter，仅提供上下文，不重复获取原音。

### 同一物理疑点的实际补听与语境收口（2026-10-19）

5. 已有三次有效不同观察后，每次额外真实调用须提供更强 continuation：
   精确争议 codepoint/字音、全部已听 observation IDs、哪项仍缺证、实际 source window/cue/context
   变化、预期可区分结果及排除对象、核验方法、失败出口。
   泛化“再听一下”、自相矛盾判据或已执行失败计划只改措辞均拒绝。
   音频计数不覆盖既有 CPA 历史与继续门，新增真实材料仍按原 recorder 接口登记。

离线验收可截获正常 transport 的发送边界并返回完整合法协议，检验附件/prompt/cache、实际消费者
及拒绝边界；必须标为离线协议验收，不计为新的真实生产听音，不宣称已证明生产音频质量。

### 补听与公共原请求账的整合（2026-10-20）

只提供窄见证而没有范围音频适配器的既有调用方，仍先走原 history gate 验证和严格 cache/fetch 路径；不能因为保存了 needs_audio 义务就跳过该公共入口。该兼容不将窄证据冒充范围补听，也不为已消费观察重建 novelty。
