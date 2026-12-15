# 80 打包与交付

> **公开版使用提示**　本页也记录维护和历史流程。以下文件未随公开版提供，相关命令仅供参考。
> `deploy_oci3_shadow_autoslice.sh`、`export_oss_snapshot.py`、`materialize_operator_reviewed_subtitle_baseline.py`

## 本步要求

执行者先读本节：一条一行，括号里是编号，频道主原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 不加转场；封面与编码并行（U25、U26）。
2. 算力溢出只在无请求时 ssh 到算力主机的 /data，用完即清（U17、U657）。
- 另见 README 总则第 11、12 条（提速先解最大耗时、原子替换不抢锁；H88、H104、C1、H50、COST-07）
- 另见 90 步本步要求第 6、7 条（小修复逐个上线、返修先改最影响的）

历史内容见 `git log -p -- docs/pipeline/80-package-delivery.md`。


## 资产写入先查绑定面

任何自动或审核后对 profile 资产键的写入，先调用
`src.autoslice.asset_write_bindings.asset_binding_surfaces(key)`。2026-12-07 之前，绑定面来自旧 runner
（阶段快照、Song 证明闭包、广域指纹、包审计策略、封面检查点、运行时绑定），这些已删除；手推车道在
步骤运行时读取 profile 资产，不写任何绑定其字节的回执，因此现在没有任何资产键有绑定面，这类写入随时可做
（`WRITE_ANYTIME`）。车道某一步开始在回执里绑定资产字节时，在该模块登记它的绑定面，部署类变更规则随之
重新适用。

人设台账接受新修订不立即写 `persona.md`；显式 promote 遵循上述规则。迁移台账须保持渲染结果与已提交
`persona.md` 逐字节相同。

普通入口 `scripts/promote_persona_projection.py --profile-id ... --inflight-inventory <清单>`
默认只读。清单 schema 为 `persona-inflight-inventory.v1`，字段为 `profile_id`、`scope`、
`captured_at`、`complete` 和 `entries`；只能由当前部署 owner 从本次真实在途集合提供完整清单，
空清单同样必须明确 scope 与采集时间。工具不把缺清单当作没有在途候选。
没有绑定面时，清单里的任何 entry 都被拒绝。
每条 entry 包含 `candidate_id`、`surface`、`receipt_path`（相对清单目录）、
`receipt_sha256`、`asset_path_pointer`、`asset_sha256_pointer`、`pinned_deploy_sha`、
`exact_contract`、`terminal`。两个 pointer 为 JSON Pointer，指向原始回执中的资产路径与
字节 SHA。
工具重开回执核 SHA，再核资产路径和当前 persona SHA；缺明确字节回执时列为 unknown 并阻止 apply。清单完整性、候选归属和终态由
部署 owner 在本次采集时核实；历史清单不能代替当前盘点。

dry-run 输出 `plan_sha256`。部署 owner 核对在途清单后，显式指定 `--apply
--expected-plan-sha256 <值> --deployment-epoch <部署批次>`；执行前重读输入和全部回执，
任何计划漂移均拒绝写入。未终态的钉部署或 exact 候选一律推迟，不用任意标记绕过隔离确认。
工具只原子更新选定投影；提交和正常部署仍由部署 owner 完成，不把本地 apply
当作部署成功。审核回复和转录方法见 [41](41-semantic-repair.md#终审字幕之后的人设事实审核)。

## 非歌切候选封面的交付闭包

新 skill 成品除既有字幕、烧录、边界、人物和最终像素证据外，必须完整交付
<delivery-name>.title-cover/choose.json 与 artifacts 表列出的文件，包括固定文案、
最终 SRT、各候选图、比较图、素材来源/hash、CPA 原始图像裁决及逐项得分理由。
普通 prepare/commit 按同一事务逐文件封存；失败重试整组目录使用一致的 retry 前缀。
日常 manifest 将其投影为 cover_choices/<candidate>/choose.json，写 cover_choice 与
cover_choice_sha256。title_cover_package.py 在导入与审计时重算候选选择，比对当前
candidate/最终字幕/封面，再回放实际字体与最终像素；缺文件、原图/文字/得分或哈希漂移拒绝。
字体本体不入交付包，审计机器须有部署 owner 安装的私有字体绑定（官方或 70-cover 规定的精确批准本地来源）。
OFFLINE_TEST 生成物明确拒绝作为可投稿证据，工程测试不能冒充真实 CPA 或生产成品。
歌切和已冻结历史包仍重放各自原合同。当前方法 authority 见 [60](60-title.md)、[70](70-cover.md)。


最终边界见证保存其实际消费的完整源审查；较晚同问题的源审查不覆盖该原件。历史缺件仅从
逐哈希验证的冻结快照恢复完整原像及确定性 endpoint，完整摘要必须精确命中原见证，再装入
便携包。人工序列边界 owner 在包内验收时重放原 ledger、原生词时观察及实际字幕。

包审计对 record 内所有终审结构的 `unresolved_findings_disclosed` 执行未解决门
（`src/autoslice/unresolved_findings_gate.py`）：只有上述统一保留裁决并集通过，其余任何
行都以 `POSTBURN_UNRESOLVED_FINDINGS` 阻断，规则见 [41](41-semantic-repair.md)。

显示长度与行数审查按歌切包内实际 ASS 的真实事件进行；同时重验其与当前歌词 SRT、最终视频的
hash 绑定，并逐字节重放正常 SRT→ASS 投影。原歌词及大小写不为显示门而改写，字数/行数
阈值不放宽；没有该绑定的历史包继续原检查。此显示验收不替代演唱、歌词或发布验收。

当前 Song v3 源图—成品身份 PASS 随正常包保留原始见证、源图及对比图，并绑定候选和
最终封面 hash；联合审查和上传复验消费同一包内证据。旧身份 PASS 只提供当场参考，
联合 CPA 仍独立判定当前构图和文字，不能覆盖它的 FAIL；不得仅凭标题猜主播身份。

正常显示归一化之后，同一句可以再次接受合法 CPA typed 修复。最终 owner 检查须重放完整 SRT 哈希链，并逐笔核对该句不变的时间窗、完整 before/after、CPA mutation authority 及终稿/说话人字幕。旧修复仍保留为历史，不再要求旧拼写出现在终稿；缺链、时间漂移或未授权变化继续拒绝。全视觉去重后复用的 cue 编号不能当作原句身份。

## 机械制作验收优先（频道主）

已验证的烧录实现、字体/布局与本次 source/SRT/ASS/片头/音轨参数一致，且现有机械检查通过时，
不把“没有逐条读完/没有全片播放/没有原色概览”单独列成交付阻塞。内容正确性仍由已经生效的
BCUT→CPA 与按需局部听证、文字/边界/声源/标题封面门负责；机械层复用这些有效结果，不因烧录
又从头人工或模型全文审阅。正常批量制作以实际输入/输出绑定、现有 ASS 重放、片头/音轨/时长
和编码验证为准；实现、字体、布局改变或发现具体异常时，只对受影响位置做回归抽帧/局部复核。
既有失败、来源不明或字节漂移不因本条变成通过，也不得填写从未发生的观看声明。
同 BV 的可执行机械验收入口与旧人工 receipt 的区别只见 [90](90-publish.md#机械验收与真实人工复核的分流2026-09-14)。


本文件是打包步骤的**分步权威**。

## profile manifest 存档

修改 manifest 后运行 `python3 scripts/archive_channel_profile.py profiles/<id>/profile.json`，
再运行 `python3 scripts/validate_channel_profile.py --profile <id> --config-only`。存档工具先核对
索引中的所有旧版本再登记当前原字节；校验器要求仓内 `profiles/` 当前版本已登记且历史原件完整，缺少上一版
存档或修改 manifest 而未更新存档均失败。新频道初始化自动登记首版。
显式外部 manifest 的配置探针仍只做原有配置校验。
外部 manifest 同样可用存档工具的绝对路径参数登记原字节；配置校验加 `--check-history` 检查
该绝对定位的完整版本链，不需要手工复制或重新绑定任务。
开源导出会转换 manifest 中的工具定位，因此不复制或改签私库历史；导出器在全部转换完成后，
按公开 manifest 的实际字节建立公开包自己的首版存档，不能据此接纳私库旧任务。

## 审计使用实际制作运行环境

封面像素重放依赖 Pillow/FreeType 和 layout engine。运行 canonical auditor 时使用
已验证的生产/制作 Python 环境，并记录 interpreter、Pillow、FreeType、auditor source
身份；不能用系统 Python 的失败直接判定既有成品损坏。若出现
`COVER_RENDERED_TEXT_PIXEL_ARTIFACT_MISMATCH`，先核对同一包的哈希与两端运行环境，
再用已存在的正确环境重放。保留首次失败和后续结果；不放宽逐像素比较、不修改媒体
或重抽模型判决来掩盖环境差异。一次成功只关闭该环境下的像素门，完整包审计、身份
证据、联合 QC、来源去重及发布验收仍分别执行。

## 公开快照

运行 `tools/oss_slim/build_public.sh <全新目录>` 连续完成两步。只有末尾校验成功的 `tree/` 可推送，`export/` 只供比较。不要手改公开树。

1. `python3 scripts/export_oss_snapshot.py <export-dir>`：按 `config/title_skill_source.json` 从 `AGENT_TOOLKIT_ROOT` 或 `AGENT_TOOLKIT` 带入封面脚本，整库脱敏并扫描；`docs/oss/**` 最后落盘，覆盖同名文件。
   登记与精确锚点的漂移（含已删文档的残留登记）由 `find_drift` 检查。
2. `tools/oss_slim/build_public.sh <export-dir> <out-tree>`：只留 `roots-export.txt` 可达的部分。
   `PYTHON`（pytest）、`RUFF_PYTHON`（ruff，缺则停）；公开根 conftest 派生自私库根（`public_conftest.py`）；语句数比已提交的
   `report-export.json` 涨超 25% 即停，预期才设 `PUBLIC_GROWTH_OK=1`。末步
   `rescan.py` 重跑禁词与 owner-word 门（账本缺失则失败；命中靠 `PUBLIC_PHRASINGS` 或 `docs/oss` 替换文档修）。

按命令行在主机上启动的脚本不会被可达性分析带进来，须写进 `roots-export.txt`；依赖私有夹具的新测试
登记进 `public_expected_failures.txt`。推送前在 `<out-tree>` 与 `<export-dir>` 上跑同一批
保留的测试并比较，不得新增失败；改 `docs/oss/**` 前先跑私库 `tests/test_export_oss_snapshot.py`。

## 用户反例与声文分歧诊断

用户指出当前成品存在未知错句时，原机械审计和时间锚点 PASS 不阻止必要内容复查。
已有 `text_correctness_status=UNASSESSED` 不能解释成逐句文字正确；没有进入时间锚点的
短句或大幅改写句仍须保留为可调查对象。复查先不提示错误位置或答案，使用原音轨、当前
字幕和来源上下文发现疑点，再对具体窗口盲听证，回到 CPA 文字裁决；不恢复默认全片 AGY。

实际修订仍须有当前输入绑定的 CPA 决定和必要局部音频，保留旧稿及未影响字幕，重新验证
对应实际视频、片头与音轨。诊断、修订预览、生产接纳及公开交付分别记账。

## 成片交付原则

快车道、人工定点修复与普通生产都必须交付完整成片：谈话片头仅加一次、字幕实际烧入
所上传的视频、开头到结尾所需内容齐全。主会话核对的是包内最终 MP4 的真实画面/音轨，
不是文件名里的 `burned`、旁边一份 SRT 或 record 自报的 `PREPENDED`。
字幕样式按 [40](40-subtitle-text.md) 的当前默认执行。

谈话成片烧录完成后，必须从**这份最终 MP4 的实际音轨**取得独立 BCUT 时间见证，并运行
`final_subtitle_audio_gate.py`。检查自行重算媒体、
交付 SRT、见证 SRT 与 provenance 哈希，按 record 中实际片头长度只加一次偏移；至少三条
足够长且唯一的语句覆盖首、中、尾。整体错位、局部漂移、输入漂移阻断交付；锚点不足而已有锚点无矛盾不阻断（回执 `INSUFFICIENT`，A4 记 FLAG，
唯一判定 `anchor_timing_verdict.blocks_delivery`）。
“唯一”按同一句话在两边音轨里出现几次判定（`anchor_policy.anchor_uniqueness=sentence-occurrence-order.v1`）：
单条或相邻两条字幕与该句相似度达到锚点下限（ASR 变体），或任意连续字幕精确包含该句，都算一次出现；
两边该锚之前、之后的其他出现次数必须相等，零即唯一，非零则按出现顺序一一对应，且须与每个唯一锚的
起点次序一致，否则全部有序重复锚作废。次数不等的重复句不作锚；字数下限、展布、整体偏移门槛不变。
无该键的旧回执按旧规则重放；捕获遇旧规则缓存只用已录 BCUT 重算回执，不再调用 BCUT。
最终声文捕获的FFmpeg音频提取必须同时使用`-nostdin`和子进程`stdin=DEVNULL`，
防调用者JSON/管道/PTY输入被当作退出等交互指令。此隔离不替代实际音轨、
哈希、锚点和时长的后续检查，也不保证其他损坏输入能完成。
默认抽音器在首次交给BCUT前还须解码计帧：产物为非空普通文件、唯一MP3音频流、
单声道16kHz、正帧数及有限正时长，探测错误或非法结构按现有抽音失败拒绝。
静音合法，不按能量阈值删；该检查不证明抽音覆盖完整源时长或字幕正确。
已验证暖缓存仍按原哈希/声文合同复用，不重新抽音、探测或调用BCUT。
包内留同 stem 的 `.subtitle-audio-witness.srt`、`.subtitle-audio-provenance.json`、
`.subtitle-audio-bcut.raw.json` 与 `.subtitle-audio-correspondence.json`，record 同时绑定检查结果。
四件套均纳入 canonical auditor 的 `audited_inputs` 哈希清单，不得漏任一份。该绑定不代替90步骤的当前声文校验，也不表示包审计查过声文语义/时间；修改、丢失或新增这些旁车会使旧审计的输入闭包失效。
该检查是粗偏移门，不证明每个短句或字幕的消失时刻，不授权按 BCUT 改字，也不替代
CPA 文字裁决及本页规定的最终机械验收/具体异常局部复核。原音轨相关性、哈希一致、旧字幕审片 PASS 不能代替它。

## 快车道与提速边界

授权范围、并串行边界与就绪优先见 [90](90-publish.md#快车道授权与串行发布边界)；#12/#13 的顺手修授权仅在各自候选范围内有效，未点名内容冻结。

## 产物角色与时间优先级

同一 candidate 的每套 video/subtitle/cover/boundary/title/record 必须显式声明产物角色，不能只按
文件修改时间决定发布资格。角色和完整 ancestor record hash 闭包必须写入并纳入 record 本身，
角色声明不能替代 record/manifest 的绑定：

- `RELEASE_CANDIDATE` 是可能进入既有发布门的当前候选，但仍必须通过 package audit、最终复核、
  标题/封面质检、manifest 与授权上传门。
- `DIAGNOSTIC_TRAINING` 是流水线输出与人工真值的对照样本，用于找出差异、优化流水线；它
  永远是 `RELEASE_EXCLUDED`，不能继承父证据或被当作当前发布包。
- `HISTORICAL_EVIDENCE` 是不可变历史依据，只能作为 parent，不能充当 current 发布产物。

因此“最新”只在**同一角色、同一 lineage** 内按时间选择；较晚生成的诊断样本不会取代较早但已
完成修复的发布候选。旧诊断样本先保留为训练/测试证据，只有完成无引用扫描、封存与独立
清理授权后才能删除。

修改点范围以 [40](40-subtitle-text.md) 为准，由 `operator_correction_policy.py` 解析；
明确穷尽或非穷尽声明都优先于问题数量；机器修改数不是人审覆盖率。错误签发的完整冻结
基线不得作为压掉终审疑点的依据，按 [40](40-subtitle-text.md) 保留历史并撤出当前发现。

## 交付包的审计规则

- talk 成品强制前置在册片头（`assets/lidousha/intro/branding_intro.v1.json`）；`branding_intro.py` 按主片 SHA-256 确定性加权轮换并 fail-closed。登记 `one_shot.clips` 的片头不进轮换，只给精确匹配录制日期和 candidate id 的切片；素材缺失或 hash 不符时拒绝交付。`rotation.launch_boost_days` 与 `launch_weight` 为窗口内的 `introduced_at` 片头加权；`require_branding_intro` 每个 delivery context 只取一次 UTC 快照，并将有效权重、快照时间和 active expiry 写入 rotation receipt，跨到期可重放。已有 delivery 按记录的 `intro_id`、media SHA 和 offset pin；**歌切不带片头**；**李豆沙不是主角的切片（如其他主播看李豆沙的 reaction）也不带李豆沙片头**（频道的要求）。验收按 record 的 `intro_id` 对照 manifest hash/时长，不得写死 variant 时长。`AUTOSLICE_BRANDING_INTRO=off` 仅测试/应急。
- 片头在最终烧录内拼接，下游 sha256 绑定 with-intro 字节；`.srt`/`.ass` sidecar 保持内容时间轴，偏移只记录在 `burned_preview.branding_intro.intro_offset_ms`。
- canonical package auditor 对 operator-v3 `DELIVERY_LOCAL` baseline 必须现场加载当前 repo-sealed
 authority，要求 record 的 `redelivery_baseline.current_source_interval` 与 manifest 交付绝对区间
 完全一致，并要求最终 clean SRT bytes 等于 reviewed baseline。旧 full-piece 标签、二次 crop、cue
 丢失或仅靠旧 projection receipt 的包一律失败，不能进入 manifest/same-BV repair。
- 终态跨面校验：所有 `required=true`、projection-bound 且通过 final-owner verification 的 source truth
 owner，与未被更高权威覆盖的 reviewed baseline mapping，必须在最终 clean SRT 和 speaker
 SRT 的精确投影时间窗逐项存活；`required:false` 只是 best-effort，不能计入 required owner
 或用来制造 owner PASS。discovery `local_windows` 仅用于定位，最终 owner 必须来自有效
 `source-truth-resolved-target-projection.v1`。文字/说话人 ASS 也必须绑定同一最终文本与
 hash；低权威 repair 只有在真实 owner 已通过后才能记为 superseded。projection 的连续
 多 cue 若在最终 hygiene 中被合并/重切，final-owner receipt 以连续窗口并集的 exact payload
 验真并披露 `source-truth-final-recue-coalescence.v1`；非连续窗口、额外邻句或非 exact
 payload 不得走该窄门。
- package auditor 按 resolver 的最终半开区间独立重算 source-truth 分类：完全 inside 的
 required truth 必须逐窗通过 final clean/speaker contract；完全 outside 的 truth 必须具有
 context-only receipt；straddle 或同一 truth 的 mixed inside/outside windows 一律拒绝。
 因此“全部 required truth 都在成片外”的合法包可有
 `required_truth_row_count=0`、`required_window_count=0`，但其
 `context_only_truth_row_count`、ID、逐窗关系和最终 interval 必须完整、可重算，不能靠空计数
 逃过审计。
- current/story-contract 的 talk/recovery item 必须把 `speaker_srt`、`ass_path` 对应的真实字节
 与各自 SHA 放进 package。`uniform_host` 下，前者复用无标签的最终 clean SRT，后者是实际
 Sapphire72 ASS；不另造 speaker manifest 或双人标签 SRT。该分支须满足
 `review_package_ass_audit.uniform_host_fallback_declared` 的 record/chat 绑定，不能仅凭
 模式字符串豁免。显式分离模式才使用独立 speaker SRT/ASS。所有路径仍为 package-relative
 regular file，禁止越界、缺文件或 symlink；song lane 不进入 talk speaker gate。
- reviewed baseline 执行 exact interval replay 时，必须在 mapping 中 hash-bound 保留每个
 重叠输入 cue 的 replay 前文本、时间和 current cue index。最终权威若撤回较早的
 correction/owner，只有从这些去重后的 pre-replay cue 能重建出旧文本、且 replay 后文本
 精确等于 reviewed baseline 时，才可记为 causal revert/superseded；只看最终 cue 几何、
 baseline 命中或空的 `before` 字段都不能注销既有 owner。
- ASS 审计须重验 speaker SRT 与 record/chat 绑定，并按实际显示模式重放全部字幕事件；
 缺失、非法或投影漂移均阻断。`uniform_host` 使用单色主播样式和 clean SRT，显式分离才
 重放 LDS/GUEST。实现见 `src/autoslice/review_package_ass_audit.py:audit_review_package_ass`；
 覆盖见 `tests/lidousha/test_review_package_audit.py:test_current_review_ass_replays_all_speaker_events_even_after_hash_rebinding`、
 `tests/lidousha/test_review_package_audit.py:test_uniform_host_fallback_package_passes_full_parity`。
- 定点修复是**发布真值轨**，不是对 autoslice 的覆盖式“纠正历史”。同一候选必须同时保存：
 (a) 独立、对人工真值盲的完整流水线 SRT，(b) 用于上传的人工真值 SRT，及 (c) hash-bound
 的逐 cue diff receipt；它们用于定位流水线失误，诊断轨不得回写发布真值，也不得把真值反哺
 给盲流水线来制造假收敛。`scripts/materialize_operator_reviewed_subtitle_baseline.py` 只能在
 三份产物一起写出时编译 operator full-ownership pin。
- 穷尽报告的每个 cue 必须有结构化 decision：明确改字只能是
 `OPERATOR_EXACT_TEXT`（逐 cue typed `REVIEWER_OPERATOR` authority、精确 release text；可以确认
 release text 与 pipeline 原文相同）；未列
 cue 必须是 `OPERATOR_UNCHANGED_FREEZE`，逐项绑定原 pipeline cue 的 index、时间与文本 hash；
 模型 proposal 只能附着在 `OPERATOR_UNCHANGED_FREEZE`（候选未改变发布文本）或
 `OPERATOR_EXACT_TEXT` 的 `rejected_machine_proposal`（候选被明确否决）上，绝不能独占一个
 cue、凑作人工 coverage 或改上传真值。自由格式的
 `authority` 字符串、例如“像 X、让 Gemini 听”，不构成频道主精确文本授权。缺 decision、漏 cue、
 区外变化、候选被冒充为人工结论或诊断/发布 hash 漂移均 fail-closed。
- 旧 `operator-reviewed-text-full-ownership-pin.v1` 仍可作为普通 hash-bound reviewed
 baseline 依现有 contract 重放，但不可再触发 operator full-ownership 快路径。重新物化或需要
 快路径的资产必须使用带独立 pipeline/diff/decision artifacts 的 v2 pin；不得把旧自由文本 pin
 原地补标为人工裁定。
- provider 盲听的原始回包只能作为诊断证据，不能变成频道主真值。若同一封存音频与无诱导
 prompt 的结果不收敛，必须写 `DELEGATED_PROVIDER_REVIEW_UNRESOLVED` blocking evidence，
 禁止物化 baseline、快路径或烧录，直到频道主给出新的精确文本授权。
- governed late source truth 是唯一允许在 expected-value choke point 之后覆盖词面的 lane，
 并且只接受
 `decision_authority=REVIEWER_OPERATOR_TRUTH` 的 `VERIFIED_ACTIVE` 行；除可重算的
 glossary expected-value canon 外，CPA/AGY/ASR/词表/structured event 只能作为
 `PROPOSED` 候选证据。package auditor 必须拒绝缺该字段或由
 非 operator authority 自升 active 的新行，防止旧机器 ledger 覆盖已经正确的 CPA 结果。
- 最终 SRT 先过 `lidousha-srt-release-policy.v1`：每个 block 必须被严格解析，连续编号、
 合法且正向的时间、至少 300ms、单调无 overlap、非空/非孤立标点/非孤立实词单字、媒体边界
 合法；字母数字每秒超过 12 个且前后紧邻至少 1 秒无字幕空档的非 owner 锁定句报 `SRT_CUE_READ_TOO_FAST`；紧贴邻句或 owner 锁定句只记 FLAG。独立语气词/拟声词仅按 `subtitle_validation.py` 的有限集合（包括“噗”）判断；已有
 相邻呼名回声与“有”的完整回答例外保留，不能推广为任意单字放行，也不能为凑字数跨静音
 并句或添加字幕。该结构分类不签发声学/语义 PASS；最终文字、时间轴与音频证据仍须通过
 各自的既有门。producer、package auditor 与 uploader 各自重跑，不能复用一次自报结果。
- 审计闸是 `scripts/audit_review_package.py`，当前输出必须为
 `lidousha-review-package-audit.v2`，policy epoch 必须精确等于
 `2026-09-17.host-only-v4-package-binding.v7`。**schema 仍是 v2，epoch 才是 v7**；不要把仍合法的
 audit schema、`lidousha-cover-route-decision.v2`、`subtitle-redelivery-baseline.v2` 或
 `lidousha-branding-intro.v2` 机械改成 v5。audit 绑定 auditor/策略代码与关键资产的
 `policy_fingerprint`、auditor source hash 以及完整 portable `audited_inputs` 闭包；
 任一文件或政策漂移都使旧 audit 失效。单独一个 `passed: true` JSON 不是证据。
- HOST_ONLY v4 item 必须携带 `lidousha-host-only-v4-package-binding.v1`，把 canonical receipt、
 comparison、reference 与 final cover 四个包内 regular file 的相对路径和 SHA 全部绑定。auditor 以
 no-follow 描述符重新读取，要求 canonical receipt 与三面 generation verification 完全相同，且
 receipt/witness 的像素 SHA 与包内实字节闭合；任一缺失、symlink/path escape、schema/authority/
 candidate 或字节漂移，统一以 `COVER_HOST_ONLY_V4_PACKAGE_BINDING_MISSING_OR_INVALID` 阻断。
- Talk/Song/Manual/Recovery builder 遇到 v4 时必须先物化 `evidence/` 内的 receipt/comparison/reference
 并重放 binding validator。旧 v4 manifest 无 binding 不可重新 audit 放行。历史 v3 包若使用
 successor，必须是 schema `host-only-v4-review-package-successor.v2`：外部 receipt/comparison 单次
 冻结、source→destination preimage 同一、v7 binding 与 canonical audit 都为 0 issue/0 blocker；
 旧 v1 TOCTOU 结果无效。successor 仍固定 `provider_calls=0 / image_generation_calls=0 /
 upload_calls=0 / upload_allowed=false`。
- SRT 渲染读取复用现有 release validator 的空行分块规则：只含空格/制表符的行也分隔字幕。
 不能把下一条的编号、时间戳和文字吃进上一条；保持原词面及各自时间窗。无编号的旧 source
 读取兼容性不等于 release 合格，最终结构检查和独立 SRT/ASS 对应检查继续执行。
- 最终 SRT 到 ASS 的字形/布局投影不得再发现或套用 `term_lexicon.json` 改词。
 词表规范化保留在草稿/来源读取和既有文字裁决阶段；最终烧录使用已完成这些步骤的 SRT。
 同一最终 SRT 不应因旁边目录或环境中的词表而产生另一种词面。现有小范围移字、换行、
 时间取整、已绑定 prebuilt ASS 和独立 SRT/ASS 逐事件复核保持不变；本规则不替代前置词面审定。
- 2026-09-09（UTC）上一版整句合并被纠正：必须保留两条原有字幕节奏，
 不能以“24字以内放得下”为由把后句提前合并。相邻同说话人/同层/同位置、无重叠、
 间隙≤120ms时，只把断词的1–2个原字符及紧随标点移动到相邻条。源SRT原字节不动，
 显示条数和各自起止时段不动；调整前后拼接文字精确一致，不能空条、增删词或整句搬移。
 原“好久不见小 / 李，总觉得……”显示为“好久不见小李， / 总觉得……”。不能用此显示
 调整冒充新的声学字级时间。跨停顿/重叠/不同说话人不猜；普通词的语义边界由CPA检查，
 机械层仅实施有界保字操作并验证宽度/时间。已发布稿仍按90原BV修复。
 Sapphire72保守24字显示宽度、28字审计上限及WrapStyle=2不变。生产/独立审计
 使用同一源cue→显示event投影；不在既有公开成品上静默重烧。
- 视觉排版另由 `review_manifest.json.subtitle_visual_contract` 约束：历史/人工默认 18 字；
 autoslice Sapphire72 显式绑定 2 行/28 字上限（注：现行 `manual_lane` 第 5 步烧录已升级为 `Resource Han Rounded CN Heavy` 84pt 及嘉宾分色/名牌，本页涉及的 `Sapphire72` / `uniform_host` 仅针对第一代历史 `StoryContract` 包重放审计，详见 [../history/gen1-legacy-contracts.md](../history/gen1-legacy-contracts.md)）。严格 SRT 结构门和视觉行宽门不可互相替代。
- 2026-07-22 起的新包按日期自动进入 StoryContract 严格审计（仍应显式声明 `story_contract_required=true`）、并必须声明 `run_mode` 与 `upload_allowed=false`；producer 的可选布尔值不能关闭新政策。审计器会用 record 中同一 StoryContract 重验最终 SRT、标题、封面文本及实际渲染行、南町专名/关系主张、字幕 hash 与 selection scorecard；封面内嵌的 contract 摘要也必须与 record 一致。任何旧字幕/旧标题/旧封面/旧 policy 字节混入都会把包判为不合规，而不是继续显示为当前成品。
- talk 包必须携带并重算 `.clip-context.json`；record、StoryContract 与 sidecar 的绑定及整片
 语境规则见 [40](40-subtitle-text.md)。
- 字幕回归与 reviewed-baseline 是 candidate-scoped 可选权威：producer record 中对应 audit
 与 path 都非空时，恢复 manifest 必须要求包内 sidecar 且逐对象核对；两者都为 null 时必须
 显式投影为 `NOT_CONFIGURED`，不得为了满足打包器而伪造“已人工审阅”基线或空 PASS。
 audit/path 只出现一项、配置过却缺 sidecar，或包内 JSON 与 record 漂移，均 fail-closed。
 边界同理：human source endpoint 必须携带 typed `boundary_end_mode` 并与 boundary audit
 精确一致。`semantic_lower_bound` 只作为下界；`published_recall_anchor` 只把旧公开
 endpoint 作为有界重审中心，允许 CPA 在 15 秒内回剪掉未完成/换题尾巴；`exact_source_pin`
 则要求最终媒体 end 精确等于 pin，不能降级成下界。机器审计必须同时验证两份不同作用域的
 PASS 回执。
 `boundary_audit.boundary_semantic_review` 必须是
 `review_scope=source_full_window`，绑定 resolver 实际消费的完整 source grid、真实 post-end
 witness、source 推荐 end 和 snap 后 source final interval。
 `boundary_audit.final_delivery_boundary_semantic_review` 必须与 StoryContract
 `boundary_semantic_review` 逐字段相等，且为 materialize 后从包内最终 SRT 重跑所得的
 `review_scope=final_delivery`：它绑定 delivery-local grid、唯一最后 closure cue 与
 `[0, 内容时长)` endpoint，并携带 PASS 的 `talk-boundary-source-separation-witness.v1`。
 auditor 必须从包内 SRT 原始字节严格解码、重新解析 cue，并重算 final-delivery grid SHA、
 最后一条 cue 的 ordinal/end/text SHA；不能只检查回执内部三处 grid hash 彼此相等。
 auditor 必须重算该 witness 的 `source_review_sha256`，并核对其中 source request/grid SHA、
 推荐 end、source final interval 与第一层回执完全一致。两层 grid/ordinal/坐标不同，不能要求
 SHA 相等；缺任一层、scope 错、把 source 回执复制成 final、witness 漂移或任一 endpoint
 binding 非 PASS 均拒发。
- `reviewed_exact_source_interval_v1` 包必须在 frozen owner contract、source boundary review 与
 boundary audit 三处携带逐字段相同、自哈希有效的 environment-independent authority；不得同时
 出现普通 terminal projection。auditor 还须将它与 redelivery baseline audit 的 source
 basename/SHA、reviewed SRT SHA、reviewed/current 半开区间、零 video tail extension、最终
 media anchor 和 candidate 重新对齐。source 与 final 两层 semantic receipt 仍分别验证完整
 cue grid、endpoint binding 与 source-separation witness；fresh-ASR diagnostic SHA 只作披露，
 不参与 authority identity。缺 grant、双 grant、tamper、迁移后路径变化以外的身份漂移，或
 exact replay 未物化到 authority 区间，均拒发且不得转普通 boundary lane。
- exact-interval grant、激活它的 reviewed-baseline manifest 及其 SRT/JSON 依赖必须来自当前
 Git HEAD 或 `DEPLOYED_AUTHORITY_MANIFEST` 封存的 canonical repo path；磁盘 spec 不得预注入
 runtime authority，也不得引用临时/伪造 repo、parent symlink 或自哈希但未提交的副本。compiler
 对同一次读取的 bytes 同时做 repository seal 与 schema/self-hash 验证；package auditor 再从
 自己运行的可信 repo root 重载 active grant，与包内副本逐字段相等后才承认。
- candidate-scoped manual-title KEEP 与 deterministic text narrowing 的 source-fact receipt 必须
 在 story contract、record staging、publish draft 三面逐字相等，并由 builder/auditor 结合包内
 最终 SRT、speaker evidence 与当前 deploy-sealed authority 重新验证。确定性 50 字标题例外只在
 上述 receipt 深验通过时有效。
- source review、resolver、retry 与 boundary audit 还必须逐字段携带并验证同 SHA 的
 `talk-boundary-search-scope.v1`。`semantic_lower_bound` 中，人工下界/结构化 payoff 可移动
 semantic search origin，required owner 只抬 delivery floor，绝对 ceiling 固定为
 `search_origin + repair_cap`。`exact_source_pin` 中 origin/floor/max recommendation 均为
 pin、minimum recommendation 为 `pin-400ms`、forward 为 0；closure 必须在该窗内，最终媒体
 end 必须等于 pin，pin 后 cue 只能作 context witness、不得取得 owner。
 `published_recall_anchor` 中 origin 绑定旧公开 endpoint，但 floor 可向前最多 15 秒；
 required owner/structured payoff 仍可抬高 floor。三种模式的 retry
 source window 都须覆盖 ceiling 后的 witness reserve，但 reserve 不扩大 endpoint cap。
 任一 surface 缺 scope/mode、hash/重算漂移、从推荐 end 二次滚动加 cap、exact 最终 end 不等于
 pin，或 source witness 窗不足都拒发。
- chat authority 的 `frozen-boundary-owner-contract.v1` 与 record boundary audit 必须携带
 完全相同的 candidate-relative required owner 列表、`owner_eligibility_scope`、
 `owner_set_sha256` 与 `contract_sha256`。source truth 必须 `required=true` 且完整落在
 immutable story scope 才可入列；padded lead/post truth 仍修字但不是 owner，straddle
 fail closed。story/chat 必须 applied 且具备对应 typed ownership contract，其中整句
 exact-read 另须 whole-line gate 明示 `owner_eligible=true`，窄
 sender/gift/coreference/entity slot 不借用该整句字段。reviewed baseline 只在最终文字映射
 门验活，不得作为 boundary owner。retry 必须验证首轮 scope/owner token 未漂移。所有 owner
 window 都在最终边界内，
 `required_boundary_owner_verification=PASS` 且
 `delivery_coverage_verification=PASS` 且
 `final_boundary_required_exclusion_count=0`。owner end 若由已审 closure cue 后的固定尾气
 覆盖，audit 必须显式记录 `tail_pad_coverage_bridge=USED`，且
 `maximum_tail_pad_ms` 必须精确等于生产常量 400；仍须证明实际 final end 到达 coverage
 lower bound、bridge 差值不超过 400ms 且未带入下一 cue。裁掉 owner 后把它标成成片外不构成
 通过。
- 已受审原稿范围内的 C9 来源分离保持按[40](40-subtitle-text.md#已审来源分离稿未点名改字是诊断不得成为新增发布条件2026-09-09)
 的`original-preserved-final-review.v1`独立验证；仅固定原稿与source-action重放覆盖的未改词面
 可以不把无关phonetic猜测变成新增交付条件。原机器FLAGGED/BLOCK/NEITHER与全部发现原样
 内嵌保留，不能把它重标CLEAN、伪造零发现或声学通过。实际validator重载原稿/授权并复用
 以下全部discovery、mutation和source/final-boundary检查；其他候选及普通生产仍严格按v2。
- correction pass 的 `final-review-audit.v1` 不是 package 放行证据。package 必须携带
 `final-review-audit.v2`，其 `reviewed_srt_sha256` 必须由包内最终 SRT 的原始字节重算，CRLF/LF
 等字节差异不得被 `read_text()` 规范化掩盖；discovery 完整、finding 合同合法且为空、
 release gate PASS，并携带 PASS 的 `subtitle-correction-mutation-audit.v1`、上述
 `final_delivery` semantic review、source separation witness 与 delivery-local endpoint
 binding。package auditor 还须把这份 final review 与 boundary audit / StoryContract 精确
 对齐；“第二遍零 finding”不能替代 correction mutation authority，source semantic PASS 也
 不能替代最终交付重审。provider/JSON 失败、null/non-list/all-invalid findings、任何未决项、
 raw-byte hash 漂移、缺失回执或 BLOCK 都阻断。
- correction pass 若为 typed `AUDITOR_UNAVAILABLE`，必须证明输入 SRT/chat audit 原子回滚、
 `findings=[]`、`applied_count=0`，并在 mutation audit 中保持
 `CORRECTION_DISCOVERY_INCOMPLETE`；后续 exact-final 空 finding 不得把它投影为 PASS。该状态
 只允许 runner 按 `provider_transient / final_review_correction_discovery` 有界重试。
- exact-final 声学回执必须包含 `subtitle-audio-timeline-binding.v1`，逐项证明
 delivery-local target/context 经 hash-bound `source_media_timeline_offset_ms` 映射到实际
 source-media target/crop；request hash、verdict、manifest 与缓存身份都必须绑定同一 offset。
 把 recut-local 时间直接裁 padded media、只在日志口头说明偏移、或复用未绑定 offset 的旧
 verdict/cache，均视为错误音频证据并拒发。
- exact-final 的 CPA `NEITHER` 必须退回有界第三候选提案层；只有音频 target/context/offset
 几何完全相同才可签发 `candidate-free-witness-reuse.v1` 复用候选盲 witness。提案层无改字权，
 新候选仍须由第二次 CPA 闭集裁决与 typed mutation receipt 授权。
- 若 exact-final 通过 CPA 授权的同轮自愈修改 SRT，包只认自愈后的最后一次
 `final-review-audit.v2` 与 raw-byte SHA；`exact-final-cpa-self-heal-audit.v1` 必须记录每轮
 before/after SHA、cue ordinal、CPA decision authority、typed mutation receipt 和 timing
 immutable，并在 redelivery baseline 存在时由 baseline audit 记录 post-exact-final SHA。
 每个自愈修复还须登记成新的 final-surface owner；若它修改了同 cue、同精确
 时间窗的早期 correction owner，只有旧文本 SHA 经有序 CPA receipt 链可达最终
 cue SHA，且整份最终 SRT SHA 与 self-heal audit 相等时，才能把旧 owner 记为
 `SUPERSEDED_BY_EXACT_FINAL_CPA`。只是窗口重叠、文本不同或缺任一 typed receipt
 都不能注销旧 owner。exact-final 发生在 boundary owner set 冻结之后，因此新
 final-surface owner 必须带 typed `POST_BOUNDARY_FREEZE_FINAL_SURFACE_OWNER` 排除理由，
 并由 registration ledger 与 self-heal receipt 双重绑定；它不反向改写 frozen boundary
 owner set。中间 FLAGGED 回执不能作为最终放行证据，自愈后未重新
 exact-final、审计链缺字段或 final-surface 冲突未和解均阻断。
- 新 native review 从上一轮终稿开启时，final-surface verifier 同时重放
 `retained_previous_runs` 中原始 typed/display 链。历史 audit 自 hash、各轮合同和显示转换
 的源帧证据必须仍有效；从历史 owner 到当前 exact SRT 必须有唯一、逐字节可重建的路径。
 规范化或完整视觉去重可按这条链退役旧显示文本，原回执保持不变；当前 CLEAN、历史
 PASS 或同窗重叠都不能单独代替链证明。断链、分叉和漂移仍阻断。
- 封面审计按 `cover_generation.route_decision.actual_treatment` 分支验真：所有路线都验
 最终 cover SHA 与 `lidousha-cover-rendered-text-pixels.v3`。包内必须同时有 final cover、
 `.cover.pre-overlay.png`、`.cover.title-mask.png`、`.cover.route-background.png`；auditor
 用对应路线的受信字体（新非歌切为部署方私有字体绑定，官方与精确批准本地来源共用同一 resolver）和 `lidousha-cover-title-render-spec.v1` 重放背景 fit、glyph mask
 与 alpha composite，并要求重组结果逐像素等于最终 PNG。包外绝对路径、同名旁路文件、
 自报 bbox/font/字号都不能补证；关系型
 screenshot_direct 另验 full-frame/no-crop deterministic compositor proof，screenshot_polish
 与 CPA 另要求独立 final-participant verifier。CPA 只认真实 AI 调用与资产 hash；任何共用
 默认字段都不能跨路线充当证据。最终 package audit
 是上传 manifest/hash gate 的前置条件，不允许把“生成过 sidecar”当成合规。可移植交付包若无法访问
 record 中的远端 `final_cover` 路径，只允许回退到 manifest 明示的交付 `cover`，且该文件必须与
 record 的 `final_cover_sha256` 完全一致；不能按相似文件名或任意现存图片替代。
- 重建的 recovery `review_manifest.json` 固定保持
 `status=finished_review_package_no_upload_pending_human_review` 与
 `upload_allowed=false`。手动 builder 仅在严格重放适用的 typed 返修 receipt 或正常首次
 发布的已验证后继时投影该状态；其余
 legacy/manual 包仍为 `review_ready`。current package audit 只证明机器可确定的结构、hash、投影与政策闭包；
 它不能证明人已完整播放最终烧录 MP4、逐句对齐音频/静音、确认结尾闭合或看过最终封面。
 因此 audit `passed=true`、state `review_ready`、本地包覆盖或该 pending-human manifest
 都不能转写为人工通过，更不能自行改成发布许可。
- exact same-BV repair 在生成 authorized manifest 前使用 90 的机械验收或真实人工复核
 分流；不再无条件要求新一次 `lidousha-final-human-review.v2`。既有 pending-human manifest
 名称是兼容状态，不自行制造逐片观看任务，也不产生上传授权。80 步保证 review manifest、
 当前 audit、record 和最终 artifact 已冻结并可重新验真；两种 receipt 的字段、入口和发布
 边界只读 [90-publish.md](90-publish.md)。旧人工证据不得自动补签或改称机械通过。
- committed `subtitle_review_points` 使用最终视频时间轴，任何窗口不得越过 record 中片头
 verification 绑定的真实 EOS（只容许与 canonical receipt 相同的 500ms 尾端取整余量）。
 evidence template 必须在创建时先做这项检查；禁止先生成一个不可能通过的模板，再把越界
 拖到 final-human receipt 阶段当成人工 blocker。尾部闭环窗口应在契约资产中明确收束到
 实际 EOS 内，不能依赖播放器播放不存在的媒体。
- final-human cover claim 必须来自当前 record 中与最终封面 SHA-256 互相绑定的
 `cover_generation.rendered_lines + rendered_text_pixels`；多人物源帧的
 `source_visible_claims` 只证明实际像素中的人物与表情。cover reference 的
 `narrative_presentation` 是创作指导，允许封面在完整故事原子中择取清晰主副标题，绝不能
 被收据直接升级为“最终 PNG 上实际显示了这些字”。缺当前 rendered-text 绑定必须拒发；
 只有在该字段上线前已冻结的历史 receipt 才按原 narrative claim 只读兼容。
- 新 BV 与 exact same-BV repair 的两条发布 lane、权限边界、正式 receipt schema、live
 验收和执行顺序只读 [90-publish.md](90-publish.md)。打包步骤不得复制、放宽或自行推导发布
 准入，也不得把 package audit、pending-human manifest 或任意旧版/手写 receipt 当成授权。
- tag 按成品字幕重算（`upload_tag_policy.py` + `scripts/suggest_upload_tags.py`）。profile
 `upload-tag-policy.v2` 固定 4 个 base 位与最多 6 个 dynamic 位，总上限 10；专名（含
 `important_content_ips` 白名单中的高显著 IP/节目名）只由确定性 owner 从标题/最终 SRT 命中，
 trigger 标点/别名只作表面，输出 canonical 正主名。LLM 仍只提通用内容词，不能发明或重复
 专名；最终 6 个 dynamic 位按人工补充 → 确定性专名/IP → LLM 内容词的既有优先级竞争。

### 来源分离后的文字退役与原边界归属（2026-09-09 UTC）

C9既有`fastlane-c9-source-action-replay.v1`会退役机器改字，但不能因此丢掉切片前已冻结的
两个媒体覆盖owner。消费者先核repo-sealed原始native chat的实际SHA、全部entity rows及
frozen contract逐字段相同，并重放旧source-action的hash/范围，再保留原required owner进入
已有geometry检查。非required和晚于boundary的改字仍不取得owner，绝不能复活退役的文字。
任何行/window/id/声明变化、extra/missing/reorder或source-action漂移仍拒绝。该规则不改原稿、
不删required owner、不豁免source/final review、raw媒体、package/发布验证，也不是历史人审复写。


### 版本化部署与在途代码租约

需要独立选择代码版本的制作任务，可在干净工作树执行
`bash scripts/deploy_oci3_shadow_autoslice.sh --stage-version oci3 <main-derived-40-hex-commit>`。
暂存接受本仓 `main` 派生但尚未合入的自有分支：显式提交须为存在的完整 40 位 commit SHA，
并与本地 `refs/heads/main` 有 Git 共同祖先；不按分支名放行，候选不必是 main 的祖先。
发起 checkout 仍须干净。普通部署与其他安装入口继续要求提交是 main 的祖先，普通部署还须从 main 发起。
该模式复用正式部署的容量、归档清单、authority 封印、版本校验与启动检查，只安装
`versions/<commit>/repo` 和版本租约 bootstrap，返回 `STAGED`；不切换 `current`、
不安装 uploader、不改旧版本或其租约，也不执行 overflow 同步。暂存回执不能用于
`--resume-owner` 恢复发布事务；已完成版本可重复暂存并核对原 inode 与字节。

任务显式以物理路径启动：
`/opt/bilive/autoslice/venv-main/bin/python -B /opt/bilive/autoslice/versions/<commit>/runtime-code-lease.py /opt/bilive/autoslice/versions/<commit>/repo /opt/bilive/autoslice/versions/<commit>/repo/<入口脚本> <参数>`。
进程代码根由入口租约的 `AUTOSLICE_RUNTIME_VERSION_ROOT` 或已加载模块的物理版本决定，
交付事务、profile 与 authority consumer 使用同一根；缺失、不完整或与运行代码冲突的
显式版本失败关闭。没有显式进程版本的调用仍解析 `current`，缺失时沿用 legacy 路径；
管理操作的 `require_current=True` 仍只检查线上指针。暂存不提供成片、state 或发布授权。

`runtime_code_lease.py` 在入口只解析一次 `current/repo`，将实际
`versions/<identity>/repo` 固定到任务环境，并对该版本目录 inode 持有共享 flock；
CLI、库导入与子任务沿用同一版本。该租约保护旧代码和资产目录的生命周期，
不占部署切换锁，不改候选输出、state 或发布锁。

普通部署只安装不存在的新版本、核验已有版本的字节，再原子切换 `current`；
不覆盖或删除旧版本，不等待其共享租约。新独立任务从新 `current` 选版本，
在途任务与子任务继续用旧版。版本化部署预检须从 `/proc/<pid>/fdinfo`
核对真实共享 flock：只打开目录或设置环境变量不能豁免未持租约的旧式进程。
升级前已启动且已绑定完整版本目录的旧 immutable CLI 或 wrapper 可继续运行；
部署只保留其目录，不要求追补新租约。
仍在直接读 mutable `repo/` 且未持全局共享租约的进程使预检拒绝；旧式 mutable
事务恢复继续使用原全局排他锁，不能借版本化入口改写它。
lane 守卫只拦会受 `current` 切换影响的 run：钉在 `versions/<sha>/` 且 task-dir 在生产 work root 外的沙箱 run 放行，其余 fail closed。

版本回收只走 `scripts/retire_versions.py`（默认 dry-run）：保留 `current`、其前两个 COMMITTED 版本、
更新或未完成的部署版本、`--keep <完整 sha>`，及被 flock、进程（含升级前旧入口）、preserve、
登记、systemd、cron 引用者；其余逐个先调用 `acquire_version_lease(repo, exclusive=True)`，持锁复查后
才删，拿不到即跳过；引用来源读不到则整次拒绝。关闭 fd 才释放租约，不能删除或替换锁 inode 绕过它。
不授权手工删线上目录。
