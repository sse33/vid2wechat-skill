"""微信公众号 100% 内联 CSS 渲染与一站式排版台生成引擎（提炼自 build_wechat_html.py）。"""

from __future__ import annotations

import html
import json
import os
import re
import struct
from pathlib import Path

CN_NUM_MAP = {
    "一": "01",
    "二": "02",
    "三": "03",
    "四": "04",
    "五": "05",
    "六": "06",
    "七": "07",
    "八": "08",
    "九": "09",
    "十": "10",
}


def load_theme(theme_path: Path) -> dict:
    return json.loads(theme_path.read_text(encoding="utf-8"))


def format_inline(text: str, colors: dict, strong_override: str | None = None) -> str:
    strong_color = strong_override or colors["strong"]
    cleaned_text = text.replace(r"\$", "$")
    s = html.escape(cleaned_text, quote=False)
    s = re.sub(
        r"`([^`]+)`",
        (
            f'<span style="padding: 1px 6px; margin: 0 2px; background-color: {colors["code_bg"]}; '
            f'color: {colors["code_text"]}; font-family: Menlo, Monaco, Consolas, monospace; '
            f'font-size: 13px; border-radius: 4px;">\\1</span>'
        ),
        s,
    )
    s = re.sub(
        r"\*\*\*([^*]+)\*\*\*",
        rf'<strong style="font-weight: 700; font-style: italic; color: {strong_color};">\1</strong>',
        s,
    )
    s = re.sub(
        r"\*\*([^*]+)\*\*",
        rf'<strong style="font-weight: 700; color: {strong_color};">\1</strong>',
        s,
    )
    s = re.sub(
        r"\*([^*]+)\*",
        rf'<em style="font-style: italic; color: {colors["muted_text"]};">\1</em>',
        s,
    )
    return s


def _read_image_dimensions(path: Path) -> tuple[int, int] | None:
    """纯 Python 标准库读取常见位图（PNG / JPEG / GIF / WebP）的物理像素宽高 (width, height)。"""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) < 24:
        return None

    # PNG: 8 字节魔数 + IHDR chunk (width @ 16..20, height @ 20..24)
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return (w, h) if (w > 0 and h > 0) else None

    # GIF87a / GIF89a
    if data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
        return (w, h) if (w > 0 and h > 0) else None

    # WebP (RIFF....WEBP)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8X" and len(data) >= 30:
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return (w, h) if (w > 0 and h > 0) else None
        if chunk == b"VP8 " and len(data) >= 30:
            w, h = struct.unpack("<HH", data[26:30])
            return (w & 0x3FFF, h & 0x3FFF)
        if chunk == b"VP8L" and len(data) >= 25:
            b0, b1, b2, b3 = data[21:25]
            w = 1 + (((b1 & 0x3F) << 8) | b0)
            h = 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
            return (w, h) if (w > 0 and h > 0) else None

    # JPEG: 扫描 SOF0..SOF15 帧头（排除 DHT=0xC4, JPG=0xC8, DAC=0xCC）
    if data[:2] == b"\xff\xd8":
        idx = 2
        total = len(data)
        while idx + 4 < total:
            if data[idx] != 0xFF:
                idx += 1
                continue
            while idx < total and data[idx] == 0xFF:
                idx += 1
            if idx >= total:
                break
            marker = data[idx]
            idx += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > total:
                break
            seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
            if seg_len < 2 or idx + seg_len > total:
                break
            if (0xC0 <= marker <= 0xCF) and marker not in (0xC4, 0xC8, 0xCC) and seg_len >= 7:
                h, w = struct.unpack(">HH", data[idx + 3 : idx + 7])
                return (w, h) if (w > 0 and h > 0) else None
            idx += seg_len

    return None


def _build_img_size_css(local_path: Path | None) -> str:
    """根据本地图片宽高比自动生成微信兼容的尺寸 CSS（防止 9:16 竖图撑爆阅读高度）。"""
    dims = _read_image_dimensions(local_path) if local_path is not None else None
    if dims is not None:
        w, h = dims
        ratio = h / float(w)
        if ratio >= 1.4:
            # 细长竖屏图（如 9:16 YouTube Shorts / 手机截图）：桌面端限宽 340px（高约 604px），手机端 max-width: 100% 自适应
            return "width: 340px; max-width: 100%; height: auto;"
        if ratio > 1.05:
            # 常规竖图（如 3:4 / 4:5）：桌面端限宽 440px，避免占满整屏
            return "width: 440px; max-width: 100%; height: auto;"
    return "width: 100%; max-width: 100%; height: auto;"


def _resolve_image_src(
    raw_src: str,
    md_dir: Path | None = None,
    html_dir: Path | None = None,
    case_dir: Path | None = None,
) -> tuple[str, Path | None, Path | None]:
    """解析 Markdown 中的图片路径：返回 (渲染用src, 缺失预期路径, 命中的本地文件Path)。"""
    cleaned = raw_src.strip()
    if cleaned.startswith(("http://", "https://", "data:")):
        return cleaned, None, None

    candidates: list[Path] = []
    p = Path(cleaned)
    if p.is_absolute():
        candidates.append(p)
    else:
        if md_dir is not None:
            candidates.append(md_dir / cleaned)
        if case_dir is not None:
            candidates.append(case_dir / cleaned)
        candidates.append(p)

    for cand in candidates:
        if cand.is_file():
            resolved = cand.resolve()
            if html_dir is not None:
                rel = os.path.relpath(resolved, html_dir.resolve()).replace(os.sep, "/")
                return rel, None, resolved
            return resolved.as_posix(), None, resolved

    expected = candidates[0] if candidates else p
    return cleaned, expected, None


def render_markdown_to_wechat(
    md_text: str,
    theme: dict,
    series_prefix: str = "",
    ep_idx: int = 1,
    total_eps: int = 1,
    md_dir: Path | None = None,
    html_dir: Path | None = None,
    case_dir: Path | None = None,
    missing_images: list[str] | None = None,
) -> dict:
    colors = theme["colors"]
    lines = md_text.splitlines()
    main_title = ""
    alt_title_1 = ""
    alt_title_2 = ""
    digest = ""
    editor_note = ""

    hr_indices = [i for i, ln in enumerate(lines) if ln.strip() == "---"]
    header_end = hr_indices[1] if len(hr_indices) >= 2 else 0

    for i in range(header_end):
        ln = lines[i].strip()
        if ln.startswith("# "):
            main_title = ln[2:].strip()
        elif ln.startswith("> **备选标题 1**："):
            alt_title_1 = ln.split("**：", 1)[1].strip()
        elif ln.startswith("> **备选标题 2**："):
            alt_title_2 = ln.split("**：", 1)[1].strip()
        elif ln.startswith("> **公众号摘要"):
            digest = ln.split("**：", 1)[1].strip()
        elif ln.startswith("*编者按：") and ln.endswith("*"):
            editor_note = ln[1:-1].strip()

    body_lines = lines[header_end + 1 :] if header_end > 0 else lines

    footer_start = None
    for idx, ln in enumerate(body_lines):
        if ln.strip().startswith("### 【"):
            footer_start = idx
            break

    if footer_start is not None:
        main_part = body_lines[:footer_start]
        while main_part and main_part[-1].strip() in ("", "---"):
            main_part.pop()
        footer_part = body_lines[footer_start:]
    else:
        main_part = body_lines
        footer_part = []

    def render_blocks(block_lines: list[str], in_footer: bool = False) -> str:
        out: list[str] = []
        i = 0
        n = len(block_lines)
        while i < n:
            raw = block_lines[i]
            stripped = raw.strip()
            if not stripped:
                i += 1
                continue
            if stripped == "---":
                out.append(
                    f'<section style="margin: 28px auto; width: 48px; height: 2px; background-color: {colors["divider"]}; border-radius: 2px;"></section>'
                )
                i += 1
                continue

            if stripped.startswith("## "):
                h2_text = stripped[3:].strip()
                m_cn = re.match(r"^([一二三四五六七八九十]+)、\s*(.*)$", h2_text)
                if m_cn:
                    part_num = CN_NUM_MAP.get(m_cn.group(1), "01")
                    clean_h2 = m_cn.group(2)
                    out.append(
                        f'<section style="margin: 36px 0 18px 0;">'
                        f'<section style="display: inline-block; padding: 2px 10px; background-color: {colors["accent"]}; color: #ffffff; font-size: 12px; font-weight: 700; letter-spacing: 1.2px; border-radius: 3px; margin-bottom: 8px;">PART {part_num}</section>'
                        f'<h2 style="margin: 0; padding: 0 0 10px 0; font-size: 18px; font-weight: 700; line-height: 1.5; color: {colors["heading"]}; border-bottom: 1px solid {colors["h2_border"]};">{format_inline(clean_h2, colors, colors["heading"])}</h2>'
                        f"</section>"
                    )
                else:
                    out.append(
                        f'<h2 style="margin: 34px 0 16px 0; padding: 0 0 10px 0; font-size: 18px; font-weight: 700; line-height: 1.5; color: {colors["heading"]}; border-bottom: 1px solid {colors["h2_border"]};">{format_inline(h2_text, colors, colors["heading"])}</h2>'
                    )
                i += 1
                continue

            if stripped.startswith("### "):
                h3_text = stripped[4:].strip()
                if in_footer and h3_text.startswith("【") and h3_text.endswith("】"):
                    badge_title = h3_text[1:-1]
                    out.append(
                        f'<p style="margin: 0 0 12px 0; font-size: 14px; font-weight: 700; color: {colors["accent"]}; letter-spacing: 1px;">✦ {format_inline(badge_title, colors, colors["accent"])}</p>'
                    )
                else:
                    out.append(
                        f'<h3 style="margin: 24px 0 12px 0; padding-left: 10px; border-left: 3px solid {colors["accent"]}; font-size: 16px; font-weight: 700; line-height: 1.5; color: {colors["heading"]};">{format_inline(h3_text, colors, colors["heading"])}</h3>'
                    )
                i += 1
                continue

            if stripped.startswith(">"):
                q_paras: list[list[str]] = []
                cur_para: list[str] = []
                while i < n and block_lines[i].strip().startswith(">"):
                    q_line = block_lines[i].strip()[1:].strip()
                    if not q_line:
                        if cur_para:
                            q_paras.append(cur_para)
                            cur_para = []
                    else:
                        cur_para.append(q_line)
                    i += 1
                if cur_para:
                    q_paras.append(cur_para)

                p_htmls = []
                for idx_p, p_lines in enumerate(q_paras):
                    mb = "0" if idx_p == len(q_paras) - 1 else "10px"
                    joined = "<br>".join(
                        format_inline(x, colors, colors["quote_strong"]) for x in p_lines
                    )
                    p_htmls.append(
                        f'<p style="margin: 0 0 {mb} 0; font-size: 14.5px; line-height: 1.8; color: {colors["quote_text"]}; letter-spacing: 0.4px; text-align: justify;">{joined}</p>'
                    )
                out.append(
                    f'<blockquote style="margin: 22px 0; padding: 14px 18px; background-color: {colors["quote_bg"]}; border-left: 3.5px solid {colors["accent"]}; border-radius: 0 6px 6px 0;">{"".join(p_htmls)}</blockquote>'
                )
                continue

            if stripped.startswith("- "):
                items = []
                while i < n and block_lines[i].strip().startswith("- "):
                    item_txt = block_lines[i].strip()[2:].strip()
                    i += 1
                    while (
                        i < n
                        and block_lines[i].startswith("  ")
                        and not block_lines[i].strip().startswith("- ")
                    ):
                        item_txt += " " + block_lines[i].strip()
                        i += 1
                    items.append(item_txt)
                li_html = "".join(
                    f'<li style="margin: 0 0 10px 0; font-size: 15px; line-height: 1.8; color: {colors["body_text"]};"><section style="font-size: 15px; line-height: 1.8; color: {colors["body_text"]}; text-align: justify;">{format_inline(it, colors)}</section></li>'
                    for it in items
                )
                out.append(
                    f'<ul style="margin: 0 0 20px 0; padding-left: 22px; color: {colors["accent"]};">{li_html}</ul>'
                )
                continue

            if re.match(r"^\d+\.\s+", stripped):
                items = []
                while i < n and re.match(r"^\d+\.\s+", block_lines[i].strip()):
                    item_txt = re.sub(r"^\d+\.\s+", "", block_lines[i].strip())
                    i += 1
                    while (
                        i < n
                        and block_lines[i].startswith("   ")
                        and not re.match(r"^\d+\.\s+", block_lines[i].strip())
                    ):
                        item_txt += " " + block_lines[i].strip()
                        i += 1
                    items.append(item_txt)
                li_html = "".join(
                    f'<li style="margin: 0 0 12px 0; font-size: 15px; line-height: 1.8; color: {colors["body_text"]};"><section style="font-size: 15px; line-height: 1.8; color: {colors["body_text"]}; text-align: justify;">{format_inline(it, colors)}</section></li>'
                    for it in items
                )
                out.append(
                    f'<ol style="margin: 0 0 20px 0; padding-left: 22px; color: {colors["accent"]}; font-weight: 600;">{li_html}</ol>'
                )
                continue

            if stripped.startswith("|") and stripped.endswith("|") and "|" in stripped[1:-1]:
                table_rows: list[list[str]] = []
                while (
                    i < n
                    and block_lines[i].strip().startswith("|")
                    and block_lines[i].strip().endswith("|")
                ):
                    row_line = block_lines[i].strip()[1:-1]
                    cells = [c.strip() for c in row_line.split("|")]
                    if not all(re.match(r"^:?-{2,}:?$", c) for c in cells if c):
                        table_rows.append(cells)
                    i += 1
                if table_rows:
                    header_cells = table_rows[0]
                    th_html = "".join(
                        f'<th style="padding: 8px 10px; background-color: {colors["quote_bg"]}; color: {colors["heading"]}; font-size: 13.5px; font-weight: 700; text-align: left; border: 1px solid {colors["banner_border"]};">{format_inline(c, colors, colors["heading"])}</th>'
                        for c in header_cells
                    )
                    tbody_rows = []
                    for r_idx, row in enumerate(table_rows[1:]):
                        row_bg = "#ffffff" if r_idx % 2 == 0 else colors["quote_bg"]
                        td_html = "".join(
                            f'<td style="padding: 8px 10px; background-color: {row_bg}; color: {colors["body_text"]}; font-size: 13.5px; line-height: 1.65; border: 1px solid {colors["banner_border"]}; vertical-align: top;">{format_inline(c, colors)}</td>'
                            for c in row
                        )
                        tbody_rows.append(f"<tr>{td_html}</tr>")
                    out.append(
                        f'<section style="margin: 20px 0; overflow-x: auto;">'
                        f'<table style="width: 100%; border-collapse: collapse; border: 1px solid {colors["banner_border"]};">'
                        f"<thead><tr>{th_html}</tr></thead>"
                        f'<tbody>{"".join(tbody_rows)}</tbody>'
                        f"</table></section>"
                    )
                continue

            m_img = re.match(r'^!\[([^\]]*)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)$', stripped)
            if m_img:
                alt_text = m_img.group(1).strip()
                raw_src = m_img.group(2).strip()
                title_text = (m_img.group(3) or "").strip()
                resolved_src, missing_path, local_img_path = _resolve_image_src(
                    raw_src,
                    md_dir=md_dir,
                    html_dir=html_dir,
                    case_dir=case_dir,
                )
                if missing_path is not None and missing_images is not None:
                    missing_images.append(str(missing_path))
                caption = alt_text or title_text
                caption_html = (
                    f'<p style="margin: 8px 0 0 0; font-size: 12.5px; line-height: 1.6; color: {colors["muted_text"]}; text-align: center; letter-spacing: 0.3px;">'
                    f"{format_inline(caption, colors)}</p>"
                    if caption
                    else ""
                )
                size_css = _build_img_size_css(local_img_path)
                out.append(
                    f'<section style="margin: 22px 0; text-align: center;">'
                    f'<img src="{html.escape(resolved_src, quote=True)}" alt="{html.escape(caption, quote=True)}" '
                    f'style="display: block; {size_css} margin: 0 auto; border-radius: 6px; border: 1px solid {colors["banner_border"]};" />'
                    f"{caption_html}"
                    f"</section>"
                )
                i += 1
                continue

            p_margin = "0 0 12px 0" if in_footer else "0 0 18px 0"
            p_size = "14px" if in_footer else "15px"
            p_color = colors["quote_text"] if in_footer else colors["body_text"]
            out.append(
                f'<p style="margin: {p_margin}; font-size: {p_size}; line-height: 1.85; color: {p_color}; letter-spacing: 0.5px; text-align: justify;">{format_inline(stripped, colors)}</p>'
            )
            i += 1
        return "\n".join(out)

    wx_parts: list[str] = []
    if editor_note:
        prefix_upper = (series_prefix or "深度专访").upper()
        if total_eps > 1:
            ep_badge = f"{prefix_upper} · 连载第 {ep_idx:02d} / {total_eps:02d} 期"
            if ep_idx == total_eps:
                ep_badge += "（收官篇）"
        else:
            ep_badge = f"{prefix_upper} · 深度特稿"
        clean_note = re.sub(r"^编者按：", "", editor_note)
        wx_parts.append(
            f'<section style="margin: 4px 0 28px 0; padding: 16px 18px; background-color: {colors["banner_bg"]}; border: 1px solid {colors["banner_border"]}; border-top: 3px solid {colors["accent"]}; border-radius: 6px;">'
            f'<p style="margin: 0 0 8px 0; font-size: 12px; font-weight: 700; letter-spacing: 1.5px; color: {colors["accent"]};">{ep_badge}</p>'
            f'<p style="margin: 0; font-size: 13.5px; line-height: 1.75; color: {colors["muted_text"]}; text-align: justify;"><strong style="color: {colors["heading"]};">编者按：</strong>{format_inline(clean_note, colors, colors["quote_strong"])}</p>'
            f"</section>"
        )

    wx_parts.append(render_blocks(main_part, in_footer=False))

    if footer_part:
        footer_inner = render_blocks(footer_part, in_footer=True)
        wx_parts.append(
            f'<section style="margin: 36px 0 8px 0; padding: 18px 20px; background-color: {colors["footer_bg"]}; border: 1px solid {colors["footer_border"]}; border-radius: 8px;">'
            f"{footer_inner}"
            f"</section>"
        )

    wx_html = (
        f'<section id="wx-article-body" style="max-width: 677px; margin: 0 auto; padding: 6px 2px; background-color: #ffffff; '
        f"font-family: -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif; "
        f'font-size: 15px; line-height: 1.85; color: {colors["body_text"]}; letter-spacing: 0.5px; word-break: break-word;">\n'
        + "\n".join(wx_parts)
        + "\n</section>"
    )

    return {
        "ep": ep_idx,
        "title": main_title,
        "alt_title_1": alt_title_1,
        "alt_title_2": alt_title_2,
        "digest": digest,
        "wx_html": wx_html,
    }


def wrap_standalone_html(ep_obj: dict, total_eps: int, accent_color: str = "#c96442") -> str:
    title_esc = html.escape(ep_obj["title"])
    alt1_esc = html.escape(ep_obj["alt_title_1"])
    alt2_esc = html.escape(ep_obj["alt_title_2"])
    digest_esc = html.escape(ep_obj["digest"])
    badge_label = (
        f"微信公众号发布排版稿 · 第 {ep_obj['ep']}/{total_eps} 期"
        if total_eps > 1
        else "微信公众号发布排版稿"
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title_esc}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; padding: 24px 16px 60px; background-color: #f2efe9; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif; color: #191918; }}
    .console {{ max-width: 740px; margin: 0 auto 20px; background: #fff; border: 1px solid #e4ddd2; border-radius: 12px; padding: 20px 24px; }}
    .console-top {{ display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; padding-bottom: 12px; border-bottom: 1px solid #f0ebe2; }}
    .badge {{ font-size: 12px; font-weight: 700; color: {accent_color}; background: #fdf4f0; border: 1px solid #f3d5c8; padding: 4px 10px; border-radius: 999px; }}
    .btn-primary {{ cursor: pointer; background: {accent_color}; color: #fff; border: none; padding: 10px 18px; font-size: 14px; font-weight: 600; border-radius: 8px; }}
    .meta-row {{ display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 10px; font-size: 13.5px; line-height: 1.6; }}
    .meta-label {{ color: #787269; font-weight: 600; white-space: nowrap; min-width: 92px; }}
    .meta-val {{ flex: 1; color: #2b2b2b; }}
    .btn-mini {{ cursor: pointer; background: #f7f4ee; color: #4a453e; border: 1px solid #dfd8cb; padding: 3px 10px; font-size: 12px; border-radius: 6px; white-space: nowrap; }}
    .paper {{ max-width: 740px; margin: 0 auto; background: #fff; border: 1px solid #e4ddd2; border-radius: 12px; padding: 36px 31px; }}
    .paper-title-preview {{ max-width: 677px; margin: 0 auto 20px; padding-bottom: 16px; border-bottom: 1px dashed #e5dfd5; }}
    .paper-title-preview h1 {{ margin: 0 0 8px 0; font-size: 22px; line-height: 1.4; color: #191918; }}
    .paper-title-preview .hint {{ margin: 0; font-size: 12px; color: #8c857b; }}
    .toast {{ position: fixed; top: 20px; left: 50%; transform: translateX(-50%); background: #191918; color: #fff; padding: 10px 20px; border-radius: 999px; font-size: 13.5px; opacity: 0; pointer-events: none; transition: opacity 0.2s ease; z-index: 9999; }}
    .toast.show {{ opacity: 1; }}
  </style>
</head>
<body>
  <div id="toast" class="toast">已复制到剪贴板</div>
  <div class="console">
    <div class="console-top">
      <span class="badge">{badge_label}</span>
      <button class="btn-primary" onclick="copyRichContent()">一键复制公众号带样式正文（直接去微信后台 ⌘+V）</button>
    </div>
    <div class="meta-row"><span class="meta-label">公众号标题：</span><span class="meta-val" id="val-title"><strong>{title_esc}</strong></span><button class="btn-mini" onclick="copyPlain('val-title', '标题已复制')">复制标题</button></div>
    <div class="meta-row"><span class="meta-label">备选标题 1：</span><span class="meta-val" id="val-alt1">{alt1_esc}</span><button class="btn-mini" onclick="copyPlain('val-alt1', '备选标题 1 已复制')">复制</button></div>
    <div class="meta-row"><span class="meta-label">备选标题 2：</span><span class="meta-val" id="val-alt2">{alt2_esc}</span><button class="btn-mini" onclick="copyPlain('val-alt2', '备选标题 2 已复制')">复制</button></div>
    <div class="meta-row" style="margin-bottom:0;"><span class="meta-label">分享摘要：</span><span class="meta-val" id="val-digest">{digest_esc}</span><button class="btn-mini" onclick="copyPlain('val-digest', '摘要已复制')">复制摘要</button></div>
  </div>
  <div class="paper">
    <div class="paper-title-preview">
      <h1>{title_esc}</h1>
      <p class="hint">注：标题请在公众号后台「标题栏」单独粘贴；点击上方主按钮仅复制下方带内联样式的正文区域。</p>
    </div>
    <div id="wx-copy-root">
{ep_obj["wx_html"]}
    </div>
  </div>
  <script>
    function showToast(msg) {{
      var t = document.getElementById('toast');
      t.textContent = msg;
      t.classList.add('show');
      clearTimeout(window.__toastTimer);
      window.__toastTimer = setTimeout(function() {{ t.classList.remove('show'); }}, 2200);
    }}
    function copyPlain(elId, msg) {{
      var text = document.getElementById(elId).innerText.trim();
      if (navigator.clipboard && navigator.clipboard.writeText) {{
        navigator.clipboard.writeText(text).then(function() {{ showToast(msg); }}).catch(function() {{ fallbackPlain(text, msg); }});
      }} else {{
        fallbackPlain(text, msg);
      }}
    }}
    function fallbackPlain(text, msg) {{
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
      showToast(msg);
    }}
    function selectAndExecCopy(node, msg) {{
      var sel = window.getSelection();
      var range = document.createRange();
      range.selectNodeContents(node);
      sel.removeAllRanges();
      sel.addRange(range);
      document.execCommand('copy');
      sel.removeAllRanges();
      showToast(msg);
    }}
    function copyRichContent() {{
      var root = document.getElementById('wx-copy-root');
      var okMsg = '已复制带样式正文！可直接去微信公众号后台 ⌘+V 粘贴';
      if (window.ClipboardItem && navigator.clipboard && navigator.clipboard.write) {{
        var item = new ClipboardItem({{
          'text/html': new Blob([root.innerHTML.trim()], {{ type: 'text/html' }}),
          'text/plain': new Blob([root.innerText.trim()], {{ type: 'text/plain' }})
        }});
        navigator.clipboard.write([item]).then(function() {{ showToast(okMsg); }}).catch(function() {{ selectAndExecCopy(root, okMsg); }});
      }} else {{
        selectAndExecCopy(root, okMsg);
      }}
    }}
  </script>
</body>
</html>
"""


def validate_episode_metadata(ep_obj: dict, md_name: str) -> list[str]:
    """校验 AI 生成的 Markdown 是否满足下游渲染与公众号投递契约。"""
    missing: list[str] = []
    if not ep_obj.get("title"):
        missing.append("主标题（# ...）")
    if not ep_obj.get("digest"):
        missing.append("公众号摘要（> **公众号摘要（Digest）**：...）")
    if missing:
        raise ValueError(f"Markdown 契约校验失败 [{md_name}] 缺少必填字段: {', '.join(missing)}")

    warnings: list[str] = []
    if not ep_obj.get("alt_title_1") or not ep_obj.get("alt_title_2"):
        warnings.append(f"[{md_name}] 缺少备选标题 1 或 2")
    digest_len = len(ep_obj["digest"].strip())
    if digest_len > 120:
        warnings.append(f"[{md_name}] 摘要长度 {digest_len} 字（超过微信 120 字上限，投递时将自动截断）")
    return warnings


def build_studio_index_html(
    episodes: list[dict],
    series_prefix: str = "",
    accent_color: str = "#c96442",
) -> str:
    """生成零外部 CDN 依赖的一站式连载排版台 index.html。"""
    studio_title = f"《{series_prefix}》公众号连载排版台" if series_prefix else "微信公众号排版台"
    title_esc = html.escape(studio_title)
    episodes_json = json.dumps(episodes, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title_esc}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; padding: 24px 16px 60px; background: #f2efe9; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif; color: #191918; }}
    .panel {{ max-width: 740px; margin: 0 auto 20px; background: #fff; border: 1px solid #e4ddd2; border-radius: 12px; padding: 20px 24px; box-shadow: 0 2px 10px rgba(0,0,0,0.03); }}
    .top {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding-bottom: 14px; margin-bottom: 14px; border-bottom: 1px solid #f0ebe2; }}
    .top h1 {{ margin: 0; font-size: 17px; color: #191918; }}
    .top p {{ margin: 4px 0 0; font-size: 12px; color: #8c857b; }}
    .actions {{ display: flex; gap: 8px; align-items: center; }}
    .btn-main {{ cursor: pointer; background: {accent_color}; color: #fff; border: none; padding: 9px 16px; border-radius: 8px; font-size: 13px; font-weight: 600; }}
    .btn-sub {{ cursor: pointer; background: #f7f4ee; color: #4a453e; border: 1px solid #dfd8cb; padding: 8px 12px; border-radius: 8px; font-size: 12px; }}
    .tabs {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }}
    .tab {{ cursor: pointer; padding: 6px 14px; border-radius: 8px; font-size: 12.5px; border: 1px solid #dfd8cb; background: #faf8f4; color: #4a453e; }}
    .tab.active {{ background: {accent_color}; color: #fff; border-color: {accent_color}; font-weight: 600; }}
    .meta-box {{ background: #faf8f4; border: 1px solid #ebe4d8; border-radius: 8px; padding: 12px 14px; }}
    .meta-row {{ display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; margin-bottom: 8px; font-size: 13px; line-height: 1.55; }}
    .meta-row:last-child {{ margin-bottom: 0; padding-top: 8px; border-top: 1px solid #ebe4d8; }}
    .meta-lbl {{ color: #787269; font-weight: 600; min-width: 82px; white-space: nowrap; }}
    .meta-val {{ flex: 1; color: #2b2b2b; }}
    .btn-mini {{ cursor: pointer; background: #fff; color: #4a453e; border: 1px solid #dfd8cb; padding: 2px 9px; font-size: 12px; border-radius: 6px; white-space: nowrap; }}
    .paper {{ max-width: 740px; margin: 0 auto; background: #fff; border: 1px solid #e4ddd2; border-radius: 12px; padding: 32px 26px; box-shadow: 0 4px 20px rgba(0,0,0,0.05); }}
    .paper-head {{ max-width: 677px; margin: 0 auto 20px; padding-bottom: 16px; border-bottom: 1px dashed #e5dfd5; }}
    .paper-head h2 {{ margin: 0 0 8px; font-size: 21px; line-height: 1.4; color: #191918; }}
    .paper-head p {{ margin: 0; font-size: 12px; color: #8c857b; }}
    .toast {{ position: fixed; top: 18px; left: 50%; transform: translateX(-50%); background: #191918; color: #fff; padding: 10px 20px; border-radius: 999px; font-size: 13px; opacity: 0; pointer-events: none; transition: opacity 0.2s ease; z-index: 9999; }}
  </style>
</head>
<body>
  <div id="toast" class="toast">已复制到剪贴板</div>
  <div class="panel">
    <div class="top">
      <div>
        <h1>{title_esc}</h1>
        <p>100% 微信公众号兼容内联样式（Inline CSS），复制后可直接去 mp.weixin.qq.com 粘贴或经 CLI 推送草稿箱</p>
      </div>
      <div class="actions">
        <button class="btn-sub" onclick="downloadCurrentHtml()">导出本期 HTML</button>
        <button class="btn-main" onclick="copyRichContent()">一键复制带样式正文（⌘+V）</button>
      </div>
    </div>
    <div id="ep-tabs" class="tabs"></div>
    <div class="meta-box">
      <div class="meta-row"><span class="meta-lbl">主标题：</span><span id="meta-title" class="meta-val" style="font-weight:600;"></span><button class="btn-mini" onclick="copyTextById('meta-title','主标题已复制')">复制标题</button></div>
      <div class="meta-row"><span class="meta-lbl">备选标题 1：</span><span id="meta-alt1" class="meta-val"></span><button class="btn-mini" onclick="copyTextById('meta-alt1','备选标题 1 已复制')">复制</button></div>
      <div class="meta-row"><span class="meta-lbl">备选标题 2：</span><span id="meta-alt2" class="meta-val"></span><button class="btn-mini" onclick="copyTextById('meta-alt2','备选标题 2 已复制')">复制</button></div>
      <div class="meta-row"><span class="meta-lbl">分享摘要：</span><span id="meta-digest" class="meta-val" style="color:#5c564e;"></span><button class="btn-mini" onclick="copyTextById('meta-digest','公众号摘要已复制')">复制摘要</button></div>
    </div>
  </div>
  <div class="paper">
    <div class="paper-head">
      <h2 id="preview-h1"></h2>
      <p>公众号标准 677px 预览区 · 标题请在微信编辑器顶部标题栏单独填写</p>
    </div>
    <div id="wx-copy-root"></div>
  </div>
  <script>
    var EPISODES = {episodes_json};
    var currentIndex = 0;
    function showToast(msg) {{
      var t = document.getElementById('toast');
      t.textContent = msg;
      t.style.opacity = '1';
      clearTimeout(window.__toastTimer);
      window.__toastTimer = setTimeout(function() {{ t.style.opacity = '0'; }}, 2200);
    }}
    function renderTabs() {{
      var box = document.getElementById('ep-tabs');
      box.innerHTML = '';
      EPISODES.forEach(function(ep, idx) {{
        var btn = document.createElement('button');
        btn.className = idx === currentIndex ? 'tab active' : 'tab';
        var isLast = EPISODES.length > 1 && idx === EPISODES.length - 1;
        btn.textContent = isLast ? ('第 ' + ep.ep + ' 期（收官）') : ('第 ' + ep.ep + ' 期');
        btn.onclick = function() {{ selectEpisode(idx); }};
        box.appendChild(btn);
      }});
    }}
    function selectEpisode(idx) {{
      currentIndex = idx;
      var ep = EPISODES[idx];
      renderTabs();
      document.getElementById('meta-title').textContent = ep.title;
      document.getElementById('meta-alt1').textContent = ep.alt_title_1;
      document.getElementById('meta-alt2').textContent = ep.alt_title_2;
      document.getElementById('meta-digest').textContent = ep.digest;
      document.getElementById('preview-h1').textContent = ep.title;
      document.getElementById('wx-copy-root').innerHTML = ep.wx_html;
    }}
    function fallbackPlain(text, msg) {{
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
      showToast(msg);
    }}
    function copyTextById(id, msg) {{
      var text = document.getElementById(id).innerText.trim();
      if (navigator.clipboard && navigator.clipboard.writeText) {{
        navigator.clipboard.writeText(text).then(function() {{ showToast(msg); }}).catch(function() {{ fallbackPlain(text, msg); }});
      }} else {{
        fallbackPlain(text, msg);
      }}
    }}
    function selectAndExecCopy(node, msg) {{
      var sel = window.getSelection();
      var range = document.createRange();
      range.selectNodeContents(node);
      sel.removeAllRanges();
      sel.addRange(range);
      document.execCommand('copy');
      sel.removeAllRanges();
      showToast(msg);
    }}
    function copyRichContent() {{
      var root = document.getElementById('wx-copy-root');
      var epNum = EPISODES[currentIndex].ep;
      var okMsg = '第 ' + epNum + ' 期带样式正文已复制！可直接去公众号后台 ⌘+V';
      if (window.ClipboardItem && navigator.clipboard && navigator.clipboard.write) {{
        var item = new ClipboardItem({{
          'text/html': new Blob([root.innerHTML.trim()], {{ type: 'text/html' }}),
          'text/plain': new Blob([root.innerText.trim()], {{ type: 'text/plain' }})
        }});
        navigator.clipboard.write([item]).then(function() {{ showToast(okMsg); }}).catch(function() {{ selectAndExecCopy(root, okMsg); }});
      }} else {{
        selectAndExecCopy(root, okMsg);
      }}
    }}
    function downloadCurrentHtml() {{
      var ep = EPISODES[currentIndex];
      var docHtml = '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><title>' +
        ep.title.replace(/</g, '&lt;') + '</title></head><body style="background:#f2efe9;padding:24px;">' +
        ep.wx_html + '</body></html>';
      var blob = new Blob([docHtml], {{ type: 'text/html;charset=utf-8' }});
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url;
      a.download = ep.filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      showToast('已导出 ' + ep.filename);
    }}
    if (EPISODES.length > 0) selectEpisode(0);
  </script>
</body>
</html>
"""


def render_case_markdown_dir(
    md_dir: Path,
    html_dir: Path,
    theme: dict,
    series_prefix: str = "",
    json_out_path: Path | None = None,
) -> list[dict]:
    html_dir.mkdir(parents=True, exist_ok=True)
    md_files = sorted(md_dir.glob("*.md"))
    total_eps = len(md_files)
    accent = theme["colors"]["accent"]
    episodes: list[dict] = []

    for idx, md_path in enumerate(md_files, start=1):
        md_content = md_path.read_text(encoding="utf-8")
        missing_imgs: list[str] = []
        ep_obj = render_markdown_to_wechat(
            md_content,
            theme=theme,
            series_prefix=series_prefix,
            ep_idx=idx,
            total_eps=total_eps,
            md_dir=md_dir,
            html_dir=html_dir,
            case_dir=md_dir.parent,
            missing_images=missing_imgs,
        )
        for warn in validate_episode_metadata(ep_obj, md_path.name):
            print(f"  [契约提醒] {warn}")
        for miss in missing_imgs:
            print(f"  [插图提醒] [{md_path.name}] 未找到本地插图文件: {miss}")
        html_filename = md_path.stem + ".html"
        ep_obj["filename"] = html_filename
        ep_obj["md_filename"] = md_path.name
        episodes.append(ep_obj)

        out_html = wrap_standalone_html(ep_obj, total_eps=total_eps, accent_color=accent)
        (html_dir / html_filename).write_text(out_html, encoding="utf-8")

    if episodes:
        studio_html = build_studio_index_html(
            episodes,
            series_prefix=series_prefix,
            accent_color=accent,
        )
        (html_dir / "index.html").write_text(studio_html, encoding="utf-8")

    if json_out_path is not None:
        json_out_path.parent.mkdir(parents=True, exist_ok=True)
        json_out_path.write_text(
            json.dumps(episodes, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return episodes
