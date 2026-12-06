# 44 字幕两步的模型分工

唯一定义在 [`assets/manual_lane/lane_rules.json`](../../assets/manual_lane/lane_rules.json) 的 `subtitle_models`，
代码由 [`subtitle_models.py`](../../src/autoslice/manual_lane/subtitle_models.py) 读取；本页照抄，不另立数值。
依据：the channel's request）；REQUIREMENTS §3 换模型按角色对等。

- **范围**：`steps` 列出的步骤，即第 3 步字幕、第 4 步说话人。按正在跑的步骤选，不按用途名选：
 同一用途在别的步骤（如第 6 步封面的 `writing-canon`）照旧用 `cpa.model` / `cpa.vision_model`。
- **生产当前**：`mode=sol`（2026-12-05 起，行政裁定止血：混合组在 215 秒的 1533470 上 draft 撞输出上限、反复 504
 卡住）；混合组长片验收（含 1533470）通过后改回 `hybrid`。原因与条件同记在 `mode_note`。
- **`mode=hybrid`（混合组）**：
 - 听：整片先由 `draft_model`（Hydrogen High）独立听写三份初稿，逐字取多数作初稿候选，交给每遍字幕代理；
 三份初稿和 Hydrogen 复听合起来只算一家听音来源。复听只用 `relisten_model`（listen 代号 `38m`，实为
 Hydrogen Low），先看 MAI/MOSS 窗口识别，仍有疑点才复听。
 - 看图：说话人看帧、作品横幅、预读屏幕、代理看帧用 `vision_model`（Hydrogen）。
 - 文字判断：这两步里所有文字调用（字幕代理、裁定、并句检查、名字一致、写法规范、引用、说话人复核等）
 用 `judge_model`（Neon），思考档位照 `effort.purposes` 各用途原档（同档对换）。
 - 兜底：按 `cpa.fallback_models` 换模型再走通道，不回落到 Sol（§8）。兜底只许同价或更便宜（公开规则）：Neon→Hydrogen；仅两条例外：Sol→Neon（同档判断模型）、Hydrogen 的非听音用途→Sol（频道的要求）。非听音的 Hydrogen 用途共五处：`cover-spoiler-read`、`title-blind-read`、`cover-text`、混合字幕看图（`subtitle_models.hybrid.vision_model`）、`title_pipeline.cover_vision_fallback_model`（Neon 看图的兜底，一跳到头）。一次调用的兜底在主模型的余额/额度被拒时可连走下去（`step_io._ask_cpa`：Neon→Hydrogen→Sol，同一次调用内），每一步不得比首选模型的现金价贵（`cost_summary.cash_rate`），走过的模型不再走；走尽仍不通时不许失败的调用（如 title-judge）不停死：整片按 BALANCE/QUOTA 挂起，下一轮续跑（见下 suspend）。听音（38m 复听、整片三份初稿）绝不换模型，只标待听并挂起整片（见上）。价目只在 `assets/manual_lane/price_table.v1.json`（`cost_summary.list_rate` 读它），守卫 `tests/test_fallback_never_dearer.py` 只放行这两条。
 - 记账：这两步的文字调用带 `--capture-auth-index`，看图调用记 `route_attempts`，用来核号池与费用。
- **听音不应答（两种 mode 都适用）**：`listen_windows.py` 的 STALL / PENDING（行政 2026-12-05 两次裁定、公开规则当日纠正）。旧码把超时记成 429，每个 8 秒的窗等 4 轮×602 秒。
 - 不应答和配额用尽分开记：超时记 STALL，写明错误与耗时，不填 429。真 429 与余额用尽照旧记窗口、不重试。
 - 只用这一级自己的模型，从不换更贵的模型（公开规则）。通道：AGY（冷却中即跳过）→ CPA（内部按它自己的顺序：免费、中转、付费）。每次调用有上限（`call_seconds`），一轮尝试不超过 `window_budget`（几分钟）。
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
- **CPA 繁忙共享预算与繁忙窗口**（`cpa_busy_window.py`，12-05 行政裁定）：CPA 内部已重试仍回 503/`upstream_overloaded` 的结果（HTTP 502/503/504，或 200 流里 code 503 的 error 事件）认作「繁忙」，记在**按模型共享**的记忆里（`provider_failure_class.backoff_*`，加锁文件，线程和进程共用，键 `cpa-busy:<模型>`），不再每次调用各数 10 次。同一模型下各用途共用一份：上游忙对它们都一样。重试上限仍是 10（`--tries`），改按「自上次成功起，全主机对该模型的繁忙结果与探测」合计。第一个繁忙结果开 120 秒窗（`open_window`，与额度窗同一机制，另一把键，不触发 `CPA_QUOTA_REFUSED`），窗结束后再失败则翻倍，上限 900 秒。窗内开始的调用只发 1 次探测；窗外开始的调用首发失败后再发 1 次（§8「立即重试一次」）即探测；探测仍繁忙就结束，由 `step_io._ask_cpa` 换同价或更便宜的兜底模型。预算用尽且窗未过期时不发请求（`CPA_BUSY_WINDOW`，`attempts=0`）。一次整段答案关窗并清零。PROCESS 的回退说明写出原模型已试次数、累计耗时与最后一个错误（`fallback_trace.spent_line`）。守卫 `tests/manual_lane/test_cpa_busy_window.py`（含 12-05 时间线回放）。`--capture-auth-index` 不加：它记的是 CPA 追踪号里的一段，不能证明只是档位序号，按「做不到不暴露凭据就不加」处理。
- **Antigravity 额度窗口也定期探测**（§8，公开规则U666）：`agy_cli.recovered_by_probe`：额度冷却长于普通 30 分钟时，到点（首个间隔 15 分钟，每次探测被拒翻倍，封顶 4 小时；没有记忆的旧窗口首次调用即探）由一个调用发最便宜的小请求（`QUOTA_PROBE_PROMPT`，low 档）。答了立即关窗（`clear_cooldown`），随后的真请求先走订阅；被拒则窗保持、间隔加倍。同一套退避记忆（键 `agy-quota:<族>`，落在 agy 状态目录）。守卫 `tests/manual_lane/test_agy_quota_probe.py`。
- **一个调用的通道顺序只写一处**（`provider_failure_class.agy_first / agy_then_cpa_shell / ask_with_fallback`，§8）：同一模型先 agy 订阅，agy 无结果或抛错再走 CPA，仍不通才换同价或更便宜的兜底模型（兜底模型同样先 agy）。`adapters.py` 的 shell、`listen_windows.py`、`pick_frame.py`、`cover_vision.py` 都调用它，不再各写一遍；共享预算和窗口也经此入口。守卫 `tests/manual_lane/test_one_channel_chain.py`（出现第二份编排即失败）。
- **通道或额度的拒绝不是终态答复**（§8 H104、COST-07，12-06）：续跑只复用模型给出的完整答复（`adapters.is_terminal_answer`：`complete` 且有正文；`cpa_text.py`、`agy_cli.py` 同一判法）。HTTP 402/403/429/5xx、通道窗口拦截（`not asked`，`attempts=0`）、超时、空答、空 `out.json` 都要重问，状态记录里的同类失败也一样（`focused_retry.may_resume_focused`，失败种类走 `provider_failure_class.WAITING_KINDS`）；窗口开着时 `cpa_text.py` 仍不发请求，重发计数仍按客户端日志累计、满 `CPA_TEXT_TRIES` 即停。守卫 `tests/manual_lane/test_refusal_not_terminal.py`。
- **按调用/按步骤落盘的记录，路线或输入变了就不再拒绝**（12-06）：已备好、没有终态答复的聚焦复审调用，部署换了复审的模型或档位后，记录与存下的问题/答复改名 `.stale-N`，用同一批疑点重新备好再问（`step_io.set_aside_focused_call`；终态答复照旧复用，路线没变而结果未知的照旧不重发）。第 3 步字幕代理另一输入的旧记录归档时，它各调用被拒的答复一并改名 `<call>.stale-N.rejected-K`，新对话的请求预算（每个调用号 `CPA_TEXT_TRIES`）自己算（`step3_refused.archive`，同一输入的重绕仍累计）。费用汇总读 `agent-trace[.标签].json` 与归档的 `.stale-N`，不读续做前副本 `.pre-resume`（`cost_summary.TRACE_FILE`）。守卫 `tests/manual_lane/test_trace_open_members_1206.py`。
- **关掉的听音梯级不发请求**：哪些梯级关闭只在 `lane_rules.json` 的 `listening.off_levels` 定义一处（现为 `argon`，其占位模型名 `no-carbon-level-off-1/-2` 也只在那里）；`step3_evidence._level` 给梯级带 `off`，`listen_windows.one()` 对它直接记 UNAVAILABLE，不发任何通道的请求，也不读写 `.unavailable` 记忆。守卫 `tests/manual_lane/test_listen_off_levels.py`。
- **Antigravity 为什么没答**落在调用记录里：`agy_cli.py` 失败时把 category / kind / rc / detail 写到 `<out>.agy-failure.json`，随后的 `cpa_text.py` 把它放进答案的 `agy_failure`，`adapters._decode_cpa_result` 再放进调用事件（state 的 cpa[]）；额度类失败照旧写 `agy-cooldown.json`，冷却中被跳过也记成 `cooldown`。守卫 `tests/manual_lane/test_agy_failure_record.py`。
- **`mode=sol`（旧路径）**：这两步沿用 `cpa.model` 与 `cpa.vision_model`，复听先 3.8、难句 argon。
- `MANUAL_LANE_SUBTITLE_HYBRID=1/0` 只为单次运行覆盖 `mode`，其它取值报错。
- 守卫：`tests/manual_lane/test_subtitle_hybrid.py` 核对范围内外的模型、Sol 路径仍可用，并要求流水线里
 每个线程池把正在跑的步骤带进子线程（漏带就会悄悄回到普通模型）。
