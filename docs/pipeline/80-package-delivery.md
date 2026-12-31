# 打包与交付

第 8 步（`stage_package.py`）把定稿视频、烧录字幕、封面、标题、简介与标签组装为可独立核验的审片包（`pkg/`），第 9 步对整包材料做一次隔离复审并在无遗留硬疑点时封存。

## 1. 成片包结构与离线审计

第 8 步运行 `package_guards.py`、`src/autoslice/manual_lane/fmr_witness_reuse.py` 与 `scripts/finished_media_review.py`，在本地完成最终 MP4 的横屏分辨率、音视频流解码完整性、16kHz PCM 波形与片头/分段偏移对齐、已绑定上游识别底稿与成片字幕时间轴对应、有声区间字幕覆盖、禁止内部占位词外泄、封面与标题字面一致性以及成员文件 SHA-256 核验（正常生产与重打包无需重复发起整片联网语音识别）。你也可以对任意导出的审片包单独运行审计命令：

```bash
.venv/bin/python scripts/audit_review_package.py --help
.venv/bin/python scripts/finished_media_review.py --help
```

第 9 步复审若发现可由明确上下文修正的字词误差，会回写源文件并自动重跑烧录与打包；若发现标题或封面事实归属硬伤，会退回第 6 步成对重写一次；若仍存在影响句意的异音硬疑点，经 `wide_held.py` 单轮宽窗补听仍无法确定时，会在 `pkg/REVIEW.md` 中列出暂扣句并停止封存，交由使用者按[疑点复核](41-semantic-repair.md)处理。若审片包结构性校验未通过会进入 `REVIEW_STRUCTURAL_HOLD` 拦截放行；仅在旧版未附复审文档但结构完整时标记为 `LEGACY_REVIEW_MISSING_STRUCTURAL_INTACT`。外部手工成品接入上传门的方式见[成品审查接口](85-finished-media-review.md)。

## 资产写入先查绑定面

维护频道人设台账（`persona_facts.v1.json`）并准备将其投影回 `assets/<id>/persona.md` 时，使用 `scripts/promote_persona_projection.py` 先在只读模式下核对目标 SHA 与当前在途候选清单（`persona-inflight-inventory.v1`）：

```bash
.venv/bin/python scripts/promote_persona_projection.py --help
```

确认无绑定冲突后再加 `--apply` 落盘，并按 `profiles/SETUP.md` 将更新后的仓库资产同步到媒体主机。每次修改 `profiles/<id>/profile.json` 后，运行 `.venv/bin/python scripts/archive_channel_profile.py profiles/<id>/profile.json` 更新清单历史记录。
