# 从 B 站历史回放取一段 1080p 素材

拿到获准使用的横屏回放链接，先在要切的位置取一段带声音的样片。脚本按分 P 查 CID（该分段的标识），优先取平台提供的 1920×1080 视频轨，必要时尝试更高分辨率。每条回放匿名可用的清晰度不同。此命令只取历史回放，不接管直播录制或录播补缺。

## 先取样，再扩大时间窗

在公开仓库根目录运行。使用 Python 3.11+ 的虚拟环境，确保 `ffmpeg`、`ffprobe` 在 PATH 里。回放工具额外需要同一环境里的 yt-dlp Python 包。

```bash
.venv/bin/python -m pip install -U yt-dlp
# 将 REPLAY_URL 设为用户提供的完整 https://www.bilibili.com/video/…/?p=… 链接
.venv/bin/python -I scripts/fetch_replay.py "$REPLAY_URL" --start 600 --out replay-sample
```

示例从该分 P 的 10 分钟处取 12 秒。把 `--start` 换成目标在**该分 P 内**的秒数，默认从零开始。单 P 也可直接传 BV 号。多 P 需要链接里的 `?p=` 或已核实的 `--cid`，两者都有时必须相符。脚本查不到分 P 对应关系就停止，不能猜第一个。短链接先解析为正式回放链接。分享链接的附加参数不决定截取时间。

成功后检查 `replay-sample/first.jpg` 的内容和 `replay-sample/replay.mp4` 的声音、画面及时间位置。确认选段后，按预算取含前后语境和剪辑余量的区间。下面把 10 分钟处前后各留 30 秒。每次使用新目录，原始素材保留不动。

```bash
.venv/bin/python -I scripts/fetch_replay.py "$REPLAY_URL" --start 570 --duration 60 --out replay-input
ffprobe -v error -show_streams -show_format -of json replay-input/replay.mp4
```

- `source.json` 记录 BV、分 P、CID、请求起点 `start_s`、时长、候选轨和尝试结果。`source` 是分轨实测，`input` 是无缩放、无补帧合并后的剪辑输入。脚本用 ffprobe 检查尺寸、编码、帧率和时间，用 FFmpeg 完整解码音视频并抽帧。关键帧和音频包可能让末尾多出少量内容，剪辑以实际画面和声音核对边界。
- 保留原弹幕和时间戳。若弹幕也以该分 P 开头为零点，局部秒数等于原秒数减 `start_s`。例如原 600 秒的弹幕在第二段落到 30 秒。直播墙钟或跨 P 记录先核对共同事件，有删节时分段对齐。
- 按实际传输安排预算，包括重试和定位开销。可累加各次尝试的 `media_bytes_read` 估计 FFmpeg 读取的媒体字节，缺字段表示未知。网络总量以实际流量计量为准。脚本不设流量硬上限。不要按整场文件大小排除高清轨。
- 交付时分别列出平台视频轨、剪辑输入和烧录成片的尺寸、帧率、耗用流量，并对照原片与成片同一时刻的截图。平台轨的尺寸不能证明主播原始推流的尺寸。放大低清素材也不能证明拿到了高清源。

## 取不到时怎么判断

命令以空用户目录运行，不读取下载器配置、缓存、浏览器登录态或其他机器的凭据。它直接按 BV 和 CID 调用 yt-dlp 的 B 站播放信息接口，无需先打开播放页。对视频和音频分别尝试平台返回的首选地址（`address=0`）、该轨备用地址，再换其他合适的轨。不要把签名链接、浏览器数据或完整调试日志贴进报告。

- 网页报错、查不到分 P、取轨失败、缺音轨或解码失败都不能推出该回放只有低清。检查 `source.json` 的 `attempts` 和命令退出信息。yt-dlp 的内部接口 `BiliBiliIE._download_playinfo` 可能变化。遇到版本问题可先更新，再用下列独立命令查看匿名轨道。格式编号按本次输出选，不跨回放硬编码。

  ```bash
  .venv/bin/python -I -m yt_dlp --ignore-config --no-cache-dir --no-cookies --no-cookies-from-browser --no-playlist -F "$REPLAY_URL"
  ```

- 如果匿名轨道列表确实只给出较低分辨率，记录本次可见上限。允许换素材时再找同频道符合条件的片段。低清输入可用于功能测试，说明受限原因，高清验收留空。
- 固定旧片回归沿用指定文件、时间窗和散列，按原画质报告。任何新下载都不能替换这份输入。
