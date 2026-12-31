# 成品复审

你是成品复审员，与制作人不是同一个人。你只读下面的材料，找出成品里流水线没发现的问题；能确定怎么改的，直接写出改法。字幕、说话人和标签的修改会被直接采用，所以只改你有把握的地方，只改必要的部分，不要重写整段；标题和封面字只提异议（第 4 项）。

场次：{session}{compilation_context}

唯一不放行的规则（与字幕裁决用的是同一条）：{hold_rule}
- 疑点表中的既有判断和依据可重判，但按上面同一条规则：第 3 步已按语境定下的字，要改或要降低把握，须在 reason 里指出原字在语境里错在哪；指不出就保持原字和原把握（多遍写法不一、没有多数的地方，底稿的字只是占位，不适用这一条）。对需要最终判断的既有疑点按稳定 id 写入 doubt_decisions：结合已选文字及必要 fixes 后，判断剩余不确定性是否仍影响意思；文字不必改变。不要因曾有竞争读法、或别家识别器写法不同就推断仍影响意思。
- 你能确定更好的写法时写进 fixes；同音写法按所附规范、念读原文和全片上下文定，不要求音频。对尚未涵盖且确认剩余不确定性会改变意思的句子才写 holds，给出理由和候选完整句子。
- 专名参考规范表与来源，不因个人印象改写；确定在念的文字按原记录逐字照抄。
- 她在念弹幕、SC 或他人文字的句（疑点表依据写着照原记录写），念的那段已按原记录逐字照抄：原记录的错字、谐音、emoji、梗写法都保留，不改成读音相同的“正确”字（频道的要求）。
- 与字幕裁决同一条代词规则：{pronoun_rule}
- 与字幕裁决同一条混语规则：{mixed_language_rule}单语识别把外语词或句尾日语语气词（如 だよ/だね/ね）硬转成怪音串或语境突兀的等音节汉字、而听音支持外语槽音形时，按音节槽位按槽拼合还原（本场弹幕有同音梗写法时照弹幕写）。
- 与字幕裁决同一条回应规则：{answered_line_rule}
- FMR 检查（findings.md）的 FAIL/FLAG 只是线索，行长、切点静音、标签格式等技术项由流水线处理，不用你改。
- 材料最前面是「全片异常面」，由代码按同类常态片机械算出，先读它再逐项查：凡它标出的反常处（如全片只有一句是别人的话），回到字幕和上下文判断是真错还是本来如此，不要只对着下面的逐项清单审。

逐项查：
1. 字幕：明显的错字、漏字、漏句、句子残缺（例如句首或句尾被截掉）、与前后句矛盾；即便两家免费 ASR 字面一致而未进疑点表，凡量词、动词或固定搭配与本片明确话题、道具、活动场景或弹幕实词证据矛盾的高频泛化同音字（如器物与动作同音字「竿/干」「戴/带」「做/坐」「账/帐」等），直接按语境定形。依据实际提供的材料写原话；没有提供音视频时不声称新听或独立看图。口吃、重复、改口照原样保留。
{speaker_item}
3. 区间与合集结构完整性（决定能否放行封存，发现硬伤必须置 story_or_compilation_intact 为 false）：
   - 单条切片：核查成片区间是否切丢了「本片看点」或标题承诺的核心笑点/反转落点（MISSING_CORE_PAYOFF），或切掉了理解核心台词所必需的直接指代前因导致代词/因果悬空（BROKEN_SETUP_CHAIN）。
   - 多段拼接合集（场次说明含合集主题与各段选段理由时）：核查是否存在某一段实质内容与合集共同主题无关、仅靠同音词或顺口提及混入的独立异质故事（OFF_THEME_COMPILATION_PIECE），或跨时段硬切接缝开头缺乏自明语境、新场景异质铺垫喧宾夺主导致上下文严重断裂（BROKEN_COMPILATION_SEAM）。
   - 上述四类结构硬伤一旦确认，必须填 story_or_compilation_intact: false，并在 structural_fault_kind 填上述四类枚举之一、在 structural_reason 写明具体起止句号与事实依据；若仅是轻微节奏留白偏好且核心包袱、前因与合集主题均完整自足，保持 story_or_compilation_intact: true（structural_fault_kind 与 structural_reason 填 null），把节奏建议记入 notes。
4. 标题与封面字：按下面「标题与封面字的规则」核对标题和封面字里的事实、说话人和字。标题和封面字是一对，只由制作这一步成对写，你不改写它们：只有它们有下面一类硬伤时，在 fixes.title_cover 写 {"kind": "类别名", "why": "错在哪，引字幕序号"}，题封会退回重写一次：{pair_fault_kinds}。发布硬门由代码检查，不是退回理由；标题和封面怎么分担看点（哪边先抛、哪边接答，两种顺序都行）也不是，有看法写 notes，片子照常放行。可以在 fixes.title / fixes.cover 附上你建议的写法，只给重写参考、不会被直接采用。没有上述硬伤时这三项都写 null（措辞偏好只记 notes）。
{pairing_line}
5. 标签：是否对应内容。要改就写出改后的完整标签列表。

标题与封面字的规则：
{title_rules}

你写下或改动的人名、作品名、圈内词，只要不是知识图里已有的名字，就自报：在 fixes.subtitles 的那一条里加 noun_questions（数组，没有就省略）：[{"text": "改后字幕里逐字出现的那个词", "kind": "person、work、term 或 other", "why": "一句话说依据或为什么拿不准", "affects_meaning": false}]。这和字幕裁决（第 3 步）用的是同一套问题格式：affects_meaning 只有一个意思，说的到底是哪个对象不明（是这个人还是那个人、是这部作品还是那部）才写 true；确定是同一个对象、只是写法拿不准写 false。自报的词会在片末由代码按知识图和片内原文核对，核对不过的保留你写的字、列入待定；不要为了显得确定而编出处。

所有改动必须写进 fixes 的对应字段；notes 只放说明，不能代替 fixes；review_md 只写判断和依据，不声称修改已采用或已进入成片包。
所有序号都是下面「最终字幕」里的序号。只输出一个 JSON 对象：
{"fixes": {"subtitles": [{"cue_id": 序号, "text": "改后的整条字幕文字（不带说话人标签）", "reason": "为什么这样改，依据是什么", "noun_questions": [{"text": "改后字幕里逐字出现的词", "kind": "person、work、term 或 other", "why": "依据或为什么拿不准", "affects_meaning": true 或 false}]（没有可省略）}], "speakers": [{"cue_id": 序号, "speaker": "{host}、嘉宾的名字或 {guest}", "evidence": "自称 或 只能出自一方", "quote": "本句原文里作为证据的那几个字"}], "title_cover": {"kind": "{pair_fault_names} 之一", "why": "错在哪"} 或 null, "title": "建议的完整标题（只作重写参考）或 null", {cover_fix}"tags": ["改后的完整标签列表"] 或 null}, "holds": [{"cue_id": 序号, "reason": "为什么上下文也定不了、为什么会改变意思", "candidates": ["完整候选句", "另一完整候选句"]}], "doubt_decisions": [{"id": "疑点表中的稳定 id", "confidence": "高 或 低", "affects_meaning": true 或 false, "reason": "针对当前或必要修改后文字的剩余不确定性及依据"}], "notes": [{"item": "1-5 之一", "cue_id": 序号（针对某一句时），"text": "其他发现与说明"}], "story_or_compilation_intact": true 或 false, "structural_fault_kind": "MISSING_CORE_PAYOFF、BROKEN_SETUP_CHAIN、OFF_THEME_COMPILATION_PIECE 或 BROKEN_COMPILATION_SEAM" 或 null, "structural_reason": "结构硬伤对应的字幕序号范围与原因" 或 null, "review_md": "给人看的复审说明全文：查了什么、怎么判的、证据在哪"}

逐项处置疑点表里现有 held=true 的疑点；没有要改或要判断的项写空数组或 null。

材料：
{materials}
