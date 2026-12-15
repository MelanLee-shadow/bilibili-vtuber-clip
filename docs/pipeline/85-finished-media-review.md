# 成品审查接口（FMR）

`scripts/finished_media_review.py`（`src/autoslice/finished_media_review/`）提供上传兼容接口，用于把流水线第 8–9 步或外部手工剪辑好的成片包统一封装为可交给 `scripts/lane_publish.py` 校验与发布的标准包结构。

## 基本流程与约束

```bash
.venv/bin/python scripts/finished_media_review.py --help
```

1. `init`：根据成员清单（视频、字幕、封面、标题、简介、标签）初始化包目录，通过硬链接绑定原始文件字节，不篡改媒体内容。
2. `check`：执行机械完整性检查（音视频流解码、分辨率、字幕格式、本地 PCM 波形与上游底稿时间轴核验或外部成品单路语音识别兜底、哈希与提名信息），写出 `evidence/` 与 `findings.md`（真实时间错位或音轨损坏直接阻断；外部双识别服务均不可用时允许完成复审保留成品，但禁止自动投稿）。
3. `attest`：将独立复审人的自由文本报告（`REVIEW.md`）、结论（`PASS` / `FAIL`）与复审人标识写入绑定哈希的回执；复审人标识不得与制作人相同。
4. `status`：查看当前包的检查摘要。
5. `seal`：在回执为 `PASS` 时生成 `review_manifest.json` 与包审计 JSON（替换线上已有 BV 时传入 `--repair-authority`）。

本接口只负责结构完整性与独立复审回执绑定，不自动修改字幕或画面，也不直接授予上传权限；实际投稿准入见[发布与同 BV 修订](90-publish.md)。
