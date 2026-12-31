<p align="center">
  <img src="assets/lidousha/emote/hd/07_%E6%9D%8E%E8%B1%86%E6%B2%99_%E8%B4%A1%E4%B8%B8.png" width="280" alt="李豆沙表情包：贡丸">
  <br>
  欢迎关注侄女小李，<a href="https://space.bilibili.com/1703797642">关注李豆沙</a>谢谢喵
</p>

# bilibili-vtuber-clip — 全自动直播录播切片流水线

[![CI](https://github.com/MelanLee-shadow/bilibili-vtuber-clip/actions/workflows/ci.yml/badge.svg)](https://github.com/MelanLee-shadow/bilibili-vtuber-clip/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)

给它一场直播录播和弹幕，它能自动挑出有梗的谈话片段，校对字幕、起标题、做封面、烧录打包，并在你确认放行后投稿 B 站。示例频道 [李豆沙](https://space.bilibili.com/1703797642) 的日常谈话切片就是由这条流水线产出的。

> A Chinese-first VTuber clipping pipeline for Bilibili: from stream recording to packaged (and optional auto-published) clip.

> [!IMPORTANT]
> **不推荐人类手动配置本项目——请直接把整个仓库交给你的 AI agent 去配置。**
> 让它先读 [AGENTS.md](AGENTS.md) 和 [profiles/SETUP.md](profiles/SETUP.md)：它会先检查环境，再按模板主动向你提问并引导你提供频道资料和接口凭据，由 agent 完成配置并跑通。

## 核心特点

- **整场录播自动挑片**：自动扫整场识别稿和弹幕热度，挑出有头有尾的谈话片段；频道账号在弹幕里发“标记”的时间点必切。
- **三路校对定字幕，拿不准才复听**：不把原始语音识别直接硬烧成片，而是让三个模型对照弹幕、人设和圈内名字表逐句校对取多数票，有歧义时再单独截音频复听；多人连麦可结合声纹与跨直播间声音到达时间差区分说话人。
- **成对起题封 + 缩略图自检**：只看定稿字幕同时构思标题与封面短句；封面画好后自动缩成手机小图检查有没有压脸或字糊成团，看不清会自动换字体重画。
- **每日圈内新闻与热词自动爬虫**：每天自动从公开渠道抓取主播 B 站动态、圈内联动企划、虚拟主播团体名册（如 VirtuaReal、PSPLive）、当季新番新游与百科外号/CP，沉淀进频道知识图谱，避免语音识别把刚出的新番或新联动听歪；所有数据源均由 JSON 配置模块化驱动，换频道或换团体改配置文件即可。
- **默认防误发保护（`PUBLISH_PAUSED`）**：公开仓库与运行目录默认附带 `PUBLISH_PAUSED` 开关，流水线默认做到第 9 步封存成片包供你验看；只有你自己删掉开关后才会自动投稿，改片重做也只在同一条 B 站稿件上换源、不会重复新投。

完整设计思路、准确率评测与踩坑记录见 **[技术报告（`docs/report/REPORT.md`）](docs/report/REPORT.md)**。

## 快速开始

**单机即可开箱运行**：新频道默认采用单机本地模式（`remote_host: "local"`），无需 SSH、`sudo` 或 `rsync`；直接配置官方 Gemini API（`GEMINI_API_KEY`，走 `/v1beta`）、标准 OpenAI API（`OPENAI_API_KEY`，走 `/v1/chat/completions`）或任意兼容网关即可跑通全流程。

用 Claude Code、Codex 或 Antigravity 打开仓库，告诉 Agent **「我要切〈主播名或直播间链接〉，按 [AGENTS.md](AGENTS.md) 帮我配置并试切第一条片。」** Agent 会先查主播的公开动态、粉丝称呼、喜好和常见梗，给你看带出处的草稿。重名时再确认是哪位，录播目录、服务配置和授权按需询问。

<details>
<summary>给开发者：离线自检命令</summary>

本项目提供可复现的配置与验证流程：先跑离线检查，再接真实录像和外部服务。需 Python **3.11+**、`ffmpeg`/`ffprobe` 与中文字体（Linux 推荐 `fonts-noto-cjk`）；跑单测前不要设置 `AUTOSLICE_PROFILE`：

```bash
git clone --depth 1 https://github.com/MelanLee-shadow/bilibili-vtuber-clip.git
cd bilibili-vtuber-clip
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

.venv/bin/python scripts/validate_channel_profile.py --profile lidousha --config-only
.venv/bin/python scripts/manual_lane.py --help
.venv/bin/python -m pytest -q
```

配置好本地目录（`profiles/<id>/manual_lane.json`）与接口凭据后，再运行自检确认 `问题 0 处`（退出码 `0`）；在未填本地路径与凭据的裸克隆状态下运行会列出待配项并以退出码 `2` 结束，属于预期提示：

```bash
.venv/bin/python scripts/manual_lane.py preflight --on-media-host
```

</details>

## 流水线一览

```text
每日新闻/动态/团体名册/新番爬虫 → 频道知识图谱
                                    ↓
录播与弹幕 → 整场识别 → 候选挑片 → 边界、查重与剪辑
          → 两份识别稿打底 → 三路代理对照弹幕/人设/知识图投票定字幕
          → 拿不准的句子逐级截音频复听 → 说话人分色 → 烧录
          → 只读定稿字幕起标题与封面 → 缩略图自检 → 成片包 → 复审 → 投稿
```

模型档位与阈值集中在一处真值 [`assets/manual_lane/lane_rules.json`](assets/manual_lane/lane_rules.json)，接官方 Gemini / OpenAI API 或自有兼容网关时只需复制 [`config/models.example.json`](config/models.example.json) 为 `config/models.json`（让 Agent 运行 `scripts/probe_models.py --probe` 自动探测并向你确认即可）；具体操作见 [操作说明](docs/pipeline/manual-lane-supervision.md) 与 [`lane_publish.py`](scripts/lane_publish.py)。

## 内置扩展能力：圈内新闻爬虫与活字乱刷

- **圈内新闻与热词爬虫**：内置 [`crawl_news_events.py`](scripts/crawl_news_events.py)、[`crawl_timely_terms.py`](scripts/crawl_timely_terms.py)、[`crawl_streamer_registry.py`](scripts/crawl_streamer_registry.py) 与 [`crawl_community_names.py`](scripts/crawl_community_names.py)，自动从 B 站公开动态与搜索、团体官方名册、Bangumi/AniList 当季新番及百科页面收集近期圈内事件、新企划和同行外号并写入候选知识图谱。爬虫源全部通过频道资产目录下的 `*_sources*.json` 模块化配置，不写死单一主播。
- **活字乱刷（语音拼接）**：另附独立语音重组工具 [`huozi_luanshua.py`](scripts/huozi_luanshua.py)，可从主播历史录播中挑选长段连续原话拼出你想听的新句子，生成多组试听方案；用法与溯源规则见 [活字乱刷操作指引](.agent/skills/huozi-luanshua/SKILL.md)。

## 使用前须知

- **默认范围说明：** 歌切专线（`src/autoslice/manual_lane/song_day.py`）默认处于暂停状态，日常自动轮次默认只制作谈话与互动切片；已发布稿件若需命令行改标题，需配置 `lane_publish` 登录态后运行 `manual_lane.py retitle --published --on-media-host`（否则直接在 B 站创作中心修改）。单机运行时将 `manual_lane.json` 中的 `remote_host` 设为 `localhost` 或在子命令加上 `--on-media-host` 即可，离线多轨与说话人标注页见 [操作说明](docs/pipeline/manual-lane-supervision.md#3-离线可视化审片与标注页面)。
- **频道与运行限制：** 代码不写死主播身份，换主播只需要让 Agent 按 [profiles/README.md](profiles/README.md) 与 [频道资产同步说明](docs/channel-assets.md) 重建配置；识别、网关或 B 站接口报错时单条任务会原地停下，恢复后续跑即可。

## 进一步阅读、致谢与许可

开发或改动流水线前请读 [流水线索引](docs/pipeline/README.md) 与 [CONTRIBUTING.md](CONTRIBUTING.md)；磁盘生命周期回收见 [运行时媒体生命周期 GC](docs/pipeline/10-source-recording.md#运行时媒体生命周期-gc)；安全问题请按 [SECURITY.md](SECURITY.md) 私下反馈，社区规范见 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。

感谢本项目实际依赖的开源项目与社区研究：

- 录制与投稿：[BililiveRecorder](https://github.com/BililiveRecorder/BililiveRecorder)、[biliup](https://github.com/biliup/biliup)
- 公开语音识别服务协议研究：[bcut-asr](https://github.com/SocialSisterYi/bcut-asr)、[CapCap](https://github.com/notepower2k1/CapCap)
- 语音检测、声纹、识字与音视频处理：[Silero VAD](https://github.com/snakers4/silero-vad)、[3D-Speaker（CAM++）](https://github.com/modelscope/3D-Speaker)、[RapidOCR](https://github.com/RapidAI/RapidOCR)（PP-OCRv6）、[FFmpeg](https://ffmpeg.org/)
- 随仓开源字体（SIL OFL 1.1）：[资源圆体](https://github.com/CyanoHao/Resource-Han-Rounded)、[得意黑](https://github.com/atelier-anchor/smiley-sans)、站酷快乐体（ZCOOL KuaiLe）、[Noto Emoji](https://github.com/googlefonts/noto-emoji)（及可选封面字体 [思源黑体](https://github.com/adobe-fonts/source-han-sans)）

本项目**软件源码**采用 [Apache-2.0](LICENSE) 许可，再分发请保留 `LICENSE` 与 [NOTICE](NOTICE)（商业使用时注明本项目并附仓库链接是礼节性请求，不是额外许可条件）。

**示例素材版权与二创合规声明：**
- `assets/lidousha/` 下的主播表情包图像（`emote/`）、角色形象描述及示例频道素材归主播本人及相关权利人所有，仅作配置结构演示，**不在 Apache-2.0 开源授权范围内**；用于其他频道或再分发时请替换为你自己获权使用的素材。
- 为任何主播配置录播截取、自动切片与投稿前，请务必确认并遵守该主播及所属社团公开的二创/切片规约与平台规则（禁止切片或禁止上传录播的频道请勿抓源或开启投稿）；使用本项目生成的素材与发布内容由使用者自行负责。

## 友情链接

- [沙按钮](https://lu-91015.github.io/shadowlee.github.io/)
