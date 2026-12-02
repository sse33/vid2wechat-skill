"""多模态音视频深度分析引擎（支持本地 agy / gemini CLI 优先，回退 GEMINI_API_KEY）。

直接对一手音视频进行逐字听写、情绪氛围、未公开删减细节与画面关键帧提取，
将分析结果沉淀为结构化 raw/analysis.md，彻底解耦后续撰稿对宿主 AI 工具（Codex / Claude / Antigravity）的模型依赖。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from src.config import resolve_workdir
from src.providers.gemini import (
    analyze_media_with_gemini,
    locate_agy_binary,
)

DEFAULT_MODEL = ""


def build_analysis_prompt(case_dir: Path, case_meta: dict, workdir: Path | None = None) -> str:
    """构建高信息密度多模态分析 Prompt（兼容本地 CLI 只读模式与 Gemini REST API）。"""
    raw_dir = case_dir / "raw"
    title = case_meta.get("title") or case_meta.get("series_prefix") or case_dir.name
    media_candidates = [
        raw_dir / "wx_audio.mp3",
        raw_dir / "wx_video.mp4",
    ]
    primary_media = next((p for p in media_candidates if p.is_file()), None)
    if not primary_media:
        raise FileNotFoundError(
            f"在 {raw_dir} 下未找到可分析的音视频媒体文件 (wx_audio.mp3 或 wx_video.mp4)"
        )

    base_dir = (workdir or resolve_workdir()).resolve()

    def _rel(p: Path) -> str:
        try:
            return p.resolve().relative_to(base_dir).as_posix()
        except ValueError:
            return str(p.resolve())

    media_rel = _rel(primary_media)
    transcript_path = raw_dir / "source_transcript.txt"
    article_path = raw_dir / "article_text.txt"
    clues_path = raw_dir / "clues" / "clues_summary.json"

    dur_sec = int(case_meta.get("duration_sec") or 0)
    if dur_sec <= 0 and (raw_dir / "source_info.json").is_file():
        try:
            s_info = json.loads((raw_dir / "source_info.json").read_text(encoding="utf-8"))
            dur_sec = int(s_info.get("duration_sec") or 0)
        except Exception:
            dur_sec = 0
    dur_fmt = f"{dur_sec // 3600:02d}:{(dur_sec % 3600) // 60:02d}:{dur_sec % 60:02d}" if dur_sec >= 3600 else (
        f"{dur_sec // 60:02d}:{dur_sec % 60:02d}" if dur_sec > 0 else ""
    )

    context_hints = [f"- 主要音视频文件：`{media_rel}`（请完整收听/观看原始音视频）"]
    if dur_fmt:
        context_hints.append(f"- 经 ffprobe 实测的原片真实总时长：**`{dur_fmt}`（{dur_sec} 秒）**（标注章节时间轴时严禁压缩或偏离该真实总时长）")
    if transcript_path.is_file():
        context_hints.append(f"- 官方字幕/逐字稿：`{_rel(transcript_path)}`（请以此字幕中的真实时间戳为准校对章节时间轴与原话）")
    else:
        context_hints.append(
            "- **【无字幕告警】**：本次未获取到带时间戳的官方字幕文件。纯音频估算时间轴易产生漂移，请在报告开头如实标注「时间戳为音频估算值，抽帧前需用 `--scene`/`--every` 或补拉字幕校准」，且第四节视觉线索须明确区分「口播提及」而非直接看到的画面。"
        )
    if article_path.is_file():
        context_hints.append(f"- 中文对照节选文本：`{_rel(article_path)}`")
    if clues_path.is_file():
        context_hints.append(f"- 视频号线索元数据：`{_rel(clues_path)}`")

    hints_str = "\n".join(context_hints)

    return f"""你是一名世界级的多模态深度事实调查与内容分析专家。
当前选题为《{title}》，请全面分析以下原始媒体与素材：
{hints_str}

【任务指引】：
1. 【只读分析约束（必遵）】：如果当前运行在命令行只读模式，**严禁执行写文件或运行 Shell 命令**，仅读取上述素材并直接在最终回复中输出完整 Markdown 报告（外层程序将自动落盘）。
2. 首先完整收听/观看主音视频文件 `{media_rel}`（并结合字幕文件校对人名、术语与精确时间点）；
3. 如果存在对照文本 `article_text.txt`，请特别比对原片与对照文章的差异，找出被原帖删减、软化或忽略的真正猛料与潜台词；
4. 直接输出一份详尽、高密度、信息零损失的标准 Markdown 分析报告，格式要求如下：

# 多模态音视频深度拆解报告：{title}

## 一、音视频元数据与章节全景时间轴
- 全片真实时长、录制场景、人物背景与主要角色。
- 结构化章节表（起止时间戳、核心议题、关键交锋总结）。

## 二、多模态情感氛围与未剪辑交锋细节
- 说话人的语气、语调（如犹豫、调侃、自嘲、兴奋、深沉叹息等具体表现）。
- 原片中的未剪辑原声细节（如碰杯声、现场笑声、插话打断、长停顿等，需标注精确时间戳）。

## 三、信息增量与原帖删减细节对比（核心重点）
- 对比对照节选文章，原片中有哪些极具价值的观点、数据、故事或人名被删去？
- 挖掘原片中透露出的幕后内幕、技术细节与行业潜规则。

## 四、关键视觉线索、道具与场景隐喻
- 现场画面道具（如 PPT 图表、终端界面、白板公式、服饰、光影等）及建议抽帧的精确时间戳，为后续正文图文混排与封面手绘插画提供素材线索。

## 五、连载或深度特稿编排建议
- 推荐拆解的期数（或单篇特稿）与各期核心标题/副标题（封面主标题控制在 9~11 个纯中文字符）。
- 每期的核心时间区间与内容重点。

请直接输出 Markdown 正文，保持客观、严谨、信息量极大，不要添加任何包裹说明。"""


def resolve_analysis_filename(model: str, tag: str = "") -> str:
    """根据模型名称与自定义标签动态生成防覆盖的分析报告文件名。"""
    clean_model = re.sub(r"[^a-zA-Z0-9_\.-]", "_", model or "gemini")
    if tag:
        clean_tag = re.sub(r"[^a-zA-Z0-9_\.-]", "_", tag)
        return f"analysis_{clean_tag}_{clean_model}.md"
    return f"analysis_{clean_model}.md"


def run_multimodal_analysis(
    case_dir: Path,
    model: str = DEFAULT_MODEL,
    backend: str = "",
    output_path: Path | None = None,
    tag: str = "",
    timeout_sec: int = 600,
    force: bool = False,
    workdir: Path | None = None,
) -> Path:
    """调用统一 Gemini Provider 对指定选题的音视频媒体进行多模态分析，输出防覆盖的 analysis_*.md。"""
    case_dir = case_dir.resolve()
    eff_workdir = (workdir or case_dir.parent.parent).resolve()
    raw_dir = case_dir / "raw"

    media_candidates = [raw_dir / "wx_audio.mp3", raw_dir / "wx_video.mp4"]
    primary_media = next((p for p in media_candidates if p.is_file()), None)
    if not primary_media:
        raise FileNotFoundError(
            f"在 {raw_dir} 下未找到可分析的音视频媒体文件 (wx_audio.mp3 或 wx_video.mp4)"
        )

    case_json_path = case_dir / "case.json"
    case_meta = {}
    if case_json_path.is_file():
        case_meta = json.loads(case_json_path.read_text(encoding="utf-8"))

    # 预先检查是否已有缓存分析（仅在明确指定输出路径或显式 model 时可直接命中）
    if output_path and output_path.resolve().is_file() and not force:
        print(f"分析文件已存在，跳过重新分析（使用 --force 可强制重新运行）：\n  -> {output_path.resolve()}")
        return output_path.resolve()
    if model and not output_path:
        pre_dest = raw_dir / resolve_analysis_filename(model=model, tag=tag)
        if pre_dest.is_file() and not force:
            print(f"分析文件已存在，跳过重新分析（使用 --force 可强制重新运行）：\n  -> {pre_dest}")
            return pre_dest

    prompt = build_analysis_prompt(case_dir, case_meta, workdir=eff_workdir)
    if not (raw_dir / "source_transcript.txt").is_file():
        print(
            "[WARN] 未检测到 raw/source_transcript.txt（可能无字幕或遭遇限流）。\n"
            "       本次 analyze 将基于音频轨分析，时间轴可能存在估算偏差；抽帧前建议补拉字幕（extract --subs-only）或使用 extract-frames --scene/--every 校准画面。"
        )
    extra_files = [
        ("官方字幕/逐字稿", raw_dir / "source_transcript.txt"),
        ("中文对照节选", raw_dir / "article_text.txt"),
        ("视频号线索元数据", raw_dir / "clues" / "clues_summary.json"),
    ]

    clean_md, used_backend, used_model = analyze_media_with_gemini(
        prompt=prompt,
        media_path=primary_media,
        workdir=eff_workdir,
        extra_text_files=extra_files,
        backend=backend,
        model=model,
        timeout_sec=timeout_sec,
    )

    if output_path:
        dest_path = output_path.resolve()
    else:
        dest_path = raw_dir / resolve_analysis_filename(model=used_model, tag=tag)

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_text(clean_md + "\n", encoding="utf-8")

    latest_shortcut = raw_dir / "analysis.md"
    latest_shortcut.write_text(clean_md + "\n", encoding="utf-8")

    if case_json_path.is_file():
        rel_dest = f"raw/{dest_path.name}"
        case_meta["analysis"] = rel_dest
        case_meta["analysis_backend"] = used_backend
        analyses_map = case_meta.get("analyses", {})
        analyses_map[used_model] = rel_dest
        case_meta["analyses"] = analyses_map
        case_json_path.write_text(
            json.dumps(case_meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    print(
        f"多模态音视频深度分析已完成 (后端={used_backend}, 模型={used_model})：\n"
        f"  -> {dest_path}\n"
        f"  (已同步更新最新指向 -> {latest_shortcut.name})"
    )
    return dest_path


__all__ = [
    "DEFAULT_MODEL",
    "build_analysis_prompt",
    "locate_agy_binary",
    "resolve_analysis_filename",
    "run_multimodal_analysis",
]
