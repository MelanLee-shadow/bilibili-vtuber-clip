# 流水线分步权威索引

> **公开版使用提示**　本页也记录维护和历史流程。以下文件未随公开版提供，相关命令仅供参考。
> `check_mypy_strict.sh`、`bilibili_member_api.py`、`title_cover_staging.py`

## 总则

本节适用于所有步骤；各步自己的要求在各步文档顶部的「本步要求」一节。一条一行，括号里是编号，频道主原话只在台账里。

1. 给 agent 读的文字，凡能机械化的就改成检查或测试，改完把文字删掉；余下的靠盲测、消融证明有用才留（U621）。
2. 说「根治」就是抽象修复：修产生这一类失败的规则，并在没见过的同类成员上验证；只逐点打补丁的，退回重做（H68、A2）。
3. 环境事实、概念与能力（如认梗）只许有一份定义或一个接口，各处复用，不各写一份（H33、H74、U321、U322）。
4. 生成端与检查端用同一份定义；错在生成端就改生成端，不在后面再叠一道拦截（H8、H39、U515、U516）。
5. 按增加做：只重做在用的部分，边界用类型约束；新代码满足旧接口，先建好再迁移，真实片验证通过后才删旧代码（H49、H51、U332、U675）。
6. 代码硬阻断只留真底线与确定性机械违规：凭据隐私边界、不重发或误删线上 BV、引号原话子序列（不添字、不丢否定词、不张冠李戴）、封面不挡真脸且字够大看得清、违禁词与 80 字平台上限，以及 `src/autoslice/manual_lane/title_pair.py` 的两类题封机械硬拦——① 封面字逐行是标题正文的保序子序列、或整张封面/每行与标题正文按顺序有 `>=80%` 字符重样（`cover_is_subset` 防偷懒照搬，三轮仍照搬停片不封存）；② 封面写了 `SC：台词` / `弹幕：台词` 却在当场聊天记录主播开口前找不到对应原文（`cover_chat_quote_problem`）。而“同一笑点用不同词句呼应”以及句式文风、留白尺度这类软审美不写成 Python 硬拦截，也不写成逐案判例文件，审美在 skill 的同行母型、润色、路人盲读门和排序器里调（12-01 松绑、V4.6 题封成对更新）。
7. 终极形态是无人值守，不依赖 Codex、ChatGPT 监督。
8. 出错尽力自修、不停工（GOAL-01、GOAL-02）。
9. CPA 是代理：疑点怎么取证、留还是删、定哪个字，由它定并自己复核（U44）。
10. 代码只负责执行，不拿白名单去推翻模型的判断。
11. 提速先解实测里最大的耗时（整片处理 5～6 小时不行），按真实整片的净收益验收，不拿微基准充数（H88、H104）。
12. 写入用原子替换，不去抢锁（C1、H50、COST-07）。
13. 公开项目面向任意主播、供 Agent 使用。
14. 公开 README 去掉 AI 腔和防御腔；分支用完即清（U372）。
15. 主播专属内容（含提示词、字幕色）只放在 profile 里，换 profile 即切成另一位主播。
16. 新 AI 照仓库为一位新主播建 profile，真切一段来验收，不成就改；过检后可在本号单列合集宣传并注明非人工（U333）。
17. 手推线就是唯一流水线；旧链文书和一次性代码删掉，新代码引用旧模块的名单只减不加，生产入口连不到的模块要清（U279）。
- 另见 90 步本步要求第 2 条（事务管理与发布分开；GOAL-12）

**本目录是切片流水线的分步文档权威。** 结构规则：

1. **每一步的规则只写在该步的 step 文件里**（或 step 文件明确指向的更强机器权威：
   code/schema/profile asset）。用户已批准的 skill 方法由对应 step 接入；普通非歌切按 60/70 指向的 lidousha-title-cover。
2. **其他任何文档（AGENTS.md、skill、memory）只允许放入口、
   操作方法或历史证据，不允许另立规则正文。** 复制即债。
3. **主会话先读本索引，再亲读本次任务涉及的 step**，确认当前要求后才发任务。
   委派包应给出实际 host/产物、适用 step、用户最新指令、改动范围和验收终点；不能让子任务
   从旧报告自行猜默认路线。无需为普通单步工作重读无关步骤或全仓。
4. 改某步规则 = 改对应 step 文件 + 它指向的代码/资产强制层；随后必须扫描 README、skills、workflows、assets 与历史 runbook 中的冲突措辞。历史事实可以保留，但必须有醒目的历史快照标记和当前入口。
5. 纠偏时先核对已有实现：若只是文档落后于已生效的用户要求/代码，修正文档并检查链接和
   冲突措辞；若行为本身错误，再修改对应代码/资产并运行相关验证。不能把“增加新门、全量
   测试”作为每次文档纠偏的前提，也不能把文档更新宣称为代码已部署。
5b. **先找门，再建门。** 新增任何 gate / reason code / 校验谓词之前，必须先 grep 既有
   reason code 与谓词，并在 commit body 里写明「查过：没有 / 有但不覆盖 X」。
   反复实证的同一个病——**门建好了，但消费位接错或没人知道它在**：为救援而建的
   witness 被接成整体替换既有路由；「待建的门」其实早已实现且 reason code 更精确，
   新加的重复门只会遮蔽它；「待建的模式」其实本就是现行为。
   查的成本是一次 grep，不查的成本是一条遮蔽门加一轮返工。同理适用于测试：补测试前
   先数既有覆盖，把缺口收窄到可陈述的那几个函数，别补一批已有的。

   **类型边界。** [AST 棘轮测试](../../tests/test_typed_boundary_ratchet.py) 按文件检查全仓 Python
   的四类未类型化字典注解，唯一计数基线是
   [typed_boundary_ratchet.v1.json](../../config/typed_boundary_ratchet.v1.json)：四类注解已有计数只能下降，
   下降后下调基线；新文件隐式采用零上限，无需登记基线。`schema_version` 字面量保留统计，
   不设增减门。新的 `src/autoslice/` Python 模块还必须加入
   [白名单](../../config/mypy_strict_allowlist.txt)，测试只检查成员资格；`tests/`、`scripts/` 无此要求。用
   [`scripts/check_mypy_strict.sh`](../../scripts/check_mypy_strict.sh) 检查白名单；它严格检查选中模块，
   读取旧依赖的类型但不报告旧依赖内部错误（`--follow-imports=silent`），不重写旧代码。
   OCI3 的 mypy 只安装在 `/home/user/vtuber-ci/venv-typecheck/`，不修改生产虚拟环境。
   文档与代码增长由 [尺寸棘轮](../../config/size_ratchet.v1.json) 在合并前检查。

6. runtime 状态不固化进本目录。按 [10](10-source-recording.md) 确认当前 host 和 source root，
 读取当前部署的 `$AUTOSLICE_BASE/{repo,state,out,reports}` 与 B 站公开/创作中心面；
 不能把旧部署路径当成永久 authority。
7. 同一适用范围的用户要求有冲突时，按**用户消息原始时间**采用较新的要求，明确标记
 被替代的旧条款；会话摘要、助手提议、代码注释和文件修改时间都不能代替用户裁定。
 候选专属授权不扩大成全局规则，实验/诊断路线不自动晋升为日常默认。
8. **Gemini 的 CPA 传输入口。** [统一原生客户端](../../src/autoslice/cpa_gemini_client.py)
 默认启用，`AUTOSLICE_CPA_GEMINI_ENABLED=0` 应急关闭（回原 AGY/Google 路径）；启用时经同一客户端发原生 `generateContent`。
 同一用途先单独调 agy 订阅（OCI3/本机，不经 CPA；模型映射与冷却表只用 [agy_cli.py](../../assets/manual_lane/remote/agy_cli.py) 那一份，映射不到的模型不换），失败再走 CPA（频道主/U667）；CPA 内凭据轮换、冷却与付费回退由 CPA 管理，调用方保留模型、提示、媒体绑定、缓存和裁决身份并另存传输回执（`/responses` 文字与看图默认 `gpt-6.2-sol` 且 `cpa.fallback_model=""` 不切往 Neon、通道耗尽即挂起续跑，字幕模型与唯一兜底真值见 [44](44-models.md) 与 [41](41-semantic-repair.md)）。依据是 COST-04 中 统一用同一个接口调用 CPA 即可，模型拼写按 COST-05 转换，不暗中换代。
 客户端在每次 HTTP 请求前持久预约，结束记状态、trace、usage；归属或成本不可得记 `UNKNOWN`，不把 credential index 当免费/付费证明。
 账本 `AUTOSLICE_CPA_GEMINI_LEDGER` 缺省在 runtime `state/cpa-gemini/requests.jsonl`；可用非敏感 `AUTOSLICE_CPA_GEMINI_AUTH_TIERS` JSON 表映射层级。
 文件转同字节内联输入，完整 JSON 上限 20,000,000 字节（含 base64 与提示开销）。临时例外表仅登记 CPA 尚不支持的原生 AGY 生命周期
 （含 metadata/取回及同生命周期实时续用，保留原 key/预约身份）和超限 Files 上传：按操作预选现有路径，独立实时 `generateContent` 仍走 CPA；
 逐笔保留 `agy_cli`/`google_files_api` 传输及原因，CPA 支持后删除。已选 CPA 请求失败不触发厂商直连回退。同一底层模型只计一票，
 付费准入与逐笔账沿用原契约，不确定记 `UNKNOWN`。工具轨迹与原生回执分别校验，不伪造 AGY 文件读取或 sandbox 记录。
 最终媒体的物理能力哨兵按实际 Files/CPA-inline 协议分别绑定，防止复用另一条传输的
 证明。默认开启且配置了 Files 例外 key 时使用联合能力契约：同一隐藏声画输入分别经
 CPA 与 Files 传输，两个结果均须读出同一隐藏答案并独立留回执；仍只算同一模型一票。
 这项能力绑定与模型的语义裁决身份分别记录。
 代码开关不授予部署、生产切换或真实请求授权；这些仍按各自运行任务验收。

本轮逐字出处、冲突处理及实现/部署差异见
[2026-09-06 要求核对](../reviews/2026-09-06-pipeline-requirements-reconciliation.md)。
该报告是证据索引；规则正文仍只在下面各 step。

提速并行设计的历史证据与当前映射见 [source-bound review](../reviews/2026-08-23-pipeline-speedup-source-bound.md)；
该页仅作 provenance/入口，不增加分步规则；并行与发布边界见 [80-package-delivery.md](80-package-delivery.md)、
[90-publish.md](90-publish.md) 及上述 speedup source-bound 文档。这里不写死任何当前
runtime 状态。

流水线整体怎么工作、背后的想法和还依赖哪些旧代码，见 [manual-lane-architecture.md](manual-lane-architecture.md)（说明，不是规则；与 step 不一致时以 step 为准）。

第一代旧代码清理（2026-12-06）删掉的脚本、旧模块和只测它们的测试，只讲它们的叙述已随之删除；和在用代码同段、删不干净的只写「已删脚本」，不留文件名（`tests/test_doc_code_refs.py` 要求文档里的文件名必须存在）。原文在本地标签 `archive/autoslice-gen1`（不推送，`git show archive/autoslice-gen1:<原路径>` 可读），不要因为文档里还留着相关叙述就恢复。防回长见 `tests/test_gen1_no_regrowth.py`：新流水线只能引用 `config/gen1_legacy_boundary.v1.json` 冻结名单里的旧模块，名单只减不增；任何生产入口都够不到的旧模块让测试变红，须连同只测它的测试一起删。

> 第一代（gen1）历史兼容契约归档于 [../history/gen1-legacy-contracts.md](../history/gen1-legacy-contracts.md)。

| 步 | 文件 | 职责 | 代码入口 |
|---|---|---|---|
| 10 | [10-source-recording.md](10-source-recording.md) | 录制、源健康 | `ops/recording/bililive_recorder_adapter.py` |
| 20 | [20-selection.md](20-selection.md) | 候选召回、Tier/量化校准、exact 状态、**同主题合并** | `src/autoslice/manual_lane/discover.py`、`discover_select.py`、`core_draws.py`、`src/autoslice/semantic_candidate_selector.py`、`selection_scorecard.py` |
| 30 | [30-boundary.md](30-boundary.md) | 双层语义边界：source full-window 见证、resolver 与 final-delivery 重审 | `src/autoslice/manual_lane/step_cut.py`、`trim.py`、`src/autoslice/boundary_resolver.py` |
| 40 | [40-subtitle-text.md](40-subtitle-text.md) | 字幕文本链：ASR→专名→弹幕→语义修复→materialize 后精确 SRT 终审 | `src/autoslice/manual_lane/step3_subtitles.py`、`playbook_step3.py`、`listen_obs.py`、`context_hotwords.py`、`src/autoslice/chat_event_timing.py`、`entity_audio_verifier.py`、`topic_entity_graph.py` |
| 41 | [41-semantic-repair.md](41-semantic-repair.md) | 语义修复、专名/幻听/长程呼应与权威裁决 | `src/autoslice/manual_lane/step3_adjudicate.py` |
| 44 | [44-models.md](44-models.md) | 字幕与说话人模型分工、并发分级与挂起：GPT-6.2-Sol 主推理/看图 + Hydrogen Low 按需复听（含可选 hybrid 开关） | `src/autoslice/manual_lane/subtitle_models.py`、`assets/manual_lane/lane_rules.json` `subtitle_models` |
| 45 | [45-entity-settle.md](45-entity-settle.md) | 代词定案：每个他/她/它指谁，字形由代码按出处定，没有出处不改字 | `src/autoslice/manual_lane/entity_pronoun.py`、`entity_settle.py`、`entity_lookup.py`、`settle_review.py`、`package_guards.py` `ENTITY_UNSETTLED` |
| 50 | [50-song-lane.md](50-song-lane.md) | 歌切专线：识别、LRC 对齐、host-vocal 证明、完整性 | `src/autoslice/manual_lane/song_day.py` |
| 60 | [60-title.md](60-title.md) | 标题（谈话 + 歌切铁律） | `src/autoslice/manual_lane/step6_title.py`、`title_lean.py`、`title_pair.py`、`src/autoslice/title_policy.py`、`title_cover_quotes.py` |
| 60 | [60-title-reading.md](60-title-reading.md) | 60 的一部分：读片背景（知识图梗义、同时段弹幕） | `src/autoslice/manual_lane/title_understanding.py`、`chat_window.py`、`graph_context.py` |
| 70 | [70-cover.md](70-cover.md) | 封面路由、最终像素、人物与真实字形 | `src/autoslice/manual_lane/step6_cover.py`、`cover_blocks.py`、`cover_blind_read.py`、`cover_glyph_redraw.py`、`src/autoslice/title_cover_staging.py`、`title_cover_candidates.py`、`cover_style.py`、`cover_private_font.py`、`cover_title_rendering.py`、`cover_text_pixel_evidence.py`、`cover_route_evidence.py` |
| 70 | [70-cover-layout.md](70-cover-layout.md) | 70 的一部分：非歌切候选工作流与评分、构图样板（容量、放不下时的顺序、轮换）、联动嘉宾 | `src/autoslice/manual_lane/step6_cover.py`、`step6_cover_round.py`、`cover_guests.py`、`src/autoslice/cover_layout_rotation.py`、`assets/manual_lane/remote/cover_candidates.py`、`cover_split.py` |
| 80 | [80-package-delivery.md](80-package-delivery.md) | 打包、片头、严格 SRT、raw-byte 与双层边界回执闭包 | `src/autoslice/manual_lane/stage_package.py`、`anomaly_sheet.py`、`package_guards.py`、`src/autoslice/subtitle_validation.py`、`review_package_ass_audit.py`、`scripts/audit_review_package.py` |
| 85 | [85-finished-media-review.md](85-finished-media-review.md) | 手动成品审查车道＝上传兼容接口：只绑定复审结论（PASS、复审人≠制作人）与成品/`REVIEW.md` 哈希，不规定怎么审；简介 `description_extra` | `scripts/finished_media_review.py`、`src/autoslice/finished_media_review/`、`scripts/audit_review_package.py`（FMR 分派）、`scripts/lane_publish.py`、`src/autoslice/channel_envelope.py` |
| 90 | [90-publish.md](90-publish.md) | authorized upload、最终感知复核 receipt、durable 同 BV 修复、合集与公开验证 | `scripts/lane_publish.py`、`src/autoslice/bilibili_member_api.py` |
