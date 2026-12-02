"""AI 系列封面全自动创作与无痕扩边引擎（本地 agy 优先，回退 GEMINI_API_KEY）。

自动结合专栏主题、配色规范与单期视觉隐喻生成插画底稿，
并自动级联 ffmpeg 边缘镜像扩边（pad-cover）输出 1410 × 600（2.35:1 头条 + 1:1 转发卡片）成品。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from src.config import resolve_theme_path
from src.media_ops import pad_cover_banner
from src.providers.gemini import generate_cover_image_with_gemini
from src.writer.templates import build_cover_design_prompt

DEFAULT_MODEL = ""


def _extract_subtitle_from_markdown(md_path: Path) -> str:
    """从 Markdown 文件的 H1 或文件名中提取 9~11 字符的封面副标题。"""
    if not md_path.is_file():
        return ""
    lines = md_path.read_text(encoding="utf-8").splitlines()
    for ln in lines:
        if ln.startswith("# "):
            title = ln[2:].strip()
            if "：" in title:
                sub = title.split("：", 1)[1].strip()
                sub_clean = re.sub(r"[，。？！、\s]", "", sub)
                return sub_clean[:10]
            return title[:10]

    stem = md_path.stem
    if "_" in stem:
        part = stem.split("_", 1)[1]
        return part[:10]
    return stem[:10]


def generate_case_cover(
    case_dir: Path,
    ep_idx: int,
    subtitle: str = "",
    metaphor: str = "",
    reference_cover: Path | None = None,
    backend: str = "",
    model: str = DEFAULT_MODEL,
    width: int = 1410,
    height: int = 600,
    timeout_sec: int = 300,
    workdir: Path | None = None,
) -> Path:
    """全自动执行：Gemini 生图（agy 优先，回退 GEMINI_API_KEY）-> 归档底稿 -> 1410x600 扩边 -> 回写 case.json。"""
    case_dir = case_dir.resolve()
    eff_workdir = (workdir or case_dir.parent.parent).resolve()
    case_json_path = case_dir / "case.json"
    case_meta = {}
    if case_json_path.is_file():
        case_meta = json.loads(case_json_path.read_text(encoding="utf-8"))

    series_prefix = case_meta.get("series_prefix") or "专栏特稿"
    theme_name = case_meta.get("theme", "anthropic_warm")

    bg_hex = "#F7F0E2"
    accent_hex = "#C96442"
    try:
        theme_file = resolve_theme_path(theme_name, workdir=eff_workdir)
        t_data = json.loads(theme_file.read_text(encoding="utf-8"))
        colors = t_data.get("colors", {})
        accent_hex = colors.get("accent", accent_hex)
        if theme_name == "tech_clean":
            bg_hex = "#F4F7FB"
        elif theme_name == "anthropic_warm":
            bg_hex = "#F7F0E2"
    except FileNotFoundError:
        pass

    if not subtitle:
        md_candidates = list((case_dir / "markdown").glob(f"{ep_idx:02d}_*.md"))
        if md_candidates:
            subtitle = _extract_subtitle_from_markdown(md_candidates[0])
    if not subtitle:
        subtitle = f"深度对谈第{ep_idx:02d}期"

    if not metaphor:
        metaphor = (
            f"minimalist editorial vignette illustrating key concepts of episode {ep_idx:02d}: "
            f"modern technology elements, clear line work, matching color palette {accent_hex} and {bg_hex}"
        )

    design_brief = build_cover_design_prompt(
        series_prefix=series_prefix,
        ep_idx=ep_idx,
        subtitle_cn=subtitle,
        visual_metaphor=metaphor,
        bg_hex=bg_hex,
        accent_hex=accent_hex,
    )

    ref_path = reference_cover or (case_dir / "covers" / "01_封面原画_插画底稿.jpg")
    effective_ref = ref_path if (ref_path.is_file() and ep_idx > 1) or (reference_cover and reference_cover.is_file()) else None

    covers_dir = case_dir / "covers"
    covers_dir.mkdir(parents=True, exist_ok=True)
    raw_dest = covers_dir / f"{ep_idx:02d}_封面原画_插画底稿.jpg"

    print(f"正在生成第 {ep_idx:02d} 期封面底稿...")
    print(f"  前缀/铭牌 : {series_prefix} | 第 {ep_idx:02d} 期")
    print(f"  主视觉标题 : {subtitle}")
    print(f"  配色主题   : {theme_name} (bg={bg_hex}, accent={accent_hex})")

    _, used_backend, used_model = generate_cover_image_with_gemini(
        design_brief=design_brief,
        dest_path=raw_dest,
        workdir=eff_workdir,
        reference_image=effective_ref,
        backend=backend,
        model=model,
        timeout_sec=timeout_sec,
    )
    print(f"  已归档封面底稿 ({used_backend}/{used_model}): {raw_dest}")

    padded_dest = covers_dir / f"{ep_idx:02d}_公众号封面_连载铭牌版.png"
    w, h = pad_cover_banner(
        src_image=raw_dest,
        dest_image=padded_dest,
        target_width=width,
        target_height=height,
    )
    print(f"  已完成无痕镜像扩边 ({w}x{h}): {padded_dest}")

    if case_json_path.is_file():
        episodes_status = case_meta.get("episodes_status", [])
        rel_cover = f"covers/{padded_dest.name}"
        found = False
        for ep in episodes_status:
            if int(ep.get("ep", 0)) == ep_idx:
                ep["cover"] = rel_cover
                found = True
                break
        if not found:
            episodes_status.append({"ep": ep_idx, "cover": rel_cover, "status": "rendered"})
        case_meta["episodes_status"] = episodes_status
        case_json_path.write_text(
            json.dumps(case_meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"  已同步更新 {case_json_path} 第 {ep_idx:02d} 期 cover 记录")

    return padded_dest
