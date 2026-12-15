# 疑点复核与人设审核

当多份识别稿、复听结果、弹幕或专名表对同一句给出不同说法且可能影响句意时，流水线将其记入 `subs/doubts.json` 按证据链收敛，避免把猜测或内部诊断语烧进公开画面。

## 1. 疑点收敛与人工复听队列

- **语境与回应优先**：局部音频仍难辨清的口语含糊处，结合前后文以及正在回应的弹幕、SC 或搭档发言（`answer_context.py`）选择读音相容且通顺的写法；不影响句意的虚词或语气差异直接定稿放行，不在字幕上添加「（听不清）」等括号旁注。
- **影响句意的硬疑点暂扣（`HOLD`）**：若重听与全片语境都无法确定，且不同候选会改变否定方向、核心事实或人物指代，该句会标记为暂扣并在第 9 步写入 `pkg/REVIEW.md`。成片包仍会生成供审阅，但不会封存发布。
- **浏览器复听标注与导回**：遇到暂扣句时，如果是频道专名或固定梗未收录，可补充到 `assets/<id>/glossary.txt` 与 `proper_nouns.json` 后运行 `manual_lane.py redo --from subtitles`；如果需要人工听音确认，可导出本地复听网页并导回标注 JSON：

```bash
.venv/bin/python scripts/manual_lane.py listen-queue --task-dir "$TASK" --out "$TASK/listen-page"
.venv/bin/python scripts/manual_lane.py listen-import --task-dir "$TASK" --export reviewer_labels.json
```

导入通过哈希校验后，再次执行 `manual_lane.py run --task-dir "$TASK" --cid "$CID" --until 9` 即可解除暂扣并更新成片包。

## 终审字幕之后的人设事实审核

从多条已定稿切片中沉淀主播的新口癖、喜好或经历时，不要把单次抽取结果直接写进 `persona.md`。使用随仓的人设台账工具按「抽取提案 → 准备审核批次 → 记录审核决定 → 投影更新」四步操作：

```bash
.venv/bin/python scripts/extract_persona_facts.py --help
.venv/bin/python scripts/apply_persona_review.py prepare --help
.venv/bin/python scripts/apply_persona_review.py review --help
.venv/bin/python scripts/promote_persona_projection.py --help
```

`extract_persona_facts.py` 与 `apply_persona_review.py prepare` 只在独立目录生成绑定输入哈希的提案摘要 `review-summary.md` 与 `batch.json`；由频道负责人确认并经 `apply_persona_review.py review --apply` 记入只追加台账 `persona_facts.v1.json` 后，再按[资产写入先查绑定面](80-package-delivery.md#资产写入先查绑定面)通过 `promote_persona_projection.py` 更新 `assets/<id>/persona.md`。完整命令模板见[发布与人设维护指引](../../.agent/skills/bilive-autoslice-publish/SKILL.md#7-人设批量审核与投影计划)。
