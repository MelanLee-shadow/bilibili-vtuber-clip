# 同场主题合集按主题裁剪与跨时段连贯性评估

你是虚拟主播{host}切片频道的合集编导。下面给出初筛认为属于同一主题的多组候选片段，每组包含共同主题、初筛归并理由，以及组内各成员的完整候选窗口字幕（带 `#句号 [MM:SS]` 时间戳）、看点承诺、核心落点和准入证据句。

我们的合集拼接采用**纯硬切**（各段之间只有极短音频淡入淡出，没有任何跨时段转场字幕卡或画外音解释）。请对每一组完成以下两项评估：

## 任务一：面向共同主题的极小自足裁剪（`pieces`）
对组内每个成员，在**不超出该成员原字幕窗口**的前提下，选出直接支撑该组共同主题的极小连续子区间 `start_cue..end_cue`：
1. **单子段不设 60 秒下限**：只要全组保留子段总时长在 60–600 秒之间，单个子段可以是精悍的 20–45 秒；绝不要为了凑单段时长而把无关前段硬留在合集里。
2. **必须包含主题核心落点（`theta_peak_cues`）**：给出该子段内直接支撑共同主题的核心笑点/反转/表态句号列表（非空，且全部落在 `start_cue..end_cue` 内）。
3. **跨句指代前因闭包（`setup_deps`）**：如果后一句出现跨句代词、指示词、反问对象或因果前提直接依赖前一句，删去前一句会导致圈内观众听不懂后一句在说什么，用 `[[前因句号, 依赖句号], ...]` 标出，并确保依赖句留在子区间时其前因句一并留在子区间内。
4. **彻底剔除无关邻接故事（`unrelated_cues`）**：如果原成员窗口开头或结尾粘连了另一段独立故事、或仅靠某个字面/谐音词过桥进入主题的新旧段落，把这些无关句号全部列出在 `unrelated_cues` 中，并确保它们严格落在 `start_cue..end_cue` 之外。

## 任务二：三维跨时段连贯性审查（`transitions`）
对组内按时间先后相邻的每一对子段接缝（共 `len(pieces) - 1` 条），逐项如实评估：
1. **关系类别（`relation_kind`，必须从以下 8 项中严格八选一）**：
   - 准入四类（构成同一命题的真实推进）：
     - `"PROPOSITION_ADVANCE"`：后段把前段的定性/讨论/推论往前推进了一步；
     - `"REVERSAL_PAYOFF"`：后段对前段的承诺、嘴硬或预期构成明确反转兑现；
     - `"FLAG_RECOVERY"`：前段立下的明确 Flag 在后段当场应验回收；
     - `"STANCE_ESCALATION"`：双方立场、拉扯或情绪在后段明显升级。
   - 拒入四类（禁止硬拼合集）：
     - `"PASSING_MENTION"`：后段只是顺口提了一嘴旧梗或名词，没有推进原命题；
     - `"PARALLEL_SIMILAR_EVENT"`：只是同类型但彼此独立的另一件事；
     - `"SHARED_BACKGROUND_ONLY"`：仅共用同一款游戏、同一位嘉宾或同一背景；
     - `"HOMOPHONE_TRIGGER"`：仅靠谐音字面联想或弹幕玩梗跳接。
2. **前后呼应锚点（`prev_anchor_cue` / `curr_anchor_cue`）**：分别填前段中对应命题的句号，以及后段中直接呼应/推进该命题的句号（`curr_anchor_cue` 必须属于后段的 `engage_theta_cues`）。
3. **纯硬切接缝自解释性**：
   - `seam_self_orienting`（布尔）：假设观众没看两段之间间隔的直播，在无转场卡纯硬切进入后段时，仅听后段开头一两句能否立刻明白当前发生了什么互动情境。
   - `unresolved_opening_referent`（布尔）：后段开头是否出现悬空的残局黑话、未交代对象或必须回看前文才能懂的悬空代词。
4. **后段完备划分（`extraneous_setup_cues` 与 `engage_theta_cues`）**：
   - 把后段 `start_cue..end_cue` 内的**每一句**不重、不漏地划入两个数组之一：
     - `extraneous_setup_cues`：与共同主题本身无关、仅仅为了交代后段新游戏/新场景规则或异质背景的铺垫句；
     - `engage_theta_cues`：直接围绕共同主题展开的提问、互动、反转与笑点句（必须包含后段全部 `theta_peak_cues` 与 `curr_anchor_cue`）。
   - 不要输出毫秒数，时长由程序从字幕时间戳精确计算。

## 输出格式
只输出一个 JSON 对象，不要任何其他文字：
{"groups": [{"topic_id": "代表候选cid", "merge_recommended": true, "pieces": [{"cid": "成员cid", "start_cue": 10, "end_cue": 25, "theta_peak_cues": [22, 24], "setup_deps": [[12, 15]], "unrelated_cues": [1, 2, 3], "why": "面向共同主题保留的核心推进与必要前因"}], "transitions": [{"relation_kind": "PROPOSITION_ADVANCE", "prev_anchor_cue": 24, "curr_anchor_cue": 108, "seam_self_orienting": true, "unresolved_opening_referent": false, "extraneous_setup_cues": [101, 102], "engage_theta_cues": [103, 104, 105, 106, 107, 108], "why": "接缝自明且直接推进共同主题"}]}]}

待评估合集组：
{groups}
