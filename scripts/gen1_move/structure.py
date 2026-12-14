"""新结构的归包表和量具入口，只此一份(Fable, 清理令 D 第 3 步)。

ASSIGNMENT 取自 Fable 的 assign.py，加行政对 d4-batch1-2 的裁定(见下面标「裁定」的几处)；
层号表和同层例外表不在这里，只在 tests/test_import_layers.py 里写一处。
move_table.py 与 assign.py 都从这里取归包。
"""
from __future__ import annotations

import contextlib
import io
import os
import runpy
import sys
from collections.abc import Mapping
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]

ASSIGNMENT: Mapping[str, str] = {
 'base': 'cpa_gemini_client response_format base_default evidence_identity prompt_material_hash principles_markers'
         ' validation_memo contract_rejection retained_json_graph discovery_evidence_presentation',  # 后四个: 裁定(d4-batch1-2 TASK-2 第 1 条)，叶子模块，被 evidence_identity/prompt_material_hash 在函数体里 import
 'profile': 'channel_profile profile_manifest_history channel_envelope clip_profile cover_profile_assets branding_intro branding_intro_one_shot intro_receipt'
           ' channel_profile_surfaces',  # 裁定(TASK-2 第 2 条)
 'net': 'bounded_http public_bilibili_search bilibili_wbi bilibili_member_api crawl_window bilibili_search_router crawl_degradation community_comment_discovery',
 'models': 'provider_failure_class llm_client cpa_model_ladder provider_slots structured_output deployed_code_root cpa_runtime provider_admission infra_retry_policy',
 'text': 'acoustic_pinyin romaji_kana name_initials surface_canon term_authority chat_read_aloud_match text_scripts published_song_history',
 'knowledge': 'knowledge_graph combined_knowledge_graph topic_entity_graph_load topic_entity_graph_fields topic_entity_graph',
 'selection': 'selection_scorecard semantic_candidate_selector isolated_source_read channel_census boundary_payoff_extension full_session_candidate_selector content_ip_signal boundary_resolver auto_review session_relation_authority talk_quota_authority talk_filler danmaku_evidence chat_context_horizons source_media_concat',
 'subtitles': 'subtitle_validation subtitle_display_limits subtitle_rendering burned_subtitles cue_split_hygiene review_evidence witness_disagreement jingting_chunker restatement_recall review_package_ass_audit speaker_label_display final_subtitle_audio_gate subtitle_audio_correspondence producer_media subtitle_audio_masked shadow_review',
 'title_cover': 'title_policy title_editorial_method title_quote_check title_cover_quotes title_cover_scoring cover_layout_rotation cover_style_rotation cover_emote cover_canvas cover_generation cover_style',
 'publication': 'publication_registry publication_authority_store publication_state_projection new_bv_repair_authority first_publication_boundary part_name_contract authorized_upload_metadata upload_tag_policy upload_description authorized_upload_recovery_cli publication_queue publication_readiness publication_queue_backoff selection_support_override repository_asset_authority publication_manifest_prepare publication_authority historical_fastlane_authority producer_delivery_transaction upload_ledger_scope publication_identity clip_context',
 'crawl': 'community_name_crawler community_name_graph timely_term_crawler topic_entity_crawler news_event_crawler news_event_seeds streamer_registry_crawler streamer_dynamics psplive_roster_crawler clip_performance news_event_judge community_name_wiki news_event_graph clip_name_identity community_relation_semantics community_query_plan community_acceptance',
 'KNOT_title_repair': 'authorized_upload_title_repair',
 'KNOT_findings': 'unresolved_findings_gate',
}

# 两个结里的重函数不搬(新结构第五节)；追依赖时只跟小名字。
KNOT_HEAVY = frozenset({
    ('authorized_upload_title_repair', 'validate_title_repair_successor'),
    ('unresolved_findings_gate', 'unresolved_findings_problem'),
})


# 名字级归包(裁定 TASK-2 第 4 条): load_related_streamers 牵到爬虫模块里的两个函数和它们牵的四个小名字
# 归 profile(读频道和主播登记配置)；爬虫模块其余仍归 crawl，爬虫那批以后改成从 profile 引用(上层引用下层，合规)。
NAME_ASSIGNMENT: Mapping[tuple[str, str], str] = {
    ('streamer_registry_crawler', n): 'profile'
    for n in ('load_source_config', 'reviewed_account_records', 'SOURCE_SCHEMA', 'StreamerRegistryError', '_iso_timestamp', '_safe_atom')
}
# 裁定(Fable, d4-batch4): surface_canon.normalize_caption_display_surfaces 用 jingting_chunker.parse_srt_cues。
# parse_srt_cues 的名字级闭包只有这四个叶子名字(只 import 标准库)，按名字归 text，消掉 text -> subtitles 的向上引用；
# jingting_chunker 其余仍归 subtitles(第 5 批)，到时从 text 引用(上层引用下层，合规)。
NAME_ASSIGNMENT = {
    **NAME_ASSIGNMENT,
    **{('jingting_chunker', n): 'text' for n in ('SrtCue', '_SRT_TIME_RX', '_parse_srt_time_ms', 'parse_srt_cues')},
}

# 这一轮不搬、整个留在旧模块的名字(裁定 TASK-2 第 3 条): 它所牵的 audience_text、subtitle_acceptability_policy 已于 12-13 整个搬到 text 包(手工搬，不经本表)。
NOT_MOVED: frozenset[tuple[str, str]] = frozenset({
    ('channel_envelope', 'description_extra_problems'),
    # clip_profile 的合集名字(SEASON_TITLES/SEASON_IDS/season_ids 及其初始化)这一轮也不搬: 导出器的补丁
    # (scripts/_export_oss_policy.py 里按路径 src/autoslice/clip_profile.py 替换账号专属的合集 ID)要改路径，
    # 而那个文件正被 fix/oss-strip-step-req-1206 修改；搬了而不改补丁，公开树会漏出私有 ID。留给能碰该文件的下一批。
    ('clip_profile', 'SEASON_TITLES'), ('clip_profile', 'SEASON_IDS'), ('clip_profile', 'season_ids'),
    ('clip_profile', '_channel_season_routes'), ('clip_profile', '_CHANNEL_ROUTES'),
    # d4-batch4: registered_terms 在函数体里 try 内 import chat_authority.load_referent_groups(转手到 chat_evidence)，
    # 那两个模块没归包；依赖没归包模块的名字本批不搬，留在旧模块，等没归包模块定性后再搬。
    ('term_authority', 'registered_terms'),
})

# 额外的种子(裁定 d4-batch4 对 text <-> subtitles 循环): parse_srt_cues 在批内范围里没有种子能追到它
# (只有没归包的 producer 模块里的 normalize_caption_display_surfaces 用它)，但裁定要求它连同闭包本批一起归 text 搬走。
EXTRA_SEEDS: frozenset[tuple[str, str]] = frozenset({('jingting_chunker', 'parse_srt_cues')})


# 现有四个包(第 4 层，新结构第二节): 新包(第 0 到 3 层)里的定义不许引用它们，连函数体里的 import 也不行。
OLD_PACKAGES: frozenset[str] = frozenset({'manual_lane', 'finished_media_review', 'lane_publish', 'who_said'})


def name_package(module: str, name: str) -> str | None:
    """一个旧模块里的名字归哪个包: 名字级归包优先，其次按模块。"""
    return NAME_ASSIGNMENT.get((module, name)) or module_package().get(module)


def module_package() -> dict[str, str]:
    return {m: p for p, ms in ASSIGNMENT.items() for m in ms.split()}


def load_slice(root: Path | str, surface: Path | str) -> dict[str, object]:
    """跑 slice.py(不写输出)，返回它的全局命名空间: close / lines / d / M / deps 等。"""
    argv = sys.argv
    sys.argv = ['slice.py', str(root), str(surface), os.devnull]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return runpy.run_path(str(HERE / 'slice.py'))
    finally:
        sys.argv = argv
