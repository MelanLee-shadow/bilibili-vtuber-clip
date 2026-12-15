# 模型与并发

流水线各步骤的默认模型、推理档位、超时预算与回退规则保存在一处真值基准表 `assets/manual_lane/lane_rules.json` 中；接入自有网关或中转服务时，不要手改 `lane_rules.json`，而是从 `config/models.example.json` 复制创建本地 `config/models.json`（已加入 `.gitignore`，不含密钥，`rsync` 同步仓库时自动带到媒体主机）统一覆盖各槽位模型。凭据文件保存在媒体主机的 `<autoslice_base>/` 目录下（详见[服务与凭据说明](../credentials.md)）。

首次配置或更换网关时，按[搭建指南第 2.5 节](../../profiles/SETUP.md)由配置 Agent 先列出可用模型，实测文字、看图和复听，再向用户确认模型分配。示例配置中的模型名仅作演示，直接复制会覆盖下文的默认选择：

```bash
# 1. 列出模型，实测当前配置的文字、看图和复听能力（可能计费）
.venv/bin/python scripts/probe_models.py --env-file <autoslice_base>/cpa.env --probe

# 2. 按确认结果复测，三项通过才写入 config/models.json
.venv/bin/python scripts/probe_models.py --env-file <autoslice_base>/cpa.env \
  --text-model <文字主推理模型> --vision-model <看图模型> --listening-model <音频复听模型> \
  --listening-probe-model <轻量探针模型或""> --write --probe
```

## 1. 角色分工

- **文字与视觉判断（`text_model` / `vision_model`，凭据 `cpa.env`）**：负责选片评估、边界判定、三遍字幕代理、代词定案、标题与封面写手/判官、缩略图盲读及第 9 步成片复审。优先读取 `config/models.json` 的 `text_model` 与 `vision_model`，未创建该文件时沿用 `lane_rules.json` 中 `cpa.model` 与 `cpa.vision_model`（各细分用途在 `effort.purposes` 单独设定推理档位）。
- **局部盲听（`listening_model`）**。字幕代理按需取最长 30 秒的共享块，疑点复审还可扩大听音范围。默认由 `gpt-6.3-astra`（低推理档）通过 `/v1/responses` 的 `input_audio` 听原声，不向它展示待选写法。听写只作证据，由 `gpt-6.2-sol` 对照识别稿、弹幕和上下文定字。
- **兼容与重试**。显式选择 Gemini 或 Gemma 系列时，网关改用 `/v1beta/models/<model>:generateContent` 内联音频。运行时若已启用 `agy` 且支持所选模型，会先试该客户端，再按需回到网关。默认 Astra 不应答时会用同一模型重试，等待期满仍无结果会标记听音缺失。
- **故障探针（`listening_probe_model`）**。复听首次失败时先给原模型发一条短文本。若网关拒绝，再用 `gpt-6.1-terra` 交叉检查，帮助区分单模型与网关故障。填 `""` 可关闭这次交叉检查。探针不提供听写证据。
- **整片辅助识别（可选 `mai.env` / `moss.env`）**：在两家公开语音识别服务（必剪、剪映）底稿之外提供多路转写与说话人分簇线索；未配置对应 `.env` 时自动标为不可用，单人与常规切片照常运行。

## 2. 并发分级与繁忙回退

- **三类并发闸（`parallel.py`）**：请求按通道性质自动分为三类——按量计费接口不设固定并发上限，仅在遇到上游 `429` / `5xx` 时按 `Retry-After` 退避；订阅池通道从配置的起步并发（`concurrency.cpa.start`）自适应升降档；公开语音识别服务与公开百科检索等公开接口严格限速排队，防止触发站点风控。
- **繁忙共享窗口与同档回退（`step_io.py`、`fallback_model` / `fallback_models`）**：`config/models.json` 默认将 `fallback_model` 设为空串 `""`、`fallback_models` 设为空表 `{}`，主模型额度耗尽或上游持续返回繁忙错误时，主机在共享窗口内合并探测次数并原地挂起等待恢复，不自动升级到更昂贵的模型；若在 `config/models.json` 或 `lane_rules.json` 显式登记了同档或更低成本备用模型映射，则仅在登记范围内切换。路由记录使用按片加盐摘要，不写入原始密钥或账号标识。
