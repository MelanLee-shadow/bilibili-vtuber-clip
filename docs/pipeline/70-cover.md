# 封面

第 6 步在选定成对的[标题](60-title.md)与封面文案后，调用随仓自带的 `skills/title-cover/` 渲染工具（`render_cover.py`、`cover_blocks.py`、`face_zones.py`、`choose_cover.py`、`redraw_background.py`）生成 `1920x1080` 封面并通过缩略图盲读自检。

## 1. 版式、字体与护脸几何

- **线式巨字与多块分排**：1–2 行短句走线式大字（`giant`）；多拍对话或 3 行以上文案走多位置分块（`blocks`，2–4 块贴近对应说话人，无黑条遮罩），每块字号不低于 `120px`。
- **随仓开源字体轮换（`src/autoslice/cover_style_rotation.py`）**：默认在随仓分发的 `ResourceHanRoundedCN-Heavy.ttf`（资源圆体 Heavy）与 `SourceHanSansSC-Heavy.otf`（思源黑体 Heavy）之间按版式和近期记录轮换，生僻缺字回退 `ZCOOLKuaiLe-Regular.ttf`；也可在 `profiles/<id>/manual_lane.json` 的 `cover_font` 指定自定义字体。单独数字 `0` 自动做斜线区分，避免与字母 `O` 混淆。
- **竖屏舞台与护脸边界**：窄于 16:9 的直播源帧先由 `cover_stage.py` 置入横屏中央并以同帧模糊补齐两侧；`face_zones.py` 锁定人物眉眼鼻区域（脸框上部 `62%`）零遮挡，优先整脸不碰。
- **180px 缩略图盲读自检**：成图由 `cover_readback.py` 缩至手机信息流尺寸做无上下文抄字核对；若笔画粘连或误读，自动由 `cover_glyph_redraw.py` 切换第二字体或描边配方免费重绘，仍无法读清则换下一构图重试。

## 2. 画面路由与外部封面导入

流水线优先从本片真实直播截帧（配合可选频道表情素材）中挑选人物清晰、表情契合的免费候选；仅当免费截帧均不满足条件时，才按需调用生图模型制作前景或场景候选。已有人工设计好的成品封面时，可直接导入并续跑后续打包校验：

```bash
.venv/bin/python scripts/manual_lane.py import-cover --help
```

构图样板轮换与多人联动嘉宾立绘配置见[构图与联动素材](70-cover-layout.md)。
