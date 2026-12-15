# 现行流水线（`manual_lane`）架构说明书

> **公开版使用提示**　本页也记录维护和历史流程。以下文件未随公开版提供，相关命令仅供参考。
> `deleter_preview.py`、`install_oci3_crawler_timers.py`

本文写给第一次接手本项目的 agent 与开发者。读完后应当能完整回答：一场直播从本地录制落盘、双网盘归档与断流补救，到无人值守选片、剪辑、三遍代理定字幕、四段式分说话人、横屏舞台化烧录、V4.6.11 成对题封、四层标签、成片孤例检查、隔离复审单轮宽窗重听，直到受控发布与运行时回收，每一步由谁做判断、为什么这样设计、边界在哪里。

- **真值依据**：主线仓库 `main`（2026-12-14），核对 `src/autoslice/manual_lane/`、`src/autoslice/lane_publish/`、`assets/manual_lane/remote/`、`ops/recording/`、`assets/manual_lane/lane_rules.json` 与 `config/gen1_legacy_boundary.v1.json`。
- **文档定位**：本文只作全局架构导览与工程原理说明，**不是分步执行规则**。各步验收口径与边界条件仍以 `docs/pipeline/` 各分步权威文档及其指向的代码为准；两边不一致时以分步文档与代码为准，并请同步更新本文。
- **历史隔离**：2026-12-06 至 12-07 大清理（Big Cut）已移除第一代（Gen1）旧生产链；已退场的第一代契约与中途实验统一归档于 `../history/gen1-legacy-contracts.md`，不与现行架构混写。

---

## 一、总体定位与五条核心工程思想

整套流水线把一条切片拆成「大模型负责理解与取证、确定性代码负责规则与几何收口」的十个步骤。贯穿全线的底层工程取舍浓缩为五条思想：

1. **情报一次查清全线共用，只传带出处的事实、不叠跨步哈希回执**
   作品名、角色表、圈内梗义、当晚已证实连线嘉宾、弹幕爆发区与非语音声学事件都在前置阶段一次查清，作为带出处的结构化事实落盘（如 `context/references.json`、`subs/sound_events.json`、`speaker/presence.json`），供字幕代理、说话人归属、题封生成与标签步骤共用。步骤之间**不叠字节级 SHA 互锁回执**——第一代正是把共享状态与跨步哈希校验绑死在一起，才导致上游改一字、下游全作废。
2. **给足全片上下文与工具箱，让强模型自主取证**
   不把依赖语境的任务切碎成几十次窄窗口小问答。第 3 步字幕代理与第 6 步题封写手都在单次会话/调用中拿到整片底稿、前置背景与按需工具，由强模型结合全片前后文自己决定重听哪段音频、查哪条弹幕、看哪帧画面。
3. **只有实测随机方差大的环节，才独立跑多遍做局部投票**
   同一版本模型对同一条片跑两遍字幕，字面会有 3–16 字的随机波动；6 遍运行出现过的 75 处真错里有 55 处在另一遍写对了。因此在实测多遍显著优于单遍的第 3 步字幕环节，默认并行跑 **3 遍**独立代理做去标点局部三取二投票（实测 5 遍不比 3 遍更准）；无方差收益的环节绝不盲目叠遍数。
4. **字面照抄、代词填字与几何排版全归确定性代码，不靠模型自觉**
   念弹幕/SC 逐字照抄（含大小写与 emoji）、致谢句礼物闭集核对、同音代词按证据链填字、专名替换前的普通识别器近音把关、规范词表统一、字数与时间轴折算、封面护脸几何与 `180px` 缩略图字形对齐，全部由 Python 代码强制执行。
5. **只有改变句意且查无实据的硬疑点才 `HOLD`，其余取通顺说法推进**
   拿不准不等于整片停工。只有当音频重听与全片语境（含被回应的弹幕/SC/上一句台词）都定不下来，且不同写法**确实改变句意、否定方向或指代对象**时，才标 `HOLD` 暂扣封存；不影响句意的语气小字、口吃重复或表外同音写法，按语境取最通顺读法记录推进。

---

## 二、全链路总览表与调度拓扑

流水线在拓扑上分为三层：**日常资料与录制底座层**、**直播日自动发现与选片层**（`auto_run.py` -> `discover*.py`）、以及**单片十步生产层**（`stages.py` 与 `runner.py`）。

### 2.1 日常资料与录制底座层

- **本地高速盘 spool 落盘与 CD2 双网盘驱逐（`ops/recording/recording_spool_mover.py`）**：录播姬容器先写宿主机本地 spool；分段封口后由守护进程经 CloudDrive2 双传至 115 与 123 网盘（兼容 `ops/recording/recording_rescued_archive.py` 补救分段），双端落盘校验后安全驱逐本地旧录播，并以 `--disk-guard-only` 独立看守磁盘水位。
- **断流下播 10 分钟后自动回放补救（`replay_rescue.py`）**：直播途中网络闪断产生录制缺口时，`replay_rescue_state.py` 在下播静默稳定约 10 分钟后派发补救：有备用录制源时由 `replay_rescue_merge.py` 无损裁切补齐；否则自动拉取官方「直播回放」投稿，过大小、时长窗与全流零错解码三道硬门后，由 `replay_align.py` 做音频波形互相关对齐切出缺口，再经 `replay_land.py` 配齐原 XML 弹幕与回执入库。
- **每日圈内爬虫与分层知识图（`combined_knowledge_graph.py`）**：`config/scheduled_crawlers.v1.json`（由 `scripts/install_oci3_crawler_timers.py` 安装系统定时器）驱动只读爬虫群——每日跑 `crawl_news_events.py`、`crawl_community_names.py`、`crawl_streamer_dynamics.py`、`crawl_timely_terms.py`、`crawl_clip_performance.py`，每周跑 `crawl_streamer_registry.py` 与 `crawl_psplive_roster.py`。流水线通过 `combined_knowledge_graph.py` 按权威序叠合仓库已审定图（`knowledge_graph.py`）与运行时爬虫候选图；新专名入图由 `name_evidence.py` 把关，**只认人类手打字面证据**（`>=2` 场且 `>=2` 名观众的弹幕/SC、主播直播标题、百科/Bangumi、或 `>=2` 名外部 UP 主标题/评论），模型成片字幕只作检索线索。
- **周边语音检索拼接（`huozi_luanshua.py`）**：`scripts/huozi_luanshua.py`（核心逻辑 `src/autoslice/huozi_luanshua.py`）检索历史已核实主播本人原话与时间轴，供制作「活字乱刷」重组音频与定制片头。

### 2.2 无人值守定时轮次与选片召回链（`auto_run.py` -> `discover*.py`）

宿主机定时器每轮运行 `auto_run.py`：先对未完成直播日跑 `discover.py`，再推进所有在途切片，顺带制作当日最多一条歌切待审包（`song_day.py`，不自动上传），最后触发已上线稿件的中间媒体回收。

1. **北京时间凌晨 4 点切直播日**：归档按 `Asia/Shanghai` 凌晨 4 点切直播日，夜播不拆天。目录静默达标且无未闭合缺口（`discover_coverage.py`，触碰缺口者暂标 `RECORDING_GAP_OPEN` 等 `replay_rescue.py` 补齐）后才启动选片。
2. **30 分钟重叠窗粗转写 + 同音人物提示（`discover_media.py` + `discover_aids.py`）**：每段约 30 分钟源录像保留相邻重叠窗跑必剪粗转写与弹幕解析。`discover_aids.py` 向选片输入注入三类只读助读提示：本场已点名的知识图人物与别名、粗转写中的完全同音异写片段、以及命中 `assets/manual_lane/mishearing_pairs.json` 的已知误听对（仅助读，不改字幕）。
3. **弹幕突发区逐一交代、短交互节拍与选座（`discover_beats.py` + `discover_select.py`）**：语义召回（`discover-recall`）必须对每个弹幕突发区（bursts）逐一交代看点或剔除理由，配合 `discover_beats.py` 捕捉短促互动节拍，再由 `discover_select.py` 按准入门、七维评分与每日配额排座。
4. **跨段回接前因（`discover_lead_in.py`）与同晚同话题归并（`discover_topics.py`）**：全天分段召回结束后，`discover_lead_in.py` 对因缺上文被判“看不懂”的候选跨回上一段录像末尾补接真正起点（总长受 `gates.py` 约束）；`discover_topics.py` 通读当晚全部候选理由与核心原话，把隔段时间再聊的同一话题或二次返场归并为一席，交 `compilation.py` 按时间序拼接。

### 2.3 单片实际执行顺序：`1 -> 0 -> 2 -> 3 -> 4 -> 5 -> 6 -> 7 -> 8 -> 9 -> 10`

步骤表注册在 `stages.py`（`STEPS`），由 `runner.py` 按依赖推进。**第 1 步排在第 0 步之前**，是因为选片给的只是粗区间，必须先由第 1 步定准故事切点 `[start_ms, end_ms]`，第 0 步外片查重才能精确比对站内他人切片是否已完全覆盖本段；查重通过后才进第 2 步调 `ffmpeg` 剪视频，避免白剪媒体与白跑下游。

| 执行序与步骤 | 职责 | 谁判断 | 核心入口与模块 | 主要产物 |
|---|---|---|---|---|
| 前置自动轮次 | 录播巡检、缺口补救、召回、接前因、并话题、建片状态 | 模型召回 + 规则排座 | `auto_run.py`、`replay_rescue.py`、`discover.py`、`discover_aids.py`、`discover_beats.py`、`discover_lead_in.py`、`discover_topics.py`、`discover_select.py`、`clip_init.py` | `<task>/discover/ledger.json`、`state/<cid>.json` |
| **1** `boundary` | 对照前后各 12 句粗转写定准起止句边界 | 模型（`high`） | `step_cut.py`（`stage_impl.py` `step1_boundary`） | 更新 `state/<cid>.json` 切点 |
| **0** `dedupe` | 查同场他人已发切片，仅完全覆盖本段时拦截 | 确定性工具 | `step_cut.py`（`step0_dedupe`）、`scripts/check_external_duplicate_clips.py` | 查重记录与同行标题缓存 |
| **2** `cut` | 远端 `ffmpeg` 剪出源片段（或多段拼接） | 确定性工具 | `step_cut.py`（`step2_cut`）、`compilation.py` | `cut/cut.mp4` |
| **3** `subtitles` | 前置共享情报 + 单/多人统一 3 遍 `_Agent` 9 工具取证 + 三取二投票 + 确定性代码按序收口 | 3 遍代理 + 代码收口 | `step3_subtitles.py`、`playbook_step3.py`、`playbook_turns.py`、`listen_obs.py`、`context_hotwords.py`、`playbook_vote.py`、`split_vote.py`、`read_aloud_copy.py`、`gift_names.py`、`entity_settle.py`、`name_consistency.py`、`name_sound.py`、`writing_canon.py`、`sound_events.py` | `subs/final.srt`、`subs/doubts.json`、`subs/entity_settle.json`、`subs/sound_events.json` |
| **4** `speaker` | 四段式分段定人（到达时间差 / 看视频框字幕带 OCR / 单人消幽灵嘉宾 / 三路投票）+ 双遍一致 trim + 重脏话核对 | 时间差/声纹/OCR + 模型内容复核 | `step4_speaker.py`、`arrival.py`、`step4_other_voices.py`、`presence.py`、`collab_guests.py`、`speaker_v8.py`、`speaker_inclip.py`、`guest_identity.py`、`trim.py`、`curse_rule.py` | `speaker/speaker.srt`、`speaker/presence.json` |
| **5** `burn` | 窄画幅铺 1920×1080 横屏、84pt 开源圆体与自动嘉宾色、多人圆角名牌 ASS 烧录与拼片头 | 确定性工具 | `step5_burn.py`、`cover_stage.py`、`person_colours.py`、`person_colour_auto.py`、`render_ass.py`、`burn_subtitles.py`、`prepend_intro.py`、`intro_attestation.py` | `burn/final.ass`、`burn/final.burn.ass`、`burn/final.mp4` |
| **6** `title_cover` | V4.6.11 `lean` 成对题封（约 6–8 次调用）+ 护脸几何（`160px`）+ 2–4 块对话封面 + `180px` 缩略图裸眼抄字重绘 | 成对写手/盲读/双判官 + 几何对齐代码 | `step6_title.py`、`title_lean.py`、`title_blind_read.py`、`cover_blind_read.py`、`title_pair.py`、`title_pair_judge.py`、`step6_cover.py`、`cover_fonts.py`、`face_zones.py`、`cover_blocks.py`、`cover_readback.py`、`cover_glyph_redraw.py` | `title/title.txt`、`title/accepted.json`、`cover/cover.png` |
| **7** `tags` | 四层投稿标签合成 | 规则映射 + 模型阅读 | `step7_tags.py`、`tags_remote.py`、`session_work.py` | `tags/tags.json` |
| **8** `package` | 成片打包、字幕下数字静音门、零成本异常孤例表 | 确定性工具 | `stage_package.py`（`step8_package`）、`anomaly_sheet.py`、`package_audio.py`、`package_guards.py` | `pkg/`、`pkg/ANOMALY.md` |
| **9** `review` | 无上下文隔离复审、单轮宽窗重听（`MAX_ROUNDS=1`）、题封硬伤退回第 6 步成对重写、沉淀新词与人设 | 复审模型 + 宽窗听音 + 增量重建 | `stage_package.py`（`step9_review`）、`wide_held.py`、`cover_rewind.py`、`knowledge_observe.py`、`persona_observe.py` | `pkg/REVIEW.md`、封存成片包 |
| **10** `upload` | 双位置 `PUBLISH_PAUSED` 拦截、`tid=27, copyright=3` 首发、同 BV 换源、线上改题 | 显式授权 + 状态机 | `step10_run.py`、`step10_route.py`、`published_retitle.py`、`review_streak.py`、`scripts/lane_publish.py`（`src/autoslice/lane_publish/`） | `upload/upload_state.json`、`upload/online.json` |

---

## 三、第 3 步字幕深度解析（单人与多人联动已于 2026-12-14 统一）

`assets/manual_lane/lane_rules.json` 中 `subtitle_agent.linked_sessions = true`（2026-12-14 启用）：**单人片与多人连麦片现统一走三遍自主取证代理 `playbook_step3.py`**；仅在带人工逐句锁定标注（`reviewer_labels`）或显式关闭开关时才退走旧疑点阶梯 `variant_c.py`。

由于第 4 步按整行字幕赋说话人颜色，多人片必须保证**「一行绝不合并两个人的话」**：`playbook_turns.py` 复用剪映真实停顿切点（`lane_lines.py` 的 `plan` / `apply_split`，消除按字数均分的时间漂移），在代理并句的每处来源边界与句末标点核查 1.2s 声纹块 `speaker/chunks-pred.json`——仅当两侧时长均 `>= 1.0s`（`min_side_s`）、声纹覆盖率均 `>= 0.5`（`min_heard`），且两侧最高类同属分类器内同一人物、质量占比均 `>= 0.8`（`same_share`）时才允许同留一行；证据不足或含未知嘉宾一律切开。

统一后的第 3 步按四段推进：

### 3.1 第一段：前置共享情报（一次查清，三遍共用）

1. **双免费 ASR 打底与 1.2s 声纹触发整片商用旁证**：`free_asr_paced.py` 先跑必剪与剪映（含 `orphans` 补漏与 `split` 停顿切分）并切 1.2s v8 声纹块。纯单人片开头不跑整片商用识别；**一旦非主播声纹块占比 `>= 5%` 或连续 `>= 3` 段**，立即并行加跑整片 `MAI-Transcribe-2.5` 与 `MOSS`（`witness_asr.py`）。整片 MAI 严格只带 **43 词固定核心热词表**（`mai_hotwords.py`，以 `hotwords_sha256` 绑定缓存，不含日常同音梗词、短缩写或未过滤弹幕词）。
2. **五项前置语境与音系骨架**：
   - `work_context.py`：抽帧读画面标题栏/UI 认出作品正名并拉取角色表；
   - `references.py`：提取最多 5 个底稿未交代的片外指称，先查 `combined_knowledge_graph.py` 知识图、缺省走免费检索写入 `context/references.json`（查实人物/事件同步喂给爬虫种子），供第 3 步与第 6 步共用；
   - `prelisten_screen.py`：预读屏幕横幅与内嵌硬字幕；
   - `answer_context.py`：关联每句所回应的刚念读留言、句前最近未念 SC（3 条）/弹幕（5 条）或上一说话人台词；
   - `shared_skeleton.py` + `syllable_confusion.py`：提取复述/排比句的双侧或单侧共享句式骨架锁定指称槽位，并按训练集统计的普通话五槽位混淆表 `assets/manual_lane/syllable_confusion.json` 折合日英罗马音跨语种清浊/不送气中立化与普通话音系空缺。

### 3.2 第二段：3 个独立 `_Agent` 四步循环与 9 件工具

`playbook_step3.py` 并行跑 3 个独立 `_Agent`（`gpt-6.2-sol`，`high` 档，`max_output_tokens = 32768`），各自执行 **计划 -> 取证 -> 初稿 -> 对照系统机械提示自查定稿** 四步循环（过有声漏字、书名号长句版幅、异常读速三道门），配备 **9 件工具**：
- `listen`：按句号请求重听所在音频块（连麦片自动切多说话人听音提示词）；
- `danmaku`：按时间窗查整场弹幕与 SC 原文；
- `frame`（`agent_frame.py`）：看指定时刻画面，**先调远端 `screen_ocr.py` 本地 OCR**，读不出有效字才升格调视觉模型看图；
- `words`：查剪映逐词时间戳核对吞音与断句；
- `work`：按关键词深查作品背景与角色表（`work_lookup.py`）；
- `spelling`：查频道规范写法表（`step3_text_classes.py`）；
- `names`：查本场已登记参与者名单；
- `hints`：按 `cue_ids` 拉取系统机械计算的疑点、近音与应答提示；
- `compare`：按 `cue_ids` 对齐查看必剪与剪映两份底稿的逐槽位差异与备注。

两项核心声学机制保障听音既准又省：
- **`listen_obs.py` 30 秒固定音频块共享观察表**：`listen_obs.py`（`blocks_of`）将整片切为上限 `cap_s = 30s`（切开每侧 `>= 12s`）、前后各扩 `0.75s / 0.70s` 语境边距的固定块，按 `(音频指纹, 模型, 窗口, 语速, 提示词, 样本号)` 缓存于 `listen/obs/`。离线实测 30s 块因声学上下文完整，真值字听清率（`93.76%`）显著高于 15s（`90.97%`）与 10s（`90.67%`）；三遍代理问同一块时共享同一份结果（仅 `sample0_empty=true` 时补抽第 2 样本）。
- **局部窗口动态热词（`context_hotwords.py`）与音频 token 消耗门（`AUDIO_NOT_CONSUMED`）**：局部重听（及第 9 步宽窗重听）时，`context_hotwords.py`（`dynamic_mai_hotwords`）在 43 个固定核心词后动态拼入本场已证实嘉宾、画面作品名、前置查实梗词、满 2 场的观察专名、弹幕/SC 命中图谱词与《作品名》及片内高把握已定专名（剔除常用词，上限 **`MAX_HOTWORDS = 80`**），交 `MAI-Transcribe-2.5`（`witness_windows.py`）与 `Gemini 4 Hydrogen (Low)`（`38m`）同窗重听。同时 `provider_failure_class.py`、`listen_windows.py` 与 `playbook_listen.py` 强检按秒音频 token 消耗：若返回 HTTP 200 台词但音频 token 未按秒消费，当场判 `AUDIO_NOT_CONSUMED`（`STALL`）拒收，杜绝网关静默丢音频编台词。

### 3.3 第三段：去标点三取二局部投票（`playbook_vote.py`）与分歧送听（`split_vote.py`）

`playbook_vote.py`（`merge`）将三份定稿剥去标点对齐，选与另两遍总距离最近的一遍作底稿保留分句与时间轴，把跨度 `<= 12` 字的局部差异按三取二多数打补丁并闭合配对标点。凡实词位置三遍无多数（忽略 `particles` 无实意语气词与纯同音拼写分歧）或三遍凑巧同字但全员自报低把握，`split_vote.py`（连同 `near_sound_terms.py` 一音之差普通词检查、`sibling_misheard.py` 同片同音错听联动检查）绝不盲改，统一标 `vote_conflicts -> vote_pending -> HOLD`，强制留给第 9 步宽窗音频重听裁决。

### 3.4 第四段：确定性代码按序收口与重脏话音节核对

投票合稿后，代码严格按确定性顺序收口（`playbook_step3.py` `finish` -> `step3_doubts.py` `write_subtitles` -> `step3_subtitles.py`）：
1. **`read_aloud_copy.py`（念弹幕 / SC 逐字照抄）**：回查句前 `90s` 弹幕与整场 SC，前后 `>=4` 字吻合、仅差 1–2 个近音字的实锤念读机械照原记录逐字抄写（保留大小写、符号与 emoji），并按逐字时间将念读段与主播评论拆为独立字幕行。
2. **`gift_names.py`（360s 礼物闭集核对）**：在句前 `360s` 本场真实送礼记录中联合匹配送礼人（排除 `no_sender` 泛称）与句尾礼物音节：唯一近音直接抄正标准礼物名，多礼物近音冲突标 `HOLD` 等重听；单纯送礼观众昵称记 `affects_meaning = false` 不卡片。
3. **`game_sound.py`（游戏与软件系统音剔除）**：复听确认为非主播发声的游戏语音或软件提示音从字幕轨移除。
4. **`entity_settle.py`（仅同音代词挖空 `〔p007〕` 连线填字）**：`entity_pronoun.py` **仅将第三人称同音代词（`他/她/它/TA` 及复数）挖空为 `〔p007〕`**，模型（`entity-settle`）只做指代对象连线、全程不见不写代词字形，代码按 `已审定知识图 ＞ 跨场观察事实 ＞ 免费检索引文 ＞ 片内明文性别引文 ＞ 类别有出处的频道默认` 填字（无出处保原字记 `open` 不卡片）。**注：2026-12-05～12-10 试验的名词涂黑定案因抹掉识别器音节线索、6 片 0 正向改字且误拦普通词与观众名，已于 2026-12-10 退场并清除死代码**（归档见 `../history/gen1-legacy-contracts.md`）。
5. **`name_consistency.py` + `name_sound.py`（不遮蔽原字的专名明文统一与普通识别器近音门）**：在保留原字明文的前提下扫描全片 `2..5` 音节同音异写组（`settle_playbook_rows`），专名表有规范形的按表候选、表外多写法组每片一次 `name-consistency` 统一；**任何把原词改为图谱专名的操作必须过 `name_sound.py`（`gate_table_changes`）普通识别器近音门**（必剪/剪映/MOSS 至少一家写出近音字，排除带热词的 MAI）及 `noun_common.py` 常用词保护。
6. **`writing_canon.py` + `sound_events.py`**：对照 `surface_canon.py` 经一次 `writing-canon` 消歧统一规范字形并按字数时长切分落盘 `subs/final.srt`，最后由 `sound_events.py` 提取笑声、惊呼打点写入 `subs/sound_events.json`。
7. **`curse_rule.py`（主播重脏话音节数核对）**：在第 4 步定人后、第 9 步改字后及封存前幂等运行（配 `syllable_count.py`）。因 `lane_rules.json` 中 `curse_rule.listening_model` 当前固定为 `null`，系统**绝不自动落重脏话**：片内另有 `>=2` 句对应软化口头禅且听音音节吻合时自动转软化词，否则转 `HOLD` 交人工亲听。

---

## 四、第 4 步说话人（四段式分段函数）、片中修剪与第 5 步横屏烧录

### 4.1 第 4 步说话人（`step4_speaker.py`）：四段式分段函数

先由 `collab_guests.py` 以**多路实体证据只加不减证实（`confirmed`）**锁定当晚连麦名单（弹幕提及仅作候选 `chat_guests`，须有动态/标题关联或声纹把握段、字幕点名接话、同行切片标题【】同框证实），再按四类场景分流：

1. **搜到搭档当天公开录播的连麦场 -> 滑窗波形到达时间差（`arrival.py`）**：`scripts/guest_recording_audio.py` 拉取搭档录播，`scripts/arrival_speakers.py` 与 `arrival.py` 滑窗互相关算出跨直播间固定传输延迟簇，作为物理主证据（`speaker_v8.py` `fuse`）：**按每字开头 `0.3s` 定人**、**句内换人在标点处自动切分**、**同时说话的无实意短插话自动省略**，并在本机声纹 v8 主播概率 `>= 0.8` 与边缘延迟簇冲突时触发**平局保护**送复核，定出的具体嘉宾身份直通 `guest_identity.py`。
2. **单人看外部视频/动画 -> 代表帧框字幕带 + 本地 OCR 逐帧读字免重烧（`step4_other_voices.py`）**：抽 6 帧代表帧命中外部视频（`screen_min_hits = 1`）后，远端 `assets/manual_lane/remote/read_screen_subtitles.py` 框定被看视频字幕带并用 `screen_ocr.py` 本地 OCR 逐帧读字：与画面自带硬字幕重合的原视频台词**免重复烧录**，未显示句结合 v8 声纹交 `speaker-video`（`high`）裁定。
3. **纯单人场 -> 场内客观证据消幽灵嘉宾（`presence.py` + `step4_presence.py`）**：当非主播台词**总长 `<= 8s` 且最长连续 `<= 4s`**，且五项在场证据（已登记嘉宾、画面播视频、MOSS 远距持续第二声学簇、人工锁标、紧随礼物的系统语音播报）全无时，代码机械将非主播句改回主播并清掉孤立无实意语气词，写入 `speaker/presence.json`。
4. **无搭档录播的连麦场 -> v8 + MOSS + MAI 三路投票兜底（`speaker_v8.py` + `speaker_inclip.py` + `guest_identity.py`）**：结合冻结声纹 v8（双人门槛 `0.5`、三人已知类 `0.8`、含未知嘉宾 `0.9`；同场人工标充足时经 `session_voices.py` 验证启用本场分类器）、片内高纯度（`purity >= 0.85`）长句锚点定名的 MOSS 簇与 MAI 分段三路投票；已知嘉宾句过严苛阈值（`host_max <= 0.05, share_min >= 0.95, min_duration_s >= 1.0`）直定人名，剩余中间带交 `speaker-review`（`high`）仅凭明确内容证据复核。

分完说话人后，`trim.py`（`trim_run.py`）用**两次独立 `high` 档调用**检查片中无人接话的纯谢礼段（须过 `trim_thanks_words` 含谢词机械保险，否则 `NO_THANKS` 否决）、中途离题杂务段与长空白哼唱段；**仅两遍一致提议的重叠区间**才执行重剪并平移片内时钟。

### 4.2 第 5 步横屏舞台化、自动代表色与烧录片头（`step5_burn.py`）

- **横屏舞台化**：源画幅窄于 16:9 时先经远端 `cover_stage.py`（`--video`）铺成 `1920×1080` 横屏舞台（打包时 `package_frame.py` 强检 `FINAL_NOT_LANDSCAPE`）。
- **开源圆体与自动代表色**：正片统一采用随仓开源字体 `Resource Han Rounded CN Heavy` `84pt`（`Outline=6`）。已定名嘉宾代表色由 `person_colours.py` 与 `person_colour_auto.py` 按「`assets/manual_lane/person_colours.v1.json` 已登记色 -> 兄弟 profile 描边色 -> 百科应援色（强制白字对比度达标且与同场他人 `CIE76 ΔE >= 25`）-> `assets/manual_lane/person_assets.v1.json` 立绘高饱和特征色」四级自动解析缓存。
- **双 ASS 产物与片头核验**：`render_ass.py` 先校验全字形可绘制（防缺字空框 `GLYPH_MISSING`）并写出纯净 `burn/final.ass`；多人片额外调用 `subtitle_visual_ass.py` 生成带纯 ASS 矢量圆角彩色名牌与上推副轨的 `burn/final.burn.ass` 交 `burn_subtitles.py` 压制，最后由 `prepend_intro.py` 拼接常驻/定制片头并经 `intro_attestation.py` 闭环校验回执。

---

## 五、第 6 步标题与封面（V4.6.11 成对题封）及第 7–10 步

### 5.1 V4.6.11 `lean` 成对题封文本链（默认全走 `gpt-6.2-sol`，顺利一轮约 6–8 次调用）

`lane_rules.json` 默认 `title_pipeline.chain = "lean"`、`pure_gemini = false`：
1. **`title-read-1` 单次全量读片（`title_understanding.py`，1 次）**：一次喂入带说话人终稿字幕、选片理由、人设、分层知识图梗义、`subs/sound_events.json` 笑声怪叫点、弹幕爆发区与 `peer_clips.py` 同场同行标题，完成主线提炼与看点分层。
2. **`title` 写手一次成对生成 + 自润色 + 口味排序（`title_lean.py`，1 次）**：字幕置顶，写手按七类验证母型一次产出多组候选 `(title, cover_lines, cover_mode)`（`"giant"` 大字或 `"blocks"` 多块对话），同次回答内完成除湿润色与频道主口味排序；润色变体继承写手 `cover_lines`，下游严禁私改封面字。
3. **双路零上下文盲读 `title-blind-read` + `cover-blind-read`（`title_blind_read.py`、`cover_blind_read.py`，2 次并行）**：禁传字幕，模拟懂 V 圈通识词但未看本场直播的观众，分别单看封面字与合看整卡复述含义，指代断层或全剧透即淘汰。
4. **Python 机械门（0 次调用）**：`step6_title.py`（`title_checks`）核对前缀信封、字数与原话否定词；`title_pair.py` 以 `cover_is_subset` 拦截封面与标题按字序 **LCS 重合率 `>= 80%`（`4/5`，`>=6` 字）** 的偷懒照搬（`PAIR_COVER_SUBSET`），并以 `cover_chat_quote_problem` 对一切 `SC：...` / `弹幕：...` 封面字回查 `chat.json` / `danmaku/lines.json`，确认主播开口前真有观众发过对应字面子序列。
5. **事实判官 + 两遍成对分工判官 + 剧透检查（约 3–4 次）**：`title-judge` 只拦 **5 类真欺诈**（安错说话人/对象、删否定词反话当真、无中生有编造情节数字、游戏/立牌/做梦未点明载体写成现实真事、封面署名非本人所说）；`title-pair-judge`（`title_pair_judge.py`）两遍核验题封分工并在 `title/accepted.json` 写入精确绑定字面的 `pair` 回执（`title_acceptance.py` 缺 PASS `pair` 即抛 `PairNotJudged`）；`cover-spoiler-read`（`cover_spoiler.py`）防封面说穿片尾反转。

### 5.2 封面几何与出图后 `180px` 缩略图裸眼抄字（`step6_cover.py`）

- **三字体自动路由（`cover_fonts.py` + `cover_style_rotation.py`）**：1–2 行大字狠话优先 `zhenyan`（本地部署目录加载、不随公开仓分发）与随仓开源 `rounded_heavy`；多块对话优先字怀宽敞的 `sans_heavy`（思源黑体 Heavy）与 `rounded_heavy`，遇缺字或 `O/0`、`S/5` 易混自动换字形。
- **2 秒网格选帧、dHash 防撞脸与补透明立绘**：`pick_frame.py` 在 2 秒编号网格上挑戏剧动作帧，用人像框 `16×16 dHash` 防同晚撞脸；本机无画面的连麦搭档由 `cover_guests.py` / `cover_pack_guests.py` 从 `assets/manual_lane/person_assets.v1.json` 自动拼入官方透明立绘（`cover_rotation.py` 支持 `pack+blocks` 组合轮换）。
- **护脸几何（`face_zones.py`，`CLEAR_PUNCH_ENOUGH = 160`）与 `2–4` 块对话（`cover_blocks.py`）**：在场人物脸框**上半 `62%`（眉眼鼻）0 像素绝对禁压**；只要整脸不压字时空白区已能排下 `>= 160px` 的主笑点字，就**死保整张脸不压字**，仅当死保整脸会使主字缩到 `< 160px` 时才允许压下半 38% 嘴与下巴。`cover_blocks.py`（`cover_blocks_run.py`）支持无黑条排布 2–4 块分角色对话贴说话人。
- **出图后 `180px` 裸眼抄字重绘（`cover_thumb.py` -> `cover_readback.py` -> `cover_glyph_redraw.py`）**：成品缩至 `180px` 宽交零上下文视觉模型裸眼逐字抄写，`cover_readback.py` 对齐校验：**笑点主行 0 容错**（错字入 `doubts`），`>=4` 字副行最多容 1 字细微笔画误读（记 `small`），副行错 `>=2` 字、编辑代价超半行或 `<4` 字短副行错字即判 `COVER_TEXT_UNREADABLE`；单字粘连易混由 `cover_glyph_redraw.py` 切第二字体原位重绘重测，整行不过则触发思源黑体白字深描边 `legibility_redraw` 或换版式。

### 5.3 第 7 步至第 10 步：四层标签、成片孤例表、单轮宽窗复审与 `lane_publish`

- **第 7 步四层标签（`step7_tags.py` + `tags_remote.py`）**：合成上限 12 个标签——① 4 个固定基础标签 + 外号/CP/百合作品映射；② 高播放同行检索入口词（如「养」「嗦面」，剔除他人粉丝牌）；③ 第 6 步读片看点与知识图梗义联动标签；④ 房间标题（`session_work.py`）与画面固定栏（`work_context.py`）作品正名直通。
- **第 8 步成片包、静音硬门与零成本异常孤例表（`stage_package.py`）**：装入成片、封面、标题、简介（`upload_description.py`，连麦自动附搭档空间链接）与标签并跑 `finished_media_review`。`package_audio.py` / `package_guards.py` 对 `>=1s` 字幕区间底下整段数字静音直接报 `AUDIO_SILENT_UNDER_SUBTITLE` 阻断；`anomaly_sheet.py` 零模型调用扫描终稿所有维度的孤立少数派，对照常模 `assets/manual_lane/anomaly_norms.v1.json` 生成 `pkg/ANOMALY.md` 置顶送审。
- **第 9 步隔离复审与单轮宽窗重听（`stage_package.py` `step9_review` + `wide_held.py` + `cover_rewind.py`）**：无前序草稿隔离复审直接修普通错字、说话人与标签并增量重建，守三条硬边界：① 人工锁标（`review_owner.py`）与 `presence.py` 确认无人的单人片禁止翻案（异议只记 `dissent_register.py`）；② **未听音不得高把握关掉异音 `HOLD` 疑点**（`doubt_policy.py` 锁死）；③ 剩余音频 `HOLD` 送 `wide_held.py` 做且仅做 **`MAX_ROUNDS = 1` 单轮**约 20s 宽窗（带 `context_hotwords.py` 动态热词）的 `Gemini 4 Hydrogen (Low)`（`38m`）重听，仍定不下且改句意的留未封存态（`undecidable.py`）。若复审抓出题封硬伤（`fixes.title_cover` / `review_pair_objection.py` / `review_cover.py`），由 `cover_rewind.py` 锁住当前视频帧（`cover_kept.py`）带理由退回第 6 步成对重写。复审后顺带跑 `knowledge_observe.py` 与 `persona_observe.py` 沉淀跨 2 场候选。
- **第 10 步 `lane_publish` 受控发布（`step10_run.py` + `scripts/lane_publish.py`）**：宿主机 `<autoslice_base>/PUBLISH_PAUSED` 与导出模板哨兵双位置默认开启拦截，无人值守 `auto_run.py` 到第 9 步封存即停；人工 `run --upload` 将放行凭证与 manifest SHA-256 绑入 `upload/upload_state.json`（成片重做哈希变即停 `UPLOAD_RELEASE_STALE`；`review_streak.py` 满 10 场零改仅提示不自动解锁）。新稿投 `tid = 27, copyright = 3` 并由 `first.py` 回读公开面校验分区、类型与入合集；线上修视频/字幕走 `repair.py` 同 BV 换源，线上改标题走无特权侧 `published_retitle.py` 过同款双判官后调特权侧更新台账（`publication_registry.py`）与标签。

---

## 六、模型分工、并发分级、通道回退、挂起续跑、GC 与旧代码边界

### 6.1 生产模型分工（`assets/manual_lane/lane_rules.json`）

- **全线文字与画面看图**：默认统一走 `gpt-6.2-sol`（`cpa.model`、`cpa.vision_model`、`subtitle_models.mode = "sol"`、`title_pipeline.pure_gemini = false`；读取点 `subtitle_models.py`、`step_io.py`），按 `effort.purposes` 分 `high`（判官/复核/字幕代理，`32768` 输出上限）、`medium`（生成/盲读/裁定）、`low`（单纯确认/格式化）。
- **局部与宽窗音频重听（档位键 `38m`）**：固定 `Gemini 4 Hydrogen (Low)`（配 `gemini-3.1-flash-lite` 故障探针，`cpa_gemini_client.py` / `listen_windows.py`），强检 `AUDIO_NOT_CONSUMED`，**听音永不换用更贵模型**。
- **语音识别底稿与旁证**：每片必跑必剪 + 剪映免费打底；有他人声整片跑仅带 43 词静态表的 `MAI-Transcribe-2.5` + `MOSS`；局部重听 MAI 动态拼入本场已核实专名（`<=80` 词）。花费按 `assets/manual_lane/price_table.v1.json` 汇总于 `cost_summary.py`，单步调用上限由 `assets/manual_lane/step_call_budgets.v1.json`（`call_budget.py`）看守。

### 6.2 并发分级、通道回退、挂起续跑与运行时 GC

- **三类并发闸（`src/autoslice/base/request_class.py` + `parallel.py`）**：`METERED`（按量计费 API，如 Gemini、生图、官方付费 Key）**无人工并发上限**，只认上游 429 退避；`SUBSCRIPTION`（个人订阅池，如 Antigravity 及经 CPA 走订阅的 GPT 文本）**起步并发 8 自适应升降档**防风控；`FREE`（必剪、剪映、公开百科检索）严格限速排队。
- **通道顺序与不睡等挂起（`provider_failure_class.py` + `suspend.py`）**：单次调用先按 **`Antigravity -> CPA`** 走尽首选模型通道，`BALANCE` / `QUOTA` 写入磁盘冷却窗跳过死路；换模型回退由唯一真值 `provider_failure_class.configured_fallback_model` 读取 `lane_rules.json` 的 `cpa` 节（`step_io`、`cpa_model_ladder` / `llm_via_cpa.sh`、`pick_frame`、`cover_vision` 共用）：现行主力 `gpt-6.2-sol` 设 `fallback_model=""` 绝不回退到 `gemini-4-neon`，仅显式开启 Gemini 实验路由时允许 `Neon -> Hydrogen -> Sol` 向低现金价回退（保底 `32768` 输出 token；判官回退在 `REVIEW.md` 与 `status` 显式打标）；**注：`src/autoslice/manual_lane/` 下已退场的 `noun_settle` 名词涂黑模块已彻底移除**。全通道均不通时**绝不 sleep 阻塞**，`suspend.py` 在 `state.py` 写下 `not_before` 立即退出让位其他切片，下轮按磁盘产物与 `listen/obs/` 幂等续跑（更新规则重跑旧片用 `redo.py`）。
- **运行时 GC 与部署前删除器预览（`src/autoslice/runtime_gc.py` + `scripts/deleter_preview.py`）**：`scripts/runtime_gc.py` 只回收已确认上线稿件的中间工作媒体、结案沙盒、AGY 临时文件、旧代码版本目录与已上云补救中间体，**永不删除原始直播录播**。每次切换宿主机部署前必须跑 `scripts/deleter_preview.py` 做 `旧版 -> 待部署版 -> 旧版` 三明治 dry-run，凡新提交额外删除文件（diff 非空）即拒绝切换，直至人工核对清单传入 `--ack <sha256>`。
- **第一代旧代码单向棘轮边界**：2026-12-06 Big Cut 删除近 40 万行不可达第一代代码后，四个新包对剩余第一代工具模块的引用由 `config/gen1_legacy_boundary.v1.json` 与 `tests/test_gen1_no_regrowth.py` **单向棘轮锁死**（`allowed_from_new_code` 只许缩减、不可达旧模块零容忍）；已退场契约详见 `../history/gen1-legacy-contracts.md`。

---

## 七、去哪里看权威

- 分步权威总入口：`docs/pipeline/README.md`
- 运维命令、手工介入与状态巡检：`docs/pipeline/manual-lane-supervision.md`
- 录制、双网盘归档与断流回放补救：`docs/pipeline/10-source-recording.md`
- 自动选片、跨段接前因与同话题归并：`docs/pipeline/20-selection.md`、`docs/pipeline/30-boundary.md`
- 第 3/4 步字幕规则、模型分工与代词定案：`docs/pipeline/40-subtitle-text.md`、`docs/pipeline/44-models.md`、`docs/pipeline/45-entity-settle.md`
- 第 6 步成对标题、封面几何与版式：`docs/pipeline/60-title.md`、`docs/pipeline/70-cover.md`、`docs/pipeline/70-cover-layout.md`、`agent-toolkit/skills/lidousha-title-cover/SKILL.md`
- 第 8–10 步成片包、复审与受控发布：`docs/pipeline/80-package-delivery.md`、`docs/pipeline/85-finished-media-review.md`、`docs/pipeline/90-publish.md`
- 全线可调阈值、模型开关与实验出处：`assets/manual_lane/lane_rules.json`
- 第一代遗留引用单向棘轮与历史契约归档：`config/gen1_legacy_boundary.v1.json`、`../history/gen1-legacy-contracts.md`
- 频道主的现行要求：行政自己的要求台账（私有部署的运行状态，不随公开库分发）
