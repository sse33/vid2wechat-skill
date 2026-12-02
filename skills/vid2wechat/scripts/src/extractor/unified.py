"""Vid2WeChat 数据源统一提取接口层 (Unified Extraction Interface Layer).

统一封装微信图文、公域一手音视频与本地媒体三种数据源通道，对外暴露标准化的双提取模式：
  1. FULL (全量提取模式)：直接拉取全片，适用于常规 30~60 分钟单片（如 The Builders、Cheeky Pint 等）；
  2. SECTION (区间切片模式)：指定时间区间定向点穴截流，适用于 2~12+ 小时超长巨型大课或会议。

后链路强契约：
  无论何种模式，提取层均保证在目标选题的 raw/ 目录下交付标准基线素材：
    - raw/wx_audio.mp3 (16kHz 单声道音频)
    - raw/wx_video.mp4 (480p 轻量视频流，若源含画面)
    - raw/source_transcript.txt (原版带时间戳字幕，若有)
    - raw/source_info.json (标准化元数据台账)
  后续的 analyze (多模态理解) -> writer (分期撰稿) -> render (排版) -> gen-cover (生图) -> publish-draft (草稿)
  链路 100% 完全复用、保持一致。
"""

from __future__ import annotations

import enum
import json
from pathlib import Path
from typing import Any

from src.extractor.public_video import (
    extract_public_media,
    import_local_media,
    inspect_public_media,
)
from src.extractor.wechat_mp import (
    fetch_wechat_html,
    parse_wechat_html,
    save_wechat_clues,
)


class ExtractionMode(str, enum.Enum):
    """提取模式枚举。"""
    FULL = "full"        # 全量完整模式（常规时长）
    SECTION = "section"  # 区间切片模式（超长大课点穴）


class UnifiedExtractor:
    """统一提取引擎。"""

    @staticmethod
    def inspect(
        source_url: str,
        proxy: str = "",
        cookies_from_browser: str = "",
    ) -> dict[str, Any]:
        """快速探测公域媒体元数据、总时长与官方章节表（零下载媒体流）。"""
        return inspect_public_media(
            source_url=source_url,
            proxy=proxy,
            cookies_from_browser=cookies_from_browser,
        )

    @classmethod
    def extract(
        cls,
        case_dir: Path,
        mode: ExtractionMode = ExtractionMode.FULL,
        section: str = "",
        source_url: str = "",
        wechat_url: str = "",
        local_file: str = "",
        prefer_small: bool = True,
        audio_only: bool = False,
        subs_only: bool = False,
        no_video: bool = False,
        proxy: str = "",
        cookies_from_browser: str = "",
    ) -> dict[str, Any]:
        """统一数据源提取调度入口。
        
        Args:
            case_dir: 选题根目录（如 cases/2026-11-claude-mcp/）
            mode: 提取模式（FULL 或 SECTION）
            section: 当 mode=SECTION 时必须传入的时间区间，如 '*01:30:00-02:15:00'
            source_url: 公域一手媒体 URL（YouTube/B站/播客等）
            wechat_url: 微信公众号文章 URL
            local_file: 本地媒体文件路径
            prefer_small: 是否优先下载 <=480p 视频以降低多模态负载
            audio_only: 是否仅提取音频
            subs_only: 是否仅拉取/复用全量字幕并按区间切出双轨字幕（防长视频流限速）
            no_video: 是否仅抓取网页文本不下载视频
            proxy: 代理地址
            cookies_from_browser: 浏览器 Cookie 来源
        """
        raw_dir = case_dir / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)

        # 模式校验与参数归一化
        effective_mode = mode
        clean_section = (section or "").strip()
        if clean_section and effective_mode == ExtractionMode.FULL:
            # 若显式传入了 section，自动对齐为 SECTION 模式
            effective_mode = ExtractionMode.SECTION

        if effective_mode == ExtractionMode.SECTION and not clean_section:
            raise ValueError(
                "在 SECTION (区间切片模式) 下必须提供 --section 参数（格式如 '*01:30:00-02:15:00'）。\n"
                "提示：可先运行 'cli inspect-media --url <url>' 查看原片章节表与建议区间。"
            )

        # 通道 1：本地文件导入兜底
        if local_file:
            info = import_local_media(Path(local_file), raw_dir)
            return {
                "channel": "local_file",
                "mode": ExtractionMode.FULL.value,
                "title": info.get("title", ""),
                "duration_sec": info.get("duration_sec", 0),
                "mp3_path": info.get("mp3_path", ""),
                "mp4_path": info.get("mp4_path", ""),
                "transcript_path": "",
                "download_sections": "",
            }

        # 通道 2：显式公域一手音视频拉流（YouTube / Bilibili / 播客 RSS 等）
        effective_public_url = source_url
        if not effective_public_url and wechat_url and "mp.weixin.qq.com" not in wechat_url:
            effective_public_url = wechat_url

        if effective_public_url:
            info = extract_public_media(
                source_url=effective_public_url,
                raw_dir=raw_dir,
                prefer_small=prefer_small,
                audio_only=audio_only,
                subs_only=subs_only,
                proxy=proxy,
                cookies_from_browser=cookies_from_browser,
                download_sections=clean_section if effective_mode == ExtractionMode.SECTION else "",
            )
            return {
                "channel": "public_ytdlp",
                "mode": effective_mode.value,
                "title": info.get("title", ""),
                "duration_sec": info.get("duration_sec", 0),
                "source_duration_sec": info.get("source_duration_sec", 0),
                "video_id": info.get("id", ""),
                "primary_media_url": info.get("webpage_url", effective_public_url),
                "mp3_path": info.get("mp3_path", ""),
                "mp4_path": info.get("mp4_path", ""),
                "transcript_path": info.get("transcript_path", ""),
                "download_sections": clean_section if effective_mode == ExtractionMode.SECTION else "",
            }

        # 通道 3：微信公众号图文解析（含明文直链与视频号卡片线索提取）
        if wechat_url:
            if effective_mode == ExtractionMode.SECTION:
                raise ValueError("微信公众号直链目前仅支持 FULL 模式。若需切片，请先溯源至公域一手原片后再执行 SECTION 模式。")

            html_path = raw_dir / "wx_page.html"
            html_text = fetch_wechat_html(wechat_url, save_path=html_path)
            page = parse_wechat_html(html_text)
            (raw_dir / "article_text.txt").write_text(page.article_text, encoding="utf-8")

            res_payload: dict[str, Any] = {
                "channel": "wechat_mp",
                "mode": ExtractionMode.FULL.value,
                "title": page.title,
                "duration_sec": 0,
                "video_id": page.video_id,
                "source_url": wechat_url,
                "mp3_path": "",
                "mp4_path": "",
                "transcript_path": "",
                "download_sections": "",
            }

            if page.streams and not no_video:
                stream = page.streams[0]
                mp4_path = raw_dir / "wx_video.mp4"
                mp3_path = raw_dir / "wx_audio.mp3"
                from src.extractor.wechat_mp import download_file, extract_audio_mp3
                download_file(stream.url, mp4_path)
                extract_audio_mp3(mp4_path, mp3_path)
                res_payload.update({
                    "channel": "wechat_mp_direct",
                    "duration_sec": stream.duration_sec,
                    "mp4_path": str(mp4_path),
                    "mp3_path": str(mp3_path),
                })
            elif page.has_channels_card or not page.streams:
                save_wechat_clues(raw_dir, page)
                res_payload["channel"] = "wechat_channels_clues"

            return res_payload

        raise ValueError("请提供有效的数据源参数：--url、--source-url 或 --file")
