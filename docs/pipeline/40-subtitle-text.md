# 40 字幕文本链

> **公开版使用提示**　本页也记录维护和历史流程。以下文件未随公开版提供，相关命令仅供参考。
> `apply_subtitle_text_overrides.py`、`speaker_label_page.py`、`game_context.py`、`operator_correction_policy.py`、`song_name_pin.py`、`subtitle_text_override_schema.py`

本文件是字幕文本步骤的**分步权威**。

礼物正名与有据概括的当前裁决口径见 [41 的当前裁决与编辑呈现](41-semantic-repair.md)。
编辑呈现使用独立原生回执，保存与恢复不会把它当成逐字声学结论；已确认片段必须保留。

## 本步要求

执行者先读本节：一条一行，括号里是编号，频道主原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 看图先用本地 OCR；只有版面变了才让模型标出视频区，弹幕区不读（U658）；OCR 读不出或要理解场景才交给模型。
2. 字幕三遍取多数，已实测胜过单遍（11-11；五遍不胜三遍），保留；降费靠减少每遍重复的复听和看帧（U606），不靠 root 代做。
3. 遇到念读他人文字，先查到原文再定字，并独占一条 cue。
4. 确定在念，就照原文逐字抄（含错字、emoji、梗的写法；只抄念到的部分，规范形的词仍写规范形）；接话说自己的话不算念；照念的同义写法、补了没念的虚词不算错，补了实词必须删（U644）。
5. 念读他人文字时漏查最严重：要念的可能是很久以前的某条 SC，这套查原文的机制必须保留（U295）。
6. 直播互动是语义的一部分，按语义对待。
7. 的、地、得和语气词不纠（U229）。
8. 写法（U136）：先听准发音、再懂语义、按词来写，不按音写，也不照抄识别字（U564）；画面里看得见的作品、人物（横幅、标题、表情包）看帧来认；作品名照本名，含别字也照（U317、U504）。
9. 计分与去重（U109）：读法计票以实测最接近真听者的方式为准，可扩样本；每个 key 限 3 美元，不开新 key，除非免费好用或很便宜。
10. 计分与去重时，语气词、笑声不写、不计。
11. 计分与去重时，孤立的单字能并则并，否则不出、不计。
12. 计分与去重时，相邻文字重叠，按时间坐标和跨边界的整段识别定重复几次；证据不足宁可重复，也不丢字。
13. 机械规则由脚本生成；烧录字幕只留一个渲染器；成品拒绝带 [名字] 前缀（H8）。
14. 说话人与烧录样式（2026-12-13 起，`step5_burn.py`、`subtitle_visual_ass.py`）：全频道统一用随仓开源圆体 **`Resource Han Rounded CN Heavy` 84pt**（`Outline=6`）；纯单人片用主播代表色烧 `burn/final.ass`，多人/有嘉宾片按 `speaker/persons.json` + `person_colours.v1.json` / `person_colour_auto.py` 染各嘉宾代表色（未定名用通用嘉宾色）并生成带纯 ASS 矢量圆角名牌与上推副轨的 `burn/final.burn.ass`（旧 `uniform_host` `Sapphire72` 仅留作第一代历史包审计兼容）。
15. 单人场默认主播代表色单轨；有他人声音必须分色；综合声纹、麦克风音质/音量/采样率、性格口癖、上下文、画面字幕以及从人工排查经验抽象出的强先验，按后验定人；句内换人按语境分；定不下就用通用嘉宾色。
16. 说话人能力必须泛化（换嘉宾、换会议都行，单场经验不通用，U54）：现行生产在工程上采用四段式分段函数（能搜到搭档当天公开录播时优先用 `arrival.py` 跨直播间到达时间差，看视频用画面字幕本地 OCR，零星误触发归回主播，无录播或纯音频场景用通用声纹、`MOSS`/`MAI` 多路投票与语境模块兜底）。
17. 频道主的标注当真值，属工程副线、不汇报；要学出能力，少让他再标；与物理证据冲突先查判据再请他复标；标注页用他认可的预填结构（U459）。
18. 副句（插话附和、自停半句，异口同声除外）与游戏/软件的简短提示（播报、倒数、You died、效果音）不出字幕；非李豆沙的人声（嘉宾、她放的视频/歌曲里的人）画面没有它自己的字幕就出嘉宾字幕，有则不出（频道的要求）；游戏里有内容的话照出，分不清的留着；画面读到而对不上的人声默认是主播（读不出就按声音）；删除须有强证据（H7、U644）。
19. 中日混杂各写原文；日语按最常用写法；罗马音也不计错（U27、U251、U625）。
20. 名字进知识图只认人手打的字（`name_evidence.py`：弹幕或 SC 要至少 2 场直播、2 名不同观众，先剥表情包码；主播自己打的直播标题；百科与 Bangumi；站外别人的视频标题评论至少 2 个不同 UP 主，自己的投稿不算；频道主亲口说的）；成片字幕是模型写的，只提示哪个词值得查，不算证据（频道主、12-11）。
21. 名字用到热词和提示词时分四档，由代码在热词与提示边界把关：已审定且生僻或被听错过的进热词；已审定但识别器本来就写对的只留在图里；候选只在本片弹幕、标题或识别结果里出现了才提示，不许改字；没证据的留底不展示。
22. 听不出的按同片语境定，语境包括这句在回应的 SC、弹幕或对方的话（U756）。做法是回应规则（`assets/manual_lane/prompts/writing_answered_line.md`，第 3 步与第 9 步五份提示共用）：回应句里各来源写法不一的那一格默认取被回应句里读音相容的词，专名、外文词、梗词照原写法；「别的读法也讲得通」不是留它的理由；两家以上独立听音一致写出别的音、后文接着用换过的词、另一读法是有出处的专名或梗词时不取；两个都相容且影响句意才挂；只在各来源写法不一时用；感谢礼物、念发送者的名字、点名致谢里的礼物名和人名不归它管。材料由 `answer_context.py` 一处算出：第 3 步 hints 的 `possibly_answering`，第 9 步各次复审读的「回应语境」段（其他挂起待定的句子只在听过之后的聚焦复审里列），异常面的回应句分歧表、回扣高亮和题封 FLAG，聚焦复审前的契约检查。U762（含糊、嘴里含着东西说的词也按语境定，语境还包括本片在说的名字）没做：为它加过一段话和一份名字材料，实测对 kmx 那句不起作用、还把别处的字改错，已拿掉；它仍记在需求暂存区，不得读作已按这条处理。U756 只是核心一句的出处，其余限定来自 h1212-context-debate FINAL 和对照实测。
23. 致谢句里的礼物名是封闭集合，不由听音投票定字（SUB-12）。礼物位置结尾（句末语气词按 `FILLERS` 不计）取与名字等长的一段，越不像出处越硬：三字以上整段逐音节近音（`name_sound.window_near`，不认少说一个音节，首末字换读音不算），要本场礼物记录有该名，本场没有任何记录才用礼物表；两字近音或四字以上只差一字，要句前 360 秒内、送礼人对得上（代词、大家、各位等群称与单字不算）的本场记录，如温柔听雪→温炉听雪。改字记入 `subs/gift_names.json`，近音多名则挂起，名后还跟话的不动。实现在 `gift_names.py`，定稿前、写字幕、第 9 步复审改写都过。
24. 声纹工作区（`speaker_v8`）为可选增强：未配置时默认作为无声纹证据，联动、看视频与带歌切片照常依靠到达时间差、画面字幕、多路识别与上下文继续执行，配置后自动启用，禁止因未配置声纹停片（频道主 EST）。
- 另见 10 步本步要求第 2 条（弹幕只取弹幕文件；U607）
- 另见 41 步本步要求第 7 条（证据按整场时间线找；U255）

## 手动切片字幕的编辑裁决

`manual_lane` CPA 凭证据定字幕留删、写法，记原句、听写、理由，保留人工保护。
单人看片，第3步双粗听对同期画内字幕。核字可免听（被问的句子已被画内字幕核对，这一块就不听；其余整块听，不裁边）；旁轨多词、跟读、插话、声源、时序仍听。第4步按播放器和对白位置分段，疑段最多两图，本地按坐标逐帧读单双列、排弹幕。原对白或译文免烧，主播引语用主播色，未决用默认色；非主播的声音（画内人声，或声纹与复核都明确判给非主播的歌声、录音）且同期多帧证实画面没有对应字幕（含没有在播的视频）才用嘉宾色。跨句去重须同位连续全文、相邻时钟及双粗听证实主播接话。
游戏/软件的简短提示（播报、倒数、提示音、效果音）不出字幕（U469，R21）；她放的视频、歌曲、录音里的人声和游戏角色有内容的话（`video`）不删，分不清的留着（频道主）。`game_sound` 对代理仍写出的纯外文或数字分句，须复听至少两遍且每遍判为游戏/软件提示才删；各级各听一遍，第二级关闭时第一级换窗口名补听，空回答不算。删掉的记为有意不出字幕、打包不拦；复听没回答第3步停（`GAME_SOUND_UNHEARD`）；中文游戏语音不在此检查内。
频道主分人标注导出（`scripts/speaker_label_page.py apply`）：他写了备注或标“未知”的每一句须在 `--splits` 里有处理（拆分/`[]` 删/`keep`），缺一句即停。
定为 `[]`（没有人在说）的句连同他的备注写进推送的 `subs/not_subtitled.json`；`import-subtitles --decided-by owner` 把它们对上的有声无字幕空段记为已决定（`package_guards.record_owner_decided`，理由照记），第 8 步不为这些停；同一空段里还有他没定过的说话，照样停。apply 同时写 `speaker/speakers.json`（每句他标的人名；
speaker.srt 只分主播/连线），导入后第 4 步按它认嘉宾（[60](60-title.md) `guest_identity`），烧录颜色和标题封面都用这份人名。
导入保留代词，生成时 CPA 判指代，知识图有 `pronoun` 的按图写。CP名（`pairing_of`；B站搜索/萌娘百科人物页，一方写明即收；B站单方余字在图/名册唯一认人）含成员字，避同音词，题封标签同读（U602/U603）。折行保词、数字单位、字母数字串和《》/「」标题；第5、8步同行宽。
单人与联动第3步（`lane_rules.json` `subtitle_agent.linked_sessions = true`，2026-12-14 开启）均由CPA三遍独立列疑、选听、查询、自查修订取多数，共用同片前缀缓存键。选听按固定块：整片按句间最宽的空隙切成不超过 `lane_rules.json` `listen_obs.blocks.cap_s` 的块（`listen_obs.blocks_of`，来源见该表），代理问到的句落在哪块就听哪块（前后各带 `margin_*` 余量），一块一份听写、三遍共用，问同一块的另一句得到同一份。[模型](44-models.md)。联动片启用多人盲听提示词，先做声纹分段（与批裁决路径同一遍，第4步与 `guest_identity` 读它）；一行不并两个人的话：行内每个句末和并进来的邻句边界（复用剪映分段停顿切点），只在声纹认定两侧同一人（每侧≥1秒、同类占比≥0.8，`step3_turns`）时不切，否则切开（`playbook_turns`）；孤立单字延至第4步分人后归并；超调用/token上限拒绝。
多遍保护配对标点。查同片2–5字专名等长近音替字：表内词别句≥2次，未登记非普通词跨≥3句且≥5次；带调同音是写法疑点，由已有字幕代理/复审凭知识图/写法表及出处、念读原文和全片上下文定，不等音频；无定稿不封存。读音不同才 hold，宽窗听过后的高把握裁决才解除；整包复审在宽窗听过前不以高把握结案这样的疑点，决定与改字都不落盘，疑点照旧进宽窗（`doubt_policy.needs_listening`，`playbook_vote.closes_unheard`）；仍是低把握的决定与改字、纯同音写法疑点不在此限。增删、语气词、普通词、拼音未知不扣。同片一句把识别器各自写的同一处（2–6字，不全是虚字）定成另一写法，别句的识别也写了同音处（两字的还要紧邻字相同）而定稿照识别器原样（或差一音节）、没有这个写法的，该句进疑点走复听、不改字、只记方向（`sibling_misheard.py`；写法表里的写法除外）。三遍同一处无多数也走复听、不改字。
并句时间：代理把一句并进邻句（原句 `drop`）时，接收句用 `parts` 写明所占时间（词区间；无词时间用 `first_cue`/`last_cue` 取原 cue 整段），定稿先按这份分句计时，代理交稿时查有声无字幕空档（第 8 步同一函数）用最终实际排版的时间。代理独立成句的单字按发布规则过 `normalize.join_lone_chars`（U138）：并入同说话人、间隔≤0.15 秒的邻句，不跨静音。并不进则不出字幕，记入 `subs/lone_dropped.json`，不退回代理；分句排版会改或丢其它字（单字只是被分句切出来、原句更长）、或排不下它并成的一行时，句内不拆，每句仍盖住其 `parts` 的整段（`step3_text_classes.unsplit`），只有本身就是孤立单字的句再过 U138；分句切开一句时不留一字一段（标点不算字）；`parts` 的字与本行 `final_text` 不一致的行（它的字写在邻行的 `parts` 里，或它的 `parts` 带着邻行的字）照 `parts` 写，一个字不丢。没给 `parts` 的并句按文字对齐延长（`merged_timing`）；字母数字每秒超过 12 个的异常句，定稿时再按剪映逐词、剪映整句、其他已有整片识别、BCUT 的顺序查时间（`step3_read_time`）：同一家识别在现有时间内和空档里各有连续至少 3 个匹配字、匹配总量达到定稿一半，空档侧还要唯一对到定稿句首或句尾、并落在该识别段相应的边缘，才把字幕延到该词或识别句的真实边界，最多到邻句边界；不插值、不改字。改动及依据写 `subs/cue_read_time.json`；仍超过阈值且前后紧邻至少 1 秒无字幕空档的行连同时间和字数退回代理补证；无此空档只记提示，不能凭字数硬加时长。12 是报警线而非说话时长。被删句的 `parts: []` 不算并句声明（笑声句也这样写）。交稿时还留着有声无字幕空档的（并句没带时间、文字又对不上识别稿就是这样），逐段退回代理，直到每一段要么有行盖住，要么在 final 的 `not_subtitled` 里点名并写明是什么声音（`[{start_s,end_s,sound}]`，与空档同一段：`package_guards.undecided_of`）；只有点了名的段记入 `subs/unsubtitled.json`、第 8 步不为它停，原样再交不算决定（`playbook_step3.final_stands`）。同一关还用收尾写 final.srt 的同一排版（`playbook_step3.layout`，逐行 `normalize.shape_decided_cues`）试排定稿：排不下的行（《》/「」里的标题任何级别都不拆，比一行长就放不下）逐行退回代理，写明是哪一行、为什么；代理去掉书名号照写或改写，不许丢字改意思，改完再交。空档、排不下或读速异常且有至少 1 秒相邻空档的退回和其它协议错误一样每次多一次调用，共用调用与 token 上限，到上限按 `CPA_AGENT_CALL_CAP`/`CPA_AGENT_TOKEN_CAP` 拒绝。多遍取多数后的定稿再过版式和读速检查，不过就沿用底稿那遍自己的定稿。
逐槽核对独立转写及core覆盖的听写：音一致则保留，不让语境换音；字形从专名写法表、念读弹幕/SC和话题
选同音或近音，不要求来源写过。`name_match` 另从频道人员名单和共享圈内词表补充三字及以上连续汉字名称与别名（与专名表或本场参与者有共同写法时并入原条目并保留原名，不扩大拉丁专名已知集），并对三字及以上、未被拉丁字母拆开的连续汉字名称在既有模糊拼音下容忍最多一处单音节脱落（三字词只省去中音节——没有专门的首字、末字吞音键，恰好与并字键重合时才会命中；四字及以上可省去任一音节）或相邻两音节融合（前字声母拼后字韵母成合法音节，前字声母与前字介音拼后字无介音的韵母成合法音节——李豆说成刘——，或后字零声母被前字吸收），并容忍全长读法或上述脱落／融合读法恰有一个音节被听成近音（该音节的声母、介音、韵母各槽按训练集学出的音节近音代价合成，资产 `assets/manual_lane/syllable_confusion.json`，代价不超过验证集上定的阈值才算；弱来源名称不用此条）；凡错听片段本身为常见词、双字叠词、单字重复或高频虚词重叠时不作机械召回，且按字符位置仅跳过与已写出专名重叠的片段；名单与共享词表属于弱来源（全长同音同样排除常见词与单字重复），所有候选只作疑点/提示供后续听音与语境裁定（弱来源不套用“普通词也写成名字”规则），不得自行改字。音分歧选最可能音。指称确定才套表，
同人昵称保留；疑似念读核弹幕/SC，念读跨度照原文逐字写（含错字），独占一句`own_sentences`。不成词查名称/译名、弹幕及可用
（`read_aloud_copy`：跨度即`reading`；只差一两字而音同原文或识别稿支持其音时照抄；导入稿不改。拼接片按 compilation.json 取各段弹幕；第3步写 `danmaku/lines.json`。）
误听面与普通词同形时（`context_patterns`）仅存于手动线专名表的条件误听项（不入 `entity_confusables` 与忠实性改写白名单），且须同行非换行短语包含贴图/配图词才作为候选并核音或看图；单人第3步遇贴图、表情包或配图指针，识别一致也给 `visual_reference`。代理用 `frame` 抄字先 OCR，看角色走视觉，再查 `work`/`spelling`。
误听表命中与把握（频道主）：第 3 步拿到的误听线索有三类——误听表原样命中（`mishearing`）、两条已知误听的头尾组合（`combined_mishearing`）、只写出某条误听开头（`begins_like_a_known_mishearing`）。音节和语境对得上、且各家字面写法放在句中讲不通（如「里都杀」）时直接写规范名并判高把握，不再复查；各家字面本身就是通顺的普通说法（如「理论上」「宠物」）时，只凭误听表不判高把握，须另有一家识别器写出该名、观众在弹幕写出它（频道表情不算）或上下文明确指向它。提示词两处（`subtitle_playbook.md`、`playbook_evidence.HINTS_NOTE`）口径一致。
共享句式骨架与跨语种清浊对立/音系空缺折合（`shared_skeleton.py`、`syllable_confusion.py`）：① 代码在近窗弹幕/SC（`-90s..+5s`）与主播口播（含紧邻 `<=0.35s` 合并短句）及前后相邻口播间抽取通用共享句式骨架，同时支持双侧（`[前缀]+[槽位]+[后缀]`）、单侧前缀（`[前缀]+[槽位]`）与单侧后缀（`[槽位]+[后缀]`）三种形态，当参考侧槽位为指代名词或专名时机械锁定目标侧完整替换槽位（含槽首可能被单语识别器误切出的单字虚词）；② 针对外语/罗马音/混写专名口播音节及共享骨架槽位，按同部位清浊/送气折合（`p↔b` 及双唇连读弱化 `m↔w`、`t↔d`、`k↔g↔j/q`、同鼻尾擦塞音 `x↔ch/q`）与普通话音系空缺裂变（如不送气 `ki/gi/ke/ge` 因普通话无对应合法拼音被单语识别器拆成 `gei/ji/qi/kai/gai`）计算逐音节声学相容候选写入 `hints`，凡命中共享骨架且各家有分歧或存在声学相容在场专名的槽位须整槽核音还原；③ 三取二投票后接入不遮蔽原字的 `name_consistency.settle_playbook_rows`（同样服务开启 `subtitle_agent.linked_sessions = true` 后的多人联动三遍代理路径），将全片同音异写与跨遍候选明文对照统一写法（遇到分句、排版或读速违规自动回滚单句），绝不遮蔽名词或阻塞第 8 步。
误听自学习（`knowledge_observe.harvest_mishearings`）：每条片复审完成后，零模型调用地拿各家原始听写对齐最终字幕，收「听成什么 → 哪个图谱名」；`observed_min_sessions` 场见证即并入第 3 步误听表。因为学的是流水线自己的输出：第 3 步自己标低把握的句不学；听成的是普通说法（`noun_common.is_common`）时，须本句有上面那种旁证（MAI 带热词、偏向写出这些名字，不算旁证）才学。退出：之后任一封存成片的最终字幕把某条学来的误听面原样当真话保留，记 `kept_as_said`，这条不再作为误听线索（`contradict_mishearings`）。`is_common` 只认短语词典与已发字幕，「公园」这类词可能漏判，漏网的靠退出口收回。
日期限定检索；证据不足记疑点，确认后提议入表。第9步仅对剩余读音 hold 补宽窗（`wide_held.py`，`MAX_ROUNDS = 1` 单轮宽窗，前后句各约3秒，不跨片界/接缝，窗共用）：
先跑带动态热词的 `MAI`/`MOSS` 窗口识别与 `Gemini 4 Hydrogen (Low)`（档名 `38m`）听写，再交 CPA 聚焦复审；留原稿、疑点、覆盖及调用数。
宽窗不挂句不计票，改语境定的字须指出错处（`SETTLE_RULE`）；无多数处底稿只是占位，复听定不出按语境定（含被回应句与本片名字，`answer_context`）并写依据，语境也分不出才 hold；
无hold不调用，一轮未决可完成包但不封存。

## 声音事件（第3步旁注，第6步读）

好看的不是话的那一下——笑场、尖叫怪叫、大喊、突然变嗓、拍桌——不出字幕，但要让题封用得上（频道的要求）。第3步定稿之后（导入的推送也做）由 `sound_events.settle` 写 `subs/sound_events.json`，一个字幕都不改：
- 代码：`src/autoslice/manual_lane/sound_events.py:settle`——三路候选（识别稿/响度/弹幕，记 `found_by`）、每片至多复听 `MAX_HEARD` 处的记分、`not_heard` 记录；第3步删句理由不另作一路，阈值常量都在该文件；测试 `tests/manual_lane/test_sound_events.py`。
- 这一遍听是描述，不是把关：普通说话窗口也可能被报出声音，所以记不记由上面的候选规则决定；同一处几遍听下来 `kind` 常不一样（笑声/怪叫、叹气/哭腔），读的人把 `kind` 和 `sound` 当描述用，不当分类。
- 代码：`src/autoslice/manual_lane/sound_events.py` 的 `attribute`（第4步后补发声者：画面内容/不确定/按到达时间归属）、`title_lines`（第6步写标题的材料）、`cover_times`（封面取帧时间）；第6步只读这份记录和最终字幕，不重听。

## 当前默认与说话人样式

现行 `manual_lane` 第 5 步（2026-12-13 起，`step5_burn.py`、`subtitle_visual_ass.py`）全频道统一采用随仓开源圆体 **`Resource Han Rounded CN Heavy` 84pt**（白字彩色描边，`Outline=6`）：纯单人片用主播代表色烧单轨 `burn/final.ass`（单色是呈现策略，不等于声纹已证实每声均为主播，不能据此虚构归属）；多人/有嘉宾片按 `speaker/persons.json` + `person_colours.v1.json` / `person_colour_auto.py` 给已定名嘉宾染各自代表色（未定名用通用嘉宾色），并生成带纯 ASS 矢量圆角名牌与上推副轨的 `burn/final.burn.ass`。旧 `speaker_mode=uniform_host`（`Sapphire72`）仅保留作第一代历史包审计兼容（见 [`../history/gen1-legacy-contracts.md`](../history/gen1-legacy-contracts.md)）。打包按 [80](80-package-delivery.md) 核对真实 ASS 事件与最终视频，不能靠篡改记录字段掩盖多色烧录。

**回应弹幕放大框（版本 B）**　字幕代理只标记来源，口播照常完整写。念读或直接回应时，只有亲自查过弹幕、能确认唯一原文，才在最终裁决行加 `reply_to`（原记录的 `t_s` 和 `text`）。第 5 步复核定稿口播、时钟和原记录，完整照念且唯一匹配的长句也可自动配对。仅显示匿名正文，普通弹幕与醒目留言分开标明。

回放没有 XML 或整场 XML 只有文件头、没有任何原生记录时，从画面识别弹幕并用画面时钟。已有原生记录时只做画面分区，保留原生弹幕。沿用四帧分区给出的人物范围和共同空位，优先靠近聊天区，避开人物、播放器、挂件和底部口播字幕。找不到安全位置、文字放不下或来源有歧义就不加框。放大框短暂淡入淡出，与口播在同一次烧录中合成到画面，只有视觉副本 `burn/final.burn.ass` 带框，SRT 与 `burn/final.ass` 保留原口播。

## 普通谈话的音频分工

BCUT 始终保留为免费草稿与对照基线；MOSS/MAI/Gemini 是可叠加的音频证据能力，不能把
旧低/中/高分歧示例写成互斥架构。第二模型的常驻选择或按需升级由同源真实测试决定，
其转写不能自动替代 BCUT 时间轴或取得最终落字权。

免费识别器（BCUT、剪映）的限流按 并发不设人为上限，按真实限流自适应；免费接口不要太猛，遇到限流就等待或换接口
处理，落在每个调用方共用的 `scripts/free_asr_client.py`：BCUT 的 412/429/-509 写进主机共享的冷却记录（原子替换，不加锁），
本机所有 BCUT 调用先等它过去，连续被限就翻倍等待（上限 5 分钟），一次调用最多等 `FREE_ASR_RATE_LIMIT_BUDGET_S`（默认
1500 秒）；BCUT 自己报任务失败（state 3）就在冷却后重新提交整个任务，最多 4 次。第 3 步整片识别另由
`free_asr_paced.py` 按提供者排队；同一提供者连续失败满 attempts 次（不分哪条片，限流不算）即全机停问一个冷却期，
期间各片直接记 `PROVIDER_DOWN` 停下、下一轮再试，过后只放一次试探（12-09～12-11 旧剪映接口停用时每轮都等满 6300 秒）；第 8 步成片时间门只认 BCUT，等满仍不行才记 `AUDIO_WITNESS_UNAVAILABLE`，
留给下一轮。守卫：`tests/test_free_asr_rate_limit.py`。

- 代码：`src/autoslice/subtitle_audio_correspondence.py`、`src/autoslice/final_subtitle_audio_gate.py`——烧录后的 BCUT 见证只核时间对应（timing-only，不改字幕文字）；回执里 `text_correctness_status=ASSESSED` 只表示已盘点分歧，不表示文字已裁决。

- 代码：`src/autoslice/witness_disagreement.py`——把终稿与 BCUT 见证逐 cue 对齐，每处用词分歧（拼音不同）提名一条，只作证据，须听音裁定；放行门见 `src/autoslice/unresolved_findings_gate.py`；测试 `tests/test_witness_disagreement.py`。

- 代码：`src/autoslice/subtitle_audio_correspondence.py:_eligible_composite_groups`——单 cue anchor 盖不住开头/中段/结尾时，才试最多两条连续 cue 的复合 anchor（间隙 0–250 ms，不放宽时间门）；测试 `tests/test_subtitle_audio_correspondence.py`。

比较“增加一路”和“替换 AGY”应使用同一音频、同一旧人工真值和实际耗时/错误，不能只测
加法就宣称替换方案不可行，也不能把新近未人听的机器输出当真值。歌切的完整音轨/LRC
证明属于 [50](50-song-lane.md) 独立任务；本条不取消歌切所需的歌曲完整性验证。

### 快车道以实际受审原稿为起点（2026-09-08）

用户在已存在稿件上逐点审定时，快车道发布轨是 **受审原始 SRT + 明确点名/有依据的局部补丁**，
不是重新 ASR/全片润色后再称“已审”。原稿的路径、raw SHA、cue 及时间域必须先固定；
未列文字、编号与时间戳逐字保留。已确认正确的原词不得被后继机器稿或同音“规范”替换。
广泛的“自行修小错”许可不等于用户逐句提供了 exact text；定点上下文修复与频道主逐字裁定分别记账。

candidate 有该原稿绑定时，canonical package auditor 独立重新加载并
逐字核最终 SRT，不能以 record 未配置 baseline 或另有机器 PASS 取消绑定。

原稿逻辑上的“就地修正”仍以保留不可变前像、私有 staging 和既有原子提交保护实际文件；
字幕准备件不取消必要的烧录、实际声文检查或同 BV 发布步骤。既有原稿保留
不依赖新模型诊断先成功；普通流水线的诊断输出另存为非发布产物，独立找错、改机制、验证。
若标题/封面未被点名，不借字幕修复重做；点名标题修改仍按60/70，公开修改仍按90。

### 修改点完整性与增量复核

用户明确声明“问题已经列全/只修这些点”时，该显式范围优先，不受问题数量影响；每个
实际 changed cue 必须映射到报告点，未覆盖的变化不得混入定点交付。未声明穷尽时，既有
默认为 1–2 个点整片复核、3 个及以上按穷尽报告处理（频道主原话）。旧文档把
“3 个及以上”误抄为“超过 3 个”，该误差已纠正。不能把计数启发式
拿来推翻明确的穷尽声明，也不能借定点修复遗漏用户指出的问题。
明确说“还有其他小错、继续找错”同样优先：`only_these_errors=False` 表示非穷尽，
`None` 才是未声明；计数再多也不能把明确非穷尽改成穷尽。两种相反的显式声明同时传入
必须拒绝。CLI 用 `--no-only-these-errors` 保留该区别，不把缺省 flag 当作明确否定。
数量启发式仅决定修复范围，不证明整份机器转写已被逐句认可。新编译完整文本冻结基线时，
`materialize_operator_reviewed_subtitle_baseline.py --operator-correction-plan` 必须消费并重算
同候选的显式穷尽计划；不能以“允许发布”、机器实际改了三句、或 ledger 自报 EXHAUSTIVE
签发 `OPERATOR_UNCHANGED_FREEZE`。新基线及编译回执保存该计划，loader/fast-path 重验它；
旧已签发基线不据缺少新字段自动失效，但发现原话与冻结矛盾时须撤出当前发现入口、保留
原字节作历史证据，不能只去掉快路径 pin 而仍让全量 baseline 在后面复写错误。
此策略由 `src/autoslice/operator_correction_policy.py` 强制；本批快车道的点名范围见
[80](80-package-delivery.md)，不追加频道主二次看片要求。

字幕-only 的新交付可使用 `incremental-artifact-audit.v2` 只复核 changed cue/window；未变的
视频、封面、boundary 和 title 只能继承上一份**已通过且 hash-bound**证据，不能继承旧的
FLAGGED/失效 receipt。最终 materialize 后仍必须重算 exact-final SRT、source separation、
说话人和 package gates；增量 receipt 不是最终放行。

语义修复引擎（专名/方言/语境不合适度）的设计与规则见
[41-semantic-repair.md](41-semantic-repair.md)——那是本步的核心子权威。

## 硬约束

> **历史兼容归档提示**：以下属第一代（gen1）旧链的契约（如 `--correct moss_cpa`、`subtitle-redelivery-baseline.v2`、`final-review-audit.v2` 等）仅留作历史包与兼容审计，非现行 `manual_lane` 主线；总览见 [`../history/gen1-legacy-contracts.md`](../history/gen1-legacy-contracts.md)。

- reviewed SRT 的 `PIECE_LOCAL` / `DELIVERY_LOCAL` 必须依据它实际对应的音频时钟确定，
  不能从所在目录、旧 record 的 padded interval 或文件名推断。已按主片计时的字幕不得
  再减 `final_start_ms`；片头偏移只在主片与最终成片之间应用一次。旧时间域配置必须拒绝，
  新时间域字段本身仍不是声文同步证据，最终成片须通过 [80](80-package-delivery.md) 的实际音频检查。

- 历史独立草稿候选可显式试跑 `--correct moss_cpa`，同时保留 BCUT 对照；这不是取消 BCUT
  常驻基线的生产授权。该诊断入口为 MOSS Pro 无热词原生草稿 → 前置规范 →
  必经 CPA，疑难项仍走既有实体/终审局部声学证据和 CPA 裁决。不按未经验证的 ASR 差异阈值
  选模型。MOSS 超时、无凭据、坏响应、重叠或越界时间轴须回到 BCUT→CPA 草稿校正及后续局部听证，
  不能静默丢段或按编号套进 BCUT 时间轴。`.asr-source.json` 记录实际路线、模型、音频/响应
  hash 及回退原因；匿名 speaker 不是 HOST/GUEST 身份证据。
  `AUTOSLICE_CORRECTION_MODE` 只允许 `bcut_agy_cpa/moss_cpa/cpa`；普通生产选择 `cpa`，
  MOSS 默认推广须先完成配对全链和时间轴验收。`agy/none` 仅保留为显式 CLI 诊断，不能由
  生产环境默认开关取消 CPA。MOSS key 只从私密 `AUTOSLICE_MOSS_API_KEY_FILE` 或进程
  `AUTOSLICE_MOSS_API_KEY` 读取，禁止进源码、日志和 fingerprint。

- 同一 producer/source 的原生预算回执、状态及权限见 [41 的原生预算回执](41-semantic-repair.md)。
  同 revision 内容冲突、旧 revision 覆盖新 revision、坏 self-hash 或旧 v1 证据不得静默补签。
  回执不保存凭据或 raw provider 文本；它证明预算记账，不证明字幕正确、CPA 已裁决或最终包已放行。
- 字幕接续优先使用同一 candidate 的原 `out_root`。确需换私有输出目录时，须在构造
  observer 前保留原 `native-audio-budget.json`，以及 `native-exact/<provider>/<source SHA
  前缀>-<源窗起点>-<源窗终点>/` 内的原音与 `input.audio-evidence.<provider>.json`
  原始字节；由正常缓存入口重新核验 provider/model/audio SHA/时长和 evidence SHA。
  改字幕或更换终审请求不使同一段 candidate-free 原音失效；不得重绑旧响应、改写模型身份，
  或把旧文字裁决/PASS 当作新稿裁决。原 writer 未结束时不搬迁其目录；缺失或漂移须披露。
  私有输入的“未请求新 ASR”只记录意图，实际派发数与缓存命中须读回原回执，不能据此报零。
- 共享同一回执的合作进程使用 `native-audio-budget.json.lock` 非阻塞排他锁；忙锁或不安全锁
  在抽音/派发前拒绝，结束时不删除锁 inode。此互斥只覆盖合作执行器，任意不合作的同 UID
  文件替换不在隔离保证内；跨进程恢复继承已消费历史与当前软/硬模式。
- MAI 原生证据允许保留既有 `ENCODER_TOLERANCE_MS` 内的尾部时标误差，但必须有
  独立输入时长，且原生终点同时处于声明/输入时长的容差内。原始字节与时间不改，
  `MAI_NATIVE_ENCODER_TAIL_OVERHANG` 显式披露超出毫秒数；该结果
  `one_track_srt_eligible=false`，不能转成伪造的合法单轨字幕。严格 SRT 路线、超容差、
  未知输入时长保持原拒绝。MOSS 全零时标仍是不可用时间证据，不按文本比例补时间。
- MAI 凭据只在实际调用时从 `AZURE_ENDPOINT` 与进程 `AZURE_API_KEY` 或 owner-only
  `AUTOSLICE_MAI_API_KEY_FILE` 读取；MOSS 沿用上一条私密入口。两者禁止重定向、无隐式重试、
  secret 不写日志/receipt/fingerprint。当前普通生产默认仍为 `--correct cpa`；是否把这些
  primitives 接到 CPA 的疑点索证由独立配对真值实验决定，不能因 provider 可连通就上线。
- MAI 频道静态底表与局部重听动态热词（`definition.phraseList.phrases`）：李豆沙频道固定核心底表在 `assets/lidousha/mai_hotwords.v1.json`
  （profile 资产键 `mai_hotwords`；无此键的频道请求与加表前逐字节相同；表在却读不出或形状不对直接报错，不降级成“没有表”）。
  现行按请求粒度分段：**整片粗听**（`witness_asr.py`）发给 MAI 只带频道固定核心表 `mai_hotwords.v1.json`（现 43 词）；**局部疑点窗口重听与复审宽窗重听**（`witness_windows.py --extra-hotwords`、`wide_held.py`）经 `context_hotwords.dynamic_mai_hotwords` 在固定底表之上动态拼入已核实的本场连线名单、画面作品名、前置 `FOUND` 专名（绝不送未查实的草稿 `term`）、跨场观测专名、本片弹幕/SC 命中的图谱专名与《作品名》以及高把握定稿句中的专名（同样过四条准入规则与现代汉语常用词过滤，合并后总上限 `MAX_HOTWORDS = 80`）。合并后列表哈希
  （`mai_hotwords.hotwords_sha256`，词按原序规范 JSON 的 sha256）是结果身份与缓存键的一部分：整片
  `witness_asr.py` 与窗口 `witness_windows.py` 只复用同音频、同模型、同热词哈希的结果，结果记
  `hotwords_sha256`（无该字段的旧结果不复用）；窗口缓存文件名绑定该哈希，新旧并存不删，整片 `mai.json` 换底表后覆盖。
  调用 MAI 必须显式给出热词（`transcribe_mai` / `transcribe_mai_evidence` 的必填关键字 `hotwords`，
  空表 = 调用方明说没有表）；哪家识别器带表只在 `mai_hotwords.hotword_kwargs` 定义（MAI 一律带，
  MOSS 一律不带）。收词只收频道里高频、独立、
  纯粹的专名，以及读音和写法不一致的固定写法（如口播常读成“嘎啦game”、字幕仍写 `Galgame`），最多 80 个；
  不收日常也会说的同音词，不收动词短语，不收中英粘在一起的账号名（拆成
  两个独立词），不收三个字母以内的英文缩写（`kmx` 按口播收 `Kimo熊`）；`never` 列出明确不收的词和类别。
  形状与不变量由 `tests/test_mai_hotwords.py` 拦。改底表必须在真值片上按
  运营方留存的量法记录（不随仓分发）重新量过，再改
  `measured_phrases_sha256`。现底表是 2026-12-08 按 124 条已发片的词频选出的 43 词（去掉旧 57 词里 29 个从未出现的词，
  补进 `Kimo熊`、`钢镚`、`礼小虎` 等高频名；原始回执留在运营方的状态目录，不随仓分发）。
  同 9 条真值片 4527 字：无表 280 错、旧 57 词 248、现 43 词 235。43 比 57 少的 13 字里 8 字来自 kmx 那一条片，
  其余 8 条片互有胜负；同配置两次运行单片可差 11 字（1324810：12-07 无表 61、12-08 无表 72），所以只能说
  “补上 kmx 有效、删掉不出现的词没看出坏处”，不能说 43 词全面优于 57 词。
  脏话的软化说法（各频道 `manual_lane_channel.json` 的 `heavy_curse.softened`）严禁收入频道底表：底表随每次整片 MAI 请求发出，脏话规则与音节提示数音节用的正是整片那份 `witness/mai.json`，被喂了软化说法的 MAI 单独就能满足规则的软化步骤，而带热词的识别器写出该词不算旁证；`tests/manual_lane/test_basehotword_no_softform_1213.py` 对每个频道目录拦。

- 谈话切片的歌名候选改字前必须有绑定当前字幕与候选的语义验证，只有唯一 `MATCH` 可进入
  pin；没有足够表面证据时不得凭大意生造。实现见 `src/autoslice/song_name_pin.py`。
- 官方主播 registry 与社区称呼 snapshot 都是 occurrence-neutral 候选，但权限不同：
  `streamer_registry` 只确认官方实体/词面存在；每日 `community_names` 中的 `alias_of`、
  `fan_name_of`、`meme_of`、`associated_with`、`pairing_of` 只确认社区映射达到证据门。社区关系不得伪装成
  `official_roster`、不得进入零 CPA expected-value 表、不得生成机械 `surface → canonical`
  替换；当前 cue 仍须由音频、结构化弹幕/SC 和话题独立见证。事件/形象梗（某次事件产生
  的形象称呼、观众动物化/物件化主播的互动行为模式）须保留为 `meme_of`，不能扁平化成
  主播永久别名。关系类型由 CPA 按落地证据作语义判断；机械语法只作为特征，不能独自把昵称
  判成粉丝名。profile 的版本化 `reviewed_relations` 只可纠正已发现关系的 owner/type，须重新
  满足目标类型的证据门；不得凭人工表创建或直接接受关系。同证据哈希同 prompt 版本不重复调
  CPA，版本或证据变了才复判旧关系。
- glossary 中“一个明确 canonical + 明列误听面”的三字及以上变体自动进入零 CPA
  expected-value 表，并在所有 mutable 文本阶段后重新规范化；括号中的事故日期/说明不是
  词面。两字日常词（如“小时/留下”）无条件替换误伤先验过高，除非 profile 单独显式提升，
  仍交 CPA。这样“下斗里→沙豆李”可机械覆盖整片，而“专名A→专名B”仍被
  registered-term guard 拦截。
- 话题图只负责把当前日期/作品/活动节点和其子实体缩成候选闭集：
  `topic-resolution.v1` 必须披露 `RESOLVED`、`NO_MATCH`、`AMBIGUOUS`、`NO_GRAPH`、
  `GRAPH_EXPIRED` 或 `GRAPH_INVALID` 及 graph SHA（若已读取）。它不能直接授权改字；最终
  专名仍须音频、画面、结构化聊天或 source truth 见证。topic resolution 与 scoped graph
  context 一并进入 clip-context digest，不能在终审后偷换。
- 会话游戏语境是场级候选通道：runner 按日从录制元数据/全场弹幕/选片草稿确定性解析
  当前游戏（`session-game-context.v1`，实现见
  `src/autoslice/game_context.py`），RESOLVED 时该游戏
  的审定词表随 `glossary()` 注入为候选闭集。它与 roster/社区称呼同级：只扩大候选与解释
  空间，不证明本句出现，无机械改字权限；NO_MATCH/AMBIGUOUS/失败一律不注入且不阻断。
  同级还有会话主题提示（不是所有直播都是游戏，主播近期 B 站动态命中会话日窗口时同样作为
  候选闭集注入，实现见
  `src/autoslice/streamer_dynamics.py`）。
- “语境”默认是**整个切片和当前场次**，不是争议 cue 前后几句。clip-context 必须让审片员
  看见片内开头到结尾的 callback/复述/调侃链，也可携带与该日期和话题直接相关的结构化
  直播标题、联动对象、游戏/活动/公告实体；这些只能扩大候选与解释空间，不能在没有音频/
  画面/弹幕/source truth 见证时直接改字。前句说“姐感的妹妹”、后句拿同一句调侃，属于同一
  语义链；逐 cue 独立校正会丢掉这种证据，禁止作为生产默认。
- speech memory 只生成候选闭集，`mutation_authorized=false`；必须按 candidate/relation/date
  scope 检索并携带 `candidate_memory_id`。它不能冒充 source_surface，不能进入 glossary，
  即使与误听同音也必须走声学仲裁。片内另一个由同一 ASR 派生的 cue 同样只是相关候选，
  不得作为独立文字证人直接改字。上下文展示用的 `id=` 不是 ID 本体；终审只可在去掉
  **一个**该固定展示前缀后精确命中哈希绑定 ledger 时受控规范化，未知 ID 禁止模糊匹配。
- 音频二听只证明读音，不证明任何同音/近同音/字母写法；人名形态守卫还会特别检查带
  「小/老/阿」前缀或「神/老师/姐/哥/酱/桑/君/总/宝」后缀的跨度。没有文字权威就只回退
  该换字跨度，同 cue 其余有见证修复仍保留。守卫同时检查 draft 改写跨度本身的人名形态，
  并只额外容忍 `-n/-ng` 鼻音尾漂移来识别近同音（如 `毁神→绘声`）；不得因改写把「神」
  一起吃掉就逃过相邻后缀检查。`什么/怎么/为什么/谁/哪里/多少` 等疑问意图族发生变化则
  整 cue 回退，禁止把逐字字幕改成解释性提问。
- 字母昵称的规范词面与口播读音必须分层：已有 source-backed entity provenance、建议包含
  字母、且**整条 current/proposed 的去标点拼音在折叠相邻口语重启后完全相同**时，声学层
  听到字母名（如 `N→恩`）不得以 grapheme 不同否决 `大N`。该窄门不提供 provenance，
  不适用于普通语义改写、未知专名或发音不等价候选。
- 代码：`src/autoslice/subtitle_text_override_schema.py`——操作员只确认少数字幕文字、不授予上传权时用 `schema_version=4`，顶层只允许 `schema_version/candidate_id/upload/source_cue_witness_sha256/decision_output_witness_sha256/overrides` 六键；应用入口 `scripts/apply_subtitle_text_overrides.py`；测试 `tests/test_subtitle_text_overrides.py`。
- 已审字幕是独立于封面的文本权威。候选级资产放在 profile 的 `reviewed_subtitle_baselines`
  目录，由 runner 自动发现并写入候选指纹/spec；不得再以 `--reuse-cover` 作为是否保留人工字幕的
  条件。`subtitle-redelivery-baseline.v2` 同时绑定 SRT 哈希、源录像 basename/SHA-256 与绝对
  source coverage：本轮 BCUT 时间保留，文本按绝对源时间逐 cue 恢复旧版，再统一重放更高权威
  的全部源真值；新切点可在干净 cue 边界裁短或扩展，未审扩展区明确记账。哈希/源 identity
  漂移、覆盖边界切半 cue、漏 cue、合并/拆分、歧义映射或二次真值失败一律拒发，禁止靠重掷
  模型碰运气。只有已由 `drop_cue` 删除、无法与旧稿一一配对的静音窗会从两边同时排除；不能
  因宽真值窗内“任一 cue 已出现 required_text”就掩盖同窗其他新误听。
- `operator-reviewed-text-full-ownership-pin.v3` 的 reviewed SRT 必须显式声明唯一时间域：
  `DELIVERY_LOCAL` 表示 cue 0 已对应最终主片 source 起点，manifest 的绝对区间必须逐毫秒等于
  `[piece_start + final_start, piece_start + final_end)`，重放是 identity，禁止再减一次 crop；
  `PIECE_LOCAL` 表示 cue 0 对应完整 content piece 起点，只允许在 full-window 重放后按最终边界裁
  **一次**。缺字段、未知值、domain/区间/record/media boundary 不一致或 delivery-local cue 越过最终
  媒体时长均 fail closed。piece-local baseline 不能把媒体开场强制为 source-local 0；
  delivery-local head 若与 semantic start 的受控 lead 几何矛盾也必须拒绝。历史 C3 仅因已有独立
  deploy-sealed exact-final authority，可按其原 manifest bytes 合成 `DELIVERY_LOCAL`；不得扩展成
  通用兼容默认。
- v2 manifest 只有显式声明 `exact_interval_replay=true`，且源文件 basename、SHA-256、绝对
  起止区间全部逐字相同时，整份人工审定 SRT（含 cue 时间）才可直接重放。这防止同源重跑因
  ASR 随机漏 cue 而删除已审字幕；随后仍必须重放 source-truth。只要区间发生裁切或扩展，就
  回到上面的逐 cue 绝对时间映射，缺失、合并、拆分或漂移继续 fail closed，不能把审定时间轴
  宽松套用到另一段素材。fresh cue 形状导致的
  `replace_cue / REPLACE_CUE_TARGET_NOT_UNIQUE` 只能在这条 exact 路径延后。另一个同样窄的
  例外是 required `replace_substring` 的 mention postcondition：只在每个 failure 都是
  `MENTION_REQUIRED_TEXT_MISSING` 或 `MENTION_FORBIDDEN_TOKEN_SURVIVED`、`local_windows`
  非空、`mention_owner_resolution.status=PASS`，且 v2 source binding 完整有效时，才可延后到
  exact replay；缺 mention、无法隔离、owner BLOCK、混合 failure、timing pin 或无 exact
  authority 仍立即阻断。finalizer 还必须证明实际 replay/restore authority 有效，并把所有仍
  与最终交付区间重叠的 deferred `truth_id` 在重放后的 `applied+satisfied` 中逐个复证，不能只
  看总状态非 FAILED。完全位于最终交付区间外的 deferred truth 不应在裁掉后的成片中复现，
  但必须以 `context_only_truth_ids` 和逐窗 interval evidence 明示排除；跨过终点或同时包含
  inside/outside windows 的 truth 仍须阻断。边界角色与半开区间定义见
  [30-boundary.md](30-boundary.md)。
- 已登记 source alias 的结构化聊天必须显式绑定：官方源 basename/SHA-256、canonical sidecar
  path/SHA-256、JSONL 自身 origin epoch、alias timeline offset 与 `source_alias_id` 缺一不可；
  JSONL 的事件时钟不得从另一份官方媒体 basename 猜。已知 alias 但 sidecar 缺失、哈希漂移、
  无可解析事件时必须阻断，不能退化成误导性的 `evidence_considered=0 / NO_MATCH`。仅没有 alias
  authority 的旧录播可显式 `structured_chat_required=false`。`GUARD_BUY` 是独立 `guard`
  证据，按 username/uid/guard level 装载，并使用 300 秒上舰答谢因果窗；多事件无法唯一对应时
  保留原字幕而非猜名。
- 代码：`src/autoslice/isolated_source_read.py:read_source_bytes_isolated`——显式 JSONL/XML 来源在长驻进程外只读一次，SHA 与解析都绑定这次返回的同一份字节；测试 `tests/lidousha/test_isolated_source_read.py`。
- 结构化 SC 跨 cue 对齐时，只有 SC 从开头到当前 internal gap 的**完整规范化前缀**逐字包含
  在上一 cue，才可声明该前缀由上一 cue ownership 并从当前 span 去重。`0.8` fuzzy coverage
  只能辅助判断 gap 是否曾读过，不能替代完整前缀 exact containment；少了 `不/不是/没` 等
  极性词时必须拒绝 rebase，禁止用高相似度把反向语义当成重复前缀丢掉。
- 结构化 SC/弹幕整句复制必须另过 [41 的 whole-line support gate](41-semantic-repair.md)；
  未说出的前后缀不能补进字幕，失败时整句保持原口播。
- whole-line 结构检查判定 head/tail 支持前必须剥离**边界借字**：authority 边界侧 ≤2 字的
  孤立匹配块，若与相邻匹配块之间隔着 ≥3 字的 observed 侧插入 run，视为从转录相邻句借来的
  同形字（剥离结果披露在 `borrowed_boundary_blocks_stripped`）。非逐字朗读（加字/漏字）一律保持已审口播文本，不注入 SC 原文。
- 最终 clean/speaker SRT 在 burn 前必须通过 [80 的严格 SRT 规则](80-package-delivery.md)；
  整片 exact 文字审查前先用同一 validator 拒绝非法时间戳、非正时长、乱序和重叠；
  这些不可变时间网格问题先回正常 timing stage 修复，不消耗文字裁决去修时间。
- 日语写法的定义在 `assets/manual_lane/prompts/writing_mixed_language.md`（需求 §6：平假名、片假名、
  汉字、清楚可辨的罗马音都不算错）。罗马音不报疑点、不拦、不触发返修；计分按 `romaji_kana.py` 折成平假名比较。
  `boku/ore/atashi/wakuwaku` 已知词仍机械规范成假名（`JAPANESE_NATIVE_SCRIPT_CANON`，在 source truth 与
  release hygiene 之后重放；hash-bound 审定基线已有的假名如 `おら` 是该 cue 的正向所有权证据）。
  真正英语和已登记官方拉丁专名（如 Hime/Hina）保持原样。
- 发布级短 cue 合并必须在**所有**文本 authority 之后再跑：文本终审后执行一次，并在
  `subtitle-redelivery-baseline` 与 source-truth replay 完成后的最终成片出口再次执行。
  合并器只消费上述校验器实际拒绝的 `<300ms` / 非豁免单汉字 cue，且只并入 150ms 内最近
  邻居并写审计；尾随 `，。！？` 不得把单个实词汉字伪装成多字 cue。旧人工基线不得在
  后写阶段复活已被合并的「哦」「行」「切，」等碎片。
- `final-review-audit.v1` 只描述 correction pass 的发现、路由与修复结果；即使它显示
  `CLEAN`/`APPLIED`，也不能证明后续 source truth、baseline 或 finalizer 没有引入回归。
  放行只认 `final-review-audit.v2`：它的 `reviewed_srt_sha256` 必须绑定包内 SRT 的原始
  `read_bytes()`，不得先按文本模式或换行符规范化；discovery 明确
  `COMPLETE`，`findings` 是合法列表且 validated count 精确相等，状态 `CLEAN`、
  `release_gate=PASS`、零 finding，并携带 PASS 的 correction-mutation audit、`final_delivery`
  boundary semantic review、source separation witness 与 delivery-local endpoint binding。
  source `source_full_window` 回执仍须独立保留在 boundary audit，package 再重算 witness 对它的
  规范 SHA 绑定；它不能塞进 v2 冒充最终回执。provider/JSON 失败、缺失或 null/non-list
  findings、全部 finding 无效、任何剩余 finding、raw-byte SRT hash 漂移或任一 typed receipt
  非 PASS 都阻断。
- exact-final SRT 使用**交付局部时间轴**，而声学 verifier 绑定的通常是带前后 padding 的源
  media。每个 `subtitle-span-acoustic-check-request.v1` 必须显式携带非负
  `source_media_timeline_offset_ms`，并把它纳入 evidence/request hash；实际裁剪必须执行
  `source_media_ms = delivery_local_ms + offset`。verdict/manifest 必须以
  `subtitle-audio-timeline-binding.v1` 同时记录 delivery-local target/context 和 source-media
  target/crop。字段缺失、负数、类型错误、请求重算 hash 不符、target 越界或旧 cache 未绑定
  offset 都 fail closed；branding intro 不参与这个 pre-burn 时间轴。
- 逐字取自本候选**已绑定结构化弹幕记录**的 sender / gift 名（`clip_context.structured_chat`）
  同样正向见证其自身 kana，见证类型 `structured_chat_name`。用户名的字形归平台记录所有，
  不由主播读音决定——她用中文腔念日文假名 ID 是常态，音频 `kana_similarity=0` 不构成反证。
  该豁免精确且完全：
  cue 内**每一个**假名都必须落在这类名字里，名字旁边掺入任何臆造日语仍 fail-closed。此门
  正是为了让"原版弹幕名字必须复制过来"成立，不得反过来惩罚正确复制。
- 交付字幕的时间轴和片头偏移见 [80](80-package-delivery.md)。

### 已审来源分离稿：未点名改字是诊断，不得成为新增发布条件（2026-09-09）

依据line947及2026-08-24/09-08的明确穷尽范围，C9要求是移除被观看视频的台词，未点名的
原主播词面须保持。不能一边在原稿门禁止改字，一边要求这些同音猜测必须定案才准发布。
已删的原稿快车道复核脚本复用已验证66→37来源投影，只对RETAIN_HOST且原文/时段
精确未变的context phonetic建议生成`original-preserved-final-review.v1`；scope builder与
`final_review_contract`的实际消费都独立重验repo-sealed原稿/action/原授权及原始诊断hash。

该独立schema记`ORIGINAL_SCOPE_CONFORMANT`，内嵌的机器结果仍是原FLAGGED/BLOCK/NEITHER，
不修改原文件、不伪造CLEAN/CURRENT、不声称听清或新增人审。完整来源分离仍按原CPA/action
证明；REPLACE_HOST_ONLY、新字、时间变化、源/owner/边界finding不享有这份文字保持范围。
完整discovery、零实际非授权改字、两层边界及源分离/timebase仍复用现有验证代码；provider
失败或独立非文字失败不能被该scope隐藏。普通自动稿保持原v2零未决准入，不新增默认豁免。

这只修原稿交付文本终验的适用范围，其他80/90机器/像素/声文/来源/授权/公开对账照常，
不授新BV或sameBV权限。其他候选不能靠复制candidate字段或旧scope receipt获取该范围。

### 局部听音附件的实际媒体前置检查（2026-09-09）

本页的声学证人、CPA 权威和媒体前置验收以本文件为准。

候选盲听的短窗先经现行`_crop_black_frame_audio`生成；该函数必须禁用FFmpeg stdin，
并在provider之前验证附件的真实音视频流、正可解码帧数、有限正时长与目标裁剪时长。
`ffmpeg`退出0、文件存在或只有MP4 header不构成可用听证输入。坏附件复用既有
`ENTITY_AUDIO_CROP_FAILED`，不调用provider、不伪造见证或改字。静音是合法证据，
不能以无语音/能量为零替代媒体结构检查；局部窗口和CPA最终文字权威保持不变。

### 听音回执须显示音频已被收进（2026-12-12）

送音频给模型的调用，供应商回执显示收进了这段音频，答案才算听过：Gemini 看
`usageMetadata.promptTokensDetails` 的 AUDIO token（Gemini 4 每秒 30），缺这项明细时用 promptTokenCount
减提示词估算（不足 3 秒的窗判不了）；MAI 看 `durationMilliseconds`，MOSS 看 `usage.input_audio_seconds`。不足送出时长
四分之一（Gemini 每秒 8 token）即 `AUDIO_NOT_CONSUMED`，按停顿处理：同模型再问、转下一模型或待听，不记 OK、不作复用，
账本行与回执留原因，第 3 步 PROCESS.md 核算行列出受影响窗口。Antigravity 回执没有分模态计数，不设此门。定义
`provider_failure_class.gemini_audio_check`/`asr_audio_check`，接线 `cpa_gemini_client.generate_native`、
`listen_windows.py`、`witness_windows.py`、`witness_asr.py`；测试 `tests/manual_lane/test_listen_audio_receipt.py`、
`tests/test_audio_receipt_gate.py`。

## 音频语言发现与纯中文误识别

普通文字终稿在外文字形审查前做一次音频语言发现：
每个精确音频/当前字幕输入只做一次整段语言及语义疑点扫描。语言以原音判断，纯中文或中文通顺均不能免检；
语义不通、像音译乱码而没有安全改写候选的 cue 也必须成为补听候选。
扫描只提供区间和疑点，不提供替换正文。仅候选走既有 `foreign_span_witness` 整 cue
候选盲听写（可沿用显式 native provider）和 CPA 闭集裁决、晚期 owner 登记。
音频确认的外语 cue 可按实际说话轮次向相邻 cue 扩展；不从字形猜测轮次边界，每个 cue
只补听一次，只有新的外语音频证据才继续扩展，中文邻句不会扩展。
普通纯中文只有一次扫描，没有逐 cue 听写或 CPA 调用。未决发现先保留原稿及原观察，
不由发现器预设非关键。审计绑定实际 padded 媒体、当前输出全文和未决源窗；源稿、
exact 与烧录后消费者沿实际 recut offset 投影到当前 cue（不沿用旧编号），由既有当前
内容风险分类判断原意反转、事实错误、伤害或非关键未知。非关键项同样是待修疑点，
须按 41 的解决顺序处理，不能披露放行；关键问题继续正常 typed 裁决，失败仍 BLOCK。扫描不可用如实记录
OBSERVATION_UNAVAILABLE，不能写 CLEAN 或把服务失败当作严重内容。
后继恢复重读同一观察和当前风险请求；同输入已完成回包按原缓存重放，不重整 ASR、
不赋予观察改字权，也不重置累计账。成功改字继续走专名保护和当前成片验收。

已复核的局部人工术语若出现未列出的误识别词面，普通 source truth 可先用整句语境
判断是否已表达同义词槽；不等价时，仅当原 surface 与人工 canonical 有至少两个
字符的词内共同锚点，才允许 CPA 定位一个唯一、限长的局部变体。替换只使用原人工
canonical，逐字保留其余正文、口吃与时间；完整源SHA、原条目、源窗、当前全文、
request/raw response/provider/parser 与保存重放全部绑定。没有锚点、整句替换、未知
或证据漂移仍不授权改字，最终字幕与speaker owner再次验证实际 before→proposal。
WITHHELD 检查点转 DELIVERY 的新增保护必须重放原阶段输入、重新完成当前审查，
保留最新 delivery 的全部未决观察与累计账；新人工词槽不继承旧整片 PASS。

## 已确认角色术语的正式显示（2026-10-17）

已确认的“姐0”“年上0”由当前 profile 的受管 caption display canon 显示为“姐零”“年上零”；不全局改数字0，不匹配“姐01”等标识前缀，也不把尚未裁决的“凌云”无条件替换。正常 exact gate 在审查前及实际新修订后复用同一显示归一化入口，保留原SRT、原typed修复及 display-successor 绑定；修改后仍要普通当前审查。冻结语义等价评分与正式字形验收分列，不能更改评分取巧。

## 未完成 package 的显式 SOURCE parent（2026-10-20）

- 代码：`src/autoslice/source_checkpoint_parent.py:checkpoint_parent_paths`——失败的 producer 在 `output_root/<cid>` 留给 SOURCE parent 的原生文件（source checkpoint、live authority、native budget、CPA journal）；与 runtime GC 的 published-input closure 共用这一份命名。

## 主播本人话里的重脏话（2026-12-13，频道主；Fable 裁定 h1213-nimade-consult v3 第二节）

她说脏话的次数极少，先验上大概率没说，只有非常确定才算（986580 第 23 句被三遍写稿 2:1 写成「你妈的」，而听了音频的识别写出四个音节，她说的是口头禅「捏麻麻滴」）。主播本人的一句话是重脏话词（词表和软化说法是频道档案 `manual_lane_channel.json` 的 `heavy_curse`，按词匹配，「妈妈」「爸爸妈妈的」「曹操」不算；念的弹幕/SC 原文里有这个词的不算）时：整句去掉标点、语气词（`doubt_policy.FILLERS`）和儿化「儿」后就是这个词，才比音节数，嵌在更长的一句里的直接挂起等人听；音节只有一个数法（`syllable_count.count`：汉字一个，裸 ? 一个，括号里的存疑标记不计）。听了音频的来源（必剪、剪映、MAI、MOSS 各自对这一句的读法，`step3_evidence._trimmed_readings` 再切到这一行；已做过的窗口听音回答；专门听音）任何一个音节数和这个词不同、或听音回答带问号/存疑标记，就是异议；三遍写稿不听音频，只算「三遍都写了这个词」，不算读法。三样都满足才写重脏话：三遍写稿一致，所有读法音节数一致且无问号，专门听音（`lane_rules.json` `curse_rule.listening_model`，不受 `listening.off_levels` 影响，现在空着）三遍回答都对得上；这一格空着时重脏话一律不自动写。不满足时：本片别处至少两句有软化说法、且有一个读法的音节数对得上它，就写软化说法；否则这一句挂起（`vote_pending` 的普通 hold，不另立状态，没有疑点行的先立一行），片子不封存，列给人听。写出的重脏话和改成软化说法的都列在包的异常页「重脏话」一节，不拦发布。

一个函数两处跑（`curse_rule.settle`）：第 4 步分好说话人之后（改写软化说法），复审落字与决定之后和第 8 步、封存前（复审把词写回去也会被拦；封存前只挂起不改字）。维护者 自己定稿的句子不管；OCI3 上全部 170 个已存成片目录（148 个有成片包）免费重放，只改动 986580 第 23 句、没有一条片被挂起。代码：`src/autoslice/manual_lane/curse_rule.py`，锁：`tests/manual_lane/test_curse_rule_1213.py`。
