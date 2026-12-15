"""匿名截取获准使用的 B 站横屏回放，保留平台音视频轨和原分 P 时间基准。"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def source(value):
    if re.fullmatch(r"BV[0-9A-Za-z]{10}", value):
        return value, None
    url = urlsplit(value)
    match = re.fullmatch(r"/video/(BV[0-9A-Za-z]{10})/?", url.path)
    if url.scheme != "https" or url.netloc not in ("www.bilibili.com", "bilibili.com") or not match:
        raise ValueError("请给 BV 号或 https://www.bilibili.com/video/ 下的回放链接")
    parts = parse_qs(url.query, keep_blank_values=True).get("p", [])
    if parts and (len(parts) != 1 or not re.fullmatch(r"[1-9][0-9]*", parts[0])):
        raise ValueError("分 P 参数应为一个正整数")
    return match[1], int(parts[0]) if parts else None


def select_page(pages, part, cid):
    matches = [p for p in pages if (part is None or p["page"] == part)
               and (cid is None or p["cid"] == cid)]
    if len(matches) != 1 or not isinstance(matches[0]["cid"], int) or matches[0]["cid"] <= 0:
        raise ValueError("无法唯一匹配分 P 与 CID，请核对链接的 ?p= 和指定的 CID")
    return matches[0]


def query(bv, part, cid):
    from yt_dlp import YoutubeDL
    from yt_dlp.extractor.bilibili import BiliBiliIE

    base = f"https://www.bilibili.com/video/{bv}/"
    opts = {"quiet": True, "no_warnings": True, "cachedir": False, "socket_timeout": 15}
    with YoutubeDL(opts, auto_init=False) as ydl:
        ie = BiliBiliIE(ydl)
        response = ie._download_json("https://api.bilibili.com/x/player/pagelist", bv,
                                     query={"bvid": bv}, headers={"Referer": base})
        if response["code"] or not response.get("data"):
            raise ValueError(f"未取得分 P 列表，平台返回码 {response['code']}")
        page = select_page(response["data"], part, cid)
        ref = f"{base}?p={page['page']}"
        info = ie._download_playinfo(bv, page["cid"], headers={"Referer": ref}, query={"try_look": 1})
        if info.get("cid", page["cid"]) != page["cid"] or info.get("bvid", bv) != bv:
            raise ValueError("平台返回的回放身份不匹配")
        if not (info.get("dash") or {}).get("video"):
            raise ValueError("匿名查询未取得 DASH 视频列表，无法判断源画质")
        return ref, page, info["dash"]


def addresses(track):
    primary = track.get("baseUrl") or track.get("base_url")
    backups = track.get("backupUrl") or track.get("backup_url") or []
    for index, url in enumerate([primary, *backups]):
        if not isinstance(url, str) or re.search(r"['\s\\]", url):
            continue
        parsed = urlsplit(url)
        if parsed.scheme == "https" and re.fullmatch(
            r"[a-zA-Z0-9.-]+\.bilivideo\.(com|cn)|upos-[a-z0-9-]+\.akamaized\.net", parsed.netloc
        ):
            yield index, url


def probe(path, duration):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,width,height,avg_frame_rate,start_time,duration,nb_frames",
         "-of", "json", path], capture_output=True, check=True)
    streams = {s["codec_type"]: s for s in json.loads(result.stdout)["streams"]}
    for stream in streams.values():
        if not stream.get("codec_name"):
            raise ValueError("无法确认编码")
        if abs(float(stream["start_time"])) > 0.1 or not duration - 0.1 <= float(stream["duration"]) <= duration + 1:
            raise ValueError("音视频起点或时长不符")
    video = streams.get("video")
    if video and (video.get("avg_frame_rate") in (None, "0/0") or Fraction(video["avg_frame_rate"]) <= 0):
        raise ValueError("无法确认视频帧率")
    if video and (video["width"] < 1920 or video["height"] < 1080):
        raise ValueError("实际视频低于 1920×1080")
    return streams


def fetch_track(kind, tracks, ref, start, duration, target, attempts):
    for track in tracks:
        for index, url in addresses(track):
            # Keep the signed URL out of command lines, reports and temporary files.
            manifest = (f"ffconcat version 1.0\nfile '{url}'\noption referer '{ref}'\n"
                        f"option user_agent 'Mozilla/5.0'\noption rw_timeout 15000000\n"
                        f"inpoint {start}\noutpoint {start + duration}\n")
            attempt = dict(track=kind, id=track["id"], codec=track["codecs"], address=index)
            attempts.append(attempt)
            # Keep negative keyframe preroll as preroll, not as extra time before the audio.
            result = subprocess.run(
                ["ffmpeg", "-nostdin", "-y", "-v", "verbose", "-f", "concat", "-safe", "0",
                 "-protocol_whitelist", "pipe,https,tls,tcp", "-i", "pipe:0", "-copyts",
                 "-avoid_negative_ts", "disabled", "-map", f"0:{kind[0]}:0", "-c", "copy", target],
                input=manifest.encode(), capture_output=True)
            counts = re.findall(rb"Statistics: (\d+) bytes read", result.stderr)
            if counts and int(counts[-1]) == len(manifest.encode()):
                attempt["media_bytes_read"] = sum(map(int, counts[:-1]))
            if result.returncode:
                code = re.search(rb"HTTP error (\d{3})", result.stderr)
                attempt["failure"] = f"HTTP {code[1].decode()}" if code else "取轨失败"
                continue
            try:
                stream = probe(target, duration)[kind]
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-abort_on",
                                "empty_output_stream", "-i", target, "-f", "null", "-"],
                               check=True, capture_output=True)
            except (subprocess.CalledProcessError, KeyError, ValueError):
                attempt["failure"] = "轨道解码或尺寸、时间校验失败"
                continue
            return stream
    raise ValueError(f"{kind} 取轨或解码失败，未认定源画质受限")


def fetch(dash, ref, start, duration, work, report):
    videos = [v for v in dash["video"] if v["width"] >= 1920 and v["height"] >= 1080]
    if not videos:
        raise ValueError("本次匿名视频列表没有 1920×1080 或更高档")
    audio = dash.get("audio") or []
    if not audio:
        raise ValueError("本次匿名查询没有音轨")
    videos.sort(key=lambda v: (v["height"], v["width"], not v["codecs"].startswith("avc")))
    audio = sorted(audio, key=lambda a: -a["bandwidth"])
    report["source"] = {}
    for kind, tracks in (("video", videos), ("audio", audio)):
        report["source"][kind] = fetch_track(kind, tracks, ref, start, duration,
                                             work / f"{kind}.mp4", report["attempts"])
    output = work / "replay.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", work / "video.mp4",
                    "-i", work / "audio.mp4", "-map", "0:v", "-map", "1:a",
                    "-c", "copy", output], check=True, capture_output=True)
    streams = probe(output, duration)
    if set(streams) != {"video", "audio"}:
        raise ValueError("合并后缺少视频或音频")
    report["input"] = streams
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-abort_on", "empty_output_stream",
                    "-i", output, "-map", "0:v", "-map", "0:a", "-f", "null", "-",
                    "-frames:v", "1", work / "first.jpg"], check=True, capture_output=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="BV 号或含 ?p= 的公开回放网址")
    parser.add_argument("--cid", type=int, help="已核实的分 P CID，用于交叉核对或选 P")
    parser.add_argument("--start", type=int, default=0, help="分 P 内起点（秒）")
    parser.add_argument("--duration", type=int, default=12, help="截取秒数，默认 12")
    parser.add_argument("--out", type=Path, required=True, help="新目录，拒绝覆盖")
    args = parser.parse_args()
    if args.start < 0 or args.duration <= 0:
        parser.error("起点不能为负，时长必须为正")
    bv, part = source(args.url)
    args.out.mkdir(parents=True, exist_ok=False)
    report = dict(bvid=bv, start_s=args.start, duration_s=args.duration, attempts=[])
    try:
        with tempfile.TemporaryDirectory(dir=args.out) as tmp:
            os.environ.update(HOME=tmp, XDG_CONFIG_HOME=tmp, YTDLP_NO_PLUGINS="1")
            os.environ.pop("FFREPORT", None)
            ref, page, dash = query(bv, part, args.cid)
            report.update(page=page["page"], cid=page["cid"])
            if args.start + args.duration > page["duration"]:
                raise ValueError("时间窗超出该分 P 的时长")
            report["tracks"] = {kind: [{k: t[k] for k in ("id", "codecs", "width", "height") if k in t}
                                       for t in dash.get(kind) or []] for kind in ("video", "audio")}
            fetch(dash, ref, args.start, args.duration, Path(tmp), report)
            for name in ("first.jpg", "replay.mp4"):
                (Path(tmp) / name).rename(args.out / name)
    finally:
        with (args.out / "source.json").open("x", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, FileExistsError, FileNotFoundError) as exc:
        sys.exit(str(exc))
    except ImportError:
        sys.exit("请安装或更新 yt-dlp，检查其 BiliBiliIE 接口")
    except Exception as exc:
        # Extractor / network exceptions may contain temporary media URLs.
        code = re.search(r"HTTP Error (\d{3})", str(exc), re.I)
        reason = f"HTTP {code[1]}" if code else type(exc).__name__
        sys.exit(f"回放获取失败 ({reason})，请检查网络、工具版本和分 P 信息")
