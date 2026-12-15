# 90 授权上传、同 BV 修复与公开验收

> **公开版使用提示**　本页也记录维护和历史流程。以下文件未随公开版提供，相关命令仅供参考。
> `bili_cover_edit.py`、`do_upload.sh`、`swap_video_p.py`

## 本步要求

执行者先读本节：一条一行，括号里是编号，频道主原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 质量第一：所有疑点解决才发；仅「真听不清、但语境完全吻合」的小错可发（B2、GOAL-03、SUB-18）。
2. 事务管理与发布分开（GOAL-12）。
3. 过了终审、题封质检、包审计就发，不等频道主。
4. 不比发布时机（下播后自动切，U474）。
5. 修已发布视频：编辑同一稿件，不新传；不分 P，只留一个 P。
6. 小修复逐个上线，不积压。
7. 返修先改最影响的、最快的、机械的；字幕放最后，但也要快。
8. 换源要顺滑；认稿件凭登记与 B 站读回（PUB-05）。
9. 查重：不同视频引用同一段录像不算重复，基本同一条才算（U69）。
10. 他人已发的切片全覆盖我方的，我方不传；我方多几秒或几句的可以传。
11. 传前用最终字幕逐条重查（H62、SEL-09）。
12. 独立手做的片也要出版登记（H12、PUB-03）。
13. 给读者看的发布报告（`docs/oss/docs/report/`）不受文档体积检查，体积检查只管执行者写的记录；按类排除，不逐个豁免（U761；`config/size_ratchet.v1.json`，`tests/test_size_ratchet_report_class.py`）。
14. 公开库导出默认保留根部 PUBLISH_PAUSED，新频道初始化与文档同样默认建好 <AUTOSLICE_BASE>/PUBLISH_PAUSED，未人工放行前不自动投稿；新公开库推上 GitHub 后再在其上跑失忆金鱼冷启动测试（U772）。
- 另见 85 步本步要求第 1 条（上传前自审；U328）

历史内容见 `git log -p -- docs/pipeline/90-publish.md`。

## 新稿分区、投稿类型与已发布稿 policy 保持

新建稿件的 publish_policy 固定 tid=27、copyright=3（未声明：不标转载，也不声称自制）、source 为空（PUB-03，2026-11-24）。
第 10 步读 `assets/manual_lane/lane_rules.json` 的 `upload.publish`；scripts/do_upload.sh 写同一组值。上传命令必带 `--copyright 3`
（biliup 不带时默认 1＝自制），source 为空时不带 `--source`；规则值只认“3 且无来源”或“2 且有来源”，1 不投。
make-manifest、load/verify 和调用 uploader 前的新稿门必须一致，不能靠旧 manifest 上传 tid21 新稿。lane_publish 按清单的
`publish_policy` 投；还没投出的清单若与现行规则不一致就不投（`清单的投稿类型不是现行规则`），第 10 步停在
UPLOAD_MANIFEST_STALE，下次 run 重做清单再投。账本的 `dispatched` 行记下投出的 publish_policy。
已放行的续投遇到这一拒绝则停在 UPLOAD_RELEASE_STALE，重做清单后须重新放行。
上传记录的 `authorization` 是这一次实际的依据（唯一定义 `step10_rules.basis`）：手动记 `--quote` 原话，无人值守记所走路线的常设规则，改题用 `revision` 常设规则；手动没带原话停在 UPLOAD_QUOTE_MISSING。
新稿公开后先读回公开页再做别的：`copyright` 必须等于清单里投出的值（不是今天的规则值：规则改之前投出、还在审核的稿按它投出时的
类型核）、`rights.no_reprint` 必须为 0，字段缺失也算不符。不符则不进合集、
不写回执、不登记，账本记 `declared_type_mismatch` 和读到的值；在账本补记 `declared_type_cleared` 之前不再投任何新稿。
未声明的稿件没有转载来源，简介不以来源行开头。此前按转载发布的稿件不改类型，简介前的来源行照旧。

新稿简介由 `channel_envelope.render_publish_description` 生成：频道固定行后，标题前缀的每个
对方各一行 `相关主播：<canonical> <主页>`，主页取自 `reviewed_accounts`（与 60 的前缀同一对方
元组）。make-manifest 写入、load/verify 按标题对方重算并要求逐字相等，upload 把同一简介作为
uploader 第五个参数传入；`do_upload.sh` 不持有简介。对方解析不了时 make-manifest 拒绝。

同 BV 的标题、封面、字幕或媒体修复保留原稿 tid/copyright/source 三字段，简介前有没有来源行也随原稿（原稿是转载才有）。`revise` 标题不变、改动句无封面字则沿用原封面（`--fresh-cover` 重出）。manifest_policy 先验证
原发布 authority，再重放其绑定的原首发 manifest 或 Creator/public proof；原稿可为21、27分区，
不从新稿默认推算。缺原字段、目标 BVID/AID/CID 或 proof SHA 漂移、
Creator/public 分区及版权不一致均拒绝，不拿今天的值补缺。
同 BV 修复的 plan 与恢复验证都把 target 三字段与 plan 冻结的 before 比，
不因 append/swap 改 CID 而用 fresh 状态覆盖原 policy。

已提交的历史首发 tid21 manifest 保持原文件与 hash。未提交的旧21 manifest
不能借“历史”成新稿，同 BV authority 也不能新建 BV。

## 新候选封面的发布前复验

method=skill.candidates 的非歌切封面在 package audit 和 CPA title-cover joint-QC 中
必须重放 [80](80-package-delivery.md) 的 choose.json 闭包，核对固定文案、最终字幕、
全部素材、最终像素和 CPA 评分/身份理由；choose 高分不授予发布权限。
联合 QC 的源图身份上下文来自包内候选证据，不依赖原 producer 绝对路径或旧 HOST_ONLY
回执替代当前多图来源。私有字体绑定缺失、漂移或 OFFLINE_TEST 均阻断；官方与批准的本地来源按 70-cover 同一 resolver 验证。旧 v2 梗字回执按冻结合同重验，新候选保持九字门；兼容修复不授予发布许可。
原字幕、防编造、游戏/现实边界、人物、字体缺字、120px、260–1660安全区及最终像素门保留。

本文件是发布步骤的**分步权威**。程序入口：第 10 步首发与修订用
`scripts/lane_publish.py`；`.agent/skills/bilive-autoslice-publish/SKILL.md`
只给操作顺序，不立规则。

`lane_publish` 首发按其账本做账号级配额检查：滚动窗口内的 `posted` 达到上限，或任一投稿入口
账本记下的 21566 仍在封锁期内时，不发新稿请求，返回 8 和最早可重试时刻。lane 只读默认位置的旧入口
账本，自定义 `--ledger` 的 21566 不互认；两个入口的滚动成功数不合并，旧入口恢复首发前需先合并成功投稿数。
当场收到 21566 也记录并返回
封锁截止时刻；账本只记到秒，因此截止再留一秒。窗口、上限及账号封锁时长由
`assets/manual_lane/lane_rules.json` 的 `upload.quota` 决定；其他工具返回 8 而未给时刻时才用独立的
`retry_after_s`。只读预检与 upload 使用相同的投稿前判断，配额检查排在最后；第 10 步先预检，再在
查重结果超过 `upload.recheck_max_age_s` 或没有完成时间时重做查重，最后才发上传命令。查重以
`upload.recheck_max_seconds` 限制一次运行，每比完一个候选原子保存结论；同一清单 SHA-256 可续比，
清单变化须重比。候选内部按段保存已取得的字幕文本，被时限截断的候选下次从下一段
接着比；单独一段就用完整个时限的，结果点名该候选和段。保存的结论带比对时刻：超过 `upload.recheck_max_age_s`
的、以及上次是 `UNKNOWN` 的，每次运行重比一次（`UNKNOWN` 对上传的含义不变）；已证明的完整重复
（`FULL_DUPLICATE`）不会被丢掉，哪怕本次检索不再返回该视频，仍计入最终判定，时限耗尽时也按重复拦截。
预算耗尽而没有已证明的重复时停在 `UPLOAD_RECHECK_INCOMPLETE`，不记完成、不上传；全部候选比完后才写完成时刻，
完成时刻取其中最早的比对时刻。可重试时刻未到时不发配额或查重命令；
人工运行仍在核验清单后落盘放行记录。lane 核验与上传持锁读取的清单须与同一 SHA-256 一致；每次
发上传命令前重查 HOLD 和替代状态。预检按账本区分可首发与已有 BV 待续接，后者不再查重。
本次日志段中只有完整、无冲突的非零 `ResponseData { code: N` 拒绝才记 `not_posted`（21566 才记配额拒绝）；
无 BV 且结果不明时保留 `dispatched`，先到创作中心查清。已投出的 BV 续接与同稿件修订不受配额闸影响。
同一候选已投出 BV 或发出后结果未明时，即使清单变化也
不得再首发，须修订原稿或先查清结果。

已发布稿的审稿人改题用 `manual_lane retitle --published --on-media-host`。分工：lane 用户侧（片锁内）只做入口门（`upload/HOLD`、
频道主定题、SUPERSEDED、第 6 步与封面齐全、本地标题等于计划读到的线上标题）和与未发布改题同一套机械检查、两位判官，
然后依次以 root 运行 `scripts/lane_publish.py` 的 `retitle-pending`、`metadata-plan --preserve-type`（先 `--dry-run`）、
`metadata-run --retitle-intent`、`metadata-verify-live --retitle-plan-id`，只读返回码和最后一行 stdout；发布锁、网络、
计划与账本的每一行都由 root 一侧写，lane 侧不读写账本、不读 cookie。`metadata-plan` 打印计划文件的 `plan_sha256`，
lane 把它作为 `--expect-plan-sha256` 交给 run 与 verify-live，文件不是那份字节则拒绝（3）；改题计划（`--preserve-type`）
只能带 `--retitle-intent` 运行、只能带 `--retitle-plan-id` 核验，否则拒绝（3）。只改原 BV 的元数据，不走首发或投稿频率闸。`metadata-run` 在全部发送前检查通过后、同一把锁内先追加
`RETITLE_SENT_UNVERIFIED` 行再发编辑；线上标题、简介、标签已经是目标时不发、不记发送行，返回 10、最后一行 `already-live`。
创作中心给出明确的非零答复时由它追加 `RETITLE_NOT_APPLIED`（`confirmed_by` 为 `platform`）：除服务端/结果不明一类
（|code| 在 500..599，如 -500、-503、-504、502）外，任何非零整数答复都按平台拒绝处理，这是保守的类规则，不是平台错误码目录；
服务端类答复、传输失败或无回答保持未结案（返回 5、6，lane 再用 `retitle-pending` 判断）。`metadata-verify-live`
读回标题、标签、简介、CID 和编辑前的投稿类型，全部相符才在锁内重算该计划状态后追加 `RETITLE_VERIFIED`（已核实则不再追加第二行）；
不符返回 9，最后一行为 `mismatch not-yet|not-applied|type-changed|other|closed-not-applied|never-sent`，不结案。
`retitle-pending` 只读，最后一行 `none` 或 `pending <plan_id>`；加 `--plan-id` 且无未结案时为 `verified|not-applied|unknown <id>`
（`unknown`：从未写过发送行）。账本里畸形、重复或对不上的 RETITLE_* 行只拦它所指的那条稿件，只有不指明 BV 的行拦全部。
lane 在调用 run 之前（计划与意图文件写好后）先在片状态记 `retitle_sent_unverified`（状态“发送即将发生”），工具报告已发出后改为
“已发出未核实”；片状态有标记而账本对该计划既无发送行也无结论（`unknown`）时按从未发出处理，清除标记和计划目录后继续作为新请求。
一旦写过发送行，该计划目录（计划、日志、意图、判官记录）是凭据，lane 永不删除，工具把它按未生效结案时也一样；只有从未发送的计划才删除。
同一命令重跑只问 `retitle-pending` 并读回、不再发送；公开页仍是旧标题且超过 `upload.publish.public_wait_s` 报“编辑未生效”，
由人决定，人工结论用 `retitle-not-applied --plan-id --by --reason`（持发布锁追加 `RETITLE_NOT_APPLIED`，没有对应未结案行则拒绝），
之后再运行同一命令只清除未结案状态，要重发须再运行一次。读回核实后本地结案无条件、可重复：写标题、回执、`retitle_attempts` 和
`cover_text_recheck_pending`（新标题与时间，重判封面字是后续工作），期间出现的频道主定题、本地标题或回执变化只记入 `notes`
（尝试记录与打印的 JSON），频道主检查只在发送前。未结案期间同稿件的其他改题与修订被 `lane_publish` 元数据和修复的
plan/run/verify-live 拒绝，`manual_lane` 的 revise、redo、run、retitle、record-title-receipt 只看片状态里的这个字段（不读账本），
`status` 把畸形标记当文字显示、不抛错。发送前失败不保留计划或判官暂存文件（锁文件属运维元数据，不计）。已知边界：旧的主机外编辑工具不读这本账，未结案期间不要对该稿件使用它们。其他元数据修订仍用
`lane_publish.py metadata-plan`/`-run`/`-verify-live`（每次编辑触发重审，不进第 10 步自动路线）。

`make-manifest`、`verify`、`upload` 都对所绑 record 执行未解决疑点门
（`unresolved_findings_gate.py`，`POSTBURN_UNRESOLVED_FINDINGS`），不靠审计文件；见 [41](41-semantic-repair.md)。

## 投稿标签

标签按标题、最终字幕、读片结果和知识图词条生成（标题标签联动；圈内词写法见
`upload_tag_circle_terms.json` 的 `node_tag_forms`，U699；房间标题或画面文字栏点名的名字（`session_work` 一场查一次）进读片时用自己的出处表头，不改字幕写法，出不出标签仍由标签步骤定），随 record、manifest 和公开核验绑定。
换标题的路径同次重出；已发布稿的标签与标题同一次元数据编辑发出，失败则不发；标题没变的修订沿用线上标签。
基础标签只覆盖主播与内容类型；内容标签既贴合内容又足够通用，单片情节概括不出成标签（PUB-04；`upload_tag_prompt_blocks.py`）。内容生成降级成 `OK_NO_LLM / FAILED`
且只剩基础标签，或内容审阅被跳过（`NOT_REQUESTED`），新投稿须先完成标签审阅；CPA 正常审阅后确无合适
内容词的结果不强凑；有真实可搜索专名的既有降级结果保留原语义。
已公开稿的标签缺口只修同 BV 的 tags，读回 Creator 与 public tags，确认其他字段、视频/CID 未变；
原回执保留，另记本次修复，不改历史 manifest。
第 7 步之后任何新增或修改标签的路径（复审采用、回退合并、首发清单、已公开稿元数据编辑）
均经同一共享策略函数（`upload_tag_policy.apply_tag_policy`），策略与第 7 步一致：总数不超频道与平台上限、
按大小写不敏感去重、单标签字数与分隔符受限、保留既有或线上已有的固定基础标签。复审采用与回退合并超限时按同一优先级让出最末位：固定基础标签不让出，专名标签（保留至后续重算合并）仅在无普通标签可让出时才让，
普通标签中复审路径以新替旧、重算合并以复审保留优先于重算新增，让出的记入剔除表与过程/跳过记录。原始标签列表缺失、外形或单项非法时在过滤/合并前直接拒绝，不转换；同稿件修订沿用线上标签（`source=published`）的
既有列表在包审计中免新策略拦截，已公开稿元数据编辑传入去空白后与线上一致的既有标签时不重验，
改动标签或首发清单违反策略时附原因拒绝。

## 最终产品的自主运行目标（频道主）

日常生产由流水线自身从正常入口启动、调度、调用既有 CPA、执行内容与工程检查、
消费结果、按真实故障及 provider backoff 恢复、持久队列接续，并在完整质量和发布准入
通过后执行已授权上传与公开核对。日常运行不得依赖 维护者、外部 Codex/ChatGPT Pro
会话、Chrome 人工表单或外部“继续”消息。建设期间 Pro/Codex 可以补审和修复，
这些介入不能作为流水线自主完成的证据，也不能把人工表单变成默认等待节点。

日常目标按实际直播及项目录播的原时区/日期计算：有直播时争取下播后同日完成
5 条合格 Talk，并另做 1 条合适 Song；无直播不强行造片，同日多场共享既有日期额度。
5 是该录播日期的目标/上限，不是按 Mac 日期重置的投稿额度。普通日期窗口先处理最新
录播日期，仍保留已登记的历史恢复日；显式 `AUTOSLICE_START_DATE` 历史补录模式保留自己的
oldest-first 契约。retry/内容阻塞只保留对应候选，既有批量 checkpoint 继续消费独立尾项，
Talk 局部重试不会吞掉未受阻的 Song lane。数量目标不降低任何内容或工程准入。

文本 CPA 审阅不能冒充实际原声/原帧感知；缺失的覆盖须在普通消费者中补齐并验证。
不得另建依赖外部常驻 LLM 会话的日常监督来替代流水线。

最终验收要求正常入口在没有外部会话及手动逐步调用时完成代表性真实任务，并有
失败/backoff、重启恢复、provider 调用及上传去重的实际证据。局部测试、独立素材
核验、Pro 审阅或准备包不满足该验收。既有生产 DISABLED、真实权限与安全拒绝、
未知提交、baseline 和完整质量门继续有效；目标本身不授权跳过这些边界。

成片通过字幕终审、题封联合质检、包审计及现行发布准入后，按长期授权默认直接发布，
无需再等频道主逐片确认。无人值守发布暂停开关为仓库根 `PUBLISH_PAUSED`（公开导出默认保留）与 `<AUTOSLICE_BASE>/PUBLISH_PAUSED`（如 `/opt/bilive/autoslice/PUBLISH_PAUSED`；新频道默认建好，人工确认后再移除）。
暂停在选片前和实际动作前重查，不强杀已提交的上传；
既有 UNKNOWN 隔离与后续公开核验规则不变。
manual lane 自动轮的暂停只拦无人放行的首发；人已看过并放行后若在等平台，自动轮按放行时的上传清单续投，
清单或封存包变了须重新审看并放行。
不得按标题、最新投稿或 Creator 列表顺序猜测 BVID，也不得重调该未决内容的 uploader。
进程非零并不证明远端没有副作用。

新 manifest 的 `content_identity` 从 hash-bound record 派生并现场重验。比较原视频 SHA、原 record SHA、候选别名/来源候选、
原 package locator，以及 record 中绑定的 clip-context 的录播时间段；重编码、改名或剪裁
来源重叠不会解除 hold，同一录播中的不相交片段可独立推进。最终媒体从零开始的时间轴不作为
源时间。上传查重门只拦「基本是同一条视频」（频道的要求）：
引用同一段录像的不同视频不算重复。源窗口重叠按同一 `source_sha256` 对两侧各自取并集后，重叠总时长须
同时不低于本次上传源窗口并集总时长和该条历史上传源窗口并集总时长的 80%（双向，含等号；任一侧无窗口或总时长为 0 则不据此匹配）才判同一内容。
80% 是行政对「同一条视频」的判据，不是频道主给的数字。重渲染、重编码、换候选 id 重切、首尾各多几秒仍是同一条；
合集、加长版、截短版、多题汇总即使用到已发切片的大部分画面也是不同作品，不被 hold。
精确身份（视频/record SHA、package locator、候选别名、同日 lineage）匹配不受此阈值影响。

本地 fixture 或 no-upload 验证不授权启动无人值守生产，不证明真实合格成片或公开发布完成。

## 机械验收与真实人工复核的分流（2026-09-14）

频道主最新要求：已验证的机械烧录流程及本次输入/输出检查正确时，不必每片再完整读/看一遍。
正常交付不额外增加全片人工或模型观看；流程/字体/布局变化与具体异常只做影响范围复核。
本段替代历史“每片完整观看”的普遍前置，不抹掉既有内容失败、原件缺口或真实发布权限。

普通新 BV 的当前代码本就不要求 `final_human_review`；不得在其现有 package/声文/边界/
标题封面/授权门外凭报告添加这一项。对有 recovery authority 的同 BV 包，正常机械路线复用当前 canonical auditor、同候选/目标/标题/封面/片头绑定和 create-only writer，输出
独立的 `lidousha-mechanical-delivery-review.v1 / VERIFIED_MECHANICAL_DELIVERY`。
`fresh_human_full_playback_claimed=false`、`new_upload_authorized=false` 必须保持；没有 reviewer
个人身份、伪造八项观看 observations 或补签旧人审。receipt 绑定当前 review manifest/audit、
实际 record/video/SRT/cover 字节与精确 publication authority；构建和使用时均重跑当前审计并
重新计算绑定，旧 PASS、损坏/漂移包、错 BV/CID 或未决内容不能借此放行。

`make-manifest --final-human-review <mechanical-receipt>` 仅是既有兼容参数名；validator 会按独立
schema 走机械重验，并继续拒绝新建 BV、越权、错目标及未知上传效果重发。接到这个入口不等于
已投稿。已有原稿+delta/C1 技术路线继续适用，不重建其历史证明。

正常新片首次公开后返修同一个 BV，使用 `new_bv_repair_authority.build_new_bv_repair_authority`
消费既有 `new-bv-publication-reconciliation-authority.v1`。它重验原 manifest、公开面、合集及
uploaded 四份精确证据，凭发布登记认稿（首发包可不在），再绑定 candidate/BVID/AID/CID 与新标题；
不写入历史 recovery registry，不以 upload ledger 代替证据。此 authority 仅证明原稿目标，
不授予新投稿或内容通过；当前包的所有 authority 表面、标题封面联合QC、机械验收和正常
same-BV 实时原稿/去重/完成验证仍须通过。

原稿已完成正常 title-only 返修后，完整媒体 successor 应保留那个已验证的当前标题。
record 的 `verified_title_repair` 必须经原生 `validate_title_repair_successor` 重放精确
receipt/input/result 和 predecessor 链，才能与不可变 first-publication 标题不同；只有
状态标签、计划稿或漂移的引用仍拒绝。当前包及 prepared handle 的字节绑定照常重验。

真正需要并实际完成人工复核时，其身份、具体 observations、
完整播放声明必须真实，不能把本机械规则解释成可以给人工复核 receipt 自动填 PASS。
复核人写实际观看的人：委托 agent 自审不等于 维护者 亲自观看，不得把复核人写成 维护者。
旧进行中事务按它原先封存的 receipt 继续恢复，不为切换验收类型重发平台变更。

## 快车道授权与串行发布边界

对 Claude line 947 穷举批次，候选点名错误修复完成即使用本页既有 package、manifest、
audit、授权和公开验收门进入上传；不新增频道主二次看片/复审。按频道主
[最新就绪优先指令](../reviews/2026-09-08-ready-first-publication.md)，已通过全部发布门的候选
先进入串行上传队列；较早候选未就绪不能卡住后面的合格片。就绪集合内优先时效性，其余
按原批次顺序选取；问题候选留在独立修复队列。candidate-private prepare/package/QC 可并行；transcription/AGY 之后仅 bounded per-cue
short calls 彼此并行，待字幕、媒体和标题输入冻结后 burn 与 cover 可并行；commit lease、formal state+journal、same-BV apply、upload mutation 与 queue
advancement 必须串行。mutation 完成后 public/Creator/section 三个 read-only probes 可并行，
但 joint acceptance 是屏障，三面收敛前不得释放下一候选。workflow 病因修复可并行推进，但
不能改写 artifact release critical path 或重新引入人工复审节点。`review_ready` 不是
publication 状态。

## 增量 receipt 与发布隔离

`incremental-artifact-audit.v2` 只说明当前版本相对上一版本哪些组件、cue、时间窗或封面 ROI
真的变化，以及哪些复核已完成。它不能把未变组件的历史 evidence 从 `FLAGGED` 或 hash
漂移状态中“洗成”有效，也不能把 `review_ready` 变成上传授权。上传工具仍在
副作用前现场重跑 package audit、标题/封面 QC、manifest hash 和 ledger；任一 current
record/media/authority 不一致都拒绝。

增量入口还必须封存产物角色；角色与 ancestor record hash 闭包必须写入最终 record 并绑定到
snapshot/manifest，CLI 参数只是显式声明，不是独立信任来源。`RELEASE_CANDIDATE` 才能进入发布门；
`DIAGNOSTIC_TRAINING`
只用于把流水线输出与人工真值逐项比较，强制 `RELEASE_EXCLUDED`，不能被较新的文件时间自动升级；
`HISTORICAL_EVIDENCE` 只能保留为不可变 parent，不能成为 current 发布产物。时间优先级只适用于
同一角色、同一 lineage。诊断样本默认保留，待无引用扫描、独立封存和清理授权完成后才可删除。

因此，旧修复即使内容上符合频道主要求，也必须先被重新绑定为同一 canonical package 的
`RELEASE_CANDIDATE`，通过本页所有现有门禁；较晚的流水线诊断输出不得取代它，也不得被误传。

部署树中的 `assets/lidousha/publication_registry.v1.json` 由
`DEPLOYED_AUTHORITY_MANIFEST.json` 以当前 `DEPLOYED_COMMIT` 封存，运行中的发布对账不得
改写这份静态文件。部署模式下，`state/publication_registry.runtime.v1.json` 是经 authority
hash 校验的新增发布投影；`load_publication_registry()` 读取静态登记并合并该 runtime overlay，
所得结果才是生产上传/封面闸口使用的有效登记。静态文件、`DEPLOYED_COMMIT`、
authority manifest 缺失、漂移、损坏或含 symlink 时，对账必须在任何 runtime/state/recovery
写入前失败关闭；完整部署树及其模式仍由 no-upload soak gate 验证。普通 Git/本地工作树仍按
原规则更新静态登记。

## 发布准入

- 上传前用 `scripts/check_external_duplicate_clips.py --package <包输入.json>
  --output <检查结果.json> --evidence-dir <公开响应目录>` 做同场外部切片只读检查。
  包字段见 `--help`（源绑定、参与者、成片时长、最终SRT、我方UP mid）。
  先查主播本名（按发布时间至多翻 3 页，到直播日开始为止；U432：他人切片多不带日期），
  再查日期、嘉宾与可选 `search_terms`，总计最多8个查询；只留标题或标签含主播名的结果（他人切片常只在
  标签里写主播名，标题用组合名）。只用公开接口，不登录、不下载；WBI 返回 `data.v_voucher` 等失败时改查 search/type，回执记 attempts。
  本名检索翻到直播日开始、全部查询成功，仍没有他人切片，记 `NONE_FOUND`；
  3 页翻满还没到直播日开始，记 `UNKNOWN`（`SEARCH_WINDOW_NOT_EXHAUSTED`）。完整重复仍须同场的日期和参与者证据。
  H62 原话（2026-10-25）：频道的要求。只有某一条外部切片独自覆盖我方
  全部字幕且时间对齐证明整个成片区间无多出秒数，才记 `FULL_DUPLICATE` 并不上传；
  禁止拼合多条外部切片的覆盖来拦截。`HAS_EXTRA` 列出相对各条外片确证多出的句子/秒数，
  可继续发布准入。先做 H62 时长下界：我方时长严格大于 `外片总时长 × 1.5 + 3 秒`
  （加速上限 1.5 倍，余量 3 秒）时，对该外片记 `HAS_EXTRA`。
  回执留外片时长来源及多出秒数下界；详情失败可用检索总时长，但不据此判 `FULL_DUPLICATE`。
  公开字幕不可得时（时长已证多出也读：别人是否已有这段只能从话里看），读取该 BV/CID 的公开 DASH 音轨（不取视频或混流），调用 `scripts/free_asr_client.py` 的 bcut 优先免费链取带时间的句子，
  仍交同一字符级单调比对器。外片转写按（BV、cid、音频 SHA-256）缓存，同一音频不重复转写，我方字幕照常重比；
  每家识别器单段限 `RECOGNISER_SECONDS`，被限流即按 Retry-After 记冷却换下一家，都被限流则等最早冷却结束（≤300 秒）；
  仍不行的一段，该候选本轮无结论，回执 `unfinished_parts` 写明，记未完成、不上传，下轮续比，其余照常比对。外片发布时间早于本片那段话发生的时间（录像名里的开录时间加偏移）时不可能含它，
  不转写，记 `HAS_EXTRA`（`PUBLISHED_BEFORE_SOURCE_MOMENT`）；这一条按检索结果的发布时间先剔除，再按比对上限
  （默认 20 条，从早到晚）截断，截断即 `UNKNOWN`（`VIDEOS_TRUNCATED`）。
  对不上单一偏移时看时间轴：我方连续至少 3 句在外片里以同一偏移（相差不超过 1 秒）对上，是一段对齐段；
  字没对上、但已对上的字落在相邻对齐段偏移上的句子也算进该段。对齐段之间偏移跳变即外片剪掉或插入了内容。
  我方在第一段之前、两段之间、最后一段之后的秒数，减去外片在对应位置的秒数的 1.5 倍（加速上限）再减 1 秒后
  仍有剩余，即确证多出，记 `HAS_EXTRA`（`TIMELINE_PROVES_EXTRA`）。一段对齐段都没有、我方至少 10 句、
  逐句对上字的不超过我方句数的 10%、且外片转写每秒至少 1 个字，即外片不含我方的话，记 `HAS_EXTRA`
  （`NO_SHARED_SPEECH`）；对上字的句子多却连不成对齐段（外片加速或逐句剪过）记 `UNKNOWN`
  （`FOUND_SENTENCES_WITHOUT_TIMELINE_RUN`），外片转写过稀记 `UNKNOWN`（`EXTERNAL_TRANSCRIPT_TOO_SPARSE`）。只留公开音频 URL、字节数、SHA、ASR provider 和转写
  回执；临时音频无论成败都删。ASR 字词或时间不确定仍为 `UNKNOWN`，
  不因转写文本大致相似放宽完整覆盖门。检索或转写失败、场次不明、字幕差异
  或时间无法确证时记 `UNKNOWN` 并说明原因，不因本检查拦截。字幕内缺字不直接证明视频缺句。
  未决原因逐条写入回执 `unknown_reasons`。回执版本 `external-duplicate-check.v2`；手推线读到比对过的外片却没有对齐段字段
  （主机上的检查器比手推线旧）即报错停下，不跳过。
  回执的 `overlap` 回答“这段别人是否已经发过”：`OVERLAP`（写出与我方共有秒数最多的那条外片、共有秒数和我方在
  对齐段外的句数、秒数）、`NO_OVERLAP`（每条外片都比过且都不含我方的话）、`NONE_FOUND`、`UNDETERMINED`（逐条原因）。
  检索有界，`HAS_EXTRA` / `NONE_FOUND` / `UNKNOWN` 不创造上传授权。超过 30 分钟的视频是录播，不比对，也不算他人切片。
  音轨请求带 `Range: bytes=0-`（不带时 CDN 回 567）。手推线第 0 步用 `source_preview` 查，
  第 10 步首发前用 `final` 复查（`--upload-account required`：本机上传账号算我方）。

  比对先做 NFKC、大小写、去标点规范化，在单条外片内对连接的字符流做单调一对一
  对齐，不要求两次 ASR 断句相同。精确公共块之间或首尾长度相等、至多连续 2 字的
  替换，相邻精确块合计至少 6 字时记疑似 ASR 替换；保留原字，不用同音词表改写证据。
  每句覆盖率为精确匹配字数除以 `max(我方句长, 对应外片字符跨度)`，达到 80% 记为覆盖；
  少于 6 字的短句必须精确连续命中。80% 允许八至十字短句中的一个孤立错字，2 字上限避免
  把整段不同表达当作错字。回执逐句列出精确字数、替换/未映射字数、覆盖率及对应外片字幕
  的包围时间区间；该区间不是字级时间估计，只有与外片字幕首尾实际重合的边界才作时间锚。

  容错路径仍须至少两句不同、各含至少 6 个精确字且在双方各只出现一次的有效句及至少
  两个边界锚。`FULL_DUPLICATE` 另须所有句均覆盖、全篇精确字覆盖率至少 90%、全部字符
  （含受限替换）连续映射且无插入/删除缺口；90% 限制全篇容错预算，不是经标注集校准的
  ASR 置信概率。受限替换另须经既有 `acoustic_pinyin.text_pinyin_tokens` 确认去声调拼音相容；
  此约束不是重新听取音频或语义等价证明。缺少可选 pypinyin 依赖、拼音不相容的近形字或
  实词替换只能作为覆盖诊断，不能据此阻断。
  时间门与原精确路径相同：全部锚偏移差小于 1 微秒，且包含完整媒体区间（含无字幕首尾）；
  轻微 ASR 时间漂移仍是 `UNKNOWN`。部分覆盖只在至少两个唯一有效句
  的锚偏移差不超过 0.25 秒、且我方媒体区间超出外片时证明 `HAS_EXTRA`，列出可证实的
  外片区间外句子与多出秒数。`unmatched_sentences/unmatched_seconds` 列出未覆盖字幕和
  时间并集，仅作诊断；区间内部未命中不证明视频缺句。乱序、重复短句或多片拼合均不能
  绕过这些条件，原精确完整证明、时长下界、同场/UP 身份门及 UNKNOWN 不拦截保持不变。

- 新生成的谈话投稿和同 BV 视频修复 manifest 必须消费 [80](80-package-delivery.md) 的最终
  声文对应证据；`make-manifest`、`verify` 与实际变更前重读包内见证并重新计算检查结果，
  缺失、整体错位、锚点不足和哈希漂移均拒绝。已冻结、正在平台审核中的旧修复事务继续按
  既有 resume 合同校验原字节；仅换封面且已有 scope 证明视频未变的事务不重新调用 ASR。

- 每条都需频道主明确授权；manifest 存授权原话，工具不能替他创造授权。
- publication registry 的人工搁置不靠删历史解除：频道主明确放行后改为 `released_for_upload`，
 保留放行日期/原话与剩余准入门；它只解除 `hold_pending_review`，不等于 audit 通过，也不触发上传。
- 新投稿只接受 `authorized-upload-manifest.v3`。它必须绑定同 stem 的最终视频、封面、
 record、SRT、review manifest、冻结标题、最终 tags、StoryContract 与当前 package audit。
- package audit 必须为 `lidousha-review-package-audit.v2`，policy epoch 精确等于
 `2026-09-17.host-only-v4-package-binding.v7`。audit schema 仍是 v2；policy fingerprint、
 auditor source hash 与完整
 portable `audited_inputs` 闭包有效。上传器在任何副作用前重跑当前 canonical auditor、
 严格 SRT 与共享标题门，并要求结果与 manifest 绑定一致；自报 `passed:true` 不算。
- HOST_ONLY v4 publication 还要求 manifest item 的 `lidousha-host-only-v4-package-binding.v1` 现场
 重放通过：canonical receipt、comparison、reference、final cover 必须都是包内 canonical regular
 file，四面 SHA 闭合，receipt 与三面 generation verification 完全相同。缺 binding、旧 v1 successor、
 任一 artifact 缺失/漂移、locator 逃出包根或经过 symlink，都以
 `COVER_HOST_ONLY_V4_PACKAGE_BINDING_MISSING_OR_INVALID` 阻断。安全 v2 successor 即使 audit 通过也只到
 ready-unpublished，不能自行产生上传权。
- talk 标题统一 profile 前缀 envelope（默认 profile：`【李豆沙】`），song 精确目录式；人工正文不能绕过外壳、长度或
 结构门。tags 必须逐项等于 audited record 的冻结结果。
- normal consumer 的研究输入必须在 title staging/source-fact receipt 中带路径或内容 hash、
 适用范围和候选取舍；研究是编辑选择依据，不替代最终 SRT/同片上下文的事实裁决。上传 tags
 以最终 SRT 和当前 manifest title 生成，来源核实的作者/作品只进入候选池，由 CPA 逐项记录
 `INCLUDE`/`EXCLUDE` 及理由；不按人名数量凑满，也不猜测 ASR 音近字。
 若 ordinary record 没有本片研究投影，仍消费已部署 profile 的 `title_style` 与
 `upload_tag_policy` 通用方法，并在 `editorial-research-consumption.v1` receipt 中记录
 `candidate_projection.status=INAPPLICABLE`、`record.selection_scorecard` source/hash、适用范围和
 `inapplicable_reason`；继续使用最终 SRT 与同片上下文，不读取未部署的 reports。
- normal tag consumer 默认从当前 SRT 同 stem 的 `.publish.json`（staging）或 `.record.json`
 （后续重处理）读取 `source_entity_candidates`/`entity_candidates` 的显式投影；sidecar 必须
 绑定当前 title 与 SRT hash，且只接受 `CONFIRMED`/`VERIFIED`、逐字出现在当前标题或最终 SRT
 的作者/作品/人物候选。它把这些候选交 CPA 做逐项 INCLUDE/EXCLUDE，并在
 `source_entity_candidate_projection` 中记录路径、sidecar hash、输入 hash、适用状态与拒绝原因。
 `source_fact_review.entity_context` 的 identity/spelling-only 规则、未核 ASR 名和未部署 reports
 不会自动变成 tag 候选；缺 sidecar 时仍消费已部署通用方法，并披露 source-specific 候选层缺口。
- 新 BV 没有当前 audit + CPA 标题/最终封面联合质检 receipt + `AUTO_UPLOAD` manifest +
 artifact hash gate 就不得发布。联合质检不是操作者看完后可以旁路的口头步骤：必须通过
 `make-manifest --title-cover-qc <receipt>` 冻结进
 `package_attestation.title_cover_qc={path,sha256,bytes}`，随后 `verify` 与 `upload` 都现场重读
 receipt 与最终封面字节。
- exact same-BV repair 不消费 `AUTO_UPLOAD`；它只接受 exact closure COMPLETE、当前 audit、
 authorized manifest、最终感知 receipt、recovery publication authority 与 artifact hash
 全部绑定的既有稿修复 lane，并继续保持 `upload_allowed=false`。
- 授权上传/修复的证据必须 commit；媒体本身不因此入库。

## 新投稿流程

1. 在审片字节冻结后，以完整投稿标题和同 stem 最终 `.cover.png` 运行 CPA 联合图像质检。
 receipt 须为 `lidousha-title-cover-joint-qc.v1`，精确绑定 record 的 `candidate_id`、完整
 `title`/UTF-8 `title_sha256`、最终绝对 `cover_path`/`cover_sha256`；只能接受
 `selected_provider=cpa` 且内嵌 `cpa-frame-witness.v1` 为 `provider=cpa`、
 `status=OBSERVED`、图片路径/hash 等于最终封面、可解析的 witness answer 与 `verdict` 完全
 相等。最终 `status=PASS`、顶层 `pass=true`，且 verdict 必须同时满足：
 `lidousha_primary=true`、`thumbnail_readable=true`、`physical_text_line_count` 为 1 或 2、
 `single_clear_hook=true`、`text_overcrowded=false`、`title_cover_aligned=true`、
 `unrelated_or_misleading_elements=[]`、`pass=true`。任一不确定、AGY 代答、无关/误导元素、
 主体不突出、破碎钩子或三行以上叠字都 BLOCK，先重做封面/标题。
2. 在上述 receipt 和审片字节冻结后运行 `make-manifest --title-cover-qc ...`，只引用 package 内
 最终文件与频道主授权原话。普通新 BV 缺 receipt 直接拒绝；exact same-BV repair 继续走下文
 `--final-human-review` carrier，按前述机械/真实人工 schema 分流。
3. 先运行 `verify`；它必须重算全部 hashes、current audit、联合质检语义与政策绑定。
4. `upload` 只从 manifest 取路径/标题/元数据，不另手输参数。ledger 硬拒同 artifact
 重传；拿到 BVID 后不为“再取一次结果”重跑上传。
5. 合集取自频道 profile 的 `season_routes` 资产（谈话切片走 `talk` 路线，见
 `src/autoslice/lane_publish/manifest.py`）；频道没有该路线则在发出任何东西前停下。发布未精确入集不算
 完成；已投稿但合集/公开验证未闭环时重跑 `upload` 续接，绝不重传。

滚动 24 小时配额到 10 条或 21566 仍在封锁期时停止新投稿。配额不降低内容/审计门。

## 撤掉人工复看的判据（U452，2026-11-23）

连续 10 场直播的人工复看都没有要改的，就可以撤掉人工复看、直接自动上传（要求 §4）。仍逐条看过才传，`PUBLISH_PAUSED` 不动。
传前改过、发布后谁查出要改的，各记一行进频道资产 `review_findings.jsonl`，每行落成检查。`review_streak.py` 按直播日算连续无改场次（有账或有同 BV 修订即不干净），第 10 步写进
`review_streak.json` 和 note，`status`、`review-streak` 可读；到 10 场报频道主，他点头才撤。

## 已发稿修复：只改同一个 BV

字幕、边界、片头、视频字节、标题、封面或 tags 的修复都编辑原稿，不新建 BV、不删稿。
唯一入口是
`scripts/lane_publish.py repair-plan / repair-run / repair-status / repair-verify-live`，
核心状态机在 `src/autoslice/lane_publish/repair.py`。legacy `swap_video_p.py`、
`bili_archive_tool.py replace`、裸 API 和手工 append/edit 仍禁止。

### 仅换封面的窄路线

当且仅当视频字节、字幕、标题、简介、tags、分区、版权、source、唯一 P/CID 与 exact-section
成员关系全部不变时，才可用
`scripts/lane_publish.py cover-repair-plan / cover-repair-run /
cover-repair-status / cover-repair-verify-live`。它不 append、不换 P、不建新 BV，不能用来
修视频、字幕、标题、tags 或合集标题。`scripts/bili_cover_edit.py` 已 fail-closed，旧的
`bili-cover-edit-receipt.v1`、Creator 单面“URL 变了”或一次 edit 返回码都不是发布证据。

该路线仍用当前 `authorized-upload-manifest.v3`，并重放 same-BV
`final_human_review` 与**精确绑定新封面和当前完整标题的 CPA**
`lidousha-title-cover-joint-qc.v1`（cover-only 必需）。plan 冻结 manifest/hash、维护者 授权、publication authority、全部 package
attestation、新封面路径/hash/bytes、旧 Bilibili cover asset identity、唯一旧 CID、完整非封面
metadata，以及 Creator/public/public-tags/exact-section 四面快照。任一面不可用或不一致、
非单 P、CID/AID/BVID/section 不等于 publication authority、或 manifest 目标 metadata 除封面
外与线上不同，都在远端写入前拒绝。

该 BVID 此前走过 same-BV 视频置换、当前 CID 已不等于原始 publication authority 时，
给 `cover-repair-plan` 显式传
`--predecessor-completed <same-bv-repair-completed.v1>`。planner 重放该 completed 的旧 plan、
journal 与 CID 闭环；fresh snapshot 只允许 Creator/public cover asset 与 predecessor snapshot
不同，其余字段和 topology 必须精确相等。这样承认已完成的视频置换，但不能用
弱 cover receipt 或裸 CID 绕过前序证明。

操作顺序固定：

1. `cover-repair-plan --dry-run` 做只读四面观察；确认后去掉 `--dry-run` 再跑，create-only 写 `same-bv-cover-repair-plan.v1` 和 hash-chain journal 的
   `PLANNED` 行。
2. 先 `cover-repair-status`，再 `cover-repair-run --dry-run` 看下一动作；真执行用所有投稿/修复
   共用的 `upload.lock`。
3. runner 先 fsync `COVER_UPLOAD_INTENT`，再上传 manifest 冻结的同一封面字节。只传 cover asset
   不改稿件；此步崩溃时，只有线上 archive 仍等于 plan `before` 才可重传同一字节。
4. asset URL 被验证为 Bilibili `/bfs/archive/<hash>` 后，runner 再次读取 Creator 原始稿件，
   要求 BVID/AID、全部非封面 metadata 和完整 videos/CID 列表仍与计划一致。随后先 fsync
   `EDIT_INTENT`，由 member API 从这次 fresh view clone payload，只换 `cover`(单P名=标题)。
5. `EDIT_INTENT` 后不论成功、timeout、断连或崩溃，恢复只 poll，绝不再 edit。Creator/public 封面只能处于冻结的 old asset 或本次 uploaded new asset；其他字段、
   CID、section 任何第三值进入终态 `BLOCKED_DRIFT`。
6. Creator/public 都是 new asset（与 old 相同亦然）、其他字段与唯一 CID 不变、exact section
   仍精确才记 journal `VERIFIED`。随后 `cover-repair-verify-live --out ...` 重读四面，
   与终态 snapshot 一致后 create-only 写
   `same-bv-cover-repair-completed.v1`。该 receipt 明示 `unchanged_cid`、old/new cover、manifest、
   plan、终态 journal row 与 fresh snapshot；不靠 upload ledger，不冒充视频置换的
   `same-bv-repair-completed.v1`。成功后同一命令把该 receipt 作为
   `VERIFIED_SAME_BV_COVER` authority 接入 publication reconciliation/runtime overlay；本地投影
   失败返回 rc=6，只重跑 fresh-verify/reconciliation，不再 edit 线上稿件。

多稿在同一 upload lock 下
逐稿执行。禁止旧脚本、手工 API、跳过 CPA 联合质检或只看 Creator 单面。

执行前确认工具 source 与本次授权的远端部署/私有冻结快照一致（host 见
[10](10-source-recording.md)，不得默认选旧 `free`），目标修复包通过本页发布准入，并先做真实
dry plan；本地有代码/测试不等于 production 可用，也不等于线上稿件已修复。

同 BV 的顺序固定为：

1. 先证明 `exact-talk-contract-closure.v1.status=COMPLETE`，且最终 state、重建 manifest 与
 selection contract 的 candidate 集合完全相等；整包未闭合时，不为已完成子集先建
 repair plan；
2. 冻结最终包，重建兼容名称的 pending-human review manifest，运行 current canonical package audit；
3. 正常使用独立机械 receipt；只有实际选择人工复核时，才由真实观看者填写
 observations。不得把人工全片观看作为每片默认
 前置，也不得给未观看的人工 receipt 补签；
4. `make-manifest --final-human-review ...` 同时冻结 package/audit/receipt、publication
 authority 和频道主的修复授权原话；缺 receipt 的 recovery manifest 直接拒绝；
 `make-manifest` 是新投稿与同 BV 修复共用的无副作用冻结入口，已登记 BVID 的 publication
 authority 在这里必须保留并允许生成 manifest；“已发布不得新建 BV”的 registry gate 只在
 普通 `upload` 副作用入口硬拒。否则会在 `repair-plan` 读取 authority 之前把唯一合法修复
 lane 自锁死；
5. `verify --manifest ...` 重跑 current audit、hash 与 receipt validator；
6. 先 `repair-plan --dry-run`；它必须先用显式 biliup cookie 对目标 BVID 运行只读
 `biliup show` 登录 canary，再读真实 Creator/public/section 单 P 事实。确认后才运行
 `repair-plan` create-only 落 plan/journal；Creator/public 已一致、但 exact section
 episode title 仍是唯一历史旧值时，planner 必须把该值冻结进 `before`，
 不得因待修复的 section 标题自锁；之后仍只能在 Creator/public 已收敛
 到新 CID 和目标 metadata 后，通过已有 one-shot `SECTION_TITLE_SYNC` 状态修复。

   若本次授权范围明确为“只修点名内容”、而当前已发稿的 tags 必须原样保留，可显式传
   `--preserve-existing-tags`。这不是任意 metadata override：manifest、current audit 和最终人审
   仍完整重验；planner 必须 fresh read Creator/public，并且两面 tags 都非空、无重复、规范化后
   完全相等。只有 `tags` 可从该 live 集合冻结为 target，plan 必须保存 typed hash-bound
   preservation receipt 和 manifest 原 tags；title/desc/tid/copyright/source/cover 仍只取 manifest。
   未传 flag 的默认行为不变。runner/status/resume/verify-live 都重放 receipt；tags 或任何其他
   metadata/identity 漂移一律 fail-closed。
7. 先 `repair-status`，再 `repair-run --dry-run`；最后只用 `repair-run` 执行或幂等 resume；
8. 每次 resume 前后均可用 `repair-status` 重验**本地** plan/journal/receipt 闭包；它不访问
   线上，也不能证明当前公开态。`repair-run` 进入 `VERIFIED` 后还必须运行
   `repair-verify-live --out <same-bv-repair-completed.json>`，重新读取
   Creator/public/public tags/exact section；只有 fresh snapshot 与 journal 的 VERIFIED
   snapshot 精确相等并 create-only 生成 completed sidecar，才算公开验收闭环。

同 BV `repair-plan` 只接受 authorized manifest 顶层 hash-bound
`recovery-same-bv-publication-authority.v1`。该 authority 必须由包内 record 与 review item
两面精确投影；命令行 `--bvid` 在 adapter 构造和任何网络 observe **之前**就须与 authority
BVID 相等。只读 live snapshot 随后还要证明 Creator/public/section 的 AID 与旧单 P CID 均
等于 authority；`same-bv-repair-plan.v2` 冻结该 authority，repair-run/status 每次恢复都与 manifest
重验。这样不能把 A 包靠错误 CLI 参数指向 B 稿件。

若同一 BVID 已完成过一次同 BV 修复，publication registry 中的原始 CID 仍保持不可变；
后续 `repair-plan` 不得靠裸 CID 覆盖绕过。必须显式传
`--predecessor-completed <same-bv-repair-completed.v1>`：planner 会重放 predecessor plan
及其 hash、冻结的 manifest/replacement/人工复核 envelope、hash-chain journal 的终态
`VERIFIED` 行和 completed fresh snapshot，并要求本次 fresh Creator/public/exact-section
单 P snapshot 与该 completed snapshot 精确相等，才把 predecessor 新 CID 冻结为本次
`before`。前序 `VERIFIED` 行证明的是**当时已通过完整准入并完成的历史 CID 迁移**；后续
review-package refresh 可以更新旧包内 `review_manifest` 等可再生产路径，不得因此反向撤销
已经完成的线上迁移。planner 因而只重验前序 plan 文件 hash、冻结 envelope、journal
bindings/终态与 live snapshot，不重新把旧包按今天规则发布一遍；本次 replacement 仍必须
逐项通过当前 manifest/audit/final-human-review 全量准入。completed/plan/journal 任一路径、
hash、candidate/BVID/AID、CID 拓扑或 fresh live 面漂移都 fail closed。共享 journal 只允许
前一 owner 已 `VERIFIED` 且新 `PLANNED` 行显式绑定其终态 row hash 的单链移交，禁止分叉或
并发抢占。

1. `repair-plan --manifest … --bvid … --out … --journal …` 先重跑 manifest/audit，再只读
   Creator/public/exact section；只接受同 BVID/aid、公开 state=0、Creator 恰一 P、public 与
   section CID 同一且 section membership 恰一条。plan 与初始 journal 都 create-only，绑定
   manifest、视频/封面 hashes、目标 metadata、旧 CID、BVID/aid 与 season/section。
2. 与新投稿共用同一把上传锁。journal 为 hash-chain
   `same-bv-repair-journal.v1`；截断、改写、非法跳转、同 BVID 被另一 plan 占用或 artifact
   漂移都拒绝执行。
3. 先用 `repair-status` 和 `repair-run --dry-run` 查看本地状态/下一动作；两者不做远端写。
   其中 status 完全不访问远端，dry-run 仍须通过只读 login canary。真执行只用 `repair-run`，
   它可以跨进程反复 resume，返回 `0=VERIFIED`、`6=仍在安全等待/推进`、
   `5=BLOCKED_DRIFT`。多稿修复必须在同一 upload lock 下逐稿顺序执行，不得并发 append/swap。
4. 状态为 `PLANNED → APPEND_INTENT → APPEND_AMBIGUOUS → TWO_P_READY →
   SWAP_RETRYABLE → CREATOR_SINGLE_NEW → PUBLIC_PENDING → VERIFIED`；若唯一未收敛面是
   exact-section episode title 仍精确等于修复前标题，则中间允许
   `SECTION_TITLE_SYNC_INTENT → SECTION_TITLE_SYNC_AMBIGUOUS → VERIFIED`。任一确定性身份/
   topology/metadata 漂移进入终态 `BLOCKED_DRIFT`。普通 `repair-run` 不得离开该终态。
   禁止手改或截断 journal。
5. `APPEND_INTENT` 先 fsync 再且只再调用一次 existing-BV append；之后即使进程崩溃、响应
   丢失或 append 效果迟到，也只能 poll live Creator，绝不二次 append。找不到唯一新增 CID
   就停在 ambiguous，三 P、重复/未知 CID 直接阻断。
   **append 后简介截断**：biliup 0.2.4 的 append 走 app 端重新提交整稿，app 简介上限 250 字，
   原简介更长时 append 自身就会把 Creator（及随后 public）的 `desc` 截成前 250 字（或其去尾
   空白形式）。这不是漂移。放宽只用于 append 之后的对账与 swap 重试/传播中判断，且只放宽
   `desc`：它须等于修复前原文，或在原文超过 250 字时等于其前 250 字；其余 metadata
   （title/tags/cover/tid/copyright/source）、旧 P 与新 CID 及 filename、P 数、BVID/aid、
   public 状态与 CID、exact section 一律精确比较。`PLANNED`（append 之前）仍精确比较，
   append 前已被截断照常阻断；swap 仍写回完整简介，`VERIFIED` 与 `repair-verify-live`
   仍要求四面简介与目标完全一致。
6. swap 只允许保留 journal 已冻结的新 CID，并以同一 metadata/cover asset identity 重试；
   21540 或 timeout 后先读 live state，只有仍是原两 P topology 才重发完全相同 payload。
   Creator 已成为唯一新 CID 后只读收敛，不再 edit。
7. `PUBLIC_PENDING` 默认只轮询瞬时不可用/未传播的 public、tags 与 section。唯一机械
   收敛例外是：Creator 已为唯一新 CID 和完整目标 metadata、public 已为同一新 CID 和完整
   目标 metadata、exact section 内 BVID/AID/CID membership 恰一条，且 episode title
   **仅仅**仍等于 plan 冻结的修复前标题。此时先 fsync `SECTION_TITLE_SYNC_INTENT`，fresh
   重读 episode/season/section/order 与单 P CID 身份后，只调用一次原 episode title edit；
   无论成功、超时、响应丢失或进程崩溃，之后都只能 poll，绝不二次 edit。标题是第三种值、
   public 尚未到目标态、身份不全或任一其他字段不一致都不得机械同步。只有
   Creator/public/exact section 的 CID、title/desc/tid/copyright/source/tags/cover 与 section
   episode title 全部一致才进入幂等终态 `VERIFIED`。
8. `VERIFIED` 是 journal 记录的那次线上快照，不代表以后仍未漂移。随后必须运行
   `repair-verify-live`：它先重验 plan/manifest/journal，再做只读 login canary 和四面 fresh
   observe，要求规范化 snapshot 与终态 journal row 完全相等。成功后以
   `same-bv-repair-completed.v1` 原子 create-only 写证；目标已存在、线上漂移或任一面不可用
   都拒绝且不覆盖旧证据。

同 BV replacement 的完成证据必须持久化并同时证明：

1. 修复字节先通过当前 manifest/audit v2；
2. append 后 Creator 恰为旧 P + 新 P；
3. swap 后 BVID/aid 不变，Creator 恰一 P 且 CID 为新 CID；
4. public `state=0` 且 public CID 为新 CID；
5. public 与 Creator 的 title、desc、tid、copyright、source、tags 精确一致；
6. 目标 section 中 membership count 恰为 1、episode title 与最终发布标题精确一致，
   public season title/display 正常；
7. Creator/public 不存在本次修复产生的第二个重复 BVID；
8. replacement/public/season evidence、终态 journal row 与 fresh
   `same-bv-repair-completed.v1` sidecar 已入库并 commit。

`scripts/swap_video_p.py` 只完成 P 置换，不单独证明上述八项，永远不得把它当作发布闭环入口。

## 公开验收

`repair-run` 只有在以下四面同时匹配时才记终态 journal `VERIFIED`；随后
`repair-verify-live` 必须再次观察同样四面，fresh snapshot 精确一致后才 create-only 生成
completed sidecar：

- B 站 public view（可见、最终 CID/标题/简介/分区/版权/source/合集）；
- public tags；
- Creator archive view（唯一稿件、唯一 P、完整元数据）；
- 精确 season section API（唯一 membership、episode title 精确）。

公开/创作中心任一面尚在转码、重审或传播中，状态就是 `posted_unverified`；后续只能复验/
补合集，不得重复上传。

上述四面证明稿件身份与元数据，不单独证明观众播放到的成片正确。发布/换片后的主会话
验收还应绑定该**最终 CID** 的真实可播放媒体，确认片头、字幕呈现、关键修复窗和结尾，
并检查音轨没有漏段/错位。平台转码后 SHA 通常不同，不能要求 CDN 字节等于上传字节，
也不能因只有 metadata 成功就跳过播放面。无法取得播放面证据时须单列未验收项；
不能借此重传已成功提交的稿件。复用既有音频听证须说明其与当前音轨的对应关系，
不得把 ASR 文本、视频抽帧或一次相关性计算写成新的实际听证。

## 公开真值回写

合并稿还须消费 [20-selection.md](20-selection.md) 定义的已验证候选覆盖关系；仍只有原稿一个 BV，不把源候选重新当成新投稿。

公开验收闭环必须在同一次命令中幂等对账 publication registry 与逐日 runner state；只拿到
BVID、只写 upload ledger 或只生成 completed sidecar 都不能把命令报成完成：

- 新 BV 只接受当前 manifest、`VERIFIED_PUBLIC` public/Creator/exact-section 证据、
  `IN_SEASON_PUBLIC`（或 manifest 明示 opt-out）证据和 `authorized-upload-result.v3` 的完整
  hash 闭包。ledger 行不是出版真值，不能单独触发回写。
- same-BV 只接受 create-only `same-bv-repair-completed.v1` 的
  `VERIFIED_FRESH_LIVE` authority；journal `VERIFIED` 或历史 registry 行不能替代 fresh
  completed sidecar。
- 强证据先写 create-only reconciliation authority 和部署外 runtime registry overlay，再投影
  committed registry 与所有匹配的逐日 state。candidate 原身份字段不得被线上 CID 覆盖；
  state 行改为 `published`，保留 `prepublication_status`，线上 CID 单列 `published_cid`。
- BVID 冲突、authority/hash 漂移、同 candidate/date 重复行、找不到唯一 state candidate 或
  任一写入失败均返回 rc=6，保留已经完成的线上事实并提示只重跑 `upload` 或原
  `repair-verify-live`；绝不重传视频。若 same-BV completed sidecar 已由上次 create-only
  成功写出，重跑只允许其内容与 fresh closure 除时间戳外完全相同，并仅续做本地对账，
  不覆盖 sidecar、不调用远端变更。
- runner 每次读 state 都重放 hash-valid runtime overlay，使“公开成功后进程在 state 写入前
  崩溃”能够自动收敛；overlay 损坏或 authority 漂移时 fail closed 为
  `publication_reconciliation_blocked`，不能把旧 `candidate_rejected`/`review_ready` 当成
  当前发布结论。
- 若所需 canonical `state/<date>.json` 与其 `.bak` 都不存在，强证据仍可完成
  runtime/static registry 对账，但不得凭公开事实伪造候选集或整日状态。命令会在每个适用
  runtime root 下 create-or-append 独立的 `state/publication-recovery/<date>.json`，其 schema
  为 `publication-recovery-projection.v1`、`projection_kind=PUBLISHED_TARGET_ONLY`，并固定声明
  `original_state_status=MISSING`、`original_candidate_set=UNKNOWN`、`day_completion=UNKNOWN`。
  `entries` 按 candidate 追加，保留字符串 `candidate_id`/`cid` 身份，另列数字
  `published_cid`，并绑定完整 hash-validated publication mapping；同日第二个已发布候选只能合并
  到既有 sidecar，不能覆盖不同 authority、BVID 或 publication tuple。该 sidecar 不是公开 authority，
  不含 `picks`、`songs`、pending 集合、`publication_closure` 或 `prepublication_status`，也不参与
  day closure/terminal 判定。runner 发现缺失 state 但存在该 sidecar 或该日期 runtime registry 时，
  只返回内存 `publication_reconciliation_blocked`（明确 original state/candidate set unknown），
  直到真实 state 恢复；已有 state 但目标缺失或重复仍拒绝 overlay。

## 安全边界

- cookie、token、BVID、season/section ID 与当前登录态都从 live 环境读取或由工具验证，
  文档中的历史数字不构成 authority。
- `do_upload.sh`、裸 `biliup`、legacy app uploader 和历史 memory playbook 都不能绕过
  authorized manifest。
