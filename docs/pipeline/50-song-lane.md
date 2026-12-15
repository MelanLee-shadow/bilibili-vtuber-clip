# 歌切专线

日常自动发现（`discover`）在扫描整场录播时，会将识别出的歌曲演唱区间记录在 `recall.json`（类别为 `song`），与谈话切片分开记账。公开版默认暂停自动歌切生产，日常自动轮次（`auto`）只推进谈话与互动切片，避免误切受版权保护或未对轴的曲目。

需要手动为完整现场演唱片段对齐时间轴歌词字幕时，可按[歌词时间轴对齐指引](../../.agent/skills/song-lyrics-timeline-aligner/SKILL.md)准备经核实的参考 LRC 歌词与完整源录播片段，并使用随仓对齐脚本拟合偏移与校验字幕：

```bash
.venv/bin/python .agent/skills/song-lyrics-timeline-aligner/scripts/align_timed_lyrics.py --help
```

- **歌词与边界**：以完整一首现场演唱为单位截取边界，歌词正文严格采用核实过的参考歌词与同源识别锚点偏移对齐，不经过谈话字幕的口语改写或词表替换链。
- **包装与审核**：生成并校验 SRT/ASS 后精确重编码烧录，按频道规范设置歌切标题与封面，经[打包校验](80-package-delivery.md)人工确认后再决定是否发布。
