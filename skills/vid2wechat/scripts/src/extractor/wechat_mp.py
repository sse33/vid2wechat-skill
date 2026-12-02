"""微信公众号内嵌视频、视频号卡片线索与正文提取器。"""

from __future__ import annotations

import json
import re
import ssl
import subprocess
import urllib.request
from dataclasses import asdict, dataclass, field
from html import unescape
from pathlib import Path

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


def _build_ssl_context() -> ssl.SSLContext:
    """兼容 macOS 官方 Python 安装包未默认挂载系统根证书的情况。"""
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs() and Path("/etc/ssl/cert.pem").is_file():
        ctx.load_verify_locations(cafile="/etc/ssl/cert.pem")
    return ctx


@dataclass
class VideoStreamInfo:
    format_id: str
    width: int
    height: int
    duration_sec: int
    filesize_bytes: int
    url: str

    @property
    def filesize_mb(self) -> float:
        return round(self.filesize_bytes / (1024 * 1024), 2)


@dataclass
class ChannelsCardInfo:
    """微信公众号文章内嵌的微信视频号卡片（<mp-common-videosnap>）公开线索。"""

    nickname: str = ""
    desc: str = ""
    cover_url: str = ""
    feed_id: str = ""
    nonce_id: str = ""


@dataclass
class WeChatPageData:
    title: str
    description: str
    article_text: str
    video_id: str = ""
    streams: list[VideoStreamInfo] = field(default_factory=list)
    channels_cards: list[ChannelsCardInfo] = field(default_factory=list)
    content_images: list[str] = field(default_factory=list)


def fetch_wechat_html(url: str, save_path: Path | None = None) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": DEFAULT_UA})
    with urllib.request.urlopen(req, timeout=30, context=_build_ssl_context()) as resp:
        html_bytes = resp.read()
    html_text = html_bytes.decode("utf-8", errors="ignore")
    if save_path is not None:
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_text(html_text, encoding="utf-8")
    return html_text


def parse_wechat_html(html_text: str) -> WeChatPageData:
    title = ""
    for pat in (
        r'var msg_title = [\'"](.*?)[\'"]',
        r'<meta property="og:title" content="(.*?)"',
        r"<title>(.*?)</title>",
    ):
        m = re.search(pat, html_text, re.S)
        if m and m.group(1).strip():
            title = unescape(m.group(1).strip())
            break

    m_desc = re.search(r'<meta property="og:description" content="(.*?)"', html_text, re.S)
    description = unescape(m_desc.group(1).strip()) if m_desc else ""

    # 提取 #js_content 纯文本与正文配图直链
    article_text = ""
    content_images: list[str] = []
    start = html_text.find('id="js_content"')
    if start != -1:
        end = html_text.find("<script", start)
        raw_block = html_text[start : end if end != -1 else start + 250000]
        seen_imgs: set[str] = set()
        for m_img in re.finditer(r'data-src="(https?://[^"]+)"', raw_block):
            img_u = unescape(m_img.group(1).strip())
            if img_u and img_u not in seen_imgs:
                seen_imgs.add(img_u)
                content_images.append(img_u)

        # 去掉外层开标签残余属性（如 id="js_content" style="...">）
        first_gt = raw_block.find(">")
        inner_html = raw_block[first_gt + 1 :] if first_gt != -1 else raw_block
        stripped = re.sub(r"<[^>]+>", "\n", inner_html)
        lines = [ln.strip() for ln in unescape(stripped).splitlines() if ln.strip()]
        article_text = "\n".join(lines)

    # 提取内嵌微信视频号卡片（<mp-common-videosnap>）元数据与高清封面帧直链
    channels_cards: list[ChannelsCardInfo] = []
    for m_card in re.finditer(r"<mp-common-videosnap\b([^>]*)>", html_text, re.S | re.I):
        attr_dict = {
            k.lower(): unescape(v.strip())
            for k, v in re.findall(r'([\w-]+)\s*=\s*"([^"]*)"', m_card.group(1))
        }
        channels_cards.append(
            ChannelsCardInfo(
                nickname=attr_dict.get("data-nickname", ""),
                desc=attr_dict.get("data-desc", ""),
                cover_url=attr_dict.get("data-url", ""),
                feed_id=attr_dict.get("data-id", ""),
                nonce_id=attr_dict.get("data-nonceid", ""),
            )
        )

    # 提取 mp_video_trans_info 中的直链 MP4 视频流
    streams: list[VideoStreamInfo] = []
    seen_urls: set[str] = set()
    for m in re.finditer(r"mp_video_trans_info:\s*\[(.*?)\]\s*,", html_text, re.S):
        block = m.group(1).strip()
        if not block:
            continue
        for item in block.split("{")[1:]:
            fid = re.search(r"format_id:\s*'(\d+)'", item)
            w = re.search(r"width:\s*'(\d+)'", item)
            h = re.search(r"height:\s*'(\d+)'", item)
            dur = re.search(r"duration:\s*'(\d+)'", item)
            sz = re.search(r"filesize:\s*'(\d+)'", item)
            u = re.search(r"url:\s*'([^']+)'", item)
            if fid and u:
                clean_url = unescape(u.group(1).replace("\\x26", "&").replace("\\/", "/"))
                if clean_url in seen_urls:
                    continue
                seen_urls.add(clean_url)
                streams.append(
                    VideoStreamInfo(
                        format_id=fid.group(1),
                        width=int(w.group(1)) if w else 0,
                        height=int(h.group(1)) if h else 0,
                        duration_sec=int(dur.group(1)) if dur else 0,
                        filesize_bytes=int(sz.group(1)) if sz else 0,
                        url=clean_url,
                    )
                )

    streams.sort(key=lambda s: (s.width * s.height, s.filesize_bytes), reverse=True)
    m_vid = re.search(r"(wxv_\d+)", html_text)
    video_id = m_vid.group(1) if m_vid else ""
    return WeChatPageData(
        title=title,
        description=description,
        article_text=article_text,
        video_id=video_id,
        streams=streams,
        channels_cards=channels_cards,
        content_images=content_images,
    )


def download_file(url: str, dest_path: Path, referer: str = "https://mp.weixin.qq.com/") -> Path:
    """下载微信 CDN 媒体文件，默认携带公众号 Referer 避免防盗链 403。"""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": DEFAULT_UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=120, context=_build_ssl_context()) as resp, dest_path.open("wb") as out:
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            out.write(chunk)
    return dest_path


def save_wechat_clues(page: WeChatPageData, raw_dir: Path, max_images: int = 4) -> Path:
    """当公众号文章不含原生明文视频流（如内嵌视频号卡片或纯图文）时，
    自动保存视频号卡片文案、封面帧与正文配图至 raw/clues/，供 AI 零人工介入反查公域一手原片。
    """
    clues_dir = raw_dir / "clues"
    clues_dir.mkdir(parents=True, exist_ok=True)
    saved_covers: list[str] = []
    saved_article_imgs: list[str] = []

    for idx, card in enumerate(page.channels_cards, start=1):
        if card.cover_url:
            dest = clues_dir / f"videosnap_cover_{idx:02d}.jpg"
            try:
                download_file(card.cover_url, dest)
                saved_covers.append(dest.name)
            except Exception as exc:
                print(f"  [提示] 视频号封面下载跳过 ({exc})")

    for idx, img_url in enumerate(page.content_images[:max_images], start=1):
        dest = clues_dir / f"article_img_{idx:02d}.jpg"
        try:
            download_file(img_url, dest)
            saved_article_imgs.append(dest.name)
        except Exception as exc:
            print(f"  [提示] 正文配图下载跳过 ({exc})")

    summary = {
        "article_title": page.title,
        "description": page.description,
        "article_text_chars": len(page.article_text),
        "channels_cards": [asdict(c) for c in page.channels_cards],
        "saved_cover_files": saved_covers,
        "saved_article_images": saved_article_imgs,
    }
    summary_path = clues_dir / "clues_summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary_path


def extract_audio_mp3(video_path: Path, mp3_path: Path, ffmpeg_bin: str = "ffmpeg") -> Path:
    """从媒体文件分离出高性价比 16kHz 单声道 MP3 音轨，供大模型原生多模态音频听写与理解。"""
    mp3_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-i",
        str(video_path),
        "-vn",
        "-acodec",
        "libmp3lame",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-q:a",
        "5",
        str(mp3_path),
    ]
    subprocess.run(cmd, check=True)
    return mp3_path
