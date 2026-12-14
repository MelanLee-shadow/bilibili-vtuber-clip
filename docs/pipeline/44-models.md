# 44 字幕两步的模型分工

## 本步要求

执行者先读本节：一条一行，括号里是编号，频道主原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 换模型按角色对等：听音、出字、看图交原生多模态的便宜模型（Hydrogen，可替代原两个模型的分工）；高智力的判断与审核同档换（Sol→Neon）；不一刀切全换。
2. 并发按请求落到哪里分类，只在 `request_class.py` 一处按「提供方 + 调用已带的模型名」定，`parallel.py`、`provider_slots.py`、`provider_admission.py` 同读它（the channel's request，U152；频道的要求（付费 API 不设人为并发名额）只指免费接口和订阅通道）：
 - 按量 API（Gemini 模型走 CPA、图片请求、Google 付费 key）：无起步值无上限，请求随活产生随发出；只认提供方自己的限流信号（429、Retry-After、配额错），收到就暂停放行新请求并退避，等完恢复无上限；每次调用的请求预算 `CPA_TEXT_TRIES` 是费用规则，照旧；
 - 订阅优先（GPT 模型走 CPA，先落 GPT Plus 订阅，第 14 条；agy）：保留原自适应闸（`lane_rules.json` 的 `concurrency.cpa.start` 起步，遇 429 减半并暂停，连续成功才加；跨进程窗口 `AUTOSLICE_PROVIDER_CONCURRENCY`；agy 另由 `agy_cli.py` 限速）；认不出的模型按此处理；
 - 免费接口（lookup；剪映、BCUT、CapCut 由 `free_asr_paced.py`、`free_asr_client.py` 限速）：从小起步，被限流就降档、等或换接口；
 名额只在一个请求在途时占着；整遍字幕代理、整次标题阅读不占名额；排队按先来后到。
3. CPA 文本无回复：立即重试一次，再指数退避带抖动，总上限 10 次，尊重 Retry-After（H31、H32、QA-03、U2）。
4. 结果不明可有界重发、可跨续跑；上限按同一问题（确切提示词）计，不因进程、目录、重跑或退回而重置；未知与费用都记账，带幂等键防双付；质量预算不豁免（H104）。
5. 先复用终态答复（COST-07），再重试。
6. 只许自动调用 Antigravity，它的 OAuth 绝不挂进 CPA；额度暂不为频道主留（U598、U607）。
7. 通道断了先查 CPA 的配置缝隙（没上架、被排除、被拉黑，U595）。
8. 额度尽或明说无服务，就记窗口、不再试；首次失败或怀疑恢复时发小请求探；免费 key 原因不明保留三轮；多号池先用低价池（U337）。
9. 额度或余额用尽不停测试与生产，报频道主去充值（U612）。
10. Hydrogen 可直接用付费 key；其余模型要用付费 key，须先查清免费通道与中转，再请频道主开。
11. CPA 除了按片固定账号外，暂不改（U637、U651）。
12. 不设付费告警，日上限 5 条（H20、U609）。
13. 选片、边界、复审留 Sol（U606、U609、U642、U648）。
14. CPA 跑 GPT 先用订阅；凭据额度用尽就逐层转到付费兜底，照常干活；订阅恢复即回。
15. 第 6 步题封的文本与看图调用一律走 `cpa.model`/`cpa.vision_model`（Sol），含盲读、封面字剧透读与读房间标题；整条流水线除必须听音的调用外都是 Sol（频道的要求（EST，U764）；见 [60](60-title.md)）。`effort.purposes` 里任何用途都不指定 Gemini 模型（除 `subtitle-agent` 与 `entity-settle` 显式写 `gpt-6.2-sol` 外，其余均继承 `cpa.model`），守卫 `tests/manual_lane/test_title_gemini_chain.py`。纯 Gemini 路由（Neon 主写、挑题）是 `title_pipeline.pure_gemini=true` 的可选开关，不为省订阅额度换回 Neon（U763）。
16. 同一用途先用同一模型走完各通道：Antigravity 订阅（OCI3、本机）→ CPA 免费 → 中转 → Google 付费 key（先 credit、后真钱）（U668）。
17. 主力 `gpt-6.2-sol` 自身通道全部走尽仍不通时绝不切往 `gemini-4-neon`（`cpa.fallback_model=""`），直接挂起等恢复续跑；仅显式开启 Gemini 实验路由时才允许向同价或更低现金价模型回退（`Neon→Hydrogen→Sol`，U639、U645），唯一回退表真值由 `provider_failure_class.configured_fallback_model` 读取 `lane_rules.json`。
18. 订阅额度用尽转付费通道是常态，照常干活、不停也不报；只有付费通道断了才报频道主去充值（U697）。
19. MAI 一律用 MAI-Transcribe-2.5（U709）。
20. 行政读 CPA 配置是常设授权：只读、不改、不打印 key 本身；查模型走哪个通道、哪把 key 时直接读，不逐次再问（U760）。
- 另见 40 步本步要求第 1、2、9 条（看图先本地 OCR、字幕三遍取多数、读法计票与计费；U658、U606、U109）

唯一定义在 [`assets/manual_lane/lane_rules.json`](../../assets/manual_lane/lane_rules.json) 的 `subtitle_models`，
代码由 [`subtitle_models.py`](../../src/autoslice/manual_lane/subtitle_models.py) 读取；本页照抄，不另立数值。
依据：频道方 2026-12-04 批准生产字幕改用混合组（批准换成 Neon，回复行政提问
「生产字幕要不要换成 Hydrogen 听写加 Neon 判断」）；REQUIREMENTS §3 换模型按角色对等。

- **范围**：`steps` 列出的步骤，即第 3 步字幕、第 4 步说话人。按正在跑的步骤选，不按用途名选：
 同一用途在别的步骤（如第 6 步封面的 `writing-canon`）照旧用 `cpa.model` / `cpa.vision_model`。
- **生产定案（现行生产）**：经 6 片 63 轮三方案对照与 108 遍六组重听实测，`mode="sol"` 已正式定为现行生产方案——第 3、4 步文字主推理与看图统一走 `cpa.model` / `cpa.vision_model`（`gpt-6.2-sol`），局部疑点按 30 秒固定块（`listen_obs.py`）一步给齐 `Gemini 4 Hydrogen (Low)`（`38m`）与带动态热词（`context_hotwords.py`）的 `MAI-Transcribe-2.5`。`mode="hybrid"`（整片 Hydrogen High 三遍预听写 + Neon 判断）因长片易超时（如 215 秒的 1533470 draft 撞输出上限、反复 504）且无净准确率/成本收益，仅保留为可选实验开关（`MANUAL_LANE_SUBTITLE_HYBRID=1`）；同步记在 `mode_note`。
- **`mode=hybrid`（混合组，可选实验开关）**：
 - 听：整片先由 `draft_model`（Hydrogen High）独立听写三份初稿，逐字取多数作初稿候选，交给每遍字幕代理；
 三份初稿和 Hydrogen 复听合起来只算一家听音来源。复听只用 `relisten_model`（listen 代号 `38m`，实为
 Hydrogen Low），先看 MAI/MOSS 窗口识别，仍有疑点才复听。
 - 看图：说话人看帧、作品横幅、预读屏幕、代理看帧用 `vision_model`（Hydrogen）。
 - 文字判断：这两步里所有文字调用（字幕代理、裁定、并句检查、名字一致、写法规范、引用、说话人复核等）
 用 `judge_model`（Neon），思考档位照 `effort.purposes` 各用途原档（同档对换）。
 - 兜底（一处真值 `provider_failure_class.configured_fallback_model` 读取 `lane_rules.json` `cpa`，由 `step_io`、`cpa_model_ladder` / `llm_via_cpa.sh`、`pick_frame`、`cover_vision` 共用）：现行默认 `cpa.fallback_model=""`，即主力 `gpt-6.2-sol` 绝不回退到 `gemini-4-neon`，走尽自身通道仍遇到额度/余额/繁忙时直接按 `BALANCE/QUOTA` 挂起整片、下一轮续跑（见下 `suspend`）。仅在显式开启 `pure_gemini=true` 或 `mode=hybrid` 时，Gemini 主模型按 `cpa.fallback_models` 向更低现金价模型兜底（`Neon→Hydrogen→Sol`；其中非听音的 Hydrogen 用途共五处：`cover-spoiler-read`、`title-blind-read`、`cover-text`、混合字幕看图 `subtitle_models.hybrid.vision_model`、`title_pipeline.cover_vision_fallback_model`）。听音（`38m` 复听、整片三份初稿）绝不换模型，只标待听并挂起整片。价目只在 `assets/manual_lane/price_table.v1.json`，守卫 `tests/test_fallback_never_dearer.py` 锁定 `Sol` 零回退与唯一真值。
 - 记账：这两步的文字调用记按片加盐的 `route_tag`（见下「CPA 繁忙共享预算」条，不带 `--capture-auth-index`），看图调用在 `route_attempts` 里同样只记 `route_tag`（盐为片目录名，`pfc.route_tag` 一处定义），用来核号池与费用。
- **听音不应答（两种 mode 都适用）**：`listen_windows.py` 的 STALL / PENDING（行政 2026-12-05 两次裁定、频道主当日纠正）。旧码把超时记成 429，每个 8 秒的窗等 4 轮×602 秒。
 - 不应答和配额用尽分开记：超时记 STALL，写明错误与耗时，不填 429。真 429 与余额用尽照旧记窗口、不重试。
 - 只用这一级自己的模型，从不换更贵的模型（频道主）。通道：AGY（冷却中即跳过）→ CPA（内部按它自己的顺序：免费、中转、付费）。每次调用有上限（`call_seconds`），一轮尝试不超过 `window_budget`（几分钟）。
 - STALL 先立即再问一次。还不答，或 CPA 回 503、空回答且探针也不通、而网关没说额度或余额用尽（`cpa_model_ladder.QUOTA_REFUSAL_CODES`），这个窗标「待听」（PENDING）：按 120、240、480、600、1200、1800、3600 秒（`PENDING_BACKOFF_S`，最后一档重复）后用同一模型再听，自第一次待听起最多一个直播日（`PENDING_TOTAL_S` = `provider_failure_class.WAIT_LIMIT_S` = 86400 秒）。本轮后面的窗不再打这个模型，直接标待听。
 - 待听期间这一片照常往下做：字幕代理拿到其他识别器的结果先继续，给出 final（终审）时系统才等它的待听窗，补听结果交回代理再定稿（`playbook_listen.settle_pending`）；其他需要结果才能往下的听音轮次（`_listen_pass`）不睡等：把这一步**挂起**（下条）。
 - 挂起满一个直播日仍没答上，这个窗记 `listen_missing`（听音缺失），交终审按全片上下文定字；上下文也定不了且影响意思的才拦。
 - **整片挂起、下一轮续跑**（全流水线唯一的等待机制，`manual_lane/suspend.py`）：一步在 STALL / QUOTA / BALANCE / UPSTREAM_BUSY 下走完通道链仍不通，
 进程不睡等：这一步在片的 state 里标成挂起（`state.data["suspended"][步骤键]`：cause、since、not_before、attempts，退避 5、10、20、40、60 分钟），
 本轮其余片照常推进，`auto_run` 在 not_before 之前不再跑这片（轮次报告 `suspended`、`waiting_provider`，不算 stuck），之后自动从这一步续跑
 （已完成的步骤与模型已答的结果复用）。步骤自己要等就 `raise suspend.StepSuspended(cause, detail, not_before=…)` 或返回
 `suspend.outcome(ctx, 步骤键, cause, detail, cpa=…)`；步骤因一次通道走不通的模型调用而失败，由 runner 按失败调用标挂起，原 reason 不变。
 挂起满一个直播日（`suspend.expired`）：听音记听音缺失继续，模型调用失败则按普通停下处理（`provider_failed` 不再当作等供应商）。
 - 守卫：`tests/manual_lane/test_listen_stall_chain.py`（旧码反证：同一不应答通道，旧码等 4×602 秒后仍是 QUOTA；任何失败路径都不会让听音落到比 Hydrogen 贵的模型上）。
- **一次调用的结局只有一份分类**（两种 mode、所有模型调用客户端都适用）：`provider_failure_class.classify_failure(http, 耗时, 有无整段文本, 错误码)`
 给出 OK / STALL（≥120 秒无文本，或超时）/ QUOTA（429、`usage_limit_reached`、`RESOURCE_EXHAUSTED`）/ BALANCE（402、403、余额或花费上限码、
 `PERMISSION_DENIED`、「monthly spend」「spending cap」：账号拒绝）/ UPSTREAM_BUSY（5xx、408、过载码）/ FILTERED（空 200 或 `content_filter`）/ OTHER。
 `cpa_text.py`、`listen_windows.py`、`pick_frame.py`、`agy_cli.py` 都调它，不各写判别。BALANCE 与明确额度码记成**通道窗口**
 （`open_window`，按用户一份文件落在 `MANUAL_LANE_CHANNEL_WINDOW_DIR`，默认主机临时目录）：窗内同一模型的 CPA 通道不再发请求
 （12-05 02 时一小时内同一个 403 被重试 444 次）。夹具 `tests/fixtures/provider_failure_combos.json` 是网关 12-01 以来真实出现过的
 （状态码、耗时档、有无文本、错误码）组合，守卫 `tests/test_provider_failure_kinds.py` 要求四个客户端对每个组合分类一致。
- **CPA 繁忙共享预算与繁忙窗口**（`cpa_busy_window.py`，12-05 行政裁定）：CPA 内部已重试仍回 503/`upstream_overloaded` 的结果（HTTP 502/503/504，或 200 流里 code 503 的 error 事件）认作「繁忙」，记在**按模型共享**的记忆里（`provider_failure_class.backoff_*`，加锁文件，线程和进程共用，键 `cpa-busy:<模型>`），不再每次调用各数 10 次。同一模型下各用途共用一份：上游忙对它们都一样。重试上限仍是 10（`--tries`），改按「自上次成功起，全主机对该模型的繁忙结果与探测」合计。第一个繁忙结果开 120 秒窗（`open_window`，与额度窗同一机制，另一把键，不触发 `CPA_QUOTA_REFUSED`），窗结束后再失败则翻倍，上限 900 秒。窗内开始的调用只发 1 次探测；窗外开始的调用首发失败后再发 1 次（§8「立即重试一次」）即探测；探测仍繁忙就结束，由 `step_io._ask_cpa` 换同价或更便宜的兜底模型。预算用尽且窗未过期时不发请求（`CPA_BUSY_WINDOW`，`attempts=0`）。一次整段答案关窗并清零。PROCESS 的回退说明写出原模型已试次数、累计耗时与最后一个错误（`fallback_trace.spent_line`）。守卫 `tests/manual_lane/test_cpa_busy_window.py`（含 12-05 时间线回放）。账号段不记（做不到不暴露凭据就不加）：守卫 `tests/manual_lane/test_cpa_receipt_account.py` 遍历车道的回执、路线记录、命令行与听音通道的账本行和回执，不许有原段或追踪号。文字、看图、听音只记按片加盐的 `route_tag`（盐为片目录名：`--route-salt` / `MANUAL_LANE_ROUTE_SALT`；文字回执取最后一次完整答复那行），听音另记进程内算的 `key_tier`；只能看出同一片两次是否同一上游，读不回原段。
- **Antigravity 冷却与探测**（§8，U666）：只有 agy 明说的额度（按 `Resets in`）和登录失败写窗口（`agy_cli._cool_for`）；超时只算这次失败，一个调用发最小请求（`QUOTA_PROBE_PROMPT`）问这族还答不答，答了不冷却，被拒才开窗；长窗或带探测记忆的窗到点同样探，间隔翻倍封顶 4 小时，答了即关。守卫 `test_agy_quota_probe.py`。
- **订阅调用的时限与完整答案**（§8）：时限只在 `provider_failure_class.agy_call_seconds(族, 要写的 token)`：读入加要写量除以该族实测最慢速度，240–600 秒；调用方不写数字（等待更短用 `agy_within`）。agy 以 `print timeout` 结束而其转录末步已 DONE、无工具调用、正文即 `response`，答案算数（回执 `turn_ended:false`）；半截或无转录算失败，走下一通道。守卫 `test_agy_call_time_bound`。
- **一个调用的通道顺序只写一处**（`provider_failure_class.agy_first / agy_then_cpa_shell / ask_with_fallback`，§8）：同一模型先 agy 订阅，agy 无结果或抛错再走 CPA，仍不通才换同价或更便宜的兜底模型（兜底模型同样先 agy）。`adapters.py` 的 shell、`listen_windows.py`、`pick_frame.py`、`cover_vision.py` 都调用它，不再各写一遍；共享预算和窗口也经此入口。守卫 `tests/manual_lane/test_one_channel_chain.py`（出现第二份编排即失败）。
- **通道或额度的拒绝不是终态答复**（§8 H104、COST-07，12-06）：续跑只复用模型给出的完整答复（`adapters.is_terminal_answer`：`complete` 且有正文；`cpa_text.py`、`agy_cli.py` 同一判法）。HTTP 402/403/429/5xx、通道窗口拦截（`not asked`，`attempts=0`）、超时、空答、空 `out.json` 都要重问，状态记录里的同类失败也一样（`focused_retry.may_resume_focused`，失败种类走 `provider_failure_class.WAITING_KINDS`）；窗口开着时 `cpa_text.py` 仍不发请求，重发计数仍按客户端日志累计、满 `CPA_TEXT_TRIES` 即停。守卫 `tests/manual_lane/test_refusal_not_terminal.py`。
- **按调用/按步骤落盘的记录，路线或输入变了就不再拒绝**（12-06）：已备好、没有终态答复的聚焦复审调用，部署换了复审的模型或档位后，记录与存下的问题/答复改名 `.stale-N`，用同一批疑点重新备好再问（`step_io.set_aside_focused_call`；终态答复照旧复用，路线没变而结果未知的照旧不重发）。第 3 步字幕代理另一输入的旧记录归档时，它各调用被拒的答复一并改名 `<call>.stale-N.rejected-K`，新对话的请求预算（每个调用号 `CPA_TEXT_TRIES`）自己算（`step3_refused.archive`，同一输入的重绕仍累计）。费用汇总读 `agent-trace[.标签].json` 与归档的 `.stale-N`，不读续做前副本 `.pre-resume`（`cost_summary.TRACE_FILE`）。守卫 `tests/manual_lane/test_trace_open_members_1206.py`。
- **Antigravity 为什么没答**记在 `<out>.agy-failure.json`，经 `cpa_text.py` 进调用事件。
- **`mode=sol`（现行生产）**：这两步文字与看图沿用 `cpa.model` 与 `cpa.vision_model`（`gpt-6.2-sol`），局部复听用 `38m`（`Gemini 4 Hydrogen (Low)`）。
- `MANUAL_LANE_SUBTITLE_HYBRID=1/0` 只为单次运行覆盖 `mode`，其它取值报错。
- 守卫：`tests/manual_lane/test_subtitle_hybrid.py` 核对范围内外的模型、Sol 路径仍可用，并要求流水线里
 每个线程池把正在跑的步骤带进子线程（漏带就会悄悄回到普通模型）。
