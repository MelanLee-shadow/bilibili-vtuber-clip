# 模型与并发

流水线各步骤的默认模型、推理档位、超时预算与回退规则保存在一处真值基准表 `assets/manual_lane/lane_rules.json` 中；接入自有网关或中转服务时，不要手改 `lane_rules.json`，而是从 `config/models.example.json` 复制创建本地 `config/models.json`（已加入 `.gitignore`，不含密钥，`rsync` 同步仓库时自动带到媒体主机）统一覆盖各槽位模型。凭据文件保存在媒体主机的 `<autoslice_base>/` 目录下（详见[服务与凭据说明](../credentials.md)）。

首次配置或更换网关时，按[搭建指南第 2.5 节](../../profiles/SETUP.md)由配置 Agent 先实测探测网关暴露的模型与三路协议连通性，再向用户确认模型分配并落盘复测：

```bash
# 1. 探测网关可用模型并实测文字(/v1/responses)、看图、音频复听(/v1beta)连通性
.venv/bin/python scripts/probe_models.py --env-file <autoslice_base>/cpa.env --probe

# 2. 按确认结果写入 config/models.json 并复测
.venv/bin/python scripts/probe_models.py --env-file <autoslice_base>/cpa.env \
  --text-model <文字主推理模型> --vision-model <看图模型> --listening-model <音频复听模型> \
  --listening-probe-model <轻量探针模型或""> --write --probe
```

## 1. 角色分工

- **文字与视觉判断（`text_model` / `vision_model`，凭据 `cpa.env`）**：负责选片评估、边界判定、三遍字幕代理、代词定案、标题与封面写手/判官、缩略图盲读及第 9 步成片复审。优先读取 `config/models.json` 的 `text_model` 与 `vision_model`，未创建该文件时沿用 `lane_rules.json` 中 `cpa.model` 与 `cpa.vision_model`（各细分用途在 `effort.purposes` 单独设定推理档位）。
- **局部音频复听与探针（`listening_model` / `listening_probe_model`）**：第 3 步与第 9 步对分歧句做 30 秒音频块或宽窗补听时，读取 `config/models.json` 的 `listening_model`（未覆盖时走 `lane_rules.json` 的多模态音频模型配置，亦支持媒体主机已登录的 `agy` CLI）；首次复听报错时通过轻量文本探针 `listening_probe_model`（设为空串 `""` 可关闭）区分网关整体故障与单模型不可用。听音通道暂不可用时任务会安全挂起等待恢复，不会用纯文字猜测冒充听音证据。
- **整片辅助识别（可选 `mai.env` / `moss.env`）**：在两家公开语音识别服务（必剪、剪映）底稿之外提供多路转写与说话人分簇线索；未配置对应 `.env` 时自动标为不可用，单人与常规切片照常运行。

## 2. 并发分级与繁忙回退

- **三类并发闸（`parallel.py`）**：请求按通道性质自动分为三类——按量计费接口不设固定并发上限，仅在遇到上游 `429` / `5xx` 时按 `Retry-After` 退避；订阅池通道从配置的起步并发（`concurrency.cpa.start`）自适应升降档；公开语音识别服务与公开百科检索等公开接口严格限速排队，防止触发站点风控。
- **繁忙共享窗口与同档回退（`step_io.py`、`fallback_model` / `fallback_models`）**：`config/models.json` 默认将 `fallback_model` 设为空串 `""`、`fallback_models` 设为空表 `{}`，主模型额度耗尽或上游持续返回繁忙错误时，主机在共享窗口内合并探测次数并原地挂起等待恢复，不自动升级到更昂贵的模型；若在 `config/models.json` 或 `lane_rules.json` 显式登记了同档或更低成本备用模型映射，则仅在登记范围内切换。路由记录使用按片加盐摘要，不写入原始密钥或账号标识。
