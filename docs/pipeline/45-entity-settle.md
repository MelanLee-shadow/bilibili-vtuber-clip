# 代词与专名定案

汉语口语中「他 / 她 / 它」同音，圈内主播名、作品名和联动外号也常被通用语音识别写成近音日常词。流水线在第 3 步收尾及第 9 步复审后通过确定性代码配合频道知识图统一收口。

## 1. 代词字形按指代对象定案

- `entity_settle.py` 读取整片字幕与场次背景，先判断每处第三人称代词具体指代哪位人物、动物、事物或开放群体，再由代码按频道人设、主播名册与已核实出处机械填入「他 / 她 / 它」（复数泛指群体或语境天然开放的复数代词保留原稿并记为 `open`，不误拦成片）。
- 指代对象明确但缺少可靠性别/类别依据，且字形差异会影响观众理解时，第 8 步会以 `ENTITY_UNSETTLED` 提醒补充人物资料或复核。

## 2. 专名一致性与近音把关

- **知识图与专名表**：频道专名存放在 `assets/<id>/proper_nouns.json`、`glossary.txt` 与知识图 `assets/<id>/knowledge/` 中。更新专名后运行以下命令刷新误听对照与知识图投影：

```bash
AUTOSLICE_PROFILE=<id> .venv/bin/python -m src.autoslice.manual_lane.mishearing
AUTOSLICE_PROFILE=<id> .venv/bin/python scripts/build_knowledge_graph.py project
```

- **近音门禁（`name_consistency.py`、`name_sound.py`）**：把识别稿中的词统一替换为词表专名时，代码会核对公开语音识别底稿在该处是否确实有声学相近的读音（或片内弹幕/画面已出现该词面），防止把主播原本说的普通日常词误改成专名。未确认的生词保持原字面，绝不打码遮蔽。
