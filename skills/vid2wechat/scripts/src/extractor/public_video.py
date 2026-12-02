"""公域一手音视频提取器（基于项目 .venv 内置 yt-dlp）与本地媒体文件标准导入通道。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from src.extractor.wechat_mp import extract_audio_mp3
from src.publisher.wechat_api import load_dotenv_file

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}


def _find_node_runtime() -> str:
    """探测本机可用的 Node.js 可执行文件，供 yt-dlp 处理 YouTube JS 签名挑战。"""
    found = shutil.which("node")
    if found:
        return found
    nvm_root = Path.home() / ".nvm" / "versions" / "node"
    if nvm_root.is_dir():
        candidates = sorted(nvm_root.glob("*/bin/node"))
        if candidates:
            return str(candidates[-1])
    return ""


def probe_media_duration(media_path: Path, ffprobe_bin: str = "ffprobe") -> int:
    """使用 ffprobe 获取音视频总时长（秒）。"""
    if not media_path.is_file():
        return 0
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    res = subprocess.run(cmd, check=False, capture_output=True, text=True)
    val = res.stdout.strip()
    try:
        return int(round(float(val)))
    except ValueError:
        return 0


def format_duration_hms(seconds: int) -> str:
    """将秒数格式化为 MM:SS 或 HH:MM:SS。"""
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _parse_timestamp_sec(ts_str: str) -> float:
    """将 HH:MM:SS(.mmm)、MM:SS(.mmm) 或纯数字秒解析为秒数。"""
    s = ts_str.strip()
    if re.match(r"^\d+(?:\.\d+)?$", s):
        return float(s)
    s = s.replace(",", ".")
    parts = s.split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    raise ValueError(f"无法解析时间戳: {ts_str}")


def _parse_section_range(section_spec: str) -> tuple[float, float] | None:
    """解析 yt-dlp --download-sections 区间字符串（如 '*00:00:00-00:06:49'），返回 (start_sec, end_sec)。"""
    clean = (section_spec or "").strip().lstrip("*").strip()
    if not clean or "-" not in clean:
        return None
    left, right = clean.split("-", 1)
    try:
        start_sec = _parse_timestamp_sec(left)
        end_sec = float("inf") if right.strip().lower() in {"inf", "end", ""} else _parse_timestamp_sec(right)
        return (start_sec, end_sec)
    except ValueError:
        return None


def _vtt_to_timestamped_text(
    vtt_path: Path,
    section_range: tuple[float, float] | None = None,
) -> str:
    """将下载的 VTT/SRT 字幕清洗为紧凑的带时间戳纯文本参考稿（去除滚动字幕重复行，支持按切片区间过滤）。"""
    raw_lines = vtt_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    out: list[str] = []
    cur_ts = ""
    cur_sec: float | None = None
    in_section = True
    seen_recent: list[str] = []

    for ln in raw_lines:
        s = ln.strip()
        if not s or s.startswith("WEBVTT") or s.startswith("Kind:") or s.startswith("Language:") or s.isdigit():
            continue
        m_ts = re.match(r"^(\d{2}:\d{2}:\d{2}|\d{2}:\d{2})[.,]\d+\s*-->", s)
        if m_ts:
            ts = m_ts.group(1)
            cur_sec = _parse_timestamp_sec(ts)
            cur_ts = ts[3:] if ts.startswith("00:") else ts
            if section_range is not None:
                sec_start, sec_end = section_range
                in_section = (sec_start <= cur_sec <= sec_end)
            else:
                in_section = True
            continue
        if not in_section:
            continue
        clean = re.sub(r"<[^>]+>", "", s).strip()
        if not clean or clean in seen_recent[-4:]:
            continue
        seen_recent.append(clean)
        if cur_ts:
            if section_range is not None and section_range[0] > 0 and cur_sec is not None:
                rel_ts = format_duration_hms(int(max(0.0, cur_sec - section_range[0])))
                prefix = f"[{rel_ts} | 原片 {cur_ts}] "
            else:
                prefix = f"[{cur_ts}] "
        else:
            prefix = ""
        out.append(f"{prefix}{clean}")
    return "\n".join(out)


def inspect_public_media(
    source_url: str,
    proxy: str = "",
    cookies_file: str = "",
) -> dict:
    """快速探测远程公域媒体元信息与章节表，无需下载实际媒体文件。"""
    load_dotenv_file()
    eff_proxy = proxy or os.environ.get("YTDLP_PROXY", "").strip()
    eff_cookies = cookies_file or os.environ.get("YTDLP_COOKIES_FILE", "").strip()

    base_cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist"]
    node_bin = _find_node_runtime()
    if node_bin:
        base_cmd.extend(["--js-runtimes", f"node:{node_bin}"])
    if eff_proxy:
        base_cmd.extend(["--proxy", eff_proxy])
    if eff_cookies:
        base_cmd.extend(["--cookies", eff_cookies])

    meta_cmd = [
        *base_cmd,
        "--dump-single-json",
        "--no-warnings",
        source_url,
    ]
    meta_res = subprocess.run(meta_cmd, check=True, capture_output=True, text=True)
    info = json.loads(meta_res.stdout)
    while "entries" in info and info["entries"]:
        info = info["entries"][0]

    return {
        "id": info.get("id", ""),
        "title": info.get("title", ""),
        "uploader": info.get("uploader") or info.get("channel") or "",
        "upload_date": info.get("upload_date", ""),
        "duration_sec": int(info.get("duration") or 0),
        "webpage_url": info.get("webpage_url") or (f"https://www.youtube.com/watch?v={info.get('id')}" if info.get("id") else source_url),
        "description": info.get("description", ""),
        "chapters": info.get("chapters") or [],
        "subtitles": list((info.get("subtitles") or {}).keys()),
        "auto_subtitles": list((info.get("automatic_captions") or {}).keys()),
    }


def _find_cached_vtt(raw_dir: Path) -> Path | None:
    """查找 raw/ 目录下已持久缓存的全量字幕文件（防止多期切片重复请求触发 YouTube 429）。"""
    for candidate_name in ("full_course.en.vtt", "full_course.vtt", "full_subtitles.vtt"):
        p = raw_dir / candidate_name
        if p.is_file() and p.stat().st_size > 0:
            return p
    matches = sorted(raw_dir.glob("full_course.*.vtt"))
    return matches[0] if matches else None


def _slice_local_media_ffmpeg(
    src_path: Path,
    dst_path: Path,
    sec_range: tuple[float, float],
    ffmpeg_bin: str = "ffmpeg",
) -> None:
    """使用本地 ffmpeg -ss/-to -c copy 毫秒级切出目标区间媒体，彻底绕开远端流 1.5x 限速。"""
    start_sec, end_sec = sec_range
    cmd = [ffmpeg_bin, "-y", "-ss", f"{start_sec:.3f}"]
    if end_sec != float("inf"):
        cmd.extend(["-to", f"{end_sec:.3f}"])
    cmd.extend(["-i", str(src_path), "-c", "copy", str(dst_path)])
    subprocess.run(cmd, check=True, capture_output=True)


def extract_public_media(
    source_url: str,
    raw_dir: Path,
    prefer_small: bool = True,
    audio_only: bool = False,
    subs_only: bool = False,
    proxy: str = "",
    cookies_file: str = "",
    download_sections: str = "",
) -> dict:
    """使用 .venv 内的 yt-dlp 拉取公域一手视频/播客源（YouTube / Bilibili / Transistor / Podcast RSS 等），
    统一归档为 raw/wx_video.mp4（若有视频流）与 raw/wx_audio.mp3（16kHz 单声道），并附带原片字幕与章节信息。

    内置三大防限流与防中断机制：
      1. 全量字幕持久缓存（raw/full_course.en.vtt）：首次拉取后永久复用，后续分期 0 网络请求秒级重切，杜绝 429；
      2. 远端 ffmpeg 自动重连加固（-reconnect 1 -reconnect_streamed 1）：防止中途断流导致 MP4 moov atom 损坏；
      3. 超长区间（>15 分钟）防 1.5x 限速旁路：当请求长区间音频（或 --subs-only）时，自动改走 yt-dlp 多分片全速缓存
         （raw/wx_audio_full.mp3）+ 本地 ffmpeg 毫秒级切片，避免远端 ffmpeg 单连接被 YouTube 限速至 1.5x 实时速度。
    """
    load_dotenv_file()
    raw_dir.mkdir(parents=True, exist_ok=True)
    eff_proxy = proxy or os.environ.get("YTDLP_PROXY", "").strip()
    eff_cookies = cookies_file or os.environ.get("YTDLP_COOKIES_FILE", "").strip()

    base_cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist"]
    node_bin = _find_node_runtime()
    if node_bin:
        base_cmd.extend(["--js-runtimes", f"node:{node_bin}"])
    if eff_proxy:
        base_cmd.extend(["--proxy", eff_proxy])
    if eff_cookies:
        base_cmd.extend(["--cookies", eff_cookies])

    sec_range = _parse_section_range(download_sections) if download_sections else None
    sec_len = (sec_range[1] - sec_range[0]) if (sec_range and sec_range[1] != float("inf")) else 0.0
    cached_vtt = _find_cached_vtt(raw_dir)
    cached_info_path = raw_dir / "source_info.json"

    # 1. 元信息获取（若本地已有同源 source_info.json 且处于 section/subs_only 模式，直接复用免网络往返）
    info: dict = {}
    has_video_stream = True
    if cached_info_path.is_file() and (download_sections or subs_only):
        try:
            cached_info = json.loads(cached_info_path.read_text(encoding="utf-8"))
            if cached_info.get("id") and (
                cached_info["id"] in source_url or cached_info.get("webpage_url") == source_url
            ):
                info = cached_info
        except Exception:
            info = {}

    if not info:
        meta_cmd = [
            *base_cmd,
            "--dump-single-json",
            "--no-warnings",
            source_url,
        ]
        meta_res = subprocess.run(meta_cmd, check=True, capture_output=True, text=True)
        info = json.loads(meta_res.stdout)
        while "entries" in info and info["entries"]:
            info = info["entries"][0]
        formats = info.get("formats") or []
        has_video_stream = any(
            f.get("vcodec") and f.get("vcodec") != "none" for f in formats
        )

    source_duration_sec = int(info.get("source_duration_sec") or info.get("duration_sec") or info.get("duration") or 0)
    source_summary = {
        "id": info.get("id", ""),
        "title": info.get("title", ""),
        "uploader": info.get("uploader") or info.get("channel") or "",
        "upload_date": info.get("upload_date", ""),
        "duration_sec": int(round(sec_len)) if sec_len > 0 else source_duration_sec,
        "webpage_url": info.get("webpage_url") or source_url,
        "description": info.get("description", ""),
        "chapters": info.get("chapters") or [],
    }
    if download_sections:
        source_summary["source_duration_sec"] = source_duration_sec

    mp4_path = raw_dir / "wx_video.mp4"
    mp3_path = raw_dir / "wx_audio.mp3"
    full_mp3_cache = raw_dir / "wx_audio_full.mp3"

    # 字幕策略：仅请求主语言（优先原生 en / zh，避免同时拉 en+zh-Hans 触发 YouTube 429 限流），并加 --sleep-subtitles 缓速
    avail_manual = set((info.get("subtitles") or {}).keys())
    avail_auto = set((info.get("automatic_captions") or {}).keys())
    has_any_subs = bool(avail_manual or avail_auto)
    if any(k.startswith("en") for k in avail_manual):
        sub_lang = "en"
        sub_mode_flags = ["--write-subs"]
    elif any(k.startswith("zh") for k in avail_manual):
        sub_lang = "zh-Hans,zh"
        sub_mode_flags = ["--write-subs"]
    elif any(k.startswith("en") for k in avail_auto):
        sub_lang = "en"
        sub_mode_flags = ["--write-auto-subs"]
    else:
        sub_lang = "en,zh-Hans"
        sub_mode_flags = ["--write-subs", "--write-auto-subs"]

    sub_args = (
        []
        if cached_vtt is not None
        else [*sub_mode_flags, "--sub-langs", sub_lang, "--sleep-subtitles", "2"]
    )
    # 远端切片抗断流与并发分片加速参数
    network_hardening_args = [
        "--concurrent-fragments",
        "4",
        "--downloader-args",
        "ffmpeg_i:-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    ]

    if subs_only:
        # 仅拉取/复用全量字幕并按区间秒级切出双轨字幕，不拉取音视频流
        if cached_vtt is None:
            dl_cmd = [
                *base_cmd,
                "--ignore-errors",
                "--skip-download",
                *sub_args,
                "-o",
                str(raw_dir / "yt_subs.%(ext)s"),
                source_url,
            ]
            subprocess.run(dl_cmd, check=True)
    elif not audio_only and has_video_stream:
        fmt = (
            "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/best[height<=480][ext=mp4]/best[height<=480]/best"
            if prefer_small
            else "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"
        )
        dl_cmd = [
            *base_cmd,
            "--ignore-errors",
            *network_hardening_args,
            "-f",
            fmt,
            "--merge-output-format",
            "mp4",
            *sub_args,
            "-o",
            str(raw_dir / "yt_media.%(ext)s"),
        ]
        if download_sections:
            dl_cmd.extend(["--download-sections", download_sections])
        dl_cmd.append(source_url)
        subprocess.run(dl_cmd, check=True)
        downloaded_video = next(
            (p for p in sorted(raw_dir.glob("yt_media.*")) if p.suffix.lower() in VIDEO_EXTS),
            None,
        )
        if downloaded_video is None:
            raise FileNotFoundError("yt-dlp 未产出预期的视频文件")
        if downloaded_video != mp4_path:
            downloaded_video.replace(mp4_path)
        extract_audio_mp3(mp4_path, mp3_path)
    else:
        # 音频提取模式：若为超长区间（>900s / 15分钟），绕开远端 ffmpeg 1.5x 限速，改走全量高速缓存 + 本地毫秒级切片
        if sec_range is not None and sec_len > 900:
            if not full_mp3_cache.is_file():
                dl_cmd = [
                    *base_cmd,
                    "--ignore-errors",
                    "--concurrent-fragments",
                    "4",
                    "--http-chunk-size",
                    "10M",
                    "-f",
                    "bestaudio[abr<=96]/bestaudio/best",
                    *sub_args,
                    "-o",
                    str(raw_dir / "yt_audio_full.%(ext)s"),
                    source_url,
                ]
                subprocess.run(dl_cmd, check=True)
                raw_audio = next(
                    (
                        p
                        for p in sorted(raw_dir.glob("yt_audio_full.*"))
                        if p.suffix.lower() not in {".vtt", ".srt", ".json", ".part"}
                    ),
                    None,
                )
                if raw_audio is None:
                    raise FileNotFoundError("yt-dlp 未产出预期的全量音频缓存文件")
                extract_audio_mp3(raw_audio, full_mp3_cache)
                raw_audio.unlink(missing_ok=True)
            _slice_local_media_ffmpeg(full_mp3_cache, mp3_path, sec_range)
        else:
            dl_cmd = [
                *base_cmd,
                "--ignore-errors",
                *network_hardening_args,
                "-f",
                "bestaudio/best",
                *sub_args,
                "-o",
                str(raw_dir / "yt_audio_raw.%(ext)s"),
            ]
            if download_sections:
                dl_cmd.extend(["--download-sections", download_sections])
            dl_cmd.append(source_url)
            subprocess.run(dl_cmd, check=True)
            raw_audio = next(
                (
                    p
                    for p in sorted(raw_dir.glob("yt_audio_raw.*"))
                    if p.suffix.lower() not in {".vtt", ".srt", ".json", ".part"}
                ),
                None,
            )
            if raw_audio is None:
                raise FileNotFoundError("yt-dlp 未产出预期的音频文件")
            extract_audio_mp3(raw_audio, mp3_path)
            raw_audio.unlink(missing_ok=True)

    # 整理并持久缓存全量字幕文件（raw/full_course.en.vtt），若遇 YouTube 429 限流漏拉则自动延时重试 1 次并给显式告警
    sub_files = sorted(list(raw_dir.glob("yt_*.vtt")) + list(raw_dir.glob("yt_*.srt")))
    if not sub_files and cached_vtt is None and has_any_subs and not subs_only:
        print("[WARN] 首次拉流未获取到字幕（可能遭遇 YouTube HTTP 429 限流），等待 4 秒后自动重试补拉字幕 1 次...")
        time.sleep(4)
        retry_sub_cmd = [
            *base_cmd,
            "--ignore-errors",
            "--skip-download",
            *sub_mode_flags,
            "--sub-langs",
            sub_lang,
            "--sub-format",
            "vtt/best",
            "-o",
            str(raw_dir / "yt_subs_retry.%(ext)s"),
            source_url,
        ]
        subprocess.run(retry_sub_cmd, check=False)
        sub_files = sorted(list(raw_dir.glob("yt_*.vtt")) + list(raw_dir.glob("yt_*.srt")))

    if sub_files:
        if cached_vtt is None:
            cached_vtt = raw_dir / "full_course.en.vtt"
            shutil.copy2(sub_files[0], cached_vtt)
        for sf in sub_files:
            sf.unlink(missing_ok=True)

    subtitle_warning = ""
    transcript_path: Path | None = None
    if cached_vtt and cached_vtt.is_file():
        transcript_text = _vtt_to_timestamped_text(cached_vtt, section_range=sec_range)
        transcript_path = raw_dir / "source_transcript.txt"
        transcript_path.write_text(transcript_text, encoding="utf-8")
    elif has_any_subs:
        subtitle_warning = (
            "官方字幕拉取失败（可能遭遇 YouTube HTTP 429 限流），未生成 raw/source_transcript.txt。"
            "后续 analyze 仅听音频时可能出现时间戳漂移，抽帧前建议重试 `extract --subs-only` 补拉字幕或用 `extract-frames --scene/--every` 校准画面。"
        )
        print(f"[WARN] {subtitle_warning}")

    # 若尚无公众号基线文本 article_text.txt，则用原片简介与章节生成基线说明
    article_txt = raw_dir / "article_text.txt"
    if not article_txt.is_file() or article_txt.stat().st_size == 0:
        parts = [f"一手源标题: {source_summary['title']}", f"频道/来源: {source_summary['uploader']}"]
        if source_summary["chapters"]:
            parts.append("\n=== 官方章节时间轴 ===")
            for ch in source_summary["chapters"]:
                st = int(ch.get("start_time") or 0)
                parts.append(f"- {format_duration_hms(st)} {ch.get('title', '')}")
        if source_summary["description"]:
            parts.append("\n=== 原片简介 ===\n" + source_summary["description"])
        article_txt.write_text("\n".join(parts) + "\n", encoding="utf-8")

    if mp3_path.is_file() and not subs_only:
        actual_duration = probe_media_duration(mp3_path)
        if actual_duration:
            source_summary["duration_sec"] = actual_duration
    if download_sections:
        source_summary["download_sections"] = download_sections

    if subtitle_warning:
        source_summary["subtitle_warning"] = subtitle_warning

    (raw_dir / "source_info.json").write_text(
        json.dumps(source_summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    return {
        **source_summary,
        "has_video": mp4_path.is_file(),
        "mp4_path": str(mp4_path) if mp4_path.is_file() else "",
        "mp3_path": str(mp3_path) if mp3_path.is_file() else "",
        "transcript_path": str(transcript_path) if transcript_path else "",
        "subtitle_warning": subtitle_warning,
    }


def import_local_media(file_path: Path, raw_dir: Path) -> dict:
    """将本地保存的视频/音频文件（如封闭 App 导出的 MP4/MP3）标准化导入 raw/ 目录。"""
    if not file_path.is_file():
        raise FileNotFoundError(f"未找到本地媒体文件: {file_path}")
    raw_dir.mkdir(parents=True, exist_ok=True)
    ext = file_path.suffix.lower()
    mp4_path = raw_dir / "wx_video.mp4"
    mp3_path = raw_dir / "wx_audio.mp3"

    if ext in VIDEO_EXTS:
        if file_path.resolve() != mp4_path.resolve():
            shutil.copy2(file_path, mp4_path)
        extract_audio_mp3(mp4_path, mp3_path)
    else:
        extract_audio_mp3(file_path, mp3_path)

    dur = probe_media_duration(mp3_path)
    article_txt = raw_dir / "article_text.txt"
    if not article_txt.is_file():
        article_txt.write_text(f"本地导入媒体源: {file_path.name}\n", encoding="utf-8")

    return {
        "title": file_path.stem,
        "duration_sec": dur,
        "has_video": mp4_path.is_file(),
        "mp4_path": str(mp4_path) if mp4_path.is_file() else "",
        "mp3_path": str(mp3_path),
    }
