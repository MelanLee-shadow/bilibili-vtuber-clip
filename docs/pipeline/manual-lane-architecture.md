# 文件流向与流水线架构

整套流水线（`src/autoslice/manual_lane/` 与 `src/autoslice/lane_publish/`）把直播切片拆成「多模态模型负责语境理解与取证、确定性代码负责字面校验与几何排版」的模块化步骤。频道专属身份与词表全部集中在 `profiles/<id>/` 与 `assets/<id>/`，切换 `AUTOSLICE_PROFILE` 即可服务不同主播。

## 1. 三层运行拓扑

1. **日常资料与录制层**
   - 录播落盘与分段健康检查见 `ops/recording/`（[录像与弹幕](10-source-recording.md)）；
   - 圈内动态、新闻企划、团体名册与新番热词爬虫（`scripts/crawl_news_events.py`、`scripts/crawl_timely_terms.py`、`scripts/crawl_streamer_registry.py`、`scripts/crawl_community_names.py`、`scripts/crawl_topic_entity_graph.py`、`scripts/crawl_streamer_dynamics.py`）由 `config/scheduled_crawlers.v1.json` 与 `src.autoslice.scheduled_crawlers` 生成定时任务，持续沉淀候选知识图谱。
2. **整场发现与选片层（`discover.py`）**
   - `scripts/manual_lane.py discover` 扫描新直播日录像，完成整场公开语音识别、话题分段、看点评分与候选排座，记录在 `<任务目录>/discover/ledger.json`（[选片与频道普查](20-selection.md)）。
3. **单片十步生产层（`stages.py`、`runner.py`）**
   - 按 `1（边界）→ 0（外部同场查重）→ 2（剪辑）→ 3（三遍代理定字幕与代词定案）→ 4（四段式说话人归属）→ 5（横屏分色烧录与放大弹幕卡）→ 6（成对题封与 180px 缩略图自检）→ 7（标签生成）→ 8（成片包组装与机械检查）→ 9（隔离复审与宽窗补听封存）→ 10（受控发布或同 BV 修复）` 顺序推进。

## 2. 关键工程机制

- **前置事实共享**：片外指称、当场作品、声音事件与在场说话人判断在片目录内落成结构化 JSON（如 `context/references.json`、`speaker/presence.json`），供字幕、题封与标签步骤共用，重做下游步骤时无需重复重跑上游。
- **方差环节局部投票**：在单遍随机波动明显的第 3 步字幕校对中，默认并行跑 3 遍独立代理做逐句多数票，并对分歧处按 30 秒音频块共享复听（[字幕与画面](40-subtitle-text.md)）。
- **确定性门禁把关**：弹幕原文抄写、专名近音门槛、引号保序子序列、封面护脸几何（`skills/title-cover/`）及双位置 `PUBLISH_PAUSED` 暂停保护均由 Python 代码强制校验。
- **并发与生命周期管理**：请求按通道类型走 `src/autoslice/base/request_class.py` 与 `parallel.py` 三类并发闸（[模型与并发](44-models.md)）；磁盘缓存与旧版本目录通过 `scripts/runtime_gc.py` 与 `scripts/retire_versions.py` 按计划回收。

日常命令行操作与中断恢复见[操作与恢复任务](manual-lane-supervision.md)，多频道并行见[多频道隔离](batch-input-isolation.md)。
