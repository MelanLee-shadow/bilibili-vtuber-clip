# 字幕回归测试

修改字幕规范化、专名匹配、说话人归属或提示词模板后，先在不加载外部凭据、不设置 `AUTOSLICE_PROFILE` 的离线环境下运行单元测试，确认既有边界没有回退。

```bash
unset AUTOSLICE_PROFILE
.venv/bin/python -m pytest -q tests/manual_lane
```

新增或修改某个频道档案（`<id>`）的专名表、误听对照与字幕样式后，单独运行频道中立性与配置校验测试：

```bash
AUTOSLICE_PROFILE=<id> .venv/bin/python scripts/validate_channel_profile.py --profile <id> --config-only
AUTOSLICE_PROFILE=<id> .venv/bin/python -m pytest -q tests/manual_lane/test_channel_neutral.py
```

测试使用仓库自带的合成夹具与隔离临时目录，不访问线上接口，也不读取真实账号凭据。把实际遇到过的典型误听与排版边界沉淀为合成回归用例，可避免同类错误在后续改动中复发。
