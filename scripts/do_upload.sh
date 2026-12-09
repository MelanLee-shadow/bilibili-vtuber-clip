#!/bin/bash
# 仅新稿上传；同 BV 修复不调用此 wrapper。单条手动上传（部署为 recording-host:/runtime/app/tmp_manual_upload/do_upload.sh）。
# biliup 只跑一次并保留进程 rc；公开完成由 scripts/lane_publish.py 核验；绝不为取 bvid 重跑。
#
# 2009-11-10 起：禁止裸调。必须经 scripts/lane_publish.py upload
# （manifest 绑定审过的文件 hash + 幂等账本），它会带 AUTHORIZED_UPLOAD=1。
set -uo pipefail
if [ "${AUTHORIZED_UPLOAD:-}" != "1" ]; then
  echo "REFUSE: direct invocation is disabled." >&2
  echo 'From a source checkout on the deployment host: repo=$(python3 -m src.autoslice.models.deployed_code_root)' >&2
  echo 'python3 "$repo/scripts/lane_publish.py" upload --manifest <manifest.json>' >&2
  echo "(make the manifest at review time with: lane_publish.py make-manifest ...)" >&2
  exit 4
fi
not_dispatched() {
  local rc="$1"
  echo "$2" >&2
  printf 'AUTHORIZED_UPLOAD_RESULT={"schema_version":"authorized-upload-dispatch.v1","dispatch_state":"NOT_DISPATCHED","rc":%s}\n' "$rc"
  exit "$rc"
}
[ "$#" -eq 5 ] || not_dispatched 64 "REFUSE: expected video, cover, title, tags and description"
# Environment seams permit isolated wrapper tests; production defaults remain
# the deployed paths. No fallback or second invocation is allowed.
upload_workdir="${AUTOSLICE_UPLOAD_WORKDIR:-/opt/bilive/app/tmp_manual_upload}"
biliup_binary="${AUTOSLICE_BILIUP_BIN:-/opt/bilive/bin/biliup}"
upload_log="${AUTOSLICE_UPLOAD_LOG:-/tmp/last_upload.log}"
cd "$upload_workdir" || not_dispatched 72 "REFUSE: uploader work directory unavailable"
VIDEO="$1"; COVER="$2"; TITLE="$3"
[ -f "$VIDEO" ] && [ -r "$VIDEO" ] || not_dispatched 66 "REFUSE: video unavailable"
[ -f "$COVER" ] && [ -r "$COVER" ] || not_dispatched 66 "REFUSE: cover unavailable"
[ -f biliup_cookies.json ] && [ -r biliup_cookies.json ] || not_dispatched 66 "REFUSE: uploader cookie file unavailable"
[ -f "$biliup_binary" ] && [ -x "$biliup_binary" ] || not_dispatched 69 "REFUSE: biliup executable unavailable"
: > "$upload_log" || not_dispatched 73 "REFUSE: upload log unavailable"
# $4 = manifest 冻结的完整 tag 行（lane_publish.py 传入, 含基础位; 上限12
# 已实测）。无 tags 的旧 manifest 回退 AUTOSLICE_FALLBACK_TAGS。
# 频道 tag 兜底是频道身份数据：来自环境变量（见 .env.example），不硬编码。
# 简介不在本脚本：lane_publish.py 渲染后作为 $5 传入。
TAGS="${4:-${AUTOSLICE_FALLBACK_TAGS:-虚拟主播,直播切片}}"
# $5 = manifest 绑定的简介：由 channel_envelope 渲染（频道行
# + 相关主播行）后传入；本脚本不持有简介的第二份定义。
DESC="$5"
[ -n "$DESC" ] || not_dispatched 64 "REFUSE: description unavailable"
# biliup 0.2.4 has no part-name option: the single part is named after the file
# name it is given.  So the part name (= the archive title) is carried by a
# hard link "<title>.mp4" to the reviewed video, in a hidden temp directory on
# the video's own filesystem.  Never a copy, never a symlink; the package file
# is untouched; the directory is removed on every exit path (incl. signals).
part_tmp=""
cleanup_part_link() {
  if [ -n "$part_tmp" ]; then rm -rf -- "$part_tmp"; fi
  part_tmp=""
}
trap cleanup_part_link EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
title_filename_problem() {
  local title="$1" stripped bytes
  [ -n "$title" ] || { echo "title is empty"; return; }
  case "$title" in
    */*) echo "title contains '/'"; return ;;
    -*) echo "title starts with '-'"; return ;;
    .*) echo "title starts with '.'"; return ;;
  esac
  stripped=$(printf %s "$title" | LC_ALL=C tr -d '[:cntrl:]'; printf x)
  [ "$stripped" = "${title}x" ] || { echo "title contains a control character"; return; }
  bytes=$(printf %s "$title" | LC_ALL=C wc -c)
  bytes=$((bytes))
  [ $((bytes + 4)) -le 255 ] || echo "title is $bytes bytes; with .mp4 it exceeds the 255-byte file name limit"
}
problem=$(title_filename_problem "$TITLE")
[ -z "$problem" ] || not_dispatched 65 "REFUSE: title cannot be the part file name: $problem"
video_dir=$(cd -- "$(dirname -- "$VIDEO")" && pwd -P) || not_dispatched 74 "REFUSE: video directory unavailable"
part_tmp=$(mktemp -d "$video_dir/.upload-XXXXXX") || not_dispatched 74 "REFUSE: cannot create the part-name link directory beside the video"
part_link="$part_tmp/$TITLE.mp4"
ln -- "$VIDEO" "$part_link" 2>/dev/null \
  || not_dispatched 74 "REFUSE: cannot hard-link the video as the part-name file (same filesystem required; no symlink or copy fallback)"
{ [ -f "$part_link" ] && [ ! -L "$part_link" ] && [ "$part_link" -ef "$VIDEO" ]; } \
  || not_dispatched 74 "REFUSE: part-name link is not a hard link to the video"
# copyright 3 = no declared type (neither 自制 nor 转载), which has no --source; --copyright is always given because
# biliup's own default is 1 (自制).  Same values as src/autoslice/publish_policy.py.
"$biliup_binary" -u biliup_cookies.json upload "$part_link" \
  --cover "$COVER" --copyright 3 --tid 27 \
  --title "$TITLE" --tag "$TAGS" \
  --desc "$DESC" --submit app 2>&1 | tee "$upload_log"
rc=${PIPESTATUS[0]}
echo "rc=$rc"
# biliup's ResponseData debug print varies by version: `bvid: String("BV..")`
# vs `"bvid": String("BV..")` (2009-11-11 APP submit) — match both.
grep -oE "\"?bvid\"?: String\(\"BV[A-Za-z0-9]+\"\)" "$upload_log" | grep -oE "BV[A-Za-z0-9]+" | head -1 | sed "s/^/BVID=/"
printf 'AUTHORIZED_UPLOAD_RESULT={"schema_version":"authorized-upload-dispatch.v1","dispatch_state":"DISPATCHED","rc":%s}\n' "$rc"
exit $rc
