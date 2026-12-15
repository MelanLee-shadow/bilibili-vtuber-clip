# 从直播录像到审片包

第一次使用，请先按[建频道与环境配置](../../profiles/SETUP.md)准备频道档案、一段有权使用的直播录像与独立任务目录。以下命令在仓库根目录执行，请将示例中的频道标识、任务路径与片号替换为自己的实际值。

```bash
export AUTOSLICE_PROFILE=lidousha
TASK="$HOME/clip-review"
.venv/bin/python scripts/manual_lane.py preflight
.venv/bin/python scripts/manual_lane.py discover --task-dir "$TASK"
.venv/bin/python scripts/manual_lane.py status --task-dir "$TASK"
```

在状态表中选取一个片号，核对它对应的录像日期和时间窗，再运行到第 9 步生成可审阅成片包。控制端与媒体主机为同一台机器时，按[操作说明](manual-lane-supervision.md)加上 `--on-media-host`。

```bash
CID=example_clip
.venv/bin/python scripts/manual_lane.py run --task-dir "$TASK" --cid "$CID" --until 9
.venv/bin/python scripts/manual_lane.py status --task-dir "$TASK" --cid "$CID"
```

## 按主题查找

| 你想做什么 | 对应说明 |
| --- | --- |
| 接入录播、发现候选与修剪边界 | [录像与弹幕](10-source-recording.md) · [选片与频道普查](20-selection.md) · [剪辑边界](30-boundary.md) |
| 校对人声字幕、说话人分色与放大弹幕 | [字幕与画面](40-subtitle-text.md) · [疑点复核与人设审核](41-semantic-repair.md) · [代词与专名定案](45-entity-settle.md) |
| 查看模型分工与离线回归测试 | [模型与并发](44-models.md) · [字幕回归测试](42-subtitle-regression-tests.md) |
| 生成标题与封面 | [标题](60-title.md) · [读片背景](60-title-reading.md) · [封面](70-cover.md) · [构图与联动素材](70-cover-layout.md) |
| 打包校验、独立复核与受控发布 | [打包与交付](80-package-delivery.md) · [成品审查接口](85-finished-media-review.md) · [发布与同 BV 修订](90-publish.md) |
| 了解全局结构与扩展流程 | [文件流向与架构](manual-lane-architecture.md) · [操作与恢复任务](manual-lane-supervision.md) · [多频道隔离](batch-input-isolation.md) · [歌切专线](50-song-lane.md) |

仓库根目录与运行目录默认带有 `PUBLISH_PAUSED` 暂停开关。在确认成片质量并显式放行前，流水线只生成审片包，不会自动投稿。
