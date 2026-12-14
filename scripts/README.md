# scripts/ 地图

以下按用途列出主要入口，不是全部脚本的数量清单。初次上手先认识四个入口：
`preflight.py`（部署体检：字体/ffmpeg/目录/凭据/VAD 一次查清）、
`validate_channel_profile.py`（配 profile）、`manual_lane.py`（手动切片车道）、
`lane_publish.py`（上传入口）。

## 录制 / 接入

| 脚本 | 用途 |
|---|---|
| `clouddrive_upload_fatal_sentinel.sh` | CloudFS 上传 Fatal 哨兵（录制字节丢失预警） |
| `free_asr_client.py` | 免费 ASR 聚合（必剪主源 + 剪映备源；词级毫秒时间轴） |
| `silero_vad_spans.py` | silero VAD 语音跨度导出（供时间轴 QA） |
| `transcribe_live_talk_via_agy.sh` / `transcribe_live_song_via_agy.sh` | 远端 AGY 听写作业投递（按需音频见证或专门转写入口；普通谈话不默认整片精听，配置见根 README） |
| `gemini_slice_jingting.py` | 分块精听转写 runner（profile-aware） |

## 产线（选题 → 校对 → 成品）

| 脚本 | 用途 |
|---|---|
| `run_auto_review_shadow_pipeline.py` | 共享自动评审管线库（多脚本 import 它） |
| `cpa_semantic_review.py` / `cpa_semantic_qa_llm.py` | CPA 语义审查/QA 的两个入口（观众视角审查、LLM QA） |
| `crawl_streamer_registry.py` / `crawl_psplive_roster.py` | 低频官方主播名册刷新（profile 驱动；旧 PSP 入口保留兼容） |
| `crawl_timely_terms.py` / `crawl_community_names.py` / `crawl_topic_entity_graph.py` | 每日新闻时效词、社区昵称/梗名证据、话题实体图刷新 |
| `huozi_luanshua.py` | 「活字乱刷」语音重组 lane（plan/verify/render 三段，证据绑定） |

## 评审 / 校对

| 脚本 | 用途 |
|---|---|
| `apply_subtitle_text_overrides.py` | 应用已裁决的字幕修正/文本覆盖 |
| `apply_speaker_turn_overrides.py` | 应用已评审的说话人 turn |

## 修复 / 恢复（fail-closed 的逃生舱，全部 plan/hash 驱动）

| 脚本 | 用途 |
|---|---|
| `revive_rejected_candidates.py` | 复活 candidate_rejected（唯一 sanctioned 通道） |

`swap_video_p.py` 是历史兼容工具，不是允许直接运行的修复入口；同 BV 修复仍只走
`lane_publish.py repair-plan / repair-run / repair-verify-live`。

## 发布 / 稿件维护

| 脚本 | 用途 |
|---|---|
| `lane_publish.py` | **唯一上传授权入口**（manifest 冻结 + 幂等账本 + 同 BV 修复 lane） |
| `suggest_upload_tags.py` | 按成品字幕出 tag 建议（policy 门） |
| `bili_archive_tool.py` | 已发稿件维护统一 CLI（view/编辑/换封面/入合集） |
| `bili_cover_edit.py` / `bili_update_tags.py` | 单项换封面 / 换 tag |

## 部署 / 运维

| 脚本 | 用途 |
|---|---|
| `preflight.py` | 部署体检：python/ffmpeg/字体/profile 资产/凭据 env/VAD/self-ssh 一次查清（`--live` 才真调 CPA 与 Gemini） |
| `init_channel_profile.py` | 新频道脚手架：骨架复制+全部 REPLACE_ME 替换+可选身份字段一条命令做完（层 1 身份四件套仍要按问题清单填） |
| `validate_channel_profile.py` | profile 校验器（`--config-only` 起步；配置 READY 不代表声纹和全部生产依赖已就绪） |
| `runtime_gc.py` | Linux运行时GC：生命周期计划；默认仅证明，配置与定时入口见[源步骤](../docs/pipeline/10-source-recording.md#运行时gc) |
| `retire_versions.py` | 版本目录退役：按锁与引用集合回收旧部署树与独立 runtime-gc 版本目录（默认 dry-run） |
| `llm_via_cpa.sh` / `llm_via_free_groq.sh` | LLM 调用小工具（CPA / 免费 groq 层） |

## GC 接口兼容

当前版本只使用 `runtime_gc.py` 的生命周期计划与 `--scheduled` 策略入口。
公开调度示例见 `config/runtime-gc/`，完整代码树和显式环境变量由部署者提供。
