# 发布与同 BV 修订

第 10 步由 `scripts/lane_publish.py`（或 `scripts/manual_lane.py run --upload`）执行。在未显式配置上传凭据与放行前，流水线默认在生成第 9 步审片包后结束。

## 1. 防误发开关与发布前准备

- **双位置暂停开关（`PUBLISH_PAUSED`）**：仓库根目录与媒体主机 `<autoslice_base>/PUBLISH_PAUSED` 默认均处于开启状态。任一处存在该文件时，无人值守轮次（`manual_lane.py auto --upload`）都只做到封存成片包而不会自动首发；确认多条成片稳定合格前请保留该文件。
- **凭据与合集配置**：按[服务与凭据说明](../credentials.md)在仓库外准备好 `biliup` 登录态并在 `<autoslice_base>/lane_publish.json` 登记路径，同时将频道 `profile.json` 中的合集路由（`season_routes`）替换为自己账号的真实合集 ID。
- **查重、标签与配额检查**：投稿前会核对包审计结果、无未决硬疑点、外部同场切片查重（`scripts/check_external_duplicate_clips.py`）、标签策略（`scripts/suggest_upload_tags.py`）与日配额（`lane_publish.py quota`）。新稿默认按 `assets/manual_lane/lane_rules.json` 的 `upload.publish` 策略投递并读回公开页确认分区、类型与合集状态。

```bash
.venv/bin/python scripts/lane_publish.py --help
.venv/bin/python scripts/suggest_upload_tags.py --help
.venv/bin/python scripts/check_external_duplicate_clips.py --help
```

## 2. 新稿投递与已发稿同 BV 修复

不要直接裸调底层上传器，统一通过幂等账本驱动的 `scripts/lane_publish.py`（完整分步命令见[发布操作指引](../../.agent/skills/bilive-autoslice-publish/SKILL.md)）：

- **首发投递**：使用 `make-manifest`、`verify`、`upload`（或 `scripts/manual_lane.py run --task-dir "$TASK" --cid "$CID" --upload --quote "<授权说明>"`）。若网络中断，重跑同一命令会从已记录的账本状态恢复核对，不会重复投出第二条稿件。
- **已发稿同 BV 修复**：修改已公开视频的正片、封面或标题/标签元数据时，始终在同一 `BV` 稿件上操作（保持单 P，不另发新稿）：
  - 换源修复视频与字幕：先用 `scripts/manual_lane.py revise --help` 生成修订片包，再走 `lane_publish.py` 的 `repair-plan` → `repair-status` → `repair-run` → `repair-verify-live`；
  - 仅更换封面：走 `cover-repair-plan` → `cover-repair-status` → `cover-repair-run` → `cover-repair-verify-live`；
  - 仅更新线上标题、标签或简介：走 `metadata-plan` → `metadata-status` → `metadata-run` → `metadata-verify-live`（或 `scripts/manual_lane.py retitle --published --on-media-host`）。
