# 选片与频道普查

运行 `scripts/manual_lane.py discover --task-dir <任务目录>` 后，用 `status` 查看各直播日的候选与入选状态。发现账本保存在 `<任务目录>/discover/ledger.json`，按日转写稿与召回结果位于 `<任务目录>/discover/<YYYY-MM-DD>/`。

- **打分与校准**：候选质量准入与排序由 `src/autoslice/selection_scorecard.py` 配合频道资产 `slice_selection_metric.md`、`selection_score_calibration.v1.json` 执行；频道核心题材优先级在 `assets/<id>/slice_selection_metric.md` 的「优先级分层」第一层定义。
- **日级话题召回与排座链路**：整场发现按 `title_pitches -> topics -> topic_coherence -> seat_day` 推进，并经 `discover_topics.trim_and_verify_topics` 收紧边界、剔除跨题杂音与核验独立可看性后再进入排座。
- **同场外部切片查重**：选片与第 0 步通过 `scripts/check_external_duplicate_clips.py` 检索公开同场切片；已被外部切片完整覆盖且无新增完整看点的片段会停在 `COVERED_BY_EXTERNAL_CLIP`，避免重复撞题。
- **手动初始化备选片段或同场主题合集**：若想制作未自动排座的备选候选，使用 `scripts/manual_lane.py init --help`；若同一场有多段不足单发时长的同主题片段，可用 `scripts/manual_lane.py compile --help` 组装同场主题合集。选中片号后进入[剪辑边界](30-boundary.md)。

## 频道普查线索

新建或维护频道时，先用 `scripts/research_channel.py` 从公开动态整理主播称呼、粉丝牌与常见梗。积累足够历史录播后，可按[频道普查指引](../../.agent/skills/channel-census/SKILL.md)运行 `scripts/channel_census.py` 统计常见话题、活动维度与高频称呼，将生成的 `selection_census_clues.v1.json` 接入频道档案并用 `scripts/validate_channel_profile.py` 核验。

```bash
.venv/bin/python scripts/research_channel.py --help
.venv/bin/python scripts/channel_census.py --help
```

普查线索只用于辅助选片召回；单条切片的标题、引语与专名仍以当场录像的原声、画面和弹幕证据为准。
