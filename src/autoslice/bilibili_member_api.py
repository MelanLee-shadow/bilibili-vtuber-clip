"""bilibili 创作中心（member）API 的唯一封装 —— 2009-11-19 实战定稿。

此前 view/编辑/换封面/换源/入合集散落在宿主机的一次性脚本里，
cookie 格式、端点、编码的坑每写一次踩一次。硬结论全部固化在这里：

- 详情端点是 ``x/vupre/web/archive/view``；``x/vu/web/archive/view`` 是 404。
- 封面上传 ``x/vu/web/cover/up`` 必须用 form-urlencoded 整体编码
  （手拼 ``cover=data:image/png;base64,...`` 会被 ; : 断参数 → -400）。
- ``x/vu/web/edit`` 传 JSON；videos 只留新 P = UI「换视频」同效；
  编辑不占投稿配额（投稿配额是滚动 24h 窗，约 10 条，超限 code 21566）。
- 给已有稿件追加文件的唯一 CLI 入口是 ``biliup append -v <BV>``
  （cwd 必须是 cookies 所在目录）。
- 合集加集 ``x2/creative/web/season/section/episodes/add``；20080=已在集，
  幂等成功。删稿有 geetest 验证码墙（340022），只能人工。
- cookie 文件存在两种真实形态：biliup_cookies.json 的
  ``{cookie_info:{cookies:[...]}}`` 与 app/cookie.json 的
  ``{data:{cookie_info:{...}}}``；两种都要认。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .net.bilibili_member_api import QUOTA_FREQUENCY_CODE as QUOTA_FREQUENCY_CODE, SEASON_ALREADY_IN_CODE as SEASON_ALREADY_IN_CODE, DEFAULT_BILIUP_COOKIES as DEFAULT_BILIUP_COOKIES, EDIT_CLONE_FIELDS as EDIT_CLONE_FIELDS, CookieSchemaError as CookieSchemaError, load_cookie_pairs as load_cookie_pairs, build_edit_payload as build_edit_payload, BiliSession as BiliSession  # noqa: F401


def is_quota_rejection(payload: Mapping[str, Any] | None) -> bool:
    return bool(payload) and payload.get("code") == QUOTA_FREQUENCY_CODE


def replace_archive_source(
    session: BiliSession,
    bvid: str,
    *,
    new_media: Path,
    new_cover_png: Path | None = None,
    new_title: str | None = None,
) -> Mapping[str, Any]:
    """整套零配额换源：append → 等新 P → (换封面) → edit 只留新 P。"""

    before = session.archive_view(bvid)
    old_cids = [v.get("cid") for v in (before.get("videos") or [])]
    session.biliup_append(bvid, new_media)
    new_video = session.wait_new_cid(bvid, old_cids)
    cover_url = session.cover_up(new_cover_png.read_bytes()) if new_cover_png is not None else None
    current = session.archive_view(bvid)
    payload = session.build_edit_payload(
        current,
        title=new_title,
        cover_url=cover_url,
        keep_only_cid=new_video.get("cid"),
        video_title=new_title or str((before.get("archive") or {}).get("title") or "P1"),
    )
    return session.edit_archive(payload)
