# 字幕与画面

第 3 至第 5 步负责把切片原声、弹幕与画面文字整理成定稿字幕，区分说话人并烧录成横屏成片。

## 1. 双源识别、三路校对与本地识字

- **基础识别稿**：`scripts/free_asr_client.py` 调用两家公开语音识别服务（必剪、剪映）拉取带时间戳的识别稿作为底稿；配置了 `mai.env` 或 `moss.env` 时按需补充多路识别与分簇线索。
- **三遍代理投票定字**：`playbook_step3.py` 默认并行启动三路独立校对代理，结合频道 `persona.md`、`glossary.txt`、`proper_nouns.json`、当场弹幕/SC（`read_aloud_copy.py`）与句式骨架（`shared_skeleton.py`、`syllable_confusion.py`）取多数票，对分歧句按 30 秒共享音频块（`listen_obs.py`）与动态专名热词（`context_hotwords.py`）复听核实，经 `numeral_norm.py` 规范口语数字写法并由 `name_consistency.py` 统一全片专名写法。
- **念读弹幕与放大弹幕卡**：确认主播在念某条弹幕或 SC 时，字幕按观众原文抄写并独立成句；符合因果延迟（`manual_lane_channel.json` 可配 `read_aloud_min_delay_s`）的被回应留言会在烧录时同步渲染画面回应弹幕卡。
- **画面本地 OCR 优先**：提前在媒体主机运行 `scripts/setup_local_ocr.py` 准备好本地 RapidOCR 后，读取画面自带字幕、聊天框或横幅文字优先走本地识字，仅在需要理解动作表情或版面变化时调用视觉模型。

## 2. 说话人归属与分色烧录

- **四段式说话人判定**：单人杂谈默认主播样式；看视频场景比对画面自带字幕与人声，画面已有的原视频字幕不重复叠烧；多人连麦（含 `LIVE_CALLIN` 实时连麦场景）若能检索到搭档当天公开录播，由 `scripts/guest_recording_audio.py` 与 `scripts/arrival_speakers.py`（`arrival.py`）计算跨直播间声音到达时间差定人，无公开录播时结合可选声纹（`manual_lane.json` 的 `speaker_v8`，未配置则自动跳过）、分簇与上下文判定，并由 `presence.py` 过滤孤立短促误触发。
- **横屏烧录与嘉宾配色**：第 5 步（`step5_burn.py`）将窄于 16:9 的画面自动加高斯模糊衬底转为 `1920x1080` 横屏，默认使用随仓开源字体 `Resource Han Rounded CN Heavy`（84 号、6 描边）渲染。主播与默认嘉宾颜色在 `assets/<id>/subtitle_burn_style.json` 配置；已定名嘉宾优先读取 `assets/manual_lane/person_colours.v1.json`，未登记时由 `person_colour_auto.py` 自动选取高对比描边色并按 `cue_pill_spans` 生成多说话人名牌轨。
- **人工定稿导入**：已有外部校对好的 SRT 时，可通过 `.venv/bin/python scripts/manual_lane.py import-subtitles --help` 直接作为第 3 步输入导入。
