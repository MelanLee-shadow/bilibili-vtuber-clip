# 服务与凭据：配置、费用和验证边界

配置检查、CLI `--help` 和隔离单元测试不需要服务凭据。
真实制作、录制、救援和发布各有不同依赖，不必为了生成审阅包先准备上传账号。
所有 cookie、key、授权文档和声纹都应保存在仓库外，不能提交或打印到诊断报告。

**流水线入口（`scripts/manual_lane.py`）**：
- **单机本地模式（默认，`remote_host: "local"`）**：无需 SSH 或 `sudo`，可直接通过环境变量（`GEMINI_API_KEY` 或 `CPA_BASE_URL`+`CPA_API_KEY`）或当前用户私有的 `0600` 凭据文件 `<autoslice_base>/cpa.env`（文件内亦支持单独填写 `OPENAI_API_KEY`，以及可选的 `mai.env`、`moss.env`）运行；`*.env` 文件若存在则强制校验权限与父目录安全，不允许放宽。
- **可选双机部署**：控制端不读 `.env` 也不接触密钥；各步通过 SSH 在媒体主机读取 `<autoslice_base>/cpa.env`、`mai.env`、`moss.env`（支持指向当前用户或 root 私有 `0600` 常规文件的软链）。

开跑前运行 `.venv/bin/python scripts/manual_lane.py preflight`，它会在本地（或双机媒体主机）逐项检查各步要读的文件、模型配置和凭据是否在位。

若在本地单独运行独立探测脚本或爬虫工具，`.env` 只是模板，不会自动加载，需在当前 shell 显式导出：

```bash
set -a
source .env
set +a
```

## 模型一处真值与 `config/models.json` 多协议适配

流水线所有步骤的模型名统一由 `src/autoslice/manual_lane/lane_rules.py` 与 `provider_failure_class.py` 一处读取：
默认基准在 `assets/manual_lane/lane_rules.json`，按自己的官方 API 或兼容网关自定义模型名只需创建 **`config/models.json`**
（从 `config/models.example.json` 复制，已加入 `.gitignore`，不含任何密钥；单机模式就地生效，双机部署随仓库同步到媒体主机）。

首次配置时，请让配置 Agent 按 [`profiles/SETUP.md`](../profiles/SETUP.md) 第 2.5 节先自动探测接口再向你确认模型分配：

```bash
# 列出可用模型并实测文字、看图和局部复听（会联网，可能计费；环境变量已有凭据时可省略 --env-file）
.venv/bin/python scripts/probe_models.py --probe

# 复测用户选定的模型，三项通过才写入 config/models.json
.venv/bin/python scripts/probe_models.py \
  --text-model <文字模型> --vision-model <看图模型> --listening-model <音频复听模型> \
  --listening-probe-model <轻量探针模型或""> --write --probe
```

| `config/models.json` 字段 | 作用与支持协议 |
|---|---|
| `text_model` | 选片边界、三路字幕代理、代词定案、标题封面文案与片末复审共用（支持标准 OpenAI `/v1/chat/completions`、官方 Gemini `/v1beta` 与 CPA `/v1/responses`） |
| `vision_model` | 画面布局初筛、字幕代理看帧与封面选帧/缩略图判读共用（支持 OpenAI `image_url`、Gemini `inline_data` 与 `/v1/responses` `input_image`） |
| `listening_model` | 盲听原声只提供听写证据：Gemini/Gemma 模型走官方 `/v1beta/models/<model>:generateContent`（官方域名用 `x-goog-api-key` 请求头），OpenAI 音频模型（如 `gpt-4o-audio-preview`）走 `/v1/chat/completions` `input_audio`，默认 `gpt-6.3-astra` 走 `/v1/responses` `input_audio` |
| `listening_probe_model` | 运行时若接口拒绝复听模型的短文本探测，再用此模型交叉检查。默认 `gpt-6.1-terra`，填 `""` 关闭交叉检查 |
| `fallback_model` / `fallback_models` | 主模型额度耗尽或拒绝时的可选回退模型映射；默认留空 `""`（不自动换更贵模型，改为原地挂起待恢复续跑） |

`--list` 只查询模型列表。`--probe` 直接测试接口，向复听模型发送一秒合成音，核对返回的 JSON 及用量记录中的音频消耗（`probes.listening.audio_check`）。它不测试 `agy` 或故障探针，也不评估听写准确率。

保留必要的请求状态与模型标识，日志中不要包含 API key。服务不支持某个模型时应通过 `config/models.json` 修正并重新跑
`scripts/probe_models.py --probe` 验证，不能把错误响应当成有效模型回答。

## 官方 API、网关与可选音频凭据

凭据支持四种组合（写入 `<autoslice_base>/cpa.env` 或在单机模式导出为环境变量）：

```bash
# 方式 A：纯官方 Gemini API（默认直连 https://generativelanguage.googleapis.com/v1beta，使用 x-goog-api-key）
GEMINI_API_KEY=your-gemini-key

# 方式 B：标准 OpenAI 官方或兼容 API（写入 cpa.env 时可仅填 OPENAI_API_KEY；走环境变量时使用 CPA_BASE_URL + CPA_API_KEY）
CPA_BASE_URL=https://api.openai.com/v1
CPA_API_KEY=your-openai-key
# 或在 cpa.env / 独立脚本中：OPENAI_API_KEY=your-openai-key（可选 OPENAI_BASE_URL）

# 方式 C：混合模式（OpenAI 文字/看图 + 官方 Gemini 音频复听）
CPA_BASE_URL=https://api.openai.com/v1
CPA_API_KEY=your-openai-key
GEMINI_API_KEY=your-gemini-key

# 方式 D：统一兼容网关（如 CLIProxyAPI）
CPA_BASE_URL=https://your-gateway-host/v1
CPA_API_KEY=your-gateway-key
```

普通谈话切片以两家公开语音识别服务（必剪、剪映）出底稿、再由文字主模型对照语境校对为主线，只有拿不准的局部疑点才切音频复听：

| 可选组件 | 配置位置 | 验证边界 |
|---|---|---|
| `agy` CLI（可选） | 媒体主机安装并登录 `agy`，或设置 `MANUAL_LANE_AGY_BIN` | 仅在启用且支持所选模型时优先尝试，不可用时回到 `cpa.env` 网关 |
| `MAI` / `MOSS`（可选） | `<autoslice_base>/mai.env`、`<autoslice_base>/moss.env` | 用于外人声初筛后的整片旁证与局部同窗识别；未配置时自动跳过，不阻塞做片 |
| 歌词对轴（歌切可选） | `.agent/skills/song-lyrics-timeline-aligner/scripts/align_timed_lyrics.py` | 以脚本 `--help` 和歌切步骤说明为准，不沿用普通谈话的配置推断 |

缺少局部听音能力时相应质量门会按规则挂起或暂扣，不能为了出片跳过证据要求。

## 可选的网关质量反馈

主机未配置反馈时默认关闭。只设置 `CPA_QUALITY_SPOOL` 会把模型名、耗时、用量、音频检查结果和脱敏的请求标识等写到指定的本地文件。反馈不含原始音频、转写、提示词或密钥。只有同时配置 `CPA_QUALITY_FEEDBACK_URL` 和 `CPA_QUALITY_FEEDBACK_TOKEN` 才会向指定服务发送反馈。请把反馈文件和凭据留在仓库外。实际复听仍需向所选模型服务发送音频。

## 录制登录

BililiveRecorder 的 B 站登录在录播姬自己的部署中管理，见
[录制说明](../ops/recording/README.md)。不要把录制登录态、创作中心 cookie 和
上传工具 cookie 混用或写进仓库。请求的画质也不保证等于实际录到的画质。

## biliup 与创作中心登录态：只在发布或同 BV 修订时需要

使用 `biliup login` 生成登录态 JSON，保存在仓库外。该文件里的 `cookie_info.cookies`
同时携带上传与创作中心维护所需的 `SESSDATA`、`bili_jct` 等字段（以下省略号仅为结构示意，不是可用凭据）：

```json
{"cookie_info":{"cookies":[
  {"name":"SESSDATA","value":"…"},
  {"name":"bili_jct","value":"…"}
]}}
```

第 10 步发布入口 [`scripts/lane_publish.py`](../scripts/lane_publish.py) 从运行目录（`AUTOSLICE_BASE`）的
`lane_publish.json` 读取 `biliup` 可执行文件与这份 cookie 的位置：

```json
{"biliup_bin": "/absolute/path/to/biliup", "biliup_cookies": "/absolute/path/outside/the/repo/cookies.json"}
```

首发投递、同 BV 换源修复、更换封面、更新线上标题/标签以及加入合集都统一通过 `scripts/lane_publish.py` 使用这一份配置。
准备好成片包清单后，可先运行只读配额与门禁预检核对状态，不触发实际上传：

```bash
.venv/bin/python scripts/lane_publish.py --help
.venv/bin/python scripts/lane_publish.py quota --manifest /path/to/authorized-upload-manifest.json
```

发布还需要将频道 `profile.json` 里的合集路由（`season_routes`）替换为自己账号的真实合集 ID；
公共示例频道的合集 ID 不可用于其他账号。出版登记与投递账本由 `lane_publish.py` 在运行目录自动维护，无需手填。
登录与续期涉及网络和账号状态变化，不属于离线单元测试。
**不要直接裸调 `biliup` 投稿，实际发布统一通过 `scripts/lane_publish.py`**：它先审计封存包并记账再投递，
中断后重跑同一条命令会从已记录的账本状态接着核对，不会重复投出第二条稿件。

## 官方回放获取：可选方式

公开历史回放可优先使用随仓的 `scripts/fetch_replay.py` 按分 P 匿名校验并截取源区间（见 [`docs/replay-quality.md`](replay-quality.md)）；
若另行使用 BBDown，先读 [official-replay-rescue skill](../.agent/skills/official-replay-rescue/SKILL.md)。
不同工具的 JSON、Netscape cookie 文件和单行 Cookie 字符串不能直接互换。
避免把完整 cookie 放进命令行参数，以免被进程列表记录。
真实下载还需相应源权限、磁盘空间和核验计划，不能用登录成功替代这些前提。
