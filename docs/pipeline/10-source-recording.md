# 录像与弹幕

流水线提供两类视频源入口：已有本地跟播录像时，按目录规范放入 `archive_root` 供 `discover` 自动扫描；**没有本地录播时**，可直接使用 [`scripts/fetch_replay.py`](../../scripts/fetch_replay.py) 从已获授权的 B 站公开历史回放截取素材，完整操作与排查见 [`docs/replay-quality.md`](../replay-quality.md)。

## 没有本地录播：从公开历史回放取源

持有获准使用的 B 站横屏历史回放链接（多 P 链接需带 `?p=` 或配合已核实的 `--cid`）或单 P `BV` 号时，可在仓库根目录运行 [`scripts/fetch_replay.py`](../../scripts/fetch_replay.py) 匿名按分 P 时间窗截取音视频轨（环境需有 `ffmpeg`、`ffprobe` 及同一虚拟环境内的 `yt-dlp` 包，详见 [`docs/replay-quality.md`](../replay-quality.md)）：

```bash
.venv/bin/python -m pip install -U yt-dlp
.venv/bin/python scripts/fetch_replay.py --help
.venv/bin/python -I scripts/fetch_replay.py "$REPLAY_URL" --start 600 --duration 12 --out replay-sample
```

- **优先取 1080p，不保证必得高清**：获授权回放按分 P 与 `CID` 查询匿名轨道时，优先选取 `1920×1080`（1080p）视频轨，必要时尝试更高档位；不同回放匿名可得的清晰度受源流与平台返回限制，若未提供 `1920×1080` 及以上视频轨或取轨解码未过检，脚本会报错停止并在 `source.json` 记录尝试明细，不会将低清画面放大充当高清源。
- **核实实际分辨率与时间基准**：先截取短样片，对照输出的 `source.json`、`first.jpg` 并用 `ffprobe` 核实实际分辨率、帧率、音轨与分 P 内起点，确认无误后再扩大 `--duration` 截取目标区间；平台视频轨尺寸不代表主播原始推流分辨率。
- **与录播断流补救区分**：`scripts/fetch_replay.py` 只用于独立截取公开历史回放片段，不接管日常直播录制，也不改写 `archive_root` 录播目录；若已有本地录播、仅因网络闪断产生中间缺口，请使用下方的 `replay_rescue` 断流补救机制按原声波形对齐补缺。

## 本地录播目录与断流补救

开始发现候选前，先核对 `profiles/<id>/profile.json` 中的直播间号，以及 `profiles/<id>/manual_lane.json` 中媒体主机可读的 `archive_root`。按[录像目录说明](../../profiles/SETUP.md#4-录像放在哪)在 `<archive_root>/<直播间号>/<YYYY-MM-DD>/` 下放入录制完成的 `.flv` 或 `.mp4`，同名 `.xml` 弹幕文件与视频放在同一目录。

- **录制层参考配置**：录播姬容器编排、事件适配器与健康巡检示例见 [ops/recording/README.md](../../ops/recording/README.md)（`ops/recording/bililive_recorder_adapter.py`、`ops/recording/record_health_audit.py`），使用时将房间号与挂载路径替换为自己的部署目录。
- **未发现录像**：先核对日期子目录、房间号与运行用户的读取权限。若最后一段文件仍在写入，`discover` 会将其标记为 `RECORDING_MAY_BE_IN_PROGRESS` 留待下一轮处理。
- **弹幕缺失或仅有文件头**：保留原始 `.xml`，流水线仍会结合画面聊天区本地 OCR 与语音识别继续处理，详见[字幕与画面](40-subtitle-text.md)。
- **录像断流或缺口补救**：针对本地跟播录制中途闪断产生的缺口（不同于上方无本地录播时用 `scripts/fetch_replay.py` 直接截取历史回放），配置 `manual_lane.json` 的 `replay_rescue` 后可在下播稳定后拼接备用录制副本或拉取当场公开直播回放补齐缺口，操作方式见[官方录播补救](../../.agent/skills/official-replay-rescue/SKILL.md)。
- **控制端与媒体主机分离**：分别确认 `archive_root`（媒体主机）与 `danmaku_host` / `danmaku_root`（控制端拉取弹幕用）指向同一批源文件。

## 运行时媒体生命周期 GC

需要续跑、重剪或同稿修订的任务应保留原始录像、弹幕与任务目录。确认无在途任务且已有可靠备份后，可使用随仓的生命周期回收工具按以下四步执行（Linux 与 macOS 均可用，默认仅做只读计划校验，不直接删文件）：

1. **准备最小策略文件** `<AUTOSLICE_BASE>/runtime-gc.json`（保留期与受保护目录按需调整）：

   ```json
   {
     "schema_version": "autoslice-runtime-gc.v1",
     "preserve": [],
     "retention_days": { "staging": 3, "scratch": 7, "tasks": 30 }
   }
   ```

2. **只读演练（默认 Dry Run 并导出计划，可选记录历史）**：显式传入运行目录 `--base`（或设置 `AUTOSLICE_DEFAULT_BASE`）检查回收计划，加上 `--record-history` 可将本次观测写入历史账本：

   ```bash
   .venv/bin/python scripts/runtime_gc.py --base /path/to/autoslice-runtime --json /tmp/gc-plan.json --record-history
   ```

3. **确认计划后按审批计划正式回收**：

   ```bash
   .venv/bin/python scripts/runtime_gc.py --apply-plan /tmp/gc-plan.json
   ```

4. **查看可读报告或历史趋势**（纯只读，不修改磁盘）：

   ```bash
   .venv/bin/python scripts/runtime_gc.py --base /path/to/autoslice-runtime --report
   .venv/bin/python scripts/runtime_gc.py --base /path/to/autoslice-runtime --show-history
   ```

- **版本目录退役工具（仅限 Linux systemd 多版本部署）**：`scripts/retire_versions.py` 用于清理带 `versions/` 与 `/etc/systemd/system` 的服务器多版本发布树；单机 git 检出运行无需调用。
- **定时调度单元模板**：位于 `config/runtime-gc/`，启用前请核对环境变量与保留期策略。
