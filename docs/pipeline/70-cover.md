# 70 封面

> **公开版使用提示**　本页也记录维护和历史流程。以下文件未随公开版提供，相关命令仅供参考。
> `audit_title_cover_choice.py`、`prepare_cover_font.py`、`prepare_cover_shabutton.py`

## 本步要求

执行者先读本节：一条一行，括号里是编号，频道主原话只在台账里；正文是参考。多步共用的要求只在一处写全，别处只引用。

1. 封面先用免费候选；都不合格才出 1 张 AI 图，生图用最新版。
2. 生图低频、按需，用 gpt-image-2.6-sunburst 或 2.5（U171，2026-12-01）。
3. 封面人物占主体；片中有经典动作的优先截它（U138）。
4. 封面构图按同行学多种，不许一律字上人下：一图可放两三块字贴说话人，不加放字黑条或大遮罩；封面不压主角眼鼻（U691）。
5. 多块字上下按说话先后（先说的在上，优先项），字要用上画面最大空白（放字或放大）；这些都改排法，不设门（U701）。
6. 封面字号不小于 120px 才算看清，多块字每块都同（U719）。
7. O 与 0 须分清：单独 0 画斜线（仍混换第二字体），多位数不画，只改画法（U722；Fable 12-07）；英文数字跟主字体、缺字才换（12-12），撞形记 COVER_GLYPH_AMBIGUOUS 交复审；180px 盲读（`cover_readback.py`）笑点主行零容错，副行 `<4` 字错 1 字或错 `>=2` 字/整行糊掉均 FAIL（`>=4` 字容 1 字微瑕记 `small`）；汉字误读切第二字体重画，仍不清的非块级切 `sans_heavy` 去白描边与 `<0.80` 小字号比免费重画，全不过报 `COVER_TEXT_UNREADABLE` 换构图重试。
- 另见 70 步（封面构图）本步要求第 1、3 条（字色字号字位轮换、先定构图再写字；U446、U608）
- 另见 80 步本步要求第 1 条（无转场封面编码并行；U25、U26）

`persona.md` 是已审核台账的标题/封面投影，只能显式 promote 更新；事实审核与入口见
[41 人设事实审核](41-semantic-repair.md#终审字幕之后的人设事实审核)，在途处理见 [80](80-package-delivery.md#资产写入先查绑定面)。

## 多块字版式

- 成对题封、多块上限与署名核对（V4.5/V4.6.2/V4.6.8/V4.6.11，`title_pair.py`）：写手内联产出 `cover_mode`（`giant`/`blocks`）与 1–3 行 `cover_lines`（`polish_of` 继承，`cover_is_subset` 拒标题删字子序列或 `>=80%` 近拷贝）；线式通用单行上限 9 字（随模板与实测字区收紧）。多块版式（`cover_blocks.py`）支持 **2–4 块、单块至多 3 行、单行至多 12 字、总行数至多 5 行**（`lane_publish/cover_rotation.py` 支持 `pack+blocks` 轮换）：各块自有色与倾斜、贴说话人直落画面，无黑条或大遮罩（U675/U691）；取各块过 120px 下限（`OTHER_FLOOR`）且笑点最大的排法，说话先后从上到下（`said_order`）优先，再比空处小、笑点大并放大余地，无序排法仅兜底（U701）。署名除嘉宾真名 `名字：台词` 外，允许 `SC：台词` / `弹幕：台词`（及频道粉丝名），由 `title_pair.cover_chat_quote_problem` 机械回查当场聊天记录（须在主播首句念读前真实发过 `t_s <= cue.start_s`、类型匹配且保留否定词，无前缀续行须属同记录或主播回应，防编造与事后复读弹幕倒灌）。
- 同图试排多块与 180px 盲读（`step6_cover_round.blocks_cover` → `manual_lane/cover_blocks.py`，远端 `cover_blocks_run.py`）：`giant` 不拆块，`blocks` 按 `verbatim_problem` 原字原序分块；每行须在字幕、封面字或标题中有据，排不下（含 `BLOCKS_NONE_QUALIFIED`）带容量回写一次（`cover.blocks_writes` 共 2 次，记 `rewrote_for`），仍不过留现行版式（`blocks_enabled` 可关）。成图经 `cover_thumb.post_render` → `assets/manual_lane/remote/cover_readback.py` 做 180px 裸眼抄字：笑点主行（`punch_line`）零容错（错 1 字或漏读即 FAIL）；副行 `<4` 字错 1 字即 FAIL、`>=4` 字容 1 字轻微笔画误读（记 `small`）、错 `>=2` 字或糊成别的话（`cost * 2 > len(folded)`）直接 FAIL。汉字误读走 `cover_glyph_redraw.redraw` 切第二字体重画；仍因清晰度 FAIL 的非块级候选走 `cover_glyph_redraw.legibility_redraw` 切思源黑体（`sans_heavy`）并排除白描边与多行 `<0.80` 小字号比样式免费重画再读；全部候选仍读不清报 `COVER_TEXT_UNREADABLE` 换下一构图重试。
- 复审不改封面字（60-title 第 14 条）：异议把题封退回第 6 步成对重写；封面图、`choose.json` 的 `cover_blocks` 与成片包清单（取现封面图 `cover_blocks.shown_cover_lines`）三处同字，`review_reach` 逐字守卫。
- 竖屏舞台与露脸裁切（12-11，1587650、213850）：窄于 16:9 的源帧在取帧与换帧时先经 `cover_stage.py` 按高度置入 1920×1080 正中、两侧同帧放大模糊填满，量脸框按同一 `geometry` 映射（`>=16:9` 原字节不动），窗口、重裁、免费版式与 1 张 AI 图均在该舞台上进行；背景裁切按 `cover_side.seat_face` 装下整脸，画布内主播脸不足 85% 以 `BACKGROUND_HOST_FACE_CUT` 拒出。
- 护脸 `160px` 整脸优先阈值（技能 `face_zones.py` + `cover_blocks.py`，requirements §12 ④）：主角与嘉宾上 `62%`（`EYES_NOSE_FRACTION = 0.62`）眉眼鼻任何版式零像素不可碰；排布先求主角**整张脸 100% 不碰**，只要整脸不碰时笑点字号已达 `>=160px`（`CLEAR_PUNCH_ENOUGH = 160`）就死守整张脸不压嘴；仅当整脸不碰达不到 `160px` 且放开嘴和下巴（`lower_ok`）确实能让字更大时，才允许自然压过嘴部/下巴。细则见 [70-cover-layout.md](70-cover-layout.md)。

## 非歌切的现行候选工作流

已拆到 [70-cover-layout.md](70-cover-layout.md)：普通非歌切的候选流程与评分、构图样板（容量、放不下时的顺序、轮换与重复）、联动嘉宾。

## 私有素材准备与单候选验收入口

仅在部署 owner 审查后的安装窗口准备运行资产，不改共享 skill。字体准备与 producer/portable
消费者共用 cover_private_font.py 的来源合同：官方 HTTPS 下载，或频道主明确批准的唯一一份
本地文件。批准本地分支不是通用镜像/任意本地字体入口，不伪造官网下载记录；已完成的生产
安装无需重复执行。以下 create-only 命令仅供有权安装的 owner 在批准窗口使用：

    python3 scripts/prepare_cover_font.py --approved-local-file --out PRIVATE_REEJI_DIR
    python3 scripts/prepare_cover_font.py --source-page OFFICIAL_REEJI_PAGE --download-url OFFICIAL_REEJI_DOWNLOAD --out PRIVATE_REEJI_DIR
    python3 scripts/prepare_cover_shabutton.py --skill APPROVED_SKILL_DIR --out PRIVATE_SHABUTTON_DIR

LIDOUSHA_COVER_FONT_BINDING 指向字体准备工具输出的 cover-font.json；
LIDOUSHA_SHABUTTON_MANIFEST 指向沙按钮 source-manifest.json。沙按钮缺省位置为
/opt/bilive/private/title-cover/shabutton/source-manifest.json；未安装时仍可使用官方25张和实际视频帧，
显式配置了路径却缺文件或 hash 漂移则失败，不能静默吞掉坏配置。已安装的沙按钮及官方表情包
HD/alpha 全部进入候选来源清单与普通 checkpoint 身份。

审查并部署后，由整合窗口选择一个真实非歌切 candidate，经普通 producer 的题封阶段生成，
记录实际文字/图像 provider 调用、候选原始 CPA 回包、choose.json 与缩略图；本步骤不会授权发布。
针对其 publish JSON，可使用下面的只读入口重放单条成品；包已搬迁时补 --package-root：

    python3 scripts/audit_title_cover_choice.py --publish-json PUBLISH_JSON --out PRIVATE_READBACK_JSON
    python3 scripts/audit_title_cover_choice.py --publish-json PUBLISH_JSON --package-root PACKAGE_ROOT --out PRIVATE_PACKAGE_READBACK_JSON

入口没有离线字体放行开关，不发模型请求、不上传，输出 create-only 回执。之后仍执行
80/90 的包审计和独立题封联合 QC；离线假 CPA 回包、替代字体渲染或通过单元测试都不构成
一次真实候选验收。真实单候选的生成与联合 QC 由另行安排的部署验收窗口完成。

## 锐字真言体与像素安全

普通非歌切按 skill `render_cover.py` 的渐变字、白/深色/双层描边、软阴影、2–4°倾斜及线式或多块主次渲染（实现为 `cover_style.py`）。现行 `render_cover.py`（`select_cover_font`）已按字数、语气与版式在三款 SHA-256 核验超粗字体间自动路由与轮换：`zhenyan`（锐字真言体，受管私有目录绑定，不随公开仓分发）、`rounded_heavy`（`ResourceHanRoundedCN-Heavy.ttf`，SIL OFL 随仓分发）、`sans_heavy`（`SourceHanSansSC-Heavy.otf`，SIL OFL）——大字狠话（`giant` / `giant_soft`）轮换锐字真言体与资源圆体 Heavy（`SC：` 前缀行避开 `zhenyan`），多块对话（`blocks_short` / `blocks_dense`，实字 `>=16` 或 `>=3` 块为密块）优先资源圆体 Heavy 与思源黑体 Heavy，自动跳过 `recent_font_ids`；缺字、斜线零易混或汉字撞形时按 `SECOND_POOL_ORDER`（`sans_heavy → rounded_heavy`，兜底 `ZCOOLKuaiLe-Regular.ttf`）切第二字体。私有锐字真言体只留非 repo、非 symlink 的受管私有目录，不随 Git、包或
OSS 导出。cover_private_font.py 同时用于普通 producer、portable choice 审计和字形像素重放。
官方分支保持 OFFICIAL_DOWNLOAD 与真实 reeji.com HTTPS 页面/下载记录；另有唯一批准本地分支：
USER_APPROVED_LOCAL_FILE，来源 运营方本机的字体文件（路径不随仓分发），
1433148 bytes，SHA-256 ec8523db8f8373eb49e0fa87da5fd12c4d0d0896f2072a220c578c0e778d10da，
实际 ZhenyanGB / Regular / face 0。来源诚实记录 https://github.com/wordshub/free-font、
频道主明确批准及 download_url=null；不能借该分支接入未知字体或伪造官方 URL。
scripts/prepare_cover_font.py 的 --approved-local-file 只读这个固定来源并核验精确字节，
不接受调用者任意指定文件；输出 create-only 私有副本和 binding。该工具不修改服务或系统字体。
默认受管 binding 为 /opt/bilive/private/title-cover/fonts/cover-font.json，可由部署 owner 用
LIDOUSHA_COVER_FONT_BINDING 显式指定另一个非 repo 私有目录；本地批准分支只能从 binding
同目录加载固定 REEJI-ZhenyanGB.ttf，binding 的 font_path 必须相符。可额外固定
LIDOUSHA_COVER_FONT_SHA256；来源、字节数、hash、family/style/face、缺字和最终像素逐门验证。
缺少有效私有绑定不能转用系统回退字体或包内自选路径。取得字体不等于已安装生产。

最终画布1920×1080，线式版式文字全部实际像素（含描边、阴影）横向260–1660（多块版式横向安全区96–1824并避开四角界面区），梗字及各文字块至少120px。
manual lane 的 `cover_pixel_audit.py` 对每个候选重画字形、描边和阴影到原背景，核对最终 RGB 并保存文字蒙版；超界、裁断或像素不符就拒绝该候选。它是候选生成时的检查，不替代下述可移植包的独立审计。
独立审计从部署方字体绑定解析实际文件，重放 render spec、glyph mask、背景与最终 RGB；
不能只相信 bbox、字号或“已用锐字”字段。明确冻结的旧封面返修和歌切继续按原字体/布局合同重放，
不伪装成新 skill 产物。下面涉及旧 schema 的具体恢复规则只约束其明确历史合同。

历史 lidousha-cover-punch-semantic-review.v2 未声明新 shape_contract 时，公共消费者按冻结的
2–12 canonical 字且不超过9全角字宽、禁冒号合同重验，不重签旧回执。新生成写入
shape_contract=lidousha-title-cover-punch-shape.v1；skill.candidates 线式版式保持单行 1–9 字符、禁句内逗号的新门（成对内联支持 1–3 行及 `blocks` 2–4 块、单行至多 12 字、总计至多 5 行），即使回执来自旧 D、未带该字段也不能放宽。未知合同、schema、来源/
文字/hash/重试谱系漂移继续拒绝；此兼容分派不替代原语义、route 或最终像素审计。


本文件是封面步骤的**分步权威**。cover skill 只提供操作方法；
memory 和日期化报告只作历史证据，不能覆盖这里或当前代码 schema。

当前 CPA 封面图片模型按 之后生图换成 2.6 的指令统一升级：普通 images/edits、redraw、
polish 和 cover-only 再生成共同使用 `src/autoslice/cover_generation.py` 的模型选择器，
默认首发 `gpt-image-2.6-sunburst`，兼容后备为 `gpt-image-2.5`（本步要求第 2 条，U171）。模型名与可接受回执链
统一定义在 `src/autoslice/cover_image_models.py`，生成与验收共同消费。CPA 提供 Sunburst 与 Flare，
普通制作选 Sunburst；`gpt-image-2.6-flare` 可显式单模型使用。只有现有显式 model unavailable
识别门确认首选不可用，才允许第二次请求 2.5；认证错误、429、timeout、5xx、空结果和
像素不合格一律不能触发旧模型回退。`CPA_IMAGE_MODEL` 显式 override 能力保留，空白值
按默认处理；生产必须核实 launcher/systemd/实际调用的有效首选为 2.6 Sunburst，不能只检查 env 文件。
更换默认模型须核实一次真实图像接口回执；模型目录列出该名称不代表接口实际可用。
旧产物与历史回执保留原模型与 attempted_models；历史 `2.5 → 2`、`2 → 1.5` 兼容不代表普通生成可走旧首选。请求名与上游身份分记，reported_model 缺失记 UNKNOWN。生图与视觉看图分属不同路由：看图与视觉判官默认 `gpt-6.2-sol`（Sol 不可用时回落 Gemini，U594），没答成换兜底模型与缓存隔离见 [41](41-semantic-repair.md)；普通非歌切按 lidousha-title-cover 候选流执行。

封面制作、返修和历史产出诊断的操作方法见共享
agent-toolkit 里的 `lidousha-title-cover` skill（公开树随带它的脚本，见 `skills/title-cover/`），
包括从真实看点确定画面事件、查实际请求与终图；调用和验收仍走本步骤的当前路由与强制层。

用约 240px 宽的实际缩略图核对图文能否共同说明一个看点；漂亮画风、具体道具与文字可读
各自通过，不证明点击或播放收益。复盘保留源日、公开日及当时封面/媒体版本，不能用返修后
的现图解释旧版首 48 小时表现；不把先后换图观察称为随机 A/B 实验。
局部返修可显式传 `--style-ref` 选择独立 STYLE_ONLY 样张：正常请求实际发送并记录 hash，
它只授权视觉语言，不替代当场身份，不成为所有新片的必需输入。

字幕返修的 `reuse_cover` 只有在恰好一份现存封面及其合法字节绑定回执均可结转时，
才返回 `REUSED_COVER`。无封面、候选不唯一或回执失效返回 `BLOCKED_COVER_REUSE`；
接续正常封面步骤，不把空路径解释为已完成，也不自动重画已发布封面。
published sidecar 的结转必须先有合法 `recovery_publication_authority`；首次投稿不能因
`skip_cover` 或邻近旧 PNG 而进入该分支。私有 prepared 后继沿 80 的显式
`reuse_cover_source_record` route，不伪造原 BV authority。

正常导演/生图冻结当前 `input_binding`，生成期间字幕变化即拒绝。生成记录的
`request_sha256`/`response_sha256` 绑定产出最终像素那次实际 redacted 请求/响应；身份重试
以最终请求为 current，保留被拒初稿历史。stage 的 `current_binding` 再绑定最终题、SRT、
故事、研究输入和实际封面字节。旧图结转只保留像素及原见证，仍须当前联合审查，不能续期旧 PASS。

cover-only 普通 CLI 的 `--final-srt`、`--story-contract`、`--editorial-research` 在 provider 前
读取完整当前正文与对象；与 `--bind-package` 的实际同 stem 文件冲突即拒绝。导演消费相同
最终正文与研究适用输入；文件生成期间漂移不得绑定输出。
maintenance 注入 `state_transition(candidate_id, expected_record, transition)` 时，沿普通 CAS
短租约预扣既有 bounded/lifetime 预算、出锁生成、入锁复查文件/发布 authority 后调用原 binding
journal。未接此 callback 的旧 caller 保留原外层 lease。孤立 generation、输入快照及其状态 hash
保留；成功生成后、绑定前中断时，普通下一次维护读取原结果，不再占 provider slot。已到预算 cap
仍可绑定合法原结果；原输入、指纹或见证漂移则不得复用。绑定后、状态写回前中断仍沿原 journal 恢复。

`assets/lidousha/cover_repair_plans/history/` 只保存已完成或已取代的 hash-bound
证据，全部带 `do_not_execute=true`；repair CLI 会 fail-closed 拒绝。当前修复计划必须从
当前 state/artifact hashes 新建，不能复制历史候选、标题或路径。

## 当前路由优先级

> **历史第一代（gen1）与兼容重放契约归档**：以下各节仅约束旧 schema 历史包重放与兼容审计（背景总览见 [../history/gen1-legacy-contracts.md](../history/gen1-legacy-contracts.md)）；现行生产统一走上方 manual_lane V4.6.11 成对题封与多块候选工作流。

局部返修说明，导演 CPA 与
实际生图请求都须消费同一说明，并在生成记录保存内容及 SHA。它只纠正可选画面细节，
不能覆盖已验故事、当场身份或频道画风；仅将意见写在旁边的报告里不算执行。
新图仍须看实际像素并走原终检，不能因提示包含返修意见就认定问题消失。

显式重放旧 cpa_redraw schema 时，原导演及生图请求继续核对 channel profile 的 `cover_art_direction` 资产及其中的研究 provenance。研究只提供“谁遇到什么、如何回应、当场/过去转述/游戏/假设模态、图文如何互补”等编辑问题，不证明固定画风、固定布局或点击收益；导演 CPA 必须针对本条故事返回一条 `APPLY`/`DO_NOT_APPLY` 选择及理由。故事决定表情、动作、物件、布局和视觉语言，旧雷公电母封面的粗深蓝线、浅青纸感、粗漫画比例或粉/黄字只能作为有条件的历史候选，不能成为永久风格门。源图仍负责当场人物身份、服装和配饰；无字背景仍由生图生成，字层仍由受信字体确定性渲染并记录实际 palette。最终验收须把标题、StoryContract/正文和当前最终像素交给 CPA 判断研究选择是否适用、谁遇到什么以及图文是否清楚；资产存在、格式/hash 通过或 AI 路由成功均不代替该语义判断。歌曲、游戏主体、真实多人关系及显式截图路线继续遵守各自合同。
旧整帧重绘返修的导演说明也须按 HOST_ONLY 编排；被评论的游戏剧情不能使导演继承游戏截图、小窗或第二角色构图。人物参考和生图提示均只授权主播，以有来源的非人物物件及评论反应表达事件；物件中的脸、嘴、手仍属另一人物，不能用道具名绕过参与者约定。游戏主体与已验多人路线保持各自范围。
HOST_ONLY 限制参与者身份，不限制同一主播的绘制次数。明确的先后状态对照可画同一主播两次，
每处保持当场可见外观和穿戴，不能暗示第二位真实参与者。无人形屏幕或明确的编辑符号可以
表现她在评论的内容，不能冒充真实游戏截图、补画游戏人物或把故事全部交给文字层。
以回看或评论旧素材的当前反应为主体时，封面故事要把被观看的原片事件和本次主播的当前可见反应、立场、
重新解释或结论分开：旧事件是语境，不要把它画成现在新发生；一个有来源的当前反应或收口就足够，不要求
原片 inset、多分格或重复升级。完整、有来源的转述/叙事型故事若自身有具体落点，可以直接把被转述事件
作为故事主体，保留真实主语、过去时间或假设模态，不强求当前观看反应或现实现在发生。保持实际主语、时间和模态；建议/假设/将来保持原模态，游戏、作品/虚构角色的情节、
作品内关系或 CP 设想不自动证明主播/现实人物已经发生的经历或现实恋爱关系；确有来源的主播转述、当场
VTuber 互动、虚拟表演或 3D 动作仍可按实际语境描述，但游戏角色、CP 设想或虚拟身体动作不自动升级为
主播/现实人物的现实经历、现实身体或恋爱事实，也不能仅因旧事件存在就补造当前动作。
正常导演、生图和最终身份检查消费同一范围；身份不明、服装漂移和虚构事实仍须拒绝。
旧整帧重绘返修默认只传当场身份参考；样张既不默认注册为 profile 输入，也不进入必需 fingerprint。独立选用样张时才传入并记录 STYLE_ONLY。原成功流程为身份帧仅授权人物、导演根据具体故事选择视觉语言和动作、生图后只修局部错误、受信字体确定性加字。源帧的画风、背景与小窗构图不继承到普通重绘，具体反应优先于默认害羞微笑。最终像素检查不得把漂亮脸、汗滴、闪电、背景、空屏幕或配色当作事件已经表达；应判断目标、对象、前后变化、参加者数量、条件和模态是否清楚。若本次生成声明采用样张，须作为独立 STYLE_ONLY 图像实际发送，与当场身份参考分别记录 hash；联合 QC 只比较本次选择的 visual language，缺失或漂移的已声明发送证据仍拒绝。样张不授权复制旧片雷电、道具、服装或文字。使用样张的自动身份/构图修复应再次发送它；最终包只消费产出最终像素那次请求的实际参考绑定，不能结转被拒绝初稿的样张列表。导演的明确局部否定句如 `never tongue-out` 或 `without a smirk or tongue-out` 不应把原本有效的惊讶表情整体替换为默认微笑。原成功案例的生成/导演/逐轮修正流程应以其真实历史记录复原，不能从后来的带样张返修推导所有成功案例都需要样张。

杂谈截图可以用同片说话人的真实神态与具体提问、回应或引语共同表达故事。台词是否有来源由字幕和故事事实检查负责；图像终检不能仅因静帧未演出台词中的人物、物件或动作，就推断台词虚构或图文无关。只有人物名、空泛口号、主体缺失、具体图文矛盾仍须拦截，身份正确或笑容本身不是通过理由。强制 screenshot/polish 路线可采用现有 hash-bound source-composition 回执中的主体及完整脸部证据，不得被旧运动几何标记覆盖；缺证、hash 漂移或脸部不安全仍拒绝。

标题—封面联合检查使用同一判断范围：普通室内或虚拟直播背景没有被标题提及，不单独构成
图文无关；仍须指出具体矛盾、虚构的场景断言或抢占主体的元素。已返回的失败回执保留原文，
不能由程序清空其 `unrelated_or_misleading_elements` 或重标 PASS；规则接线修复后才另取新回执。
联合检查同时消费当前包已匹配封面投影的 StoryContract `selection_hook` 与源/语境绑定，
将实际问题中的事件上下文保存并 hash 绑定到回执；上传时重验该上下文，标题省略的背景
不能被当作内容不存在。故事摘要不预设像素或画风通过，具体虚构和误导仍由当前 CPA 判断。

联合检查涉及主播身份时，须消费当前包已绑定的源图—最终封面身份见证；先重验同候选、
同最终封面及包内源图/对比图/原始 CPA 回执的哈希和完整裁决，再将其作为身份参考传入。
不能省略已有参考后要求模型只凭发色、熊猫元素或标题猜身份，也不能用旧 PASS 自动填
联合检查结论；当前封面的文字、构图、图文一致性及可见身份冲突仍由新的 CPA 调用裁决。

- 普通非歌切 auto 走上方分阶段候选。游戏保留真实内容与主播；人物到齐、来源和不补造他人继续验收。
- 旧 screenshot_direct/polish schema 的返修按原故事与真实素材尺寸重放：`source-led` 保留完整源帧，用当前字体实测紧凑标题带，合成前比较布局可保留的源图大小；横向素材放进侧栏明显缩小时回退 footer。poster、overlay 与最终 art_direction 消费同一个布局/文字区。中央 4:3 源画面完整、不被文字覆盖，背景只延展源色调，不强制卡片或图形皮肤。指定的历史样式与关系型整帧 compositor 可忠实重放。卡片、配色轮换不算构图多样性。截图直出必须记 `image_generation_used=false`、`image_gen_model=none`，不得伪造生图回执；实际轻修/重绘才记录真实 CPA `images.edit` provenance。路线失败保留证据并修复，不能用未经审阅的随手截帧冒充成品。
- **游戏场分叉**：游戏场的截图封面不要求主播占画面主体；画面本来就是游戏，只要截图足够有趣，主体就是游戏——本场 `session-game-context.v1` 已 RESOLVED **且**本条选帧探到固定面捕小窗 `camera_window_bbox_frac` 时判为游戏场（两条缺一即按谈话场，fail-closed，不新建探测器）。游戏场的见证与终检都改问「小窗可见可辨 + 画面本身有事件」，`subject_confident=false` 与累计动作热区超过半屏**不再**构成重绘理由，路线走 camera-window 分支的截图 polish，物化保留**整幅**游戏画面（裁成她的小窗会丢掉频道主要的游戏主体）。
- 形象铁律：以当场直播形象为原型，只改动作/表情/Q版；禁加饰品服装；多人场景主体锁定李豆沙；表情永不吐舌头。
 HOST_ONLY 重绘使用当前 source-composition 见证的主播 bbox 原比例像素作为生图参考，
 不把小窗扩成 16:9 后混入旁边角色；参考裁片绑定原帧、bbox、见证回执和输出 hash。
 最终身份见证仍比较完整源帧和最终封面，逐项核对当场可见服装层次、衣领、领结和头部配饰；
 主播脸正确不能抵消借用另一角色服装或丢失可见配饰。姿势/Q版可变，不补造源中不可见特征。
 当前 HOST_ONLY v6 回执逐项保存源图可见特征、成品同部位观察及比较范围。源中特征所在部位
 被构图裁出或真实遮挡时，明确记为不可比较，不声称隐藏特征仍保留，也不强制近景露全身；
 同一部位可见而特征缺失、换装、借用或无法辨认，仍须阻断。必须至少有一项实际匹配，
 所有实例均比较，具体冲突清单不得程序清空。旧 v5 PASS 只按其原有更严格合同重验，旧 FAIL 不改签。
 重绘参考裁片与完整源帧终检参考分别保留，打包不能换绑；新见证必须消费当前像素与范围合同。
 已完成重绘仅被身份门拒绝时，可用成对 job-scoped `AUTOSLICE_REVIEW_COVER_FAILURE` 与
 `AUTOSLICE_REVIEW_COVER_FAILURE_SHA256` 指定原生失败回执。普通入口重验原输入、依赖、
 请求/回包与像素，仅作新的当前身份审查，不重生图；旧 FAIL 与原像素保持，当前失败仍阻断。
 已成功的原生图可用成对 `AUTOSLICE_REUSE_COVER_RESULT` 与 `AUTOSLICE_REUSE_COVER_RESULT_SHA256`
 指定原 result；普通消费者核当前标题、字幕、媒体、故事、选项及非代码资产，重验全部原始
 请求/回包、依赖与像素，再运行当前必要 QC。代码修复不单独触发重画，输入或资产实变仍拒绝复用。
- 歌切 `song-clean` 的终检消费歌曲场景，点击动机由真实演唱主体与可读《歌名》共同承担，不要求杂谈事件、反转或附加口号。身份与构图仍逐项验收：当场头套、面具或非人头部须按源图保持其佩戴与遮挡关系，不能用历史人设补造隐藏脸或把头套改成手持道具；清晰度检查覆盖实际可见头部，不要求揭开源图原本遮住的脸。新裁切、字层遮挡、身份冲突或图文矛盾仍拒绝。失败回执保留，新像素须由新实际见证裁决。
- 内置生图重绘的源图脸部不完整判定只决定截图是否可用，不单独否决重绘。仍须保留绑定源图的真实构图回执，并通过绑定源图与最终封面的身份见证及真实生图来源检查；身份无法辨认、见证缺失或哈希漂移继续阻断。
- **源图眼罩是身份特征，不是缺脸**：当 hash-bound source reference 明确显示角色原本以眼罩遮住一眼时，眼罩属于 intentional occlusion。source-composition、screenshot-polish 最终像素脸部门与 final-host identity 门不得仅因被眼罩覆盖的眼睛不可见就写 `FACE_INCOMPLETE`，也不得要求重绘揭开或凭空补出隐藏眼睛。仍必须确认可见眼、眼罩本体、嘴、下巴与脸部轮廓完整在画面内，且没有被画面边缘、卡片、已渲染标题或新增物件遮挡。Q版或其他重绘必须保留 source-visible 眼罩、当场服装层次、发型和发饰；历史 FAIL 回执保持不可变，规则修复后只以绑定新最终像素的新回执重新裁决。
- 同场创新按故事表达判断：`cover_diversity_slot` 仅给缺省布局/强调色建议，模型的有效选择可覆盖；六背景家族仅留显式历史样式重放，不再默认轮换，背景不撞色不等于多样性已完成。截图的有效 layout/title_style 不依赖 AI visual_brief；`art_direction.visual_brief` 在需要生成图像时选择镜头尺度、叙事次序、主次关系和质感，并由实际生图 prompt 消费；需要原型对照时，明确同一人的时间分格与真正多人联动的区别。真实人物、服装、故事事实与无伪字约束继续有效。
- 显式旧 schema 返修的版式按原合同选 left-split/right-split/banner/footer；短梗字先用受信字体算实际字号，够 120px 就保留所选区，装不下才在生图前换宽区，叠字时不偷换构图。歌切保留 song-clean。`title_style=clean` 使用 committed 字体链中的 SmileySans 优先、不额外旋转的奶油字与已知细描边；默认 outline 仍可用。两者都由同一 render spec/glyph mask/逐像素重放验证。双行副句保持八成字号，避免反差的后半句在缩略图里消失。
- 旧 v2 合同的 talk 封面（含自动标题、频道主手定标题与 same-BV 冻结投稿标题）
 采用 每行1–9字、共1–2行的原话/质问/反差梗字，配能说明事件的图像；历史高播放样本不构成大脸、配色或CTR最优的因果证据；
 投稿标题 authority 只冻结投稿字段，不授权把完整长标题塞进封面。只有另立且绑定
 exact `cover_text` 的 `lidousha-full-text-cover-contract.v1`
 （`authority=REVIEWER_EXPLICIT`、`scope=FULL_TEXT_COVER`）才可要求封面全文；歌切恒为
 `《歌名》`。
- 封面增量复核必须把父/当前封面分别 hash，并从实际像素计算 changed bbox；只改标题字或局部图层时，
 只有声明 ROI 完整覆盖 bbox 才可复核该 ROI。bbox 越界、画布尺寸改变、无法读取像素或未提供
 ROI 都必须回退整张封面复核；不得因 raw 文件看似只改了几字节就跳过像素检查。该范围 receipt
 仍不能替代当前封面 route、最终像素和 title-cover joint-QC gates。
- **竖屏通常不适合直接裁成横幅，应先评估真实画面是否可用**。2026-08-10 的要求：
 不是所有封面都要截图；竖屏直播通常不适合截图，通常只能重绘。旧文档把“通常”
 扩张成了“竖屏一律重绘”。显式截图例外仍不能只由 `h/w >= 1.2` 就断言没有
 好截图。只有源帧身份、脸完整、可忠实裁成可用主体的真实见证成立时，才允许竖屏继续
 截图路线；无有效见证或几何不适用仍重绘。不得为坚持截图把脸/头裁掉，其他多人/game
 专项门及最终人物/像素验收保持适用。`VERTICAL_SOURCE_MIN_ASPECT_RATIO` 的旧无条件路由若仍
 存在，属于待对齐的实现差异，不能借旧注释覆盖新要求。
- 历史选帧器的全屏 motion z-score 只用于发现动作，不能让切场、白雾、加载页等瞬时
 运动离群值压过故事讲话帧。旧实现只保留历史诊断用途；新普通候选按最终字幕时间取视频帧，
 不读取语音能量；最终选帧还须由 CPA vision 首选见证对实际像素确认主播脸完整/可用、画面不是
 空白过渡；只有 CPA 图像调用不可用或输出不合约时才允许 AGY 作披露失败原因的后备。两者均
 失败即换帧重做，不能因确定性 score 较高而放行。
- 显式旧 v2 路线在决定路由和生图前，必须验证绑定实际 reference 的 source-composition
 见证；CPA 不可用/不合约时按既有规则披露 AGY 后备。证据、路由或身份几何无效即拒绝。
 脸不完整或主体无法忠实裁切时先尝试换帧/全幅不裁，仍不合格才可重绘。最终 v3 不能因 witness 不可用就静默
 跨线为截图。**「源图没有承担 StoryContract 的反应」不在
 否决集合里**：故事由
 `narrative_presentation → COVER_TEXT` 承担（见下文），反应缺失不单独触发 polish 或重绘；仅已选择且有具体故事优势的截图例外可用帧走 direct，
 不适用时再换帧——把它当截图准入前置。
 旧单人截图路线必须按当前可信 CPA identity bbox 和 source reference 处理；不允许裁切时
 先尝试绑定原图的全幅不裁 compositor，失败才可重绘，见证无效仍须拒绝。游戏全幅及
 关系型多人 proof 保持各自合同。16:9 裁切退化整帧时须按同一来源构造 identity card；
 连该裁片也退化时只可由显式包装器如实回退全幅，不能伪称 crop 成功。
- **旧 HOST_ONLY 返修不是“主播最大即可”**：在显式重放旧合同的谈话场 StoryContract 中，
 `cover_fallback_mode=HOST_ONLY_GENERIC/HOST_ONLY_RELATION_EXPLICIT` 时，最终像素只能出现李豆沙。
 旧视频面板、小窗、头像、截图中的人物、局部脸或作为次要装饰的可辨识真人/虚拟角色均须由
 hash-bound final-pixel witness 明确判为不存在；即使李豆沙仍是最大主体也不能 PASS。单人 identity
 crop 已排除的角色不得被后续两区版式重新塞回。`VERIFIED_DUAL_STREAM_FRAME` 的真实多人任务继续
 走 required-participant inclusion/no-crop 合同；已证游戏场继续保留完整游戏画面与主播小窗，二者
 都不得被 HOST_ONLY 规则误伤。
- 返修不得单向吞掉截图路线：cover-only repair 在付费生图**之前**先看被顶替的路线。原路线
 是 `screenshot_direct/polish` 且其 hash-bound 像素仍在盘上时，通用重绘 fail closed 报
 `COVER_SCREENSHOT_ROUTE_REPAIR_REQUIRED`，须按截图路线返修；
 像素已丢时重绘是唯一出路，但必须落 `cover-repair-route-displacement.v1` typed 披露。
 `actual_treatment` 永远如实记实际产出的路线，绝不把重绘字节记成截图。
- 上述入口对原生 `screenshot_direct` 只开放**文字层重排**：原背景字节及
 `screenshot_graphic_poster` 变换证据完全不变，文字、源帧、路由与其余冻结权威仍逐项核对；
 新最终像素须重新通过脸部、主播身份、字形与联合检查。`model/image_gen_model=none`、
 生图 planned/attempted/used 全为 false；不能把 direct 改标为 polish 来通过修复器。
- 已有 direct 背景上的新梗字可走 `screenshot_punch_successor.prepare_successor`：须提供
 当前记录的原始字节、绑定同一故事和封面文案的真实 CPA v2 语义裁决，以及新像素的脸部和
 主播身份回执。绑定器逐项对照当前包权威；标题、字体、设计、源帧、背景字节及变换证据
 保持不变，只允许已裁决梗字的重新排版和 hash 相同的文件路径迁移。审计重读原始记录、
 裁决和像素文件并重放字形；联合检查仍由发布步骤独立验收。
- 路由证据的逐项拒绝理由必须带**这一帧**的真实判据（见证 verdict 的 reason 原文、场景类型、
 分数、情绪命中、主体几何置信），查表模板只能作后缀；只有模板串的 `rejected_reason` 视为
 「默认/自动选择」充数，不满足下文的逐项记录要求。
- **梗字不必是标题的连续子串，也不必与标题一致重复**：
 梗字不必是标题的连续子串；封面字块里的梗字可以和标题不一致，承接解释原因或补充说明，不需要与标题重复——**出处据实**：抽取式（逐字连续子串）硬约束**从来不是频道的
 要求**，是 2026-07-21 `409e22f` 实现梗字模式时自造的「防 LLM 编造封面字」机械代理
 （原 docstring 自述），2026-07-28 `e35b74a` 又在终审层复制加固。梗字允许改写、缩写、
 换口语说法，第二行尤其鼓励承接**解释原因或补充说明**而不是重复第一行。
 防编造动机仍然成立，改由判官的第四项布尔 `no_fabricated_fact` 承担：梗字里每个具体
 指涉（人/物/动作/数字/结论）都必须由完整最终字幕支撑，不得新增片中没有的
 人物/情节、不得把推测写成事实、不得升级程度或结果。该字段缺席即视为不通过（fail-closed），
 回执 schema 因此升为 `...semantic-review.v2`；v1 老回执过不了 v2 校验，会强制重打终审。
 「直接抽取原文」仍是合法且常见的写法，此时下文的截断护栏照旧生效。
 截断检查保留原文物理行边界；下一行开头的引号不构成上一行截掉宾语的证据。
 同一行左引号前截断仍拒绝，完整语义和反编造仍由当前 CPA 回执验收。
- 短梗字不能只过“每行 每行1–9字、共1–2行”的词面门。选择器必须把完整最终 SRT
 连同待检查的标题和封面字交给 **CPA 文字模型**做最终语义裁决，并落盘
 hash-bound `lidousha-cover-punch-semantic-review.v2`：陌生观众只看最终 1–2 行也必须能
 理解一个具体、可点击的钩子和点击理由。钩子可以由具体事件、动作/冲突/荒诞因果承担，
 也可以由有来源的主播原话、具体反应、persona 口吻或同一话题的立场反差承担，不要求
 缩略图复述完整前因后果。两个分别合法但合起来不成钩子的碎片
 必须改选；CPA 不能用“背景也许会画出道具”补文字语义缺口。
 裁决不可用、证据缺失或写不出任何自足梗字时必须重试或阻断；
 不得因标题是人工权威、`cover_punch_allowed=false`、回执为空或回执失败而把长
 `cover_text` 当作封面放行。CPA 在这里没有音频/图像输入，只裁决文字语义；
 每个 CPA 终审片段还必须本身就是一条可直接渲染的物理行（最多 9 个字符）；
 过长时由 CPA 改成更短的写法（缩短原文片段，或另写一句同样有支撑的短句）；封面嵌字
 嘉宾原话署该句说话人和联动记录能确认的真实人名。身份未定就舍去这行。采用“名字：原话”的冒号结构；需要分句时使用 CPA 的两行结果，renderer
 禁止再从中拆开专名、词组或句子。
- **分行权威等级（机器已实现）**：切点合法性只由权威定义——作者显式
 `\n` / CPA punch 段 / full-text contract / 已验证 `word_atoms` 点集。**宽度平衡器
 只能在合法点集内选择，绝不发明切点**；talk 无 contract 时 layout 的 `max_lines`
 排版预算按缩略图合同封顶；`word_atoms` 缺席时短文案锁单行，撞字号下限即阻断并转
 梗字评审重跑（CPA 给语义切分 + punch 路径先选择可读文字区，再按同一区生图）。
 此前「多行换大字」的排版预算（左右分栏 8 行）与本合同从未对账，加上「无梗字即把
 整段 `cover_text` 交平衡器」的自动回退，两者联乘产出过 3–8 行的成品，且全部落在
 `cover_text_mode=full` 路径，punch 路径零违例。
 “逐字来自原文”也不足以证明语义完整：若抽取片段在原文中正好结束于
 引号、书名号或括号左侧，说明它截掉了紧随的语义原子，确定性文字门必须拒绝。
 首行切点若把紧随的关键指称对象整体排除在外，同样必须
 fail closed；合格抽取需要完整保留该对象及其修饰内容。**无合格短文案不回退整段**
 （修正：此处原写「回退完整 `cover_text`」，与上文 :44-45 的禁令直接矛盾，
 这条政策缝正是这类截断问题的成因）——有界重试让 CPA 改成更短的写法，仍无则候选降
 `PENDING_COVER`；整句上封面只走显式 full-text contract。
 包审计须要求 final rendered lines 与 CPA `final_punch` 逐行完全一致，并重新校验
 StoryContract/cover_text hashes 与该回执。
- 旧 v2 合同的 talk 最终封面都必须通过同一缩略图文字门：物理行数只能是 1–2 行，每行最多
 9 个全角字宽。producer 成图出口、最终包收口和独立 package auditor 都执行该门；
 `reviewer_manual_override`、`cover_punch_allowed=false` 或空 punch review 均不是豁免。
 只有上文独立显式的 exact-text full-text-cover contract 可豁免全文版式；该 contract
 不能由“标题是手定的”机械推导。
- talk 封面强调字号必须 `>=120px`；渲染低于该线直接报 `COVER_TITLE_TOO_SMALL`，交付包审计也阻断。不得用“文件完整/没有裁字”代替缩略图可读性验收；应缩短梗字或换更宽版式，禁止继续缩字。
- renderer 须记录绑定文字、字体和版式的 render spec 与实际 glyph 像素；新普通封面
 只能使用已验证的私有字体绑定，旧合同和歌切沿用原受信字体，不接受系统或包内自选回退。
 最终包须含最终图、pre-overlay、title-mask 和 route-background；auditor 从包内字节
 重放字层与合成并逐像素验证，文字须在上文 1920×1080 画布的安全区内。仅自报字段
 不构成通过。实现见 `src/autoslice/cover_title_rendering.py:render_title_layer`、
 `cover_text_pixel_evidence.py:verify_rendered_text_pixel_artifacts`；回归见
 `tests/lidousha/test_cover_text_pixel_evidence.py`。
- 经审阅的封面返修可锁定短梗字；该文案必须由 hash-bound repair plan 提供并逐字验收，不得让返修入口擅自改写。
 builtin 背景只换字体叠字时，保留原调用/图片/source manifest，以 sibling renderer successor
 绑定当前封面；新旧字层都须重放同一原背景、字体和 alpha，变化只能落在两字层 mask 并集。
 文案或 render spec 发生变化必须如实声明，不伪称新图像调用或复用旧封面 hash。
 cover-only 维护分支必须从既有 `cover_generation.story_contract.selection_hook`
 （仅在旧包缺失时退到同条 state 的 `hook`）向生成器传递完整故事，不能只给标题后产生
 与交付包 StoryContract 哈希不一致的短梗字回执。
 返修 preflight 以 active record 的完整 StoryContract 为权威；publish/cover evidence 只保存
 封面所需字段投影，因此必须逐字段验证“投影属于该完整权威”，不得错误要求精简投影与完整
 对象整体相等。多个完整权威不一致、投影缺核心字段或任一已写字段漂移时仍须 fail-closed；
 后续 preflight 与最终绑定成功后必须清除旧失败字段，不能让已恢复的 state 继续携带伪 blocker。
- 字体：全链验字形；选中字体必须完整覆盖标题且 `glyph_risk=[]`，否则
 `COVER_FONT_GLYPH_COVERAGE_MISSING` 阻断。新普通封面使用已验证来源和SHA的私有锐字真言体，
 旧合同与歌切使用原受信字体；放行复验不接受任意系统字体或包内自选字体路径；实际选择、render spec 和像素证据由
 `cover_generation.py`、`cover_title_rendering.py` 与 `cover_text_pixel_evidence.py` 强制。

## 路由证据与审计

封面维护在 native import 已写 `external-package-state-binding.v1 / VERIFIED_PACKAGE_BOUND` 时，
先重验该候选固定生产包的 journal、record/publish、视频和封面哈希，使用绑定的新视频与同 stem
封面；旧 `delivered` 路径只作历史保留，不能压过新绑定。导入绑定缺失/漂移不回退旧媒体；
无导入记录的历史 Talk/Song 路径规则保持。路径解析成功不替代封面证据、审计或发布授权。

当现成封面只需为新媒体建立后继证据、无须改变图片时，可用既有截图入口的
`--preserve-existing-pixels`。它从当前 record 验证原截图路线、最终脸部/主播见证、受信字体、
遮罩与背景逐像素重放，随后只在新的专用目录 create-only 复制原 PNG 和完整 record 前像；
不重排、不重新编码、不调用 provider，也不改写历史 witness、模型或日期。该模式拒绝
替换图源、身份见证或布局输入；原像素/见证失效时仍拒绝，不能把旧 FAIL 洗成 PASS。
`pixel_preserving_successor` 绑定前像原字节及相同最终哈希，绑定器会重放该前像，并只允许
最终 locator 变化及既有原生 StoryContract 富化。该产物不自带新视频绑定或上传权，仍由
既有 transactional binder、package audit、状态接纳和90步骤完成后续；旧 binding 原件保留。

绑定入口在任何可写的 generation 富化前，先拒绝已经占用的 immutable binding 路径
（含损坏文件、目录与悬空链接）；富化后仍复核该路径。预检不预留路径，也不宣称提供并发
隔离；不得先改写旧生成记录再报绑定已存在。旧视频 binding 不自动成为新成片证据。

- 按实际成品得分选择，无预设路线；AI 作为所需补充；人工标题不等于禁用截图，也不等于封面必须全文。
  缺少合格短梗字时截图 route 必须阻断或显式重试，不能用长全文封面或静默跨线回退 AI。
  `auto` 必须落盘 `route + reason_codes + considered evidence`，从最终包可以回答
  “为何选截图/为何选 AI”。
- 路由证据必须先声明封面的叙事任务（单人表情、双人关系、物件/游戏画面等），再比较候选路线。
  `StoryContract relation_state=CONFIRMED` 且至少两个 `required_participant_ids` 时，typed
  `lidousha-cover-relationship-visual-safety.v1` 必须独立判定为 `REQUIRED`；标题/hook 是否
  命中“联动/搭档/霸凌”等关系词只解释叙事，绝不能关闭双人安全门。双人关系任务只有 hash-bound
  reference 同时看见全部 required IDs 才能选择截图；缺任一方时不能把单人图当“双人封面”，
  也不能静默调用 AI 补人。每条成片必须逐项记录截图直出、截图轻修与 CPA 重绘的接受或拒绝
  理由，不能用“默认”“自动选择”或功能不可用充当理由。
- reference authority 必须把 `source_visible_claims` 与 `narrative_presentation` 分开：
  前者只能列 exact hash-bound 源帧原分辨率人工可见的像素事实，并由
  `lidousha-cover-source-visual-verification.v1` 精确复核 reference hash、人物与逐条声明；
  后者说明哪些故事信息由封面文字/版式表达，不是源帧像素证明。例如双人同框可以是
  source-visible claim，未出现的椅子、火锅、霸凌、对质或脑瓜崩动作不能写成源画面事实。
  最终感知复核的 `cover_story_claims` 不能自行概括：集合必须精确等于包内 record
  StoryContract `cover_reference_authority` 的全部 `source_visible_claims → SOURCE_FRAME`
  加唯一 `narrative_presentation → COVER_TEXT`，逐条提供实际复核 evidence。任意遗漏、
  增补、改写、换 presentation，或用一个宽泛“关系符合”替代两面证据都阻断。
- 历史回执只认 `lidousha-cover-route-decision.v2`：必须同时记录 `required_participant_ids`、
  hash-bound `source_visible_participant_ids`、`image_generation_planned/attempted/used`、selected 与
  actual treatment、执行结果，以及 screenshot_direct / screenshot_polish / cpa_redraw 三条路线中
  两条逐项拒绝理由；旧 v1 只允许历史包读取兼容，不能作为新生产证据。HOST_ONLY 谈话场还须记录
  `lidousha-cover-host-only-visual-safety.v1 / REQUIRED`，强制 `host_identity_required=true`，并由
  `lidousha-cover-final-host-identity-verification.v4` 在最终字节上证明零非主播人物/头像；普通 v3
  “李豆沙是主角、次要人物可存在”的回执不能满足该合同。v4 producer receipt 不是 package
  authority：包内绑定须由 canonical auditor 重新读取并验证实际见证、对照图、源图与最终
  封面字节，不能用外层 PASS、缺失字段或路径/hash 漂移替代完整 identity/composition
  判定。Talk、Song、Manual、Recovery builder 通过共同物化和验证入口处理适用证据；
  旧合同及游戏/双人范围不变。
  历史 v3 完整包若只缺最终人物见证，只能使用安全 v2 create-only successor：外部 receipt 与
  comparison 各自单次 no-follow 冻结，source→destination preimage 逐文件相同后，所有落包、hash、
  binding 与 audit 都只消费冻结字节。旧 v1 “先校验 path、后再次打开复制” successor 已因 TOCTOU
  撤销，不得消费。安全结果仍须 canonical audit 0 issue/0 blocker，固定
  `provider_calls=0 / image_generation_calls=0 / upload_calls=0 / upload_allowed=false`，且不替代80步骤
  接纳或90步骤候选级上传授权。
- `screenshot_direct` / `screenshot_polish` 必须有官方源 SHA 绑定的 reference、实际 final cover
  文件与 SHA、逐字 rendered text；指定双人帧还必须匹配 reference override 的 candidate、
  source time、participant IDs 与 required treatment。截图路线不要求、也不得伪造 AI model 证据。
- screenshot proof 的 `screenshot_frame.frame_ms` 与
  `reference_selection.best_ms` 都必须是内容时间轴上的非负、非 bool 整数且精确相等；缺字段、布尔值、
  时间轴错位或任意 mismatch 都 fail closed。producer 写入与 cover repair 消费的是同一
  reference selection，禁止用“看起来是同一帧”的图片哈希或默认 `0ms` 代替时间绑定。
- 关系型 `screenshot_direct` 只允许
  `HASH_BOUND_FULL_FRAME_NO_CROP_COMPOSITOR`：reference 必须整帧、未裁切、未旋转、
  未 AI 修改，使用 deterministic `ImageOps.contain` 进入海报，人物落在中央 4:3 安全区，
  标题真实 glyph bbox 不遮关键 source content，并把 source transform 与最终 cover SHA
  一起绑定。只有这条可复验 no-crop 链成立时，source participant IDs 才能转移为 final
  participant proof；禁止简单复制 JSON 字段。
- CPA 路线必须有真实 on-disk AI background/final cover hash、attempted/selected model 与调用证据；
  `model`/`method` 默认字符串或 `ai_cover_generated=true` 不能冒充生图成功。
- `screenshot_polish` 即使单人也必须有最终像素验证：polish 模型可能返回比 prompt
  要求大得多的脸（固定 fit-crop 卡可能把嘴/下巴裁掉，曾导致这类裁切上了公开面），
  polished 像素不得继承源帧几何。生产端 `polish_face_verification`
  （`lidousha-cover-polish-face-verification.v2`，CPA-primary 图像见证，含吐舌检查）必须
  PASS 且 witness image hash 逐字节等于 final cover SHA；`FACE_INCOMPLETE` 先以
  face-safe contain 卡（`card_fit=contain_face_safe`，整脸装入 1640×700 卡）重排一次
  再终判；仍失败或出现不合格表情时，必须拒收 AI 修图像素。只有原截图另行通过
  CPA-primary 的最终成图“李豆沙为明确主体”像素门，才可退回 hash-bound
  `screenshot_direct / READY_DEGRADED`；验证不可用或原图里李豆沙只是角落小头像时阻断并
  排入有界重跑。保留失败 witness 与 attempted/used 收据，不得把坏修图留给 cover-only
  维护永久阻断，也不得跨路线改成 AI 重绘。相机窗来源（crop 证据
  `camera_window_crop=true`）
  为近全幅大脸，确定性直接走 contain 卡。包审计端同因阻断
  （`SCREENSHOT_POLISH_FACE_UNVERIFIED`）。已经交付的包须走显式 same-BV-safe 修复，绝不由通用 AI
  repair 偷换路线。已发布稿线上替换走 `scripts/lane_publish.py` 的 `cover-repair-plan` / `cover-repair-run`
  （见 [90](90-publish.md)；编辑不占投稿配额）。
- source-composition 允许的单人 identity crop 与 `FACE_INCOMPLETE` 重排统一使用 face-safe
  poster：exact 16:9 source 在中央 4:3 安全区内以 `1440×810`、`0°` contain 构图；禁止再用
  旋转的矮卡制造上下大空带，也不得无条件绘制横贯画面的 accent bar。该重排只改善确定性
  构图，不能代替下游 v3 身份、主体显著性和故事反应终检。
- CPA redraw 的李豆沙最终身份复核若得到明确 `FINAL_HOST_IDENTITY_MISMATCH`，只允许重绘一次，
  仍不匹配就阻断；若复核本身因 CPA vision 与 AGY 后备均 quota/timeout/不可解析而不可用，
  则禁止继续消耗生图额度，也禁止放过未经核验的 AI 像素。不能再把同一见证不可用状态下的
  原截图当作无条件 `screenshot_direct / READY_DEGRADED` 出口：所有实际最终成图（包括 direct）
  都必须有 hash-bound 主体 PASS。未发布包保留失败回执并排入一次正常 producer 重跑；已发布
  稿走显式 same-BV-safe 修复。
- **所有关系型路线**都必须有最终人物 proof。`screenshot_polish` 与 CPA/AI 因像素已被修改，
  绝不能继承 source participant 声明，必须由独立 final-pixel verifier 逐个确认双方可见、
  身份正确，并绑定最终 cover SHA；故事动作/反转若只由文字表达，必须作为 `COVER_TEXT`
  单独验收，不能要求或声称画面里存在。没有 verifier 或声明表现面不明确就阻断。
- 所有 `cpa_redraw` 与实际采用 AI 像素的 `screenshot_polish` 还必须通过独立的
  `lidousha-cover-final-host-identity-verification.v3`：首选 CPA vision 只看 hash-bound 的
  SOURCE/FINAL 对照图，先在源图按名牌与当场造型定位李豆沙，再确认最终封面的最大叙事主体
  仍是李豆沙，并同时裁决主体显著性：李豆沙必须足够大、脸部完整清楚、承担故事反应且形成
  第一视觉焦点；不能只是右下角可辨认的小人，不能让大片死空白、无意义纯色条/色块、装饰噪声
  或无关物件压过主体，缩略图必须有明确点击钩子。给伊索尔等其他参与者补熊猫耳、白发或熊猫
  元素不能算身份正确；主角与任一其他源人物更匹配、主体过小/不承担反应、构图不值得点击、
  无法定位源人物、CPA 与 AGY 后备均不可用、回执不可解析或 hash 不一致都必须阻断并进入一次
  有界封面重画，不能晋级 `review_ready`。生成和重画 prompt 也必须明确大号显眼主体、禁止角落
  小人/死空白/无意义装饰，避免重复同一失败模式。这里的 CPA vision 是独立于
  生图请求的第二次判断，不能让同一生图响应自证；CPA 不可用时才允许 AGY 作故障后备，回执
  必须披露 `fallback_used=true` 与 CPA 失败原因。该门独立于 `relation_state`，因此会话关系
  ledger 漏记也不能让多人物参考图绕过主播身份复核。首次 `FINAL_HOST_IDENTITY_MISMATCH`
  或 `FINAL_COVER_SUBJECT_PROMINENCE_FAILED` 必须保留被拒图与回执，用“源图名牌中的李豆沙
  才是主角、不得给其他参与者补熊猫耳冒充、李豆沙必须是大号清晰并承担反应的第一视觉焦点”
  的强化提示有界重画一次并再次复核；第二次仍失败才进入 cover-only 维护阻断。
- 任一路线在最终像素、文字、安全区、人物关系或 route evidence 上失败都 fail closed，不得跨路线
  静默降级。双人联动要求双方在 hash-bound source reference 中真实可见；没有 counterpart
  reference 时禁止凭描述画第二位。
- producer 只产出视频/字幕但封面缺失或 route proof 无效时，状态必须是
  `media_ready_cover_pending + PENDING_COVER/COVER_REQUIRED`，不得标
  `review_ready + CURRENT/COMPLIANT`。cover-only 维护成功做完像素/哈希/route 绑定后才原子晋级；
  截图 repair 仍留在截图路线，不能用通用 AI 重绘把失败偷偷改道。新 fingerprint 使旧截图
  proof 过期时，未发布的历史 `review_ready/ok/quarantine` 与已在 cover-pending 的包享有
  同一次 fingerprint-bound route-preserving producer 重生；排队时必须同步降为
  `PENDING_COVER/COVER_REQUIRED`，不得留下 `CURRENT/COMPLIANT` 的伪终态。
- 新封面门或流水线 fingerprint 使旧证据过期时，generic cover maintenance 只处理未发布包。
  `publication_registry.v1.json` 已登记 `status=published` 的候选必须在事务恢复、预算刷新和任何
  provider 调用之前排除；不得因 schema 升级自动重修公开稿或消耗生图额度。公开稿若确需改封面，
  只能走 90 步的显式授权 same-BV repair lane。registry 不可读时 generic maintenance 同样
  fail-closed 停止，不能在出版身份未知时付费重画。

## 生图实测记录与迁移边界（2026-09-09）

本节保留 2026-09-09 的历史实测范围；其中当时的缺省链和未迁移结论不代表当前模型配置，
当前默认与回退合同以上文 2026-10-18 升级规定为准。

现有`_call_cpa_image_edit`仍负责调用位与provider slot，传输实现由`cpa_image_edit.py`承接。
不改变截图优先、模型参数/缺省链、HTTP失败回退范围、独立身份检查、字形及最终像素门。
传输抽取后仍属于原有代码证明范围：Talk自动遍历，Song显式列表及package policy fingerprint
都须纳入`cpa_image_edit.py`，不能只指纹外层wrapper而漏掉实际执行的传输实现。
response回执可加`image-edit-service-observation.v1`：请求model/size与服务端reported_model、
quality/size/output_format分开，request ID仅接受有界安全标识；服务自报模型仍
`upstream_identity_verified=false`，不能伪装底层或snapshot已独立证实。未提供的usage/质量/尺寸
保持null，不从请求填回；token用量分NOT_REPORTED、INVALID、PARTIAL、INCONSISTENT与有效数值
报告，不重算/修补服务端账，cost_usd始终未知，除非以后另有实际账单证据。

逐次请求和失败耗时用本机单调时钟测量；request_elapsed不含provider slot等待，attempt_elapsed
包含该次下载/规范化，不是整条端到端时延。接口返回图先保存create-only、按内容hash命名的
raw-image.bin（0600）并记录原尺寸/格式；再走原1920×1080确定性规范化。raw字节与normalized
输出分别hash，不把裁切损失都归给模型。已有同hash文件必须仍为单链接regular0600且字节相等，
冲突拒绝覆盖。坏图保留取证但仍走原正常解码拒绝，不作为通过。该额外文件属于证据，不自动
删作垃圾，不反向改写历史生产回执。

这些记录用于比较新模型，不自动扩大 repair 白名单或切换服务默认。

已有无字背景只修字层时，梗字裁决可显式消费真实文字区和受信字体的排版约束（`render_constraint`），并由实际 fitter 作为 `punch_validator` 拒绝低于120px的回复；不能先接受长句、再缩字或跨区遮脸。模型可按已授权规则忠实缩写/改写，所有语义与最终像素门照常重验。

普通封面绑定也接纳可重放真实调用、引用和像素的 builtin imagegen 成品；保持该 provider、method 与未知 model，不伪装成 CPA images.edit。候选、当前标题、成品路径及正常路线门必须一致，随后仍完成包内身份和标题封面联合审查。
