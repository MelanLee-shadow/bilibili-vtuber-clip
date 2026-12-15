# 10 录制与源健康

> **公开版使用提示**　本页也记录维护和历史流程。以下文件未随公开版提供，相关命令仅供参考。
> `blrec_live_watchdog.py`、`clouddrive_upload_fatal_sentinel.sh`、`deleter_preview.py`、`deploy_oci3_shadow_adapter.sh`、`deploy_oci3_shadow_autoslice.sh`、`install_oci3_recording_health.sh`、`install_oci3_runtime_gc.sh`、`release_validation_recording.py`、`revive_rejected_candidates.py`、`scan_state_dangling_media_refs.py`

## 本步要求

执行者先读本节：一条一行，括号里是编号，频道主原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 录制只录李豆沙的直播间；暂停切片也照常录。
2. 弹幕只取录制下来的弹幕文件；看图时不去问弹幕（U607）。
3. 验证频道各用新录像经新 AI 切一条并上线，才可停录、删录（U385、U423、U424）。
4. OCI3 先传 115 再传 123，失败只重传、不留补救（U422）；N100 只录不传，作备份，测好即停录（U362-U364）。
5. 先写本地，再搬到 CD2（不等令牌）直连 115。
6. 直播日按北京时间 4 点分界（U429）。
7. 切片取 OCI3 本地的录像，不读 N100，不等 115 上传完成；还没被取走的录像不删（U314、U367、U368）。
8. 不另造挂载看门狗。
9. OCI3 上并行的任务数按当时的内存余量放行（REC-01）。
10. 录像有碎片或缺口时，能拼别处录像就拼；拼不出就用官方录播补救，并且自动做，不靠人工（U721、U105）。

本文件是源步骤的**分步权威**。录制、生产和发布可以位于不同主机；以当前
运行入口、源文件绑定和部署版本为准，开发目录或同名副本不构成生产证据。

- 部署与工作目录：`$AUTOSLICE_BASE/{repo,state,out,reports}`；确认当前版本。
- 源目录：入口的 `AUTOSLICE_REC_ROOT`、`AUTOSLICE_CANONICAL_REC_ROOT` 与
  候选实际绑定的 source pieces；不是任意同名文件。
- 录制服务与源账本：参考 `ops/recording/`，按自己的部署核对 compose、
  录播姬配置和 `recording/status.json`。

AGY预检接受root拥有、同group、单链接普通可执行文件的`0700`或`0755`；前者只收紧
其他用户访问，不应使root运行的生产任务停止。其他mode、symlink、hardlink、owner/group
变化仍拒绝；`--version`预检必须禁用自动更新，不改二进制内容/权限、也不把旧安装回执当作
当前版本已验证。

## 本地成品与录像目录初始化

`gemini_slice_jingting.py` 的模块导入、离线文字校验/CLI help 与显式单文件处理不探测
默认录像根。只有实际目录扫描入口才延迟选择默认根；显式 `--root` 优先于已有
`BILIVE_VIDEOS_ROOT`，未配置时保持宿主目录存在则选宿主、否则容器目录的原顺序。
这只移除无关初始化 I/O，不证明源健康，不取消目录扫描、provider、FUSE 或暂停门。

## 运行时媒体生命周期 GC

正常入口为 `scripts/runtime_gc.py`，实现位于 `src/autoslice/runtime_gc.py`。
独立输入的读取失败按 [批处理边界](batch-input-isolation.md) 隔离到分组；策略、出版登记
及 apply 身份错误仍整轮拒绝，扫描或计划失败的分组不产生删除目标。
它替换旧 out 白名单/逐媒体证明清理路线；不扫描历史正文引用、不计算媒体 SHA、
不做边缘音视频探针。原录播根和 115 原件不进入本入口，目录内完整录播文件也保留。
回收对象是可重建的派生媒体，以及终态运行中的批量 JSON 缓存与仓库代码副本（定义见下）。

窄窗盲听的缓存探针和 `candidate-blind-audio-artifacts.v1` 冷读共用
`entity_witness_cache_probe` 的媒体解析入口：仅缺失音频可经 `bound_media_recovery`
读取同 SHA 副本，或按原 request 的 `_prepare_audio_span` 与已绑定源生成临时黑帧音频。
恢复字节必须与原音频 SHA 精确相同；原记录不回写，现存漂移、链接、源/时钟及 prompt/raw
漂移仍拒收，不能通过删除 observation 或重签 no-gain proof 接续。

- 范围：`out`、`private-runs`、`reports`、`candidates`、`.prepared-deliveries`、
  旧部署暂存、`/home/user/vtuber*` 旧工作副本、`sandbox-*`/`sb-*` 实验沙箱（含 `home`、`base` 与工作根及其 `lane/` 下，由 `runtime_gc_extras.sandbox_roots` 发现；终态或超过 `7d`/`2d` 闲置窗时与 `out`/`private-runs` 同样回收派生媒体、`>1 MiB` 非决定 JSON 与仓库副本，仍保留完整录播、`RESULT.json` 等决定记录及近期写入），以及两处明确成片根
  `repo/lidousha`、`lidousha` 的日期目录，及 lane 工作根（profile `work_root`，含 `lane/task/state`）的
  `<日期>/<cid>`：仅 lane 状态 `clip.remote_dir` 指向的目录算片工作区，同规则：`lane_published`（lane reclaim 同用）
  核验已发布的片，中间媒体即回收；未发布、持 clip run lock 的片和状态 `source_dir/source_name` 指向的录播不回收；
  `discover/` 与无 lane 状态的目录不扫；不扫 repo 代码与 assets。
- `discover/` 由 lane 自己回收（`auto_run.reclaim_discover`）：该天 discovery 已完成、当天各片都「做完」（`terminal.day_done`，
  录像回收 `recordings_released` 同用这一份：已发布 `lane_published`——被取代片随取代者；或已结束的片：判定不做（`COVERED_BY_EXTERNAL_CLIP`、
  `DEDUPE_FULL_DUPLICATE`、`UPLOAD_EXTERNAL_FULL_DUPLICATE`）、定不下、被取代，终态只在 `manual_lane/terminal.py` 的 `STOPS` 定义；或被人留下 `upload/HOLD`——没有任何片步骤读 `<日期>/discover/`）后，删 `<work_root>/<日期>/discover`
  下的媒体（判据同 lane 回收中间媒体），小件留；当天有在途片、持 clip run lock 或该目录 24 小时内有写入则不删；按天记账一次。
  没做完的片超过 `lane_rules.auto.stale_days`（7）天没有任何写入，且区间与整场字幕还在、115 有该天全部录播时，该天照样回收。
- 保护优先：当前进程拥有的运行目录、实际打开的文件、实际 runner/producer 锁，
  或 24 小时内任意文件或目录有实际写入（mtime）的运行目录保留。仅本次 unlink 的文件事件
  确认没有混入其它写入、注册事件观察后的目录仍匹配 collect 活动基线，且目录 inode/device/mtime/ctime 与 `state/runtime-gc-self-touch.json`
  的记录精确一致时，不计这次 GC 自触时间；不能仅凭事后 stat 归因。无事件证据不记排除，
  检测到外部写入停止后续删除；当前结构化状态的进行中候选保留。
  死进程留下的旧 running 摘要不视为活进程；历史 STATE/TODO 路径文字不保护媒体树。
- 在途证据由其绑定生成有期限的租约，存于 `state/evidence-leases/*.json`。
  `scripts/scan_state_dangling_media_refs.py --base <运行根> --issue-source <在途SPEC或声明文件>`
  支持重复 `--issue-source`，必须显式提供 `--holder`、`--purpose`、`--until-utc`（UTC）。
  从选定 SPEC 的显式输入/路径字段、authority、SOURCE parent 和媒体 provenance 父链推导；
  COMMANDS 只读 JSON 围栏或 `source_media`/`inputs` 声明，不扫描正文路径，也不把
  `runtime_root`/`output_root` 容器字段变成整树保留。相对路径以声明文件所在目录解析。
  显式选定的行政阶段声明可在运行根外；外部输入保留其路径绑定（覆盖旧工作副本等 GC 范围），
  不沿未选定的外部 JSON 或媒体扩展读取权限。
  租约 SHA 使用已有输入绑定；无输入哈希时记录声明文件的 SHA，`purpose` 标明绑定文件，
  不重算媒体哈希，也不把该值宣称为媒体内容核验。holder 负责续期或撤销，过期租约不再保护。
  collect 与 apply 对媒体和可回收非媒体都检查租约；租约格式无效整轮拒收。
  apply 在预检及每次 unlink 前读回，活动租约新增、续期、撤销或到期均要求重做计划。
  Linux apply 同时观察租约目录及每个租约 inode 的写事件，未发生变化时复用已验证快照；
  任意事件或到期触发完整读回，监测不可用时逐项完整读回，不跳过格式检查。
  dry-run 的 `preserve_classification` 逐条区分 `covered-by-lease` 与
  `no-inflight-binding`，后者只表示当前活动租约未覆盖，不撤销其他保护条件；迁移前不自动清空 preserve。
- 出版登记是生命周期输入：GC 与上传门用同一 loader 读取已安装代码的出版登记和
  `state/publication_registry.runtime.v1.json`，与日状态合并（登记行优先）。日状态缺失
  不能把已登记出版的候选降级为闲置；登记不可读或格式错误时整次 collect 拒绝（CLI 输出 `REFUSED` JSON、
  退出码 1；终态钩子记 DEFERRED），不退回闲置规则。disk-guard 以 `ExecStartPre=-` 调用，
  拒绝不会让定时器失败，需看其日志。
- 登记行绑定的回执（`publication_reconciliation.authority`）必须在持久区：运行时登记的写者
  （`lane_publish.registry._write_row`）写入前经
  `publication_authority_store.with_durable_authority` 按内容拷入
  `<base>/state/publication-authority/<sha256>.json`（目录 0755、文件 0644，显式设定；流水线用户非 root，
  须读得到每一条；写登记文件不得收窄权限，至少 0644）。`state/` 不是 GC 根，回收不碰它；回执同一性按 sha256+bytes（`same_binding`），换路径不算冲突。
  带 `content_coverage` 的行按封存摘要识别（`publication_content_coverage`），加载时不再读其他文件。
  持久区建立前写下的旧行已在 2026-12-06 一次性迁入，迁移命令已删除。
- 已发布必须保留字节集：每个 published 行（登记行与日状态 published/covered 行）从
  `publication_reconciliation.authority` 出发，由
  `first_publication_boundary.published_recall_inputs` 推导：authority 及其 evidence、
  manifest 的 video/cover/package_attestation、record 中的全部路径（clip context、recut 等）、
  每个媒体的 `.provenance.json` 链（recut→padded→piece→录播）、`output_root/<cid>` 的
  SOURCE checkpoint 父文件（`source_checkpoint_parent.checkpoint_parent_paths`）和
  chat authority 的 `evidence-store`。只沿运行根内路径走，不探测 FUSE 录播挂载，不算哈希。
  集合内字节永久保留（`published-input`），不受成片 7 天或压力保留期影响；归档确认后的
  释放需另立入口。published-recall builder 与 GC 共用这一定义，回归测试以审计钩子记录
  真实 builder 与 SOURCE parent 打开的每个文件，断言全部落在集合内。
- 推导不完整即失败关闭：无 authority 绑定、authority 不可读或其自身哈希绑定的文件缺失时，
  该候选所在整组、相对路径含其 id 的文件和 authority 所在发布包目录全部保留
  （`published-unresolved`）。登记为 `hold_pending_review` 的候选同样整组保留（`registry-hold`）。
- 已拒绝、放弃、被替代：保护条件解除后立即回收媒体。
- 已发布：已有 VERIFIED_PUBLIC/同 BV 核验投影（日状态或登记）后，发布所在的运行——
  即其 authority 回执内容所绑 manifest（`manifest` 或 `evidence.manifest`）所在的组，与回执存放位置无关——回收必须保留集合外的中间媒体；
  该候选在任何运行中的集合外成片 MP4 都留 7 天，发布核验时间与成片写入时间取较晚者。
  发布只终结发布它的那次运行：之后对同一候选的返修、recall、重跑运行（如 OCI3
  `b-unified-*` 在 10-15 发布后于 10-21/22 写入）不因该发布进入终态，其中间媒体按闲置时钟、
  非媒体保留。未经核验的 published 行保留。
- 阻塞和其他闲置运行：媒体最后写入已过 7 天后回收；同一运行中的近期媒体保护整组。
  同目录小文字的实际写入触发 24 小时保护，不把媒体保留期重置成 7 天；
  文字中的外部路径不保护其它运行目录。闲置、阻塞、失败运行的非媒体文件全部保留。
- 终态运行的非媒体回收：仅限 `out` 与 `private-runs`。终态 = 已核验发布的发布所在运行；
  runner 自己的 `out/<date>/<cid>` 对应日状态为 `candidate_rejected`/`rejected`/`abandoned`/
  `superseded`；或私有运行根目录的自身终态记录 `RUN-LIFECYCLE.json`
  （`{"schema_version":"run-lifecycle.v1","status":<上述四种之一>}`），由结束该运行的操作者或
  编排写入。日状态裁决只终结 runner 自己的 out 目录，不终结引用同一候选的私有运行；
  `RESULT.json` 等自由格式状态（OCI3 现有 51 个运行带根元数据，status 均为自定义字串）不算
  终态；当前日状态的进行中候选优先于 `RUN-LIFECYCLE.json`。终态只给出下面两类：
  - 可回收缓存：名字不属决定类、大于 1 MiB 的 JSON/JSONL。
  - 代码副本：仓库树副本（含 `src/autoslice/` 的目录）中的 `*.py/*.pyc/*.pyo`，以及任意位置
    `__pycache__`、`.pytest_cache`、`site-packages`、`venv`/`.venv`、`node_modules` 内的文件，
    按可从 git 重建处理。运行自写的脚本（编排器、selector 等）不是副本，保留。
- 决定记录任何大小都保留：文件名含配方/区间/决定/字幕/发布登记类词元
  （spec、recipe、range、interval、boundary、clock、result、state、status、done、decision、
  verdict、receipt、record、checkpoint、provenance、clip-context、manifest、upload(ed)、
  public_verify、season_verify、publication、registry、completed、usage、journal、ledger、readme）
  的 JSON/JSONL；所有非 JSON 文字（SRT/ASS/LRC 字幕、MD、TXT、日志、XML）；≤1 MiB 的任意 JSON。
- 代码来源记录：apply 删除代码副本前，先把来源写入
  `state/runtime-gc-code-sources/<运行路径摘要>.json`：运行自身记录的 commit（`DEPLOYED_COMMIT`/
  `SOURCE_COMMIT` 文件、根元数据 `deployed_commit`/`source_commit`/`code_commit`/
  `readlink_current`）和每个文件的 git blob id；写入失败则整批拒绝、不删任何文件。
  没有记录 commit 的运行由这份 blob 清单补写来源。计划汇总按「有记录 commit」与「仅 blob 清单」
  分列字节；从未提交过的覆盖层只能凭 blob id 辨认、不能从 git 还原，是已接受的剩余风险。
- 多候选共享的运行：候选的生命周期只作用于其自身子树（相对路径含候选 id），其他候选与运行级
  文件仍按闲置规则；运行根元数据的 `candidate_id` 就是该候选、或有 `RUN-LIFECYCLE.json` 时，
  整个运行目录适用。媒体与非媒体同此。已发布必须保留字节集、登记保留、明确保留、进程/锁与
  24 小时写入保护对非媒体同样优先。
- prepared 的无后缀文件按既有 `prepared.json.artifacts` 中的媒体 role/原文件类型分类；
  无后缀字幕与其他文字角色保留。链接、跨挂载与录播目录不遍历。
- 可用空间低于 20 GiB 时，普通保留期缩为 2 天，已发布成片缩为 1 天；
  apply 后仍低于 10 GiB 时输出低空间告警。逻辑/独占块预估与实际 df 增量分别报告。

runner 持久终态写回和 producer 的日期批次结束调用同一模块；原有
`oci3-disk-guard` 定时器调用同一 CLI 兜底，`DISABLED` 不阻止 GC。终态钩子在 runner
写锁内同步运行：`apply_enabled` 不为 true 时只记 `DRY_RUN_SKIPPED`，不跑 collect；
启用后每次带出版登记与必须保留集合的 collect 在 OCI3 实测约 11–16 秒（2026-10-23）。
`runtime-gc.json` 默认 `apply_enabled=false`；首次安装不启用删除。
普通 CLI 可用 `--lease-base <临时根>` 和 `--policy-json <离线策略>` 对真实目录做只读对照；
离线策略不能用于 `--scheduled`。这些参数不写回生产策略或生产租约。
一次批准的精确计划 apply 不自动授权之后的周期删除。

先执行 `scripts/runtime_gc.py --json <plan.json> --preserve-json <保留路径数组.json>`，
审阅按类别汇总与精确 targets；用户确认后执行 `--apply-plan <plan.json>`。
非 Linux 主机复核样本时可用 `--proc <目录>`（如只含空 `locks` 文件的目录）代替进程表；
它只影响计划，apply 始终重读真实 `/proc`。
apply 重测生命周期、进程/锁与文件 metadata，只处理批准集合，不扩大到新目标。
发现前像或资格变化则拒绝；执行中变化则停止剩余项，报告已删除子集。
并发写者仍须遵守已有生产锁与候选生命周期，GC 不建立新的锁或证明体系。

独立安装使用干净工作树的 `scripts/install_oci3_runtime_gc.sh oci3 <40位-main-祖先-commit>`；
installer 拒绝非当前 main 或脏树，以 main commit 版本目录和原子 current 切换安装，
复用已有 disk-guard drop-in，不重启制作、录制，不建立新 watcher。版本目录包含完整
`src/scripts/profiles/assets/config`（出版登记与 recall 闭包经各自模块读取），安装时
在切换 current 前实际加载一次出版登记，失败即停止安装。生产部署提交后，该版本与已装版本的
这五个目录有差异（或已装版本不可读）即自动重装并读回包装脚本，失败则部署以 9 退出（不回滚）。部署前另有删除器预览（新版本的删除器会多删什么，须确认后才继续），见下文「部署前的删除器预览」。
交付验收为正常 CLI 的 OCI3 只读分类计划，再经用户批准 apply，测量 df 回升，
并确认当时实际在途 producer 的进程和产出仍正常。
`/opt/bilive/runtime-gc/<sha>` 的回收与代码版本同一退役关系（`scripts/retire_versions.py`，默认 dry-run）：
保留包装脚本写死版、其前一次安装（`SOURCE_COMMIT` 时间）、`current`、较新安装、不完整目录及被引用者，非 40 位 hex 项不碰；包装脚本读不到或没写死版本则整次拒绝。
`agy_cli` 每次无状态单轮成功返回后即清理该 UUID 的 `~/.gemini/antigravity-cli/{brain,conversations}` 临时库与脑目录，失败/超时保留排障；`--scheduled`（且 `apply_enabled=true`）另通过 `runtime_gc_extras` 清理过期 idle UUID 会话，并以 root 运行且存在 `versions/` 时自动执行 `version_retirement.retire`。

## 原稿修复引用的部署闭包（2026-09-09）

OCI3 authority manifest除既有assets/条款外，还必须沿
`*.original-repair-target.v1.json`的`authorization_ref`封存被明确引用的review文档。
输入限于仓库`docs/reviews`下的`.md/.txt`普通文件，必须匹配目标记录的原SHA；缺失、
不安全路径或不符哈希阻断部署构建。不能手改live manifest或原授权来消除报错。
部署的整树seal、authority loader和原稿package审计继续独立验证；收录文档本身不新增授权。
实现仍是`deploy_oci3_shadow_autoslice.sh`的原生生成器，不再按候选名手工列两份文件。

代码部署前可在干净、已提交的 checkout 中运行
`scripts/deploy_oci3_shadow_autoslice.sh --preflight-only oci3`。该模式仍生成本地 commit-bound
归档与 manifest，并在 OCI3 只读核对主机身份、`DISABLED`、空闲 upload mutex、shadow repo
组件和 deployed metadata 的路径安全；它不创建远端 transaction、不传输归档、不执行
prepare/install/finalize，也不改 recorder、adapter、runner 或上传状态。入口在创建本地归档前、
完成本地 commit 绑定后、远端 preflight/prepare/install/finalize 前，以及 prepare 后写入
`expected.manifest.json` 和解包 commit archive 之前，都重测可用空间。默认准入预算为
2 GiB 运行保留量加本次 committed tree、归档/解包与元数据的保守新增写入估算；
16 GiB 是 housekeeping 预警线，低于该线但预算足够仍继续，交独立 housekeeping
会话清理。预警不改变 `DISABLED`、上传和来源门。后两次
stage preflight 还必须只读重验 exact transaction owner/commit/manifest、`DISABLED` 与 upload
安全门、`prepared` phase、事务目录权限、空 stage/swapped 目录，以及 expected manifest 的
缺席或 0600 exact hash。低于门限、探测异常或任一漂移时，一律在对应 staging 写入前拒绝。
既有临时门限参数保留兼容用途，不再是正常低于 16 GiB 时继续工作的必要步骤；
rollback 特意不受容量门阻断，以便容量在事务中途下降时仍可
恢复精确前像。`PREFLIGHT_OK` 只证明当前代码部署入口具备开始
事务的机械前置，不证明 provider 已认证、source 可读、服务健康、私有全套通过或目标 commit
已部署。

### 部署前的删除器预览

部署会换掉定时删除器所跑的代码：runtime GC 经它自己的 pin（`/opt/bilive/runtime-gc/<sha>`），车道回收
（`auto_run.reclaim`、`reclaim_discover`、`reclaim_recordings`）经 `current`。下一次触发（15 / 30 分钟）就直接
apply 新选择逻辑给出的清单，而这份清单没有人看过（2026-12-06 部署：70 个片目录、5265 个文件）。所以正常部署和
`--preflight-only` 在构建、传输任何东西之前，先过 `scripts/deleter_preview.py`，这是所有这类删除器唯一的预览入口：

- 对每个删除器，在 OCI3 上依次跑已装版本（GC 的 pin、`current/repo`）、目标 commit、已装版本各一次它自己的
  dry-run（只读，任何 apply 参数都被入口和宿主端运行器拒绝）。只有目标会删、而已装版本两次都没列出的文件算
  「多出」；夹在两次已装运行之间才到期的文件因此不算新增。目标 commit 的车道代码（含
  `--stage-version` 暂存）或 GC 版本目录已装在宿主上时直接读该目录；尚未装的部分才把它的
  `src scripts ops assets profiles config` 经 `git archive` 临时放进 `/dev/shm`，返回前删除。全部已装时预览不写任何文件。
- 多出的文件写入 `<DELETER_PREVIEW_DIR>/<commit>.deleter-diff.json`（默认
  `~/.local/state/vtuber-deploy/deleter-preview/`）：按片目录（车道回收按片 id / 录播日）、按扩展名的文件数与字节、
  完整文件列表。文件里没有时钟和运行总数，同一差异得到同一 sha256。差异为空照常通过；非空则部署以 3 退出，
  打印文件路径与 sha256。读过清单、确认要删之后，用 `--deleter-diff-ack <该 sha256>` 重跑同一条命令；
  差异变了 sha256 就不同，仍然拒绝。已装删除器的 dry-run 失败时它什么也证明不了，目标会删的全部算多出；
  目标的 dry-run 失败或读不懂则停（退出 1），不当作空差异。
- `--stage-version` 不移动 `current` 和 GC pin，不做预览，也不接受确认参数。
- 登记表 `DELETERS`（入口、选择逻辑所在、dry-run 命令）与 `NOT_PREVIEWED`（其余定时单元及不预览的原因）是唯一定义；
  `tests/test_deleter_preview.py` 要求仓库里每个 `.service`、`.conf`、`.cron` 单元落在二者之一，并核对预览命令与单元文件
  实际执行的一致。新增会删文件的定时单元必须登记进 `DELETERS` 并提供 dry-run 接口；这个预览不改任何删除器的选择规则。
- 预览看不到的：`runtime_gc.collect` 从 `<base>/current/repo/profiles` 读车道配置，只有新 commit 才新增的工作根要在
  `current` 切换后才进入它的清单；录播 spool mover 经另一个安装器（`install_oci3_recording_health.sh`）上线、没有
  dry-run，不在预览内。

## OCI3 录制根、adapter 账本与取源规则

依据 频道的要求（行政聊天原话）

- 录制拓扑唯一权威是
 [`ops/recording/oci3-recording-topology.json`](../../ops/recording/oci3-recording-topology.json)：
 `spool_root` 本地录制根，`archive_root` 115 最终归档根，`backup_root` 123 备份根，
 `n100_archive_root` 禁止直接写入的 N100 归档根，`rooms` 房间列表（单房间入口用首项），
 `consumer_mounts` 三个容器挂载点；房间根由根与房间号派生，日期目录、紧凑时间戳及文件名不变。
 `recorders` 定义各录制器的主机、探测方式与 `active`/`paused`（暂停记起始日与
 频道主原话依据）；监控只读此处：暂停者不计 DOWN，在用者真探测。
 spool 必须位于本地 ext4/xfs/btrfs；CloudDrive 不可用时继续录制，告警不停录。
- `ops/recording/recording_topology.py` 是 Python 读取及渲染入口；shell 在仓库中 source
 `ops/recording/recording-health.env`，调用同一模块派生变量，无第二份值。
 安装器由拓扑与 `docker-compose.oci3-bililive-recorder.yml` 模板渲染最终 compose 与
 plain env 并事务安装；仓库模板不可直接启动。安装与 verify 由相同输入重建预期字节
 （含外置模块目录的配置副本）；改配置后按原流程重新渲染、安装、验证，不手改生成文件。
- 最终归档仍是 REC-06 的 115，禁止与 N100 共用录制根。依据 频道的要求：搬运器每件都写 115 与 123，录制器不写云盘。
 N100 只录本地、不上传：其健康检查见 `ARCHIVE_PAUSED` 即不拉起归档。
- 新账本位置由拓扑 `state_dir` 派生，含 `status.json`、`adapter-state.json`、
 `webhook-events.jsonl`。`legacy_state_dirs` 中的旧账本只读保留；安装回执记它们
 的 SHA，verify 拒绝漂移。不同位置不因同 stem 重复导入。
- 搬运唯一入口 `ops/recording/recording_spool_mover.py`，由
 `bilive-recording-spool-mover.service` 运行（同时传 `--lane-root` 与 `--rescue-root`，配合 `recording_rescued_archive.py` 把车道直写补救件也并入 115 归档保护），flock 防重复实例。它只消费 adapter
 的 FileClosed + finalized 行（N100 导入仍用自然封口 finalized 来源），不按
 mtime 或年龄猜封口，不碰 OPEN、未 remux 完或仍打开的文件。
 同 stem 的 FLV、XML、JSONL、meta、MP4 为一组；身份、SHA 与路径映射由
 `recording_archive.py` 定义，adapter、搬运器、健康审计、下游共用。
- 搬运写前只核 exact CloudFS 目标，采用 exclusive create，不覆盖既有目标；中断后
 只续写有本搬运器创建回执、前缀与源一致的文件；未知的已存在对象不接管。
 复制只依赖本地封口、目标挂载可写与容量，不等 CD2 token 或状态流 ready；
 同组五件先复制再核实，认证失败不拦复制。复制前按本地可用空间减去
 该文件待复制字节核算，至少留 8 GiB 给录制写入；不足时不创建目标、不追加，
 写 disk-guard 告警并等下一轮。spool 与 CD2 缓存同盘，不预支未核实的删除。
 错误 5–300 秒退避重试，不停消费者、不重启 CD2、不清队列。
 FUSE 阻塞只影响搬运进程；独立的 disk-guard timer 仍查本地容量。
- 状态线程启动时只做一次只读 `GetUploadFileList` 认证自检，不阻断复制；日志与归档行 `reason` 只写原因码（`CD2_AUTH_CHECK_OK/FAILED`、
 `CD2_TOKEN_NAME_PREFIX`、`CD2_AUTH_REJECTED` 等），不写令牌、请求头或远端正文。
 令牌文件只存 Bearer 值。
 状态流空闲超时报 `CD2_PUSH_IDLE_TIMEOUT` 并立即重连；其它错误清 ready，5–300 秒退避。
 ready 只描述状态连接，删本地仍逐文件核实下述两条证据。
- 本地删除必须同时满足：CD2 明确报告该路径、大小的上传 Finished；
 `GetSubFiles(forceRefresh=true)` 刷新后的唯一云对象有 id、完整路径、相同大小且
 `isCloudFile=true`。只入队、FUSE 可见、缓存可读、队列消失、大小不一致均不通过。
 Finished 由 `GetUploadFileList` 或 `PushMessage` 观察并持久保存；漏掉完成事件或
 旧版服务无此状态时保留本地，不以队列为空替代。
 只通过 CD2，不走 provider-direct 网盘 API。
- 123 副本走同样的复制与两条证据，回执在各件 `backup` 子记录；有段在传 115 时不开始 123 拷贝（11-18 115 优先）。
 **本地副本交出：平时等 123，只在三种情况下不等**（频道的要求）。整段 115 核实、选片线已拿到该件（同 inode 链接，或缺的 FLV/XML 改名移交；选片线还没建
 当天目录时不交），并且 123 也核实，才按件交出；平时 123 就从本地字节传一次，出网只算一份。只有 `backup_wait_waived`
 这一处判断说可以不等时才先交出：(a) 123 在 `provider_refusal.Ledger` 的拒绝窗口（同一份判断，不另起）；(b) 该件 123
 复制已用完停滞重传（`REUPLOAD_ATTEMPTS`，与 `reupload()` 同一个数）；(c) spool 盘可用量低于 `disk_guard` 的线
 （`DISK_GUARD_MINIMUM`，现 16 GiB，告警与此处读同一个常量，不另设阈值）。走这三种交出的件，在该件归档行记 `backup_123`
 （`state` PENDING、`reason`、`waived_because` 为 PROVIDER_REFUSAL_WINDOW / STALL_RETRIES_EXHAUSTED / SPOOL_DISK_LOW、
 `marked_at_epoch`），本地不留任何东西，并每件打一行 `BACKUP_NOT_AWAITED path=… reason=…`、写同名 tombstone 事件。之后由搬运程序补传
 （一次一个文件，115 有段在传时不开始，只在 `provider_refusal.Ledger` 放行时才开新复制（窗口内不写挂载点，窗口过后探测成功才放行其余），
 复制前仍要留出 8 GiB 加本件大小；从 115 挂载点上的原件流式复制到 123 放置（边读边核对封口 SHA，源指纹与归档行不符即拒），
 123 同大小 Finished 并核实后清标记，记 `BACKUP_123_COMPLETED`）。读 115 与写 123 都经 oci3 的 CD2 中转，出网量见
 `agent-toolkit/docs/oracle-egress.md`：补传比本地直传多一次 115 下载，所以只有上述三种情况才走它，平时增量为 0。
 connection-stub 的 successor 仍整段删、两边都要核实（见下），不走这条。
 123 核实一件（一次即可，115 删前重核）；先查 123，不重读 115。
 同会话前一段已关闭而未封装未处置时本段不删（残片下播后靠本段本地文件判定）；
 已删的段遇此从 115 核实副本取回（核 SHA，记 `LOCAL_BROUGHT_BACK`）。
 本机只留一份（11-18）：选片线读本机自录的 FLV/XML。同一文件系统上由搬运程序（唯一写者）在段封口后给选片目录
 加一个硬链接名，不再整份复制：先核 SHA，链到临时名、chown/chmod 给 ubuntu 后原子 rename，再把该行
 `local_fingerprint` 重定基线并记 `lane_linked`。只有 `lane_linked` 行放行 `st_nlink` 2（选片线删掉自己那个名后回到 1）
 且忽略 ctime，其余仍要求 nlink==1；SHA 重核不变。选片目录已有同名同大小、nlink 1、SHA 一致的整份副本
 （`oci3_lane_spool_copy.sh` 的兜底复制）会被同样原子换成链接，SHA 结果记在行里，不重复计算。绑 disposition 的
 片、前一段未处置的片不链接（它们的 stat 被绑定），跨文件系统也不链接，这些仍由脚本复制（同盘复制记
 `LANE_SPOOL_COPY_FALLBACK`）。删本地时选片线名即同一 inode 则只 unlink spool 名并记 `LOCAL_HANDED_TO_LANE`
 （POSIX 对同一文件两个硬链接的 rename 什么都不做）；选片线缺的 FLV/XML 仍改名移交。某日片全上线或 HOLD、
 115 同大小且 spool 已放手，删其视频。验证频道录像须本频道片已进「流水线验证」才停录删，
 经 `scripts/release_validation_recording.py`。
- 提供方拒绝 ≠ 停滞（2026-12-05：123 风控，CD2 上传全部 FatalError、code 5120、「预计恢复时间 2026-12-07」）。
 规则只在 `ops/recording/provider_refusal.py`，仅作用于 123 副本，115 的判定与释放不变：
 CD2 `FatalError` 且文本带提供方 code 或恢复时间即拒绝；归档行 `reason` 写 code 与原文
 （去账号 id、URL、长令牌）。窗口记在归档状态 `provider_refusal`：有恢复日期用它（只有日期算当天结束，
 北京时间；已过去的日期不算），没有就 1h 起翻倍、封顶 24h 退避。窗口内不往 CD2 复制新的 123 文件、
 不重传，门拦下时每个放置每个窗口打一行 `BACKUP_COPY_DEFERRED`；窗口过后只放一个探测重传，其结果（Finished 或新拒绝）决定其余。拒绝重传记在 `refusal_reuploads`，
 不占 `REUPLOAD_ATTEMPTS`；真停滞（含无 code/日期的 FatalError）仍最多 3 次后保留本地。
 123 的 Finished 证明平时是删本地的条件；窗口内（及上面 (b)(c)）不再是，改记 `backup_123` 待补；successor 整段删始终要它。
 补传同走此窗口：窗口内 `backup_123` 件不复制、不重传，只更新 `reason`。
- 全组 115 核实后先原子写 `archive-state.json` 的 verified 行；每个删除先写
 `archive-tombstones.jsonl`（路径、大小、SHA、CD2 依据），删后写实际结果与
 statvfs/df。重启按已授权子集恢复，释放量记实测。
 adapter 只读这份本地回执，不把已搬走的源报缺失或重 remux；不探测云盘。
 connection-stub 的 successor 整段删：115、123 都核实，先在该行写 `disposition_release`
 （绑处置 SHA、删前 stat/SHA、两边对象 id）再删；本地缺失时 adapter 与
 inventory 只认此回执，后者另重核 115 副本（不比 inode，CD2 会重编号），本地或
 云端变了仍拒绝。其余绑物理证据的（truncated、带 FUSE rebind 状态）留本地，标
 `ADAPTER_DISPOSITION_PHYSICAL_EVIDENCE`，两份核实后不每轮重读云端。
- REC-12 的容量预警沿用 16 GiB；`oci3-disk-guard.service` 的
 `95-recording-spool.conf` drop-in 调同一入口的 `--disk-guard-only`，进既有
 disk-guard journal/告警通道。此模式只读本地 statvfs，搬运卡在 FUSE 也告警；
 不清理、不停录。搬运 daemon 也报容量与积压。
- 历史 115 文件的 disposition/finalized 通过 `read_consumer_state` 只读合并旧 115 账本，
 与新账本同 key 不同身份时拒绝；不写回或改写旧账。`production-inputs` 的既有
 按精确录播 SHA 复制的链路不变，仓库没有独立扫描该目录的录制 daemon。
 N100 `sealed_archive_intake.py` 同时只读三份
 OCI3 coverage 账本，保持 OCI3 自录优先与去重；部分重叠不自动裁剪。
- 安装器 `scripts/install_oci3_recording_health.sh` 从干净已提交树或 current 指向的
 deploy-sealed 版本事务安装文件、unit、drop-in（含选片目录复制 `oci3_lane_spool_copy.sh` 及其 service/timer，
 verify 按字节核对）和新目录；不启动/enable 服务，
 不改变 root crontab、DISABLED、AUTO_UPLOAD 或发布开关。外置 adapter 仍只在容器
 停止时更换字节，字节不变时安装不要求停容器；旧根完整数据不移动、不删除。安装后由行政在维护窗口完成
 daemon-reload、启用本地录制 unit 与唯一搬运 service、核实 CD2 token 的私有文件
 配置及 disk-guard 告警消费；这是部署验收，源码完成不代表线上生效。

## 手推选片的录像缺口

同一场直播内，连续的文件用文件名的开始时间加上已抽出的转写音频时长，与下一段开始时间比较。
文件是否连续只有一个定义（`ops/recording/recording_continuity.py`，缺口、选片、live 告警共用）：录播姬 FileClosed 的
`Duration` 与开、关文件墙钟间隔之比低于 `FRAGMENTED_MAX_RATIO` 即**片段化**——慢流时录播姬补了时间戳、挤掉没收到的
时段，文件偏移不再等于墙钟偏移；否则连续；没有关文件事件（补进来的回放、旧文件）为未知，照旧处理，不新排除。
片段化文件整段记为缺口，不作选片、召回、排座、建片的来源，不用来对齐弹幕；之后连续录像覆盖整段才记为已补上。
已核实的连续开头可在同一目录的 `recording-continuity.json` 登记（`name`、`continuous_seconds`、`reason`），只缩小缺口。
已用它建成的片不改，`status` 列出；live 时 `record_health_audit.py` 对已关闭的文件用同一定义，监控报警；
还没关的文件用 adapter 写进 `status.json` 的 `recording_duration_ratio`（录播姬 `recordingStats.durationRatio`）按同一函数估计，
换这版 adapter 字节要在容器停止的维护窗口。
沿用盘点的续段时间上限，已量得的音频结束时间也可证明录像延续到何时。未抽音频的空壳按 0 秒，
其他文件的音频时长缺失时跳过相关判断。开下播时窗可读时补查开头与尾段，缺少时在 `status` 注明。
达到 `discover.recording_gap_min_seconds` 的缺口单独写入当天的账本，记录起止、秒数、关联文件与处理状态。
`status` 每次列出未处理的缺口。当天的召回、排座和建片照常，录像按现有回收条件处理。
开放的缺口由一轮盘点自带的补救接手（先拼别处录像，拼不出用官方回放；补救件与录像一样归档、回收），手动触发、读事件与落地回执见
`.agent/skills/official-replay-rescue/SKILL.md`，自动和手动是同一个入口、同一份配置。

在 `<task>/discover/<日期>/recording-gap-waivers.json` 登记放弃，数组每项照抄账本的
`start`、`end` 并写上 `reason`，下次盘点会更新状态。盘点发现补来的录像时，完成日也重新召回，
新录像的音频覆盖整段缺口后自动记为已补上。有缺口的日期会继续盘点。已核实的开下播时窗可在同一目录的
`recording-windows.json` 登记，每项填带时区的 `start`、`end` 和证据 `reason`。

## 录制栈与历史 Free locator

下列 `free` 专属路径/网络限制来自迁移前部署，仅在现场确认该 host 仍承担相应职责时适用；
它们不声明 Free 当前 active，也不覆盖 OCI3 的实际源根和服务配置。

- free 上的该录制栈仅使用官方 BililiveRecorder/录播姬，镜像版本与 digest 只在两份 compose 里各写一处
  （`docker-compose.bililive-recorder.yml`、`docker-compose.oci3-bililive-recorder.yml`，测试要求二者相同），
  文档不另记版本号。必须 ≥ 2.20.0：平台现在推送的礼物消息（`SEND_GIFT_V2`）2.18.0 不记，xml 里一条 `<gift>` 都没有。
- 仓库配置权威为
  `ops/recording/bililive_recorder.config.v3.json` 和
  `ops/recording/docker-compose.bililive-recorder.yml`。旧
  `ops/blrec-patches/`、`ops/recording/blrec_live_watchdog.py` 只作事故回溯/
  回滚材料，不再是生产启动或恢复权威。
- 画质顺序固定为
  `avc10000 → avc400 → avc250`（AVC 原画→1080P 蓝光→720P）。
  HEVC 在取得真实 codec-12 FLV 并通过当前
  FFmpeg、重封装、全包扫描和切片全链路前 fail closed，不进入生产优先级。
  配置优先级不等于实际拿到的清晰度；实际成片仍须用 ffprobe 的 codec、width、height 和录播姬日志验收，
  监控不得把“请求过 10000”写成“已录到 10000”。
- `NetworkTransportAllowedAddressFamily=Ipv4`（配置值 `1`）是生产硬门。
  free 没有可用 IPv6；不得依赖 .NET/DNS 的随机地址选择，否则会
  `streaming=true` 却连到不可达 IPv6、文件不增长（假活）。
- Bilibili Cookie 只可存在于远端权限为 `0600` 的录播姬配置；不得进入仓库、
  compose、日志或报告。Cookie 失效时仍保持 10000 优先，实际画质
  可能受 B 站匿名权限限制，须如实告警/报告。
- 标准模式、30 分钟按时切段、普通弹幕原始数据、SC、礼物、上船均开启（整场 ≥200 条弹幕却一条 `<gift>` 都没有，
  `record_health_audit` 报 `gift_capture_gaps`，监控出 WARN）；输出名固定为
  `<room_id>_YYYYMMDD-HH-MM-SS.{flv,xml}`，日期目录按 `Asia/Shanghai`。
  文件 stem 末尾必须仍是紧凑时间戳，供候选与弹幕时间权威解析。
- 直播日（U429）：北京时间 4 点分界，录像归所在直播（续段间隔≤30 分钟算同场）的开播日；选片与回收共用 `discover_media.broadcast_days`。
  判续段时一个文件的最后写入至多按开始后 `discover.recording_cut_minutes`（录播姬按时切段的分钟数）算：
  云盘归档的修改时间是上传或重写时间，不代表录到何时（2026-12-01：11-15 一份弹幕文件被记成次日，
  把 11-16 晚场并进了 11-15）。目录列举失败或缺了已读到的目录时盘点报 `ARCHIVE_LISTING_FAILED` 停下，
  不把列举里缺的日子当成没录过；只有开下播记录的日子只补账本里还没有的日期。

## 已封口的云盘归档接入

`python -m ops.recording.sealed_archive_intake` 接入一对已经自然封口的 115 FLV/XML，
复用原 adapter 的 `finalize_recording`、锁和 finalized 账本。输入为 native archive worker
的固定快照及其 SHA、精确 room/date/FLV/XML、本机 date-root 与既有 adapter state。
入口核封口与 open-file 排除、稳定性、AV/XML 验收、实际云盘文件 SHA 和 XML 时间/事件
绑定，再在本机产出 MP4、JSONL、meta，并把已核验的 source XML 原字节以同 stem `.xml`
create-only sidecar 保留下来；同字节可幂等复用，symlink 或字节漂移会 fail closed，
`finalized` 行记录 `local_xml_path`/`local_xml_sha256`，供 `find_danmaku_xml`、talk lane
和 semantic candidate selector 读取。正常源 inventory 仍须通过。它不写云盘、不伪造
`FileClosed`，也不启用切片批量生产。已有输出必须有同一来源的 finalized 账本才能复用。

## Adapter 契约

- 本地权威：`ops/recording/bililive_recorder_adapter.py`。宿主机没有
  ffmpeg/ffprobe，因此 compose 用同一固定工具镜像启动独立
  `bililive_adapter` 服务；它只运行 adapter daemon，官方
  `bililive_recorder` 仍是唯一录制器，`bilive_record` 仍只是旧脚本工具
  容器。adapter 先持久化 Webhook v2 事件，再通过带 Basic Auth 的 compose
  私网 GraphQL
  每分钟 reconciliation，原子写宿主
  对应账本的 `status.json`（OCI3 位置由录制拓扑派生）。
  宿主发布固定为 `127.0.0.1:23566`，不得把 2356 暴露到公网，也不得设置
  `BREC_HTTP_OPEN_ACCESS` 绕过录播姬的开放访问保护。
- runner 只信 schema 正确、房间匹配、180 秒内生成且
  `service_reachable=true` 的状态。状态缺失、过期、报错或 adapter 正在
  finalizing 均保持 live hold；不得猜测为下播并开始切片。
- 下播封口轮：GraphQL 首次同时报 `streaming=false`、`recording=false` 后连续稳定
  360 秒才开始，期间发布 `finalizing=true`，防 CDN 重连、状态抖动或未 flush
  时切半场。查询失败或采样间隔超过 150 秒时计时清零。
- 直播中只封已关闭的整段（有 `FileClosed`、大小一致、超过 connection-stub 上限），
  每轮一段，搬运随即双传清本地；其余等下播封口轮。runner 仍 live hold。
- 每个 FLV 必须有同路径 `FileClosed` 事件，且事件中的 `FileSize` 与磁盘
  一致，才可进入重封装。Webhook `EventId` 去重、允许乱序；事件先以 append
  + fsync 写入 0600 journal，再快速返回 204。Webhook 不到、路径复用、
  `FileOpening` 未关闭、事件大小不符或事件账本损坏都只能 fail closed。
- 其余封口只在下播轮。adapter 只处理
  迁移水位之后的文件，或已进入严格校验 Webhook 账本的精确相对路径，避免
  误扫历史 blrec 残件。空闲时不得为识别生产者逐个读取历史 XML，也
  不得反复 ffprobe 历史 FLV；CloudDrive 冷文件读取会阻塞状态心跳。
- 封口顺序固定为：

  1. FLV stream-copy 到同文件系统隐藏 staging 的 UUID `.mp4`；
  2. ffprobe 必须同时看到视频、音频、正时长，并完成输出 MP4 packet scan；
  3. 从 XML `raw` 恢复同 stem JSONL：`d → DANMU_MSG`、
     `sc → SUPER_CHAT_MESSAGE`、`gift → SEND_GIFT`、`guard → GUARD_BUY`；
  4. 从 `BililiveRecorderRecordInfo@start_time` 写 `.meta.json` 的
     `description.RecordStartTime`；
  5. sidecar 成功后 no-clobber 发布为 `<stem>.mp4`；CloudDrive 不支持
     hardlink/`RENAME_NOREPLACE`，故实际降级为 adapter 独占 reservation
     下的同目录原子 rename。既有目标无可信 ledger 一律报 CONFLICT。

- 已有 MP4/JSONL/meta 禁止覆盖；同名内容不一致即 fail closed。原始 FLV/XML
  永不删除。活动文件、API 未知、XML 不完整、无音轨、重封装/探测失败都不得
  发布 MP4。
- BililiveRecorder 首次连流可能先写一个只有 FLV header/0×0 H.264 stream 的
  连接残片，再在同一 session 立即打开正常文件。只有 adapter
  `adapter-state.json / source_dispositions` 中的 typed row 才能把这类原件从
  remux 车道排除：row 必须是
  `recording-connection-stub.v1 / IGNORED_CONNECTION_STUB /
  RECORDER_CONNECTION_STUB_NO_DECODABLE_VIDEO`，并同时绑定 source/XML 的当前
  stat+SHA-256、FileOpening/FileClosed ID 与时间、session、官方 XML（最多一条
  用户事件，XML 原字节及事件数均写入 typed row）、
  H.264 0×0 且 frame/packet 扫描均为空，以及同 session 的下一 opening。
  被排除文件必须是该 session 第一 opening，size <5 MiB、event duration 与
  open-close wall duration 均 <10 秒；下一 opening gap 必须在 0–3 秒内且已
  CLOSED，其 source size 必须匹配 webhook 与 finalized ledger，真实 MP4 SHA-256
  必须匹配 ledger 且为可探测的正尺寸双流媒体。少任一项都不得 ignore，仍走普通
  finalization 并 fail closed。
- typed row 不进入 `finalized`，不生成同 stem MP4，也绝不删除/移动 FLV/XML。
  创建 row 时只做一次 source/XML/后继 MP4 全字节 SHA-256 与媒体探测；row 另绑定
  四个文件的 size/mtime/ctime/device/inode/mode 指纹。adapter 每轮只重验 canonical
  row、当前 journal/finalized ledger 与这些不可变指纹，不得反复读取几百 MB 的历史
  MP4；任一内容、稳定 stat、ledger 或事件漂移都恢复为 status error，且不得自动重签
  旧 row。CloudFS 重挂或 placement/timestamp 漂移时，adapter 只按现行共享身份
  校验及有界子进程重新验证允许的精确情形，并追加链式回执；inventory 独立重放同一证据。
  旧后继 FLV 若无历史 SHA，不得把当前哈希冒称历史哈希。未完成复验、回执篡改、
  不允许的内容或元数据漂移均继续 fail closed。具体分支见
  `ops/recording/bililive_recorder_adapter.py:_prepare_disposition_identity_validation`、
  `:_finish_disposition_identity_rebind`；
  回归见 `tests/test_bililive_recorder_adapter.py`。
  合法、可解码的短视频不满足 0×0+零 frame/packet 条件，仍按普通规则
  finalization。
- 截断尾部事故的唯一 operator-only 例外是
  `recording-truncated-source-disposition.v1`，且 `action` 必须精确为
  `RECOVERED_TRUNCATED_RECORDING` 或
  `IGNORED_TRUNCATED_RECONNECT_FRAGMENT`；adapter 不自动发现或创建该行。
  操作入口只接受 `--apply-truncated-source-manifest` 与
  `--expected-truncated-manifest-sha256`；manifest 本身是唯一 durable intent，必须是
  `state_path.parent` 的直接 regular child、`0600`、`nlink=1`，并与 state 同 uid/gid。
  `--offline-confirmed` 仍要求最新的 service-reachable idle status；adapter `--serve`
  生命周期与 apply 共用 state-derived non-blocking flock，争用直接 fail closed。
  两种 action 都绑定原 FLV/XML 的原始 SHA-256、完整 regular-file fingerprint、
  FileClosed/Webhook projection、XML 修复 SHA、丢弃尾部字节数和恢复事件数；原 FLV/XML
  永不覆盖、移动或删除。
- `RECOVERED_TRUNCATED_RECORDING` 还必须绑定同 stem MP4/JSONL/meta 的 SHA-256 与
  fingerprint、双流正时长媒体证据、`-xerror` 全解码证据、`+genpts+discardcorrupt`
  stream-copy、视频/音频 drop count 上限、stderr warning 的 normalized SHA/显式 allow、
  原始 stderr SHA、full-decode stderr SHA，以及兼容的 `finalized` ledger。stage 已存在时
  只完整验证其 manifest-bound hash/media/packets/decode；target 已存在时同样验证后继续，
  不自动删除或重生成冲突。它才是 autoslice consumer segment。
- `IGNORED_TRUNCATED_RECONNECT_FRAGMENT` 只适用于 manifest 明示的小残片：源文件严格
  `<5,000,000` bytes、恢复后媒体 duration `<12` 秒、complete event count 为 `0`，且
  不得有 MP4/JSONL/meta 或 `finalized` row；它不是 connection-stub 的 0×0 语义，只在
  typed row 完整重验后抑制同一 relative path 的普通错误，inventory 记 `WARN`。
- recovery row 的 canonical JSON hash、路径安全性、webhook/error projection、原件与
  输出 fingerprint 任一漂移均 fail closed；每分钟只比对 source/target fingerprint，
  不重复读取大 FLV，XML/小 sidecar 才按绑定 SHA 重验。MP4 仅有 `mtime_ns`、`ctime_ns`
  漂移且 bytes/SHA、path/size/mode/device/inode 全等时，才可复用同一
  `--apply-truncated-source-manifest` + exact
  `--expected-truncated-manifest-sha256` + `--offline-confirmed` + state lock 入口，
  在既有 recovered row 内追加 hash-bound `metadata_rebinds` receipt；receipt 保留
  old/new fingerprint、changed fields、输出 SHA、manifest SHA、前 receipt hash 和自身
  canonical seal，并将 row integrity 重算。validator 只重放这条 receipt chain 得到
  effective fingerprint；source/XML/JSONL/meta、MP4 其他字段或 bytes 漂移仍拒绝，serve
  不自动建 receipt，ordinary row 不适用，重复 apply 当前状态必须无新 receipt。
- 选片只枚举封口后的
  `<ROOM>_*.mp4`；30 分钟段只是源容器，整场候选仍跨所有 segment 全局排序。

## 源健康与恢复

- OCI3 录制的启动/恢复入口为本地 `bilive-recording-consumers.service`，安装自
  `bilive-recording-consumers.oci3.service`，调用 `start_local_recording.sh`。
  它只依赖 Docker 和本地 spool；没有 CD2/FUSE 探针，也不调用挂载看门狗。
  `record_health_audit.py` 检查本地 status/state、OPEN/CLOSED/finalized、源文件及
  搬运积压；积压、CD2 错误和低容量单独告警，不将 CD2 可用性当录制健康门。
  OCI3 cron 安装自 `bilive-record-health.oci3.cron`，无需 mount probe。
- OCI3 安装器把旧 `/opt/bilive/autoslice/mount_watchdog.sh` 安装为只打印退役
  信息并 rc75 返回的兼容桩。即使旧 root cron 尚未摘除，也不会停录或重启 CD2。
  行政迁移时核对并摘除旧挂载 cron，不恢复历史 crontab；原 HOLD/释放回执保留
  为事故证据，旧 CloudDrive hold-release 事务不再是 OCI3 录制恢复入口。
- `scripts/mount_watchdog.sh`、`bilive-recording-consumers.service`（无 `.oci3`）
  和 `bilive-record-health.cron` 仅属于历史 Free FUSE 直写栈，行为不变：exact
  CloudFS 探针失败时会停消费者，并按既有冷却与受控 abort 规则恢复挂载。
  这些操作不得装入或调用于 OCI3 本地录制路径。Free 的既有 hold、锁、bind 和
  恢复约束仍由该脚本强制；不以此约束 OCI3 的本地录制。

以下缓存事故与 sentinel 属于历史 Free 直写链；OCI3 本地副本由上述核实删除门保护。

- **CloudFS 写缓存可读 ≠ 云端已持久化。** 录播姬直写 FUSE，字节先落
 clouddrive2 本地写缓存；若上传全部 Fatal（etag/md5 不一致、分片 URL 失效），
 FUSE 视图仍展示文件、选片照常通过，但缓存一丢（如容器重启）字节即蒸发。
- `scripts/clouddrive_upload_fatal_sentinel.sh`（部署为
 `/opt/bilive/autoslice/upload_fatal_sentinel.sh`，*/5 cron）扫描 clouddrive2
 日志中的 Fatal 上传错误，每个新文件在 `reports/ALERT_UPLOAD_FATAL.txt` 记一行；不拷录像，失败只靠搬运器
 重传（频道主）；spool 无原件时标 NEEDS HUMAN。
- producer 源缺失语义（`producer_media._absent_source_media_error`）：挂载根
 不可读 → `SOURCE_RECORDING_ROOT_UNAVAILABLE`（基础设施等待，归档可读恢复
 后按 timer 重试）；挂载健康但源文件消失 → `SOURCE_MEDIA_MISSING`（终态
 `candidate_rejected/source_media_missing`，不自动复跑，复活只走 sanctioned
 `scripts/revive_rejected_candidates.py`）。sanctioned revival 必须写入与最新
 revival 审计块精确绑定的 `sanctioned-revival-retry.v1/PENDING` 凭证；requeue
 消费后改为 `QUEUED`，即使修复代码在复活前已经部署、相关 fingerprint 未再变化，
 或旧 lifetime 计数已到上限，也必须获得恰好一次实际生产机会。历史上已写
 failed/recoverable 却漏写该凭证的同一 revival，只能用脚本
 `--resume-unqueued-revival` 在 reason 与 fix commit 完全相同的条件下补证，不得手改
 state。unknown 失败只有一次有界重试，
 无限 timer 重试仅限 `INFRASTRUCTURE_WAIT_FAILURE_KINDS`
 （`runtime_prerequisite`/`provider_transient`）。若 date-level preflight 后 FUSE
 在 producer 读媒体途中断开，`OSError: Transport endpoint is not connected` /
 `State not recoverable` 仍须归类为
 `runtime_prerequisite/source_media_binding`，不能落入一次性 `producer_error`。
- producer 已经生成的 piece 只有在 provenance 精确绑定同一 source path、source
 SHA-256、窗口、输出路径，且当前 piece 输出哈希仍一致时才可复用。源路径仍为
 regular file 时直接记 `HASH_BOUND_CACHE_REUSED_SOURCE_PATH_PRESENT`，避免每次
 重试都从 CloudFS 全量重读数 GB 原片；若 source root 不可达则记
 `HASH_BOUND_CACHE_SOURCE_ROOT_UNAVAILABLE`。源根健康但文件明确缺失、
 provenance 不全、窗口或任一哈希不符时仍须 fail closed，不得把缓存当源文件
 缺失的旁路。
- 同一 mid-tick 断挂若发生在 hash-bound structured-chat sidecar 读取，必须同样
 归类为 `runtime_prerequisite/source_media_binding`；requeue 在源 `stat`/`ffprobe`
 上遇到 FUSE `OSError` 时保留原失败行并退出本次恢复，不得让整个 tick traceback
 或把暂时不可见的 chat path 误报成确定性的 binding missing。
- 历史 Talk 恢复只为重建 `seg_dur_ms` 时，优先读取本地 adapter state：同一
 `date/stem` 的 `FileClosed` 时长必须与 opening/closing event ledger、source size、
 finalized target path/SHA 和封口时间全部闭合，才可直接携入队列而不重新打开冷
 CloudFS MP4。两张账都没有该 stem 才允许旧录像走 `ffprobe` fallback；任一账已出现
 但不完整、互相漂移或与记录中已有 source SHA 冲突时须 fail closed，不得 fallback。
- 活着的容器不等于健康录制。直播中两轮无字节增长、状态过期、弹幕/录制长期
 未连接均须告警；受限重启只针对 `bililive_recorder`，不得复活 blrec。
- 源完整性：视频流独立解码零损伤；BLOCK≠ok、
 0 交付≠done。
- 杀开关：`touch /opt/bilive/autoslice/DISABLED`。
- 正式部署把 `ops/` 与 `scripts/src/assets/...` 一起纳入 committed tree manifest。
 权威封印也须包含已提交资产中的JSON/SRT与被消费者引用的Markdown/纯文本证据；
 不能只复制到部署树却漏登记prompt/completion，致Git中可重放的同一原稿在部署模式失效。
 通过原生manifest builder生成，仍逐文件拒绝链接并重算字节hash，不手工补旧seal。
 外部 `/opt/bilive/recording/bililive_recorder_adapter.py` 必须由
 `scripts/deploy_oci3_shadow_adapter.sh` 在 preimage/rollback 事务中
 原子安装并做 SHA-256 readback；不得手工 `cp`。只有 recorder fresh-idle、
 CloudFS host/container mount 都为绿时才能重启 `bililive_adapter`；安装后的任一
 deploy 失败必须原子恢复 preimage 并在同样安全门下重启，无法证明时保留
 `DISABLED` 与 deploy guard。
- strict 路径在 adapter 外部字节未变化时，部署前状态必须 fresh、idle、
 `service_reachable=true` 且 `error=null`。只有待安装 adapter 字节确实变化时，才允许
 用单一修复例外越过旧 adapter 自己制造的错误：旧状态仍须 fresh/idle，且必须精确为
 `service_reachable=false`，且 `error` 为前缀 `source disposition drift:`，或精确等于
 `source disposition identity rebind hash retry is pending` / `source disposition identity
 rebind hash retry exhausted`；同时 recorder 与
 adapter 运行、host/两容器 CloudFS、旧 host/container adapter SHA 以及独立 GraphQL
 idle 查询必须全部通过，且安装前、重启前及 rollback 重启前容器内不得存在仍活着的
 `--identity-rebind-hash-child` 进程。普通 hash pending、timed-out child 等错误一律拒绝。
 新字节重启后仍须等到 fresh clean 状态、新 SHA 与健康检查全绿；rollback 只可回到
 clean 或同一精确 preimage。adapter runtime 收敛等待固定为最多 360 次、每次 5 秒
 （30 分钟）：它容纳至多十二条已持久化 rebind 的串行 hash child，但每一轮仍要求
 SHA、mount、idle 与 fresh clean status；超时、pending child 或任一 drift 都失败。
 rollback 使用同一有界等待；若回退的旧 adapter 尚不理解新 receipt，它只能保留
 `source disposition drift:` 的 fail-closed repair-idle 状态，绝不能把 receipt 当 clean。
 该例外不得成为普通 deploy 或 live-query bypass。
- 若旧 adapter 因严格 connection-stub gap 上限而留下 closed-finalization 错误，唯一
 bootstrap 例外是候选 adapter 在**不写 state/status/media**的 disposable container 中以
 `--prepare-connection-stub-bootstrap` 为每条显式 relative path 生成 O_EXCL receipt。receipt
 必须绑定候选/已安装 adapter SHA、当前 adapter-state SHA、原始 finalization-status projection
 SHA 和完整 typed rows；部署只接受
 `finalize_errors` source 集合与 receipt 精确相等的 fresh idle preimage。原子安装并重启后
 只能由新 daemon 自己写 dispositions 与 `error=null`，然后重验 receipt rows；不得手写
 status/state 或把任意 finalization error 归为 bootstrap。rollback 只有在 transaction-owned
 marker 证明新 daemon 已可能写入 receipt rows 时，才会在启动旧 adapter 前原子还原与 receipt
 byte/projection 绑定的 state/status preimage；普通 deploy rollback 绝不回写这两份运行态文件。
 receipt 建立后旧 daemon 仍会更新 `last_room_status_epoch`、state
 `cookie_health.checked_at(_epoch)`、status `generated_at(_epoch)` 与
 `bilibili_cookie.checked_at(_epoch)`，且失败诊断中仅 ffmpeg 的 `0xHEX` 进程地址是已知瞬态值；
 激活前因此只允许这些逐字面投影差异（两个 cookie 对象本身必须仍是 dict），状态的
 其他任意字段、state 的其他任意 key、两条 exact source、error 文本/计数与 typed rows 都必须仍与
 preimage/receipt 相等。不得以正则或“任意 finalization error”放宽该门。若外部安装在 marker
 之前失败，旧进程从未加载新字节：outer rollback 只在无 marker、`restart-required`、exact receipt
 与 preimage 全部验证且上述 durable projection 一致时保留旧 heartbeat 而不重启。
