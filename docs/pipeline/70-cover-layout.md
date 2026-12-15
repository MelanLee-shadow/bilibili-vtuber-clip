# 构图与联动素材

本页补充[封面](70-cover.md)的构图样板轮换、画面界面清理与多人联动嘉宾素材准备。

## 1. 构图样板与轮换

- 频道构图样板定义在 `assets/<id>/cover_layout_templates.json`，配色与描边轮换定义在 `assets/<id>/cover_style_rotation.json`。
- 取景时先保住人物头顶与下巴完整，再尽量裁掉直播间礼物横条、进度条和聊天框。裁不掉的界面原样保留，不自动局部打码。只有竖屏两侧补齐、联动分屏嘉宾格底板和边缘延展使用构图虚化。
- 发布前，`src/autoslice/lane_publish/cover_rotation.py` 会比对同一频道最近已登记稿件的版式家族，避免相邻稿件连续使用完全雷同的构图。

## 2. 多人联动构图与嘉宾素材包

当切片包含已核实的连麦嘉宾、而主播直播画面中未同框显示对方形象时，流水线可从 `<work_root>/assets/people`（或 `AUTOSLICE_PEOPLE_DIR`）读取公开立绘或头像素材，优先尝试等宽分屏（`panels-top` / `panels-bottom` / `panels-diagonal`），其次尝试两侧立绘（`collab-bodies-*`）或游戏底帧圆头像（`collab-portraits` / `collab-stacked`）。

使用随仓工具可按公开成员名册抓取并核验嘉宾形象素材：

```bash
.venv/bin/python scripts/fetch_person_assets.py --help
```

素材登记清单位于 `assets/manual_lane/person_assets.v1.json`，下载的图片保存在工作目录外，不写入 Git 仓库。未准备嘉宾素材包时，流水线会自动选用基于本片真实截帧的可用构图。
