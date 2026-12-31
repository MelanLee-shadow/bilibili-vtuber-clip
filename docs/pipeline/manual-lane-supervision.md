# 操作与恢复任务

所有日常命令在仓库根目录通过 `scripts/manual_lane.py` 执行。控制端与媒体主机是同一台机器时，在支持该参数的子命令中加上 `--on-media-host`；分离部署时，控制端通过 `profiles/<id>/manual_lane.json` 配置的 SSH 别名驱动媒体主机。

```bash
.venv/bin/python scripts/manual_lane.py preflight
.venv/bin/python scripts/manual_lane.py discover --help
.venv/bin/python scripts/manual_lane.py run --help
.venv/bin/python scripts/manual_lane.py auto --help
.venv/bin/python scripts/manual_lane.py status --help
```

## 1. 步骤顺序一览

`run --until N` 会按产物状态推进到步骤 `N`（默认日常制作使用 `--until 9` 生成审片包；步骤 `10` 仅在显式传入 `--upload` 且已配置放行时执行）：

| 步骤 | 作用 | 主要产物与说明 |
| --- | --- | --- |
| `1` 边界 | 确定完整故事起止切点（必切短片段可归入同场主题合集） | [剪辑边界](30-boundary.md) |
| `0` 外部查重 | 检索公开同场外部切片，拦截完全重复片段 | `dedup/result.json`（[选片](20-selection.md)） |
| `2` 剪辑 | 在媒体主机切出源音视频片段并校验时长 | `cut/` |
| `3` 字幕 | 双源公开语音识别 + 三遍代理取证投票 + 30 秒块复听 + 代词/专名定案 | `subs/final.srt`、`subs/doubts.json`（[字幕](40-subtitle-text.md)、[专名](45-entity-settle.md)） |
| `4` 说话人 | 到达时间差 / 画面自带字幕去重 / 可选声纹与分簇定人 | `speaker/speaker.srt`、`speaker/persons.json` |
| `5` 烧录 | `1920x1080` 横屏舞台化、说话人分色名牌、回应弹幕卡与片头合成 | `burn/final.ass`、成品 MP4 |
| `6` 标题与封面 | 成对生成标题与封面文案、双判官审核、构图渲染与 `180px` 盲读自检 | `title/title.txt`、`cover/choose.json`（[标题](60-title.md)、[封面](70-cover.md)） |
| `7` 标签 | 按成品字幕、场次作品与频道标签策略生成投稿标签 | [发布与同 BV 修订](90-publish.md) |
| `8` 成片包 | 组装可审阅包并执行音视频流、声文覆盖与字面一致性检查 | `pkg/`（[打包与交付](80-package-delivery.md)） |
| `9` 复审 | 隔离复审整包材料；有硬疑点时单轮宽窗补听，仍未决记入 `pkg/REVIEW.md` | 封存审片包或 `HOLD` 暂扣（[疑点复核](41-semantic-repair.md)） |
| `10` 发布 | 经 `scripts/lane_publish.py` 执行首发投递或同 BV 修复 | 受 `PUBLISH_PAUSED` 保护（[发布](90-publish.md)） |

## 2. 中断续跑与定向重做

1. **查看停顿原因**：运行 `manual_lane.py status --task-dir "$TASK" --cid "$CID"` 并打开对应片目录下的 `PROCESS.md`。先确认原进程已退出，再根据记录补齐缺失文件、网络或服务额度；已落盘的前置步骤会在再次执行 `run` 时自动复用。
2. **从指定步骤重做**：补充了 `glossary.txt` / `proper_nouns.json` 或调整参数后，用 `manual_lane.py redo --task-dir "$TASK" --cid "$CID" --from <步骤名>` 清除该步及下游状态，再执行 `run --until 9`。
3. **处理暂扣与修订**：第 9 步暂扣的硬疑点用 `listen-queue` / `listen-import` 导回人工听音结果；剔除片中冗余闲聊用 `trim`；已发布稿件做换源修订用 `revise`，仅改标题用 `retitle`。完整主机环境要求见[建频道与环境配置](../../profiles/SETUP.md)。

## 3. 离线可视化审片与标注页面

需要人工核对多轨对齐、时间轴或逐句说话人标签时，可生成离线 HTML 页面在本地浏览器中审阅：

```bash
.venv/bin/python scripts/multitrack_showroom.py --help
.venv/bin/python scripts/multitrack_timeline.py --help
.venv/bin/python scripts/speaker_label_page.py --help
```
