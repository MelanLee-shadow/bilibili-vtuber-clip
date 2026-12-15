# 录像与弹幕

开始发现候选前，先核对 `profiles/<id>/profile.json` 中的直播间号，以及 `profiles/<id>/manual_lane.json` 中媒体主机可读的 `archive_root`。按[录像目录说明](../../profiles/SETUP.md#4-录像放在哪)在 `<archive_root>/<直播间号>/<YYYY-MM-DD>/` 下放入录制完成的 `.flv` 或 `.mp4`，同名 `.xml` 弹幕文件与视频放在同一目录。

- **录制层参考配置**：录播姬容器编排、事件适配器与健康巡检示例见 [ops/recording/README.md](../../ops/recording/README.md)（`ops/recording/bililive_recorder_adapter.py`、`ops/recording/record_health_audit.py`），使用时将房间号与挂载路径替换为自己的部署目录。
- **未发现录像**：先核对日期子目录、房间号与运行用户的读取权限。若最后一段文件仍在写入，`discover` 会将其标记为 `RECORDING_MAY_BE_IN_PROGRESS` 留待下一轮处理。
- **弹幕缺失或仅有文件头**：保留原始 `.xml`，流水线仍会结合画面聊天区本地 OCR 与语音识别继续处理，详见[字幕与画面](40-subtitle-text.md)。
- **录像断流或缺口补救**：配置 `manual_lane.json` 的 `replay_rescue` 后，可拼接备用录制副本或拉取公开直播回放补齐缺口，操作方式见[官方录播补救](../../.agent/skills/official-replay-rescue/SKILL.md)。
- **控制端与媒体主机分离**：分别确认 `archive_root`（媒体主机）与 `danmaku_host` / `danmaku_root`（控制端拉取弹幕用）指向同一批源文件。

## 运行时媒体生命周期 GC

需要续跑、重剪或同稿修订的任务应保留原始录像、弹幕与任务目录。确认无在途任务且已有可靠备份后，可使用随仓的生命周期回收工具生成回收计划并清理过期中间缓存与退役部署目录（默认仅做只读计划校验，不直接删文件）：

```bash
.venv/bin/python scripts/runtime_gc.py --help
.venv/bin/python scripts/retire_versions.py --help
```

定时调度单元模板位于 `config/runtime-gc/`，启用前请核对环境变量与保留期策略。
