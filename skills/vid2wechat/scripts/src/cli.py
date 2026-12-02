"""Vid2WeChat 统一命令行入口（跨工具便携 Skill / 仓库双用基线）。"""

from __future__ import annotations

import argparse
import html as html_lib
import importlib.util
import json
import re
import shutil
import sys
from pathlib import Path

from src.config import (
    PACKAGE_ROOT,
    SKILL_ROOT,
    ensure_config_file,
    get_default_author,
    get_gemini_config,
    get_global_config_env,
    get_search_config,
    is_wechat_configured,
    list_available_themes,
    load_env_cascade,
    resolve_theme_path,
    resolve_workdir,
    update_env_file,
)
from src.cover_gen import (
    DEFAULT_MODEL as DEFAULT_COVER_MODEL,
    generate_case_cover,
)
from src.extractor import (
    ExtractionMode,
    UnifiedExtractor,
    check_youtube_reachability,
    derive_queries_from_case_clues,
    parse_duration_spec,
    save_search_artifacts,
    search_public_videos,
)
from src.extractor.analyzer import (
    DEFAULT_MODEL as DEFAULT_ANALYZER_MODEL,
    run_multimodal_analysis,
)
from src.media_ops import (
    extract_frames_at_timestamps,
    extract_frames_by_scan,
    format_time_slug,
    pad_cover_banner,
    slice_audio_mp3,
)
from src.providers.gemini import probe_gemini_capabilities
from src.publisher.wechat_api import WeChatMPPublisher, WeChatNotConfiguredError
from src.renderer.html_builder import load_theme, render_case_markdown_dir

ROOT_DIR = PACKAGE_ROOT
PRESERVED_STATUSES = {"draft_pushed", "published", "published_via_openapi"}


def _get_workdir(args: argparse.Namespace) -> Path:
    wd = resolve_workdir(getattr(args, "workdir", "") or "")
    load_env_cascade(workdir=wd)
    return wd


def _load_case_meta(case_dir: Path) -> dict:
    meta_path = case_dir / "case.json"
    if meta_path.is_file():
        return json.loads(meta_path.read_text(encoding="utf-8"))
    return {"slug": case_dir.name}


def _save_case_meta(case_dir: Path, meta: dict) -> None:
    meta_path = case_dir / "case.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _rel_to_case(path: Path, case_dir: Path) -> str:
    try:
        return path.resolve().relative_to(case_dir.resolve()).as_posix()
    except ValueError:
        return str(path)


def _upsert_episode_record(meta: dict, ep_num: int, updates: dict) -> dict:
    records: list[dict] = list(meta.get("episodes_status", []))
    by_ep = {int(r["ep"]): dict(r) for r in records if "ep" in r}
    cur = by_ep.get(ep_num, {"ep": ep_num})
    cur.update(updates)
    by_ep[ep_num] = cur
    meta["episodes_status"] = [by_ep[k] for k in sorted(by_ep)]
    return cur


def _format_sec(seconds: int) -> str:
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def cmd_init_config(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    target = (workdir / ".env") if args.scope == "local" else get_global_config_env()
    cfg_path, created = ensure_config_file(target_path=target, force=args.force)

    updates: dict[str, str] = {}
    field_map = {
        "gemini_backend": "GEMINI_BACKEND",
        "gemini_key": "GEMINI_API_KEY",
        "gemini_proxy": "GEMINI_PROXY",
        "search_source": "SEARCH_SOURCE",
        "search_prefix": "SEARCH_SOURCE_PREFIX",
        "search_cmd": "SEARCH_CUSTOM_CMD",
        "proxy": "YTDLP_PROXY",
        "wechat_appid": "WECHAT_MP_APP_ID",
        "wechat_secret": "WECHAT_MP_APP_SECRET",
        "wechat_author": "WECHAT_DEFAULT_AUTHOR",
        "wechat_enabled": "WECHAT_PUBLISH_ENABLED",
    }
    for arg_name, env_key in field_map.items():
        val = getattr(args, arg_name, None)
        if val is not None and val != "":
            updates[env_key] = val

    if updates:
        update_env_file(cfg_path, updates)

    secret_keys = {"GEMINI_API_KEY", "WECHAT_MP_APP_SECRET"}
    masked_keys = [
        f"{k}={'***' if k in secret_keys else v}" for k, v in updates.items()
    ]

    if args.json:
        print(
            json.dumps(
                {
                    "config_path": str(cfg_path),
                    "scope": args.scope,
                    "created": created,
                    "updated_keys": sorted(updates.keys()),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    action_label = "已自动创建" if created else "已定位现有"
    print(f"{action_label}配置文件（权限已设为 600）: {cfg_path}")
    if masked_keys:
        print("已写入配置项: " + ", ".join(masked_keys))
    else:
        print("如需修改配置，可直接编辑该文件或再次运行 init-config 传入 --search-source / --gemini-key / --wechat-appid 等参数。")


def cmd_doctor(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    loaded_envs = load_env_cascade(workdir=workdir)
    auto_created_config = ""
    if not loaded_envs and not getattr(args, "no_auto_init", False):
        cfg_path, created = ensure_config_file(get_global_config_env(), force=False)
        if created:
            auto_created_config = str(cfg_path)
            loaded_envs = load_env_cascade(workdir=workdir)

    gem_caps = probe_gemini_capabilities(workdir=workdir)
    gem_cfg = get_gemini_config(workdir=workdir)
    search_cfg = get_search_config(workdir=workdir)
    wx_enabled = is_wechat_configured(workdir=workdir)

    has_ffmpeg = bool(shutil.which("ffmpeg"))
    has_ffprobe = bool(shutil.which("ffprobe"))
    has_ytdlp = importlib.util.find_spec("yt_dlp") is not None
    has_node = bool(shutil.which("node"))

    yt_ok: bool | None = None
    yt_msg = "未探测（加 --check-network 可实时探测 YouTube 连通性）"
    if args.check_network and search_cfg.source == "youtube":
        yt_ok, yt_msg = check_youtube_reachability(proxy=search_cfg.proxy)

    gemini_ready = gem_caps.effective_analyze_backend != "missing"
    core_ok = gemini_ready and has_ffmpeg and has_ffprobe and has_ytdlp

    report = {
        "ok": core_ok,
        "workdir": str(workdir),
        "skill_root": str(SKILL_ROOT),
        "loaded_env_files": [str(p) for p in loaded_envs],
        "auto_created_config": auto_created_config,
        "themes": list_available_themes(workdir=workdir),
        "dependencies": {
            "ffmpeg": has_ffmpeg,
            "ffprobe": has_ffprobe,
            "yt_dlp": has_ytdlp,
            "node": has_node,
        },
        "gemini": {
            "required": True,
            "ready_for_analyze": gemini_ready,
            "ready_for_cover": gem_caps.effective_cover_backend != "missing",
            "configured_backend": gem_cfg.backend,
            "effective_analyze_backend": gem_caps.effective_analyze_backend,
            "effective_cover_backend": gem_caps.effective_cover_backend,
            "agy_cli": str(gem_caps.agy_bin) if gem_caps.agy_bin else "",
            "gemini_cli": str(gem_caps.gemini_cli_bin) if gem_caps.gemini_cli_bin else "",
            "has_api_key": gem_caps.has_api_key,
        },
        "search": {
            "source": search_cfg.source,
            "proxy_configured": bool(search_cfg.proxy),
            "custom_prefix": search_cfg.custom_prefix,
            "custom_cmd_configured": bool(search_cfg.custom_cmd),
            "youtube_reachable": yt_ok,
            "youtube_detail": yt_msg,
        },
        "wechat_publish": {
            "optional": True,
            "enabled": wx_enabled,
            "pipeline_end_stage": "wechat_draft_api" if wx_enabled else "html_preview",
            "default_author": get_default_author(workdir=workdir),
        },
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if not core_ok:
            sys.exit(1)
        return

    print("=" * 68)
    print("Vid2WeChat 环境与能力自检 (doctor)")
    print("=" * 68)
    print(f"工作目录 (workdir) : {workdir}")
    print(f"Skill 资源目录     : {SKILL_ROOT}")
    print(f"已加载 .env 文件   : {', '.join(str(p) for p in loaded_envs) or '(无，仅使用进程环境变量)'}")
    if auto_created_config:
        print(f"自动初始化配置     : 已自动创建默认模板 -> {auto_created_config}")
    print(f"可用排版主题       : {', '.join(report['themes']) or '(无)'}")
    print("-" * 68)
    print("1. 基础媒体依赖：")
    print(f"   - ffmpeg / ffprobe : {'OK' if (has_ffmpeg and has_ffprobe) else 'MISSING (请安装 ffmpeg)'}")
    print(f"   - yt-dlp           : {'OK' if has_ytdlp else 'MISSING (请安装 yt-dlp[default])'}")
    print(f"   - node (YouTube JS): {'OK' if has_node else 'WARN (建议安装 Node.js 以稳定解析 YouTube)'}")
    print("2. Gemini 账号与模型能力（必填核心依赖 · CLI 优先，回退 API Key）：")
    print(f"   - agy CLI          : {gem_caps.agy_bin or '未安装'}")
    print(f"   - gemini CLI       : {gem_caps.gemini_cli_bin or '未安装'}")
    print(f"   - GEMINI_API_KEY   : {'已配置' if gem_caps.has_api_key else '未配置'}")
    print(f"   - 多模态分析后端   : {gem_caps.effective_analyze_backend.upper()}")
    print(f"   - 封面生图后端     : {gem_caps.effective_cover_backend.upper()}")
    if not gemini_ready:
        print("   [ERROR] 未检测到可用 Gemini 账号！首选安装登录 agy CLI，或配置 GEMINI_API_KEY。")
    elif gem_caps.effective_cover_backend == "missing":
        print("   [NOTE]  当前仅检测到 gemini CLI（仅支持多模态分析）；如需封面生图，建议安装登录 agy CLI 或补充 GEMINI_API_KEY。")
    print("3. 搜索源配置（默认 YouTube，无外网时可自定义切换）：")
    print(f"   - SEARCH_SOURCE    : {search_cfg.source}")
    print(f"   - YTDLP_PROXY      : {'已配置' if search_cfg.proxy else '未配置'}")
    if search_cfg.source == "custom":
        print(f"   - 自定义搜索配置   : prefix={search_cfg.custom_prefix or '--'} | cmd={'已配置' if search_cfg.custom_cmd else '--'}")
    if search_cfg.source == "youtube":
        status_str = "OK" if yt_ok is True else ("UNREACHABLE" if yt_ok is False else "未检测")
        print(f"   - YouTube 连通性   : {status_str} ({yt_msg})")
        if yt_ok is False:
            print("   [WARN]  无法访问 YouTube！请配置 YTDLP_PROXY，或设置 SEARCH_SOURCE=bilibili / custom。")
    print("4. 微信公众号 OpenAPI 投递（可选流程）：")
    if wx_enabled:
        print("   - 状态             : ENABLED（已配置 AppID/AppSecret，完整流程含草稿箱自动投递）")
        print(f"   - 默认作者署名     : {get_default_author(workdir=workdir) or '(未设置，可用 --author 指定)'}")
    else:
        print("   - 状态             : OPTIONAL / 未配置（流水线将自动止步于 HTML 预览与一键复制排版台）")
    print("=" * 68)

    if not core_ok:
        sys.exit(1)


def cmd_inspect_media(args: argparse.Namespace) -> None:
    _get_workdir(args)
    print(f"正在探测远程媒体元数据与章节表: {args.url} ...")
    info = UnifiedExtractor.inspect(
        source_url=args.url,
        proxy=args.proxy,
        cookies_from_browser=args.cookies_from_browser,
    )
    total_sec = info["duration_sec"]
    total_fmt = _format_sec(total_sec)
    print("\n" + "=" * 60)
    print(f"标题: {info['title']}")
    print(f"来源: {info['uploader']} (发布日期: {info['upload_date'] or 'N/A'})")
    print(f"时长: {total_fmt} ({total_sec} 秒)")
    print(f"网址: {info['webpage_url']}")

    chapters = info.get("chapters") or []
    if chapters:
        print(f"\n官方章节清单 (共 {len(chapters)} 个模块):")
        print("-" * 60)
        for idx, ch in enumerate(chapters, 1):
            st = int(ch.get("start_time") or 0)
            et = int(ch.get("end_time") or 0)
            dur = et - st
            title = ch.get("title", f"Chapter {idx}")
            print(f"  [{idx:02d}] {_format_sec(st)} - {_format_sec(et)} (时长 {_format_sec(dur)}) | {title}")
        print("-" * 60)
        first_ch = chapters[0]
        st_0 = _format_sec(int(first_ch.get("start_time") or 0))
        et_0 = _format_sec(int(first_ch.get("end_time") or 0))
        print("推荐点穴提取命令 (指定区间):")
        print(f'  extract --case <slug> --source-url "{info["webpage_url"]}" --section "*{st_0}-{et_0}" --prefer-small')
    else:
        print("\n(未发现官方预定义章节表，建议结合原片简介或按固定时长进行点穴切片)")
        print(f'  extract --case <slug> --source-url "{info["webpage_url"]}" --section "*00:00:00-00:45:00" --prefer-small')

    subs = info.get("subtitles") or []
    auto_subs = info.get("auto_subtitles") or []
    print(f"\n外挂字幕: {', '.join(subs[:8]) or '(无原生字幕)'}")
    print(f"自动字幕: {', '.join(auto_subs[:8]) or '(无自动字幕)'}")
    print("=" * 60 + "\n")


def cmd_search(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    case_dir: Path | None = None
    if args.case:
        case_dir = workdir / "cases" / args.case
        if not case_dir.is_dir():
            raise FileNotFoundError(f"未找到选题目录：{case_dir}")

    queries: list[str] = list(args.query or [])
    if not queries and case_dir is not None:
        queries = derive_queries_from_case_clues(case_dir)
        if queries:
            print(f"已从选题线索自动推导检索词: {queries}")
    if not queries:
        raise ValueError("请通过 -q / --query 提供至少 1 个搜索关键词，或指定已提取线索的 --case")

    min_dur_sec = parse_duration_spec(args.min_duration) if args.min_duration else (900 if args.long_form else 0)
    max_dur_sec = parse_duration_spec(args.max_duration) if args.max_duration else 0
    eff_source = (args.source or get_search_config(workdir=workdir).source or "youtube").strip().lower()

    filter_tip = []
    if min_dur_sec > 0:
        filter_tip.append(f"最小时长>={_format_sec(min_dur_sec)}")
    if max_dur_sec > 0:
        filter_tip.append(f"最大时长<={_format_sec(max_dur_sec)}")
    tip_str = f" ({', '.join(filter_tip)})" if filter_tip else ""

    print(f"正在检索公域音视频资源 [源={eff_source}]: {queries}{tip_str} ...")
    results = search_public_videos(
        queries=queries,
        limit_per_query=args.limit,
        min_duration_sec=min_dur_sec,
        max_duration_sec=max_dur_sec,
        exclude_live=not args.include_live,
        enrich_top=args.enrich,
        proxy=args.proxy,
        cookies_from_browser=args.cookies_from_browser,
        source=eff_source,
        workdir=workdir,
    )

    print("\n" + "=" * 78)
    print(f"共命中 {len(results)} 条符合条件的去重视频（搜索源={eff_source}）：")
    print("-" * 78)
    for idx, r in enumerate(results, 1):
        date_part = f" | {r.upload_date}" if r.upload_date else ""
        ch_part = r.channel or "NA"
        print(f"  [{idx:02d}] {r.video_id} | {r.duration_str:>8}{date_part} | {ch_part} | {r.title}")
        if r.description:
            print(f"       简介: {r.description[:140]}...")
        if r.chapters_count or r.subtitles:
            print(f"       章节: {r.chapters_count} 个 | 字幕: {', '.join(r.subtitles) or '无'}")
        if r.matched_chapters:
            print(f"       关键章节: {' | '.join(r.matched_chapters[:3])}")
    print("=" * 78)

    output_path: Path | None = None
    if args.output:
        p = Path(args.output)
        output_path = p if p.is_absolute() else (workdir / p)

    md_path, json_path = save_search_artifacts(
        results=results,
        queries=queries,
        min_duration_sec=min_dur_sec,
        max_duration_sec=max_dur_sec,
        case_dir=case_dir,
        output_path=output_path,
        append=args.append,
        source=eff_source,
    )
    if md_path:
        print(f"已归档检索 Markdown 台账: {md_path}")
    if json_path:
        print(f"已归档检索 JSON 数据: {json_path}")

    if case_dir is not None and args.pick > 0:
        if args.pick > len(results):
            raise ValueError(f"--pick {args.pick} 超出检索结果数量 ({len(results)})")
        picked = results[args.pick - 1]
        meta = _load_case_meta(case_dir)
        meta["first_hand_source_url"] = picked.url
        if not meta.get("source_url"):
            meta["source_url"] = picked.url
        _save_case_meta(case_dir, meta)
        print(f"已将第 [{args.pick:02d}] 条结果绑定至 case.json: {picked.url}")
        print(f'下一步提取命令: extract --case {case_dir.name} --source-url "{picked.url}" --prefer-small')
    elif results:
        top = results[0]
        target_case = case_dir.name if case_dir else "<slug>"
        print(f'推荐提取命令: extract --case {target_case} --source-url "{top.url}" --prefer-small')


def cmd_init_case(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    case_dir = workdir / "cases" / args.slug
    for sub in ("raw", "markdown", "html", "covers", "figures"):
        (case_dir / sub).mkdir(parents=True, exist_ok=True)
    existing = _load_case_meta(case_dir)
    default_author = args.author or existing.get("default_author") or get_default_author(workdir=workdir)
    meta = {
        "slug": args.slug,
        "title": existing.get("title", ""),
        "source_url": args.url or existing.get("source_url", ""),
        "video_id": existing.get("video_id", ""),
        "duration_sec": existing.get("duration_sec", 0),
        "series_prefix": args.prefix or existing.get("series_prefix", ""),
        "episodes_count": existing.get("episodes_count", 0),
        "theme": args.theme or existing.get("theme", "anthropic_warm"),
        "default_author": default_author,
        "episodes_status": existing.get("episodes_status", []),
    }
    _save_case_meta(case_dir, meta)
    print(f"已初始化选题目录: {case_dir}")


def cmd_extract(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    case_dir = workdir / "cases" / args.case
    raw_dir = case_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    meta = _load_case_meta(case_dir)

    mode_val = getattr(args, "mode", "full") or "full"
    mode = ExtractionMode(mode_val)
    section = getattr(args, "section", "") or ""

    target_wechat_url = args.url or meta.get("source_url", "")
    target_public_url = args.source_url or ""
    if target_wechat_url and "mp.weixin.qq.com" not in target_wechat_url and not target_public_url:
        target_public_url = target_wechat_url
        target_wechat_url = ""

    mode_desc = "区间切片模式" if (mode == ExtractionMode.SECTION or section) else "全量完整模式"
    sec_info = f" [{section}]" if section else ""
    print(f"正在启动统一数据源提取 (模式: {mode_desc}{sec_info}) ...")

    result = UnifiedExtractor.extract(
        case_dir=case_dir,
        mode=mode,
        section=section,
        source_url=target_public_url,
        wechat_url=target_wechat_url,
        local_file=args.file or "",
        prefer_small=args.prefer_small,
        audio_only=args.audio_only,
        subs_only=getattr(args, "subs_only", False),
        no_video=args.no_video,
        proxy=args.proxy,
        cookies_from_browser=args.cookies_from_browser,
    )

    ch = result.get("channel", "unknown")
    meta["media_channel"] = ch
    meta["extraction_mode"] = result.get("mode", mode.value)
    if result.get("title") and not meta.get("title"):
        meta["title"] = result["title"]
    if result.get("video_id"):
        meta["video_id"] = result["video_id"]
    if result.get("duration_sec"):
        meta["duration_sec"] = result["duration_sec"]
    if result.get("source_duration_sec"):
        meta["source_duration_sec"] = result["source_duration_sec"]
    if result.get("primary_media_url"):
        meta["primary_media_url"] = result["primary_media_url"]
    if result.get("download_sections"):
        meta["download_sections"] = result["download_sections"]
    if target_wechat_url:
        meta["source_url"] = target_wechat_url
    elif not meta.get("source_url") and (result.get("primary_media_url") or target_public_url):
        meta["source_url"] = result.get("primary_media_url") or target_public_url
    _save_case_meta(case_dir, meta)

    if ch == "wechat_channels_clues":
        print("未发现明文 MP4 直链，已自动提取溯源线索包 -> raw/clues/clues_summary.json")
        print("请根据线索检索公域一手原片（或改用 SEARCH_SOURCE / --file 本地媒体），然后运行：")
        print(f'  extract --case {args.case} --source-url "<公域一手URL>" --prefer-small')
    else:
        print(
            f"数据源素材已就绪 (通道={ch}, 模式={result.get('mode', 'full')}, 时长={result.get('duration_sec', 0)}s):\n"
            f"  MP4: {result.get('mp4_path') or '(纯音频播客源)'}\n"
            f"  MP3: {result.get('mp3_path')}\n"
            f"  字幕: {result.get('transcript_path') or '(无外挂字幕，直接走多模态原声听写)'}"
        )


def cmd_slice_audio(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    case_dir = workdir / "cases" / args.case
    audio_path = Path(args.audio) if args.audio else (case_dir / "raw" / "wx_audio.mp3")
    label = f"{args.label}_" if args.label else ""
    out_name = f"{label}{format_time_slug(args.start)}_{format_time_slug(args.end)}.mp3"
    out_path = Path(args.output) if args.output else (case_dir / "raw" / "slices" / out_name)

    sliced = slice_audio_mp3(audio_path=audio_path, start=args.start, end=args.end, out_path=out_path)
    size_mb = round(sliced.stat().st_size / (1024 * 1024), 2)
    print(f"已完成无损音频切片 ({args.start} -> {args.end}, {size_mb}MB): {sliced}")


def cmd_extract_frames(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    case_dir = workdir / "cases" / args.case
    video_path = Path(args.video) if args.video else (case_dir / "raw" / "wx_video.mp4")
    out_dir = Path(args.out_dir) if args.out_dir else (case_dir / "figures")

    if args.timestamps:
        specs = [s.strip() for s in args.timestamps.split(",") if s.strip()]
        frames = extract_frames_at_timestamps(
            video_path=video_path,
            timestamp_specs=specs,
            out_dir=out_dir,
            label=args.label,
        )
    elif args.scene is not None or args.every is not None:
        frames = extract_frames_by_scan(
            video_path=video_path,
            out_dir=out_dir,
            scene_threshold=args.scene,
            every_sec=args.every,
            start=args.start,
            end=args.end,
            min_gap_sec=args.min_gap,
            max_frames=args.max_frames,
            label=args.label,
        )
    else:
        raise ValueError("请指定 --timestamps、--scene 或 --every 之一")

    print(f"已导出 {len(frames)} 张视频关键帧 -> {out_dir}")
    for fp in frames:
        print(f"  - {_rel_to_case(fp, case_dir)}")


def cmd_render(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    case_dir = workdir / "cases" / args.case
    meta = _load_case_meta(case_dir)

    theme_name = args.theme or meta.get("theme", "anthropic_warm")
    series_prefix = args.prefix or meta.get("series_prefix", "")
    theme = load_theme(resolve_theme_path(theme_name, workdir=workdir))

    episodes = render_case_markdown_dir(
        md_dir=case_dir / "markdown",
        html_dir=case_dir / "html",
        theme=theme,
        series_prefix=series_prefix,
        json_out_path=case_dir / "raw" / "episodes_data.json",
    )

    existing_by_ep = {
        int(r["ep"]): dict(r) for r in meta.get("episodes_status", []) if "ep" in r
    }
    merged_records: list[dict] = []
    for ep in episodes:
        ep_num = int(ep["ep"])
        prev = existing_by_ep.get(ep_num, {})
        rec: dict = {
            "ep": ep_num,
            "markdown": f"markdown/{ep['md_filename']}",
            "html": f"html/{ep['filename']}",
        }
        if prev.get("cover"):
            rec["cover"] = prev["cover"]
        if prev.get("draft_media_id"):
            rec["draft_media_id"] = prev["draft_media_id"]
        prev_status = prev.get("status", "")
        rec["status"] = prev_status if prev_status in PRESERVED_STATUSES else "rendered"
        merged_records.append(rec)

    meta["theme"] = theme_name
    if series_prefix:
        meta["series_prefix"] = series_prefix
    meta["episodes_count"] = len(episodes)
    meta["episodes_status"] = merged_records
    _save_case_meta(case_dir, meta)

    print(
        f"已完成 {len(episodes)} 篇内联样式 HTML 与 index.html 一键复制排版台渲染 -> {case_dir / 'html'}"
    )
    if not is_wechat_configured(workdir=workdir):
        print(
            "提示：当前未配置微信公众号 OpenAPI（可选流程），HTML 预览输出即为本次流水线最终交付物。\n"
            f"  预览入口 -> {case_dir / 'html' / 'index.html'}"
        )


def cmd_pad_cover(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    src_path = Path(args.input)
    dest_path = Path(args.output)
    w, h = pad_cover_banner(
        src_image=src_path,
        dest_image=dest_path,
        target_width=args.width,
        target_height=args.height,
    )
    print(f"已完成封面无痕镜像扩边 ({w}x{h}): {dest_path}")

    if args.case and args.ep:
        case_dir = workdir / "cases" / args.case
        meta = _load_case_meta(case_dir)
        _upsert_episode_record(
            meta,
            args.ep,
            {"cover": _rel_to_case(dest_path, case_dir)},
        )
        _save_case_meta(case_dir, meta)
        print(f"已同步更新 {case_dir / 'case.json'} 第 {args.ep} 期 cover 字段")


def _resolve_local_inline_image(raw_src: str, case_dir: Path) -> Path:
    p = Path(raw_src)
    if p.is_absolute():
        if p.is_file():
            return p
    else:
        for base in (case_dir / "html", case_dir, Path.cwd()):
            cand = (base / p).resolve()
            if cand.is_file():
                return cand
    raise FileNotFoundError(f"正文引用的本地插图不存在: {raw_src} (case={case_dir.name})")


def _upload_inline_images_for_draft(
    pub: WeChatMPPublisher,
    access_token: str,
    content_html: str,
    case_dir: Path,
) -> str:
    """将 wx_html 中的本地 <img src="..."> 自动上传至微信内部图床并替换为 mmbiz.qpic.cn URL。"""
    cache_path = case_dir / "raw" / "wx_img_cache.json"
    cache: dict[str, dict] = {}
    if cache_path.is_file():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))

    uploaded_count = 0
    reused_count = 0
    cache_dirty = False

    def _replace_src(match: re.Match[str]) -> str:
        nonlocal uploaded_count, reused_count, cache_dirty
        prefix, raw_val, suffix = match.group(1), match.group(2), match.group(3)
        src_val = html_lib.unescape(raw_val).strip()
        if not src_val or src_val.startswith(("http://", "https://", "data:")):
            return match.group(0)

        img_path = _resolve_local_inline_image(src_val, case_dir)
        stat = img_path.stat()
        cache_key = _rel_to_case(img_path, case_dir)
        cached = cache.get(cache_key)
        if (
            cached
            and cached.get("size") == stat.st_size
            and cached.get("mtime_ns") == stat.st_mtime_ns
            and cached.get("url")
        ):
            wx_url = cached["url"]
            reused_count += 1
        else:
            wx_url = pub.upload_article_image(access_token, img_path)
            cache[cache_key] = {
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "url": wx_url,
            }
            cache_dirty = True
            uploaded_count += 1

        return f'{prefix}{html_lib.escape(wx_url, quote=True)}{suffix}'

    def _rewrite_img_tag(tag_match: re.Match[str]) -> str:
        tag_html = tag_match.group(0)
        return re.sub(
            r'(\bsrc=")([^"]*)(")',
            _replace_src,
            tag_html,
            count=1,
        )

    rewritten = re.sub(r"<img\b[^>]*>", _rewrite_img_tag, content_html, flags=re.IGNORECASE)
    if cache_dirty:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if uploaded_count or reused_count:
        print(f"正文插图图床处理完成: 新上传 {uploaded_count} 张, 复用缓存 {reused_count} 张")
    return rewritten


def cmd_publish_draft(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    if not WeChatMPPublisher.is_configured(workdir=workdir):
        msg = (
            "微信公众号 OpenAPI 未配置（WECHAT_MP_APP_ID / WECHAT_MP_APP_SECRET 缺失，或已设置 WECHAT_PUBLISH_ENABLED=false）。\n"
            "该环节属于可选流程：未配置时流水线止步于 HTML 预览文件输出（cases/<slug>/html/index.html）。\n"
            "如需启用自动投递草稿箱，请在 .env 或 ~/.config/vid2wechat/.env 中配置公众号凭据后重试。"
        )
        if args.verify_only or args.skip_if_unconfigured:
            print(msg)
            return
        raise WeChatNotConfiguredError(msg)

    pub = WeChatMPPublisher(workdir=workdir)
    token = pub.get_access_token()
    if args.verify_only:
        total = pub.get_draft_count(token)
        print(f"微信公众号 OpenAPI 鉴权与草稿箱接口验证通过！当前草稿箱共有 {total} 篇草稿。")
        return

    if not args.case:
        raise ValueError("正式推送草稿时必须提供 --case 参数")

    case_dir = workdir / "cases" / args.case
    meta = _load_case_meta(case_dir)
    episodes_json = case_dir / "raw" / "episodes_data.json"
    if not episodes_json.is_file():
        raise FileNotFoundError(f"未找到渲染数据 {episodes_json}，请先执行 render")

    episodes = json.loads(episodes_json.read_text(encoding="utf-8"))
    ep = next((x for x in episodes if int(x["ep"]) == args.ep), None)
    if ep is None:
        raise ValueError(f"未找到第 {args.ep} 期数据，请先执行 render")

    cover_arg = args.cover
    if not cover_arg:
        ep_rec = next(
            (r for r in meta.get("episodes_status", []) if int(r.get("ep", 0)) == args.ep),
            {},
        )
        if ep_rec.get("cover"):
            cover_arg = str(case_dir / ep_rec["cover"])
    if not cover_arg:
        raise ValueError("未指定 --cover 且 case.json 中无该期 cover 记录，请先提供封面 PNG")

    cover_path = Path(cover_arg)
    author = args.author or meta.get("default_author") or get_default_author(workdir=workdir)

    wx_html = _upload_inline_images_for_draft(pub, token, ep["wx_html"], case_dir)
    thumb_id = pub.upload_cover_material(token, cover_path)
    draft_id = pub.push_draft(
        access_token=token,
        title=ep["title"],
        content_html=wx_html,
        digest=ep["digest"],
        thumb_media_id=thumb_id,
        author=author,
    )

    _upsert_episode_record(
        meta,
        args.ep,
        {
            "cover": _rel_to_case(cover_path, case_dir),
            "draft_media_id": draft_id,
            "status": "draft_pushed",
        },
    )
    _save_case_meta(case_dir, meta)
    print(f"已成功推送到微信公众号草稿箱并回写 case.json！draft media_id = {draft_id}")


def cmd_analyze(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    case_dir = workdir / "cases" / args.case
    if not case_dir.is_dir():
        raise FileNotFoundError(f"未找到选题目录：{case_dir}")
    output_path = Path(args.output) if args.output else None
    res = run_multimodal_analysis(
        case_dir=case_dir,
        model=args.model,
        backend=args.backend,
        output_path=output_path,
        tag=args.tag,
        timeout_sec=args.timeout,
        force=args.force,
        workdir=workdir,
    )
    print(f"分析完成: {res}")


def cmd_gen_cover(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    case_dir = workdir / "cases" / args.case
    if not case_dir.is_dir():
        raise FileNotFoundError(f"未找到选题目录：{case_dir}")
    ref_path = Path(args.reference_cover) if args.reference_cover else None
    padded_path = generate_case_cover(
        case_dir=case_dir,
        ep_idx=args.ep,
        subtitle=args.subtitle,
        metaphor=args.metaphor,
        reference_cover=ref_path,
        backend=args.backend,
        model=args.model,
        width=args.width,
        height=args.height,
        timeout_sec=args.timeout,
        workdir=workdir,
    )
    print(f"已完成第 {args.ep:02d} 期封面创作与无痕扩边: {padded_path}")


def cmd_status(args: argparse.Namespace) -> None:
    workdir = _get_workdir(args)
    wx_enabled = is_wechat_configured(workdir=workdir)
    cases_root = workdir / "cases"
    if not cases_root.is_dir():
        print(f"当前工作目录尚无 cases/ 目录：{cases_root}")
        return

    if args.case:
        case_dirs = [cases_root / args.case]
    else:
        case_dirs = sorted(p for p in cases_root.iterdir() if p.is_dir() and not p.name.startswith("."))

    print(
        f"工作目录: {workdir} | 公众号投递: "
        f"{'已启用 (含 Step 5 草稿箱)' if wx_enabled else '未配置 (流水线止步于 HTML 预览输出)'}"
    )
    for case_dir in case_dirs:
        if not case_dir.is_dir():
            print(f"=== 选题: {case_dir.name} (目录不存在) ===")
            continue
        meta = _load_case_meta(case_dir)
        has_mp4 = (case_dir / "raw" / "wx_video.mp4").is_file()
        has_mp3 = (case_dir / "raw" / "wx_audio.mp3").is_file()
        has_txt = (case_dir / "raw" / "article_text.txt").is_file()
        ana_rel = meta.get("analysis", "raw/analysis.md")
        has_ana = (case_dir / "raw" / "analysis.md").is_file() or (
            bool(ana_rel) and (case_dir / ana_rel).is_file()
        )
        print(f"=== 选题: {meta.get('slug', case_dir.name)} ===")
        print(f"  标题/前缀 : {meta.get('title') or meta.get('series_prefix') or '(未设置)'}")
        print(
            f"  原始素材  : MP4={'OK' if has_mp4 else '--'} | MP3={'OK' if has_mp3 else '--'} | 基线文本={'OK' if has_txt else '--'} | 分析报告={'OK' if has_ana else '--'}"
        )
        records = meta.get("episodes_status", [])
        if not records:
            print("  分期进度  : 尚未生成成稿（下一卡点：执行 analyze 并提交【卡点 A：分期大纲确认】）")
            continue
        author_disp = meta.get("default_author") or get_default_author(workdir=workdir) or "(未设置)"
        print(f"  分期进度  : 共 {len(records)} 期 (主题={meta.get('theme', 'anthropic_warm')}, 署名={author_disp})")
        for r in records:
            ep_no = r.get("ep", "?")
            md_ok = "OK" if r.get("markdown") and (case_dir / r["markdown"]).is_file() else "--"
            html_ok = "OK" if r.get("html") and (case_dir / r["html"]).is_file() else "--"
            cov_ok = "OK" if r.get("cover") and (case_dir / r["cover"]).is_file() else "--"
            st = r.get("status", "pending")
            if st == "rendered" and not wx_enabled:
                st = "rendered (HTML预览交付完成)"
            print(f"    - 第 {int(ep_no):02d} 期 | MD={md_ok} | HTML={html_ok} | 封面={cov_ok} | 状态={st}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vid2wechat",
        description="Vid2WeChat (视界成文) — 跨工具便携视频拆解、内联排版与可选公众号草稿投递流水线",
    )
    parser.add_argument(
        "--workdir",
        default="",
        help="指定用户选题工作目录（存放 cases/ 与 .env；默认原生仓库用仓库根目录，跨工具 Skill 用当前 cwd）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser(
        "doctor",
        help="环境与能力预检（自动初始化缺失配置模板、强校验 Gemini 账号、探测搜索源与可选公众号 API 状态）",
    )
    p_doc.add_argument("--check-network", action="store_true", help="实时探测默认搜索源（YouTube）网络连通性")
    p_doc.add_argument("--no-auto-init", action="store_true", help="缺失配置文件时不自动创建 ~/.config/vid2wechat/.env")
    p_doc.add_argument("--json", action="store_true", help="以 JSON 格式输出自检结果供 Agent 解析")
    p_doc.set_defaults(func=cmd_doctor)

    p_cfg = sub.add_parser(
        "init-config",
        help="自动创建配置目录与 .env 文件（chmod 600），并支持以参数方式安全写入配置项",
    )
    p_cfg.add_argument(
        "--scope",
        choices=["global", "local"],
        default="global",
        help="配置位置：global（~/.config/vid2wechat/.env，默认）或 local（当前工作目录 ./.env）",
    )
    p_cfg.add_argument("--force", action="store_true", help="覆盖重置为默认模板（慎用）")
    p_cfg.add_argument("--gemini-backend", choices=["auto", "agy", "gemini-cli", "api"], help="设置 GEMINI_BACKEND")
    p_cfg.add_argument("--gemini-key", help="设置 GEMINI_API_KEY")
    p_cfg.add_argument("--gemini-proxy", help="设置 GEMINI_PROXY")
    p_cfg.add_argument("--search-source", choices=["youtube", "bilibili", "custom", "direct"], help="设置 SEARCH_SOURCE")
    p_cfg.add_argument("--search-prefix", help="设置 SEARCH_SOURCE_PREFIX（用于 custom 搜索源）")
    p_cfg.add_argument("--search-cmd", help="设置 SEARCH_CUSTOM_CMD（用于 custom 搜索源）")
    p_cfg.add_argument("--proxy", help="设置 YTDLP_PROXY")
    p_cfg.add_argument("--wechat-appid", help="设置 WECHAT_MP_APP_ID（可选）")
    p_cfg.add_argument("--wechat-secret", help="设置 WECHAT_MP_APP_SECRET（可选）")
    p_cfg.add_argument("--wechat-author", help="设置 WECHAT_DEFAULT_AUTHOR（可选）")
    p_cfg.add_argument("--wechat-enabled", choices=["true", "false"], help="显式开关 WECHAT_PUBLISH_ENABLED")
    p_cfg.add_argument("--json", action="store_true", help="以 JSON 输出配置结果")
    p_cfg.set_defaults(func=cmd_init_config)

    p_insp = sub.add_parser("inspect-media", help="快速探测公域音视频元数据与章节表（零下载媒体流）")
    p_insp.add_argument("--url", required=True, help="公域视频或音频 URL")
    p_insp.add_argument("--proxy", default="", help="可选代理地址（也可在 .env 配置 YTDLP_PROXY）")
    p_insp.add_argument("--cookies-from-browser", default="", help="可选从浏览器读取 Cookie（如 chrome）")
    p_insp.set_defaults(func=cmd_inspect_media)

    p_srch = sub.add_parser(
        "search",
        help="标准化公域音视频检索模块（默认 YouTube，支持 bilibili 与自定义搜索源）",
    )
    p_srch.add_argument(
        "-q",
        "--query",
        action="append",
        default=[],
        help="搜索关键词（可多次传入 -q '词1' -q '词2'；若绑定 --case 且省略则自动从 clues 推导）",
    )
    p_srch.add_argument(
        "--source",
        default="",
        help="搜索源覆盖（youtube / bilibili / custom / direct；省略时读取 SEARCH_SOURCE，默认 youtube）",
    )
    p_srch.add_argument("--case", default="", help="可选绑定选题目录名（自动归档至 cases/<slug>/raw/search_results.md/.json）")
    p_srch.add_argument("--min-duration", default="", help="过滤最短时长（如 '20m'、'15:00'、'1200'）")
    p_srch.add_argument("--max-duration", default="", help="过滤最长时长（如 '120m'、'2h'）")
    p_srch.add_argument("--long-form", action="store_true", help="长访谈预设（自动过滤 <15 分钟碎片视频）")
    p_srch.add_argument("--limit", type=int, default=10, help="每个关键词检索候选条数（默认 10）")
    p_srch.add_argument("--enrich", type=int, default=3, help="对前 N 条命中结果拉取发布日期、简介与字幕详情（默认 3）")
    p_srch.add_argument("--output", default="", help="可选独立输出文件路径（如 topics/search.md 或 .json）")
    p_srch.add_argument("--append", action="store_true", help="当指定 --output 为 Markdown 时，以追加模式写入")
    p_srch.add_argument("--pick", type=int, default=0, help="配合 --case 使用：自动将第 N 条结果 URL 写入 case.json")
    p_srch.add_argument("--include-live", action="store_true", help="保留正在直播中的流（默认自动排除）")
    p_srch.add_argument("--proxy", default="", help="可选代理地址")
    p_srch.add_argument("--cookies-from-browser", default="", help="可选从浏览器读取 Cookie")
    p_srch.set_defaults(func=cmd_search)

    p_init = sub.add_parser("init-case", help="初始化一个新的视频转文章选题目录")
    p_init.add_argument("slug", help="选题目录标识，如 2026-12-openai-devday")
    p_init.add_argument("--url", default="", help="源视频或公众号文章链接")
    p_init.add_argument("--prefix", default="", help="连载标题统一前缀")
    p_init.add_argument("--theme", default="anthropic_warm", help="默认排版配色主题")
    p_init.add_argument("--author", default="", help="公众号作者署名（省略时读取 WECHAT_DEFAULT_AUTHOR）")
    p_init.set_defaults(func=cmd_init_case)

    p_ext = sub.add_parser("extract", help="统一提取数据源（支持 full 全量拉流与 section 区间点穴切片双模式）")
    p_ext.add_argument("--case", required=True, help="目标选题目录名")
    p_ext.add_argument("--mode", choices=["full", "section"], default="full", help="提取模式：full 或 section")
    p_ext.add_argument("--section", default="", help="当 mode=section 时指定时间区间，例如 '*01:30:00-02:15:00'")
    p_ext.add_argument("--url", default="", help="微信公众号文章或公域视频 URL（省略时读取 case.json）")
    p_ext.add_argument("--source-url", default="", help="溯源定位到的公域一手原片 URL")
    p_ext.add_argument("--file", default="", help="本地音视频文件路径（无外网/私域兜底导入通道）")
    p_ext.add_argument("--prefer-small", action="store_true", help="优先下载 <=480p 轻量视频流以加速多模态理解")
    p_ext.add_argument("--audio-only", action="store_true", help="仅下载音频流并转码为 16kHz MP3")
    p_ext.add_argument("--subs-only", action="store_true", help="仅拉取/复用全量字幕并切出区间双轨字幕")
    p_ext.add_argument("--no-video", action="store_true", help="仅抓取公众号网页文本与线索，不下载视频")
    p_ext.add_argument("--proxy", default="", help="可选代理地址")
    p_ext.add_argument("--cookies-from-browser", default="", help="可选从浏览器读取 Cookie")
    p_ext.set_defaults(func=cmd_extract)

    p_slc = sub.add_parser("slice-audio", help="无损切分轻量 MP3 音频片段用于秒级时间轴二次校准")
    p_slc.add_argument("--case", required=True, help="目标选题目录名")
    p_slc.add_argument("--start", required=True, help="起始时间，如 17:22 或 00:17:22")
    p_slc.add_argument("--end", required=True, help="结束时间，如 24:22 或 00:24:22")
    p_slc.add_argument("--label", default="", help="切片文件名前缀标签，如 ep03")
    p_slc.add_argument("--audio", default="", help="自定义输入 MP3 路径（默认 raw/wx_audio.mp3）")
    p_slc.add_argument("--output", default="", help="自定义输出切片路径（默认 raw/slices/ 下）")
    p_slc.set_defaults(func=cmd_slice_audio)

    p_frm = sub.add_parser("extract-frames", help="从原视频提取关键画面或 PPT 静态帧至 figures/ 供正文图文混排")
    p_frm.add_argument("--case", required=True, help="目标选题目录名")
    p_frm.add_argument("--video", default="", help="自定义视频路径（默认 raw/wx_video.mp4）")
    p_frm.add_argument("--out-dir", default="", help="输出目录（默认 figures/）")
    p_frm.add_argument("--timestamps", default="", help="指定时间戳列表（逗号分隔，支持 01:15=slide1）")
    p_frm.add_argument("--scene", type=float, default=None, help="转场/PPT 翻页自动检测阈值（推荐 0.30~0.40）")
    p_frm.add_argument("--every", type=float, default=None, help="按固定秒数等间隔抽帧（如 45）")
    p_frm.add_argument("--start", default="", help="扫描模式起始时间")
    p_frm.add_argument("--end", default="", help="扫描模式结束时间")
    p_frm.add_argument("--min-gap", type=float, default=5.0, help="场景检测最小间隔秒数（默认 5.0）")
    p_frm.add_argument("--max-frames", type=int, default=30, help="扫描模式最多导出帧数（默认 30）")
    p_frm.add_argument("--label", default="", help="输出文件名前缀标签，如 ep01")
    p_frm.set_defaults(func=cmd_extract_frames)

    p_ana = sub.add_parser(
        "analyze",
        help="调用 Gemini 模型进行多模态音视频听写与深度分析（本地 CLI 优先，回退 GEMINI_API_KEY）",
    )
    p_ana.add_argument("--case", required=True, help="目标选题目录名")
    p_ana.add_argument(
        "--backend",
        default="",
        choices=["", "auto", "agy", "gemini-cli", "api"],
        help="覆盖 Gemini 调用后端（默认读取 GEMINI_BACKEND=auto：agy -> gemini-cli -> api）",
    )
    p_ana.add_argument(
        "--model",
        default=DEFAULT_ANALYZER_MODEL,
        help="可选覆盖模型名（省略时按所用后端自动选择最佳默认模型）",
    )
    p_ana.add_argument("--tag", default="", help="可选自定义标签（如 v1、round2），拼接在输出文件名中")
    p_ana.add_argument("--output", default="", help="可选自定义输出 Markdown 路径")
    p_ana.add_argument("--timeout", type=int, default=600, help="分析超时秒数（默认 600）")
    p_ana.add_argument("--force", action="store_true", help="强制重新分析覆盖现有报告")
    p_ana.set_defaults(func=cmd_analyze)

    p_gcov = sub.add_parser(
        "gen-cover",
        help="调用 Gemini 生成专栏封面并自动级联 1410x600 无痕扩边（agy 优先，回退 GEMINI_API_KEY）",
    )
    p_gcov.add_argument("--case", required=True, help="目标选题目录名")
    p_gcov.add_argument("--ep", type=int, required=True, help="目标期数序号（如 1）")
    p_gcov.add_argument("--subtitle", default="", help="封面副标题（省略时自动从对应 markdown 标题推导）")
    p_gcov.add_argument("--metaphor", default="", help="视觉隐喻描述")
    p_gcov.add_argument("--reference-cover", default="", help="参考图路径（保持系列画风一致）")
    p_gcov.add_argument(
        "--backend",
        default="",
        choices=["", "auto", "agy", "api"],
        help="覆盖生图后端（默认 auto：agy -> api）",
    )
    p_gcov.add_argument("--model", default=DEFAULT_COVER_MODEL, help="可选覆盖模型名")
    p_gcov.add_argument("--width", type=int, default=1410, help="目标成品宽度（默认 1410）")
    p_gcov.add_argument("--height", type=int, default=600, help="目标成品高度（默认 600）")
    p_gcov.add_argument("--timeout", type=int, default=300, help="生图超时秒数（默认 300）")
    p_gcov.set_defaults(func=cmd_gen_cover)

    p_ren = sub.add_parser("render", help="校验并渲染 markdown/ 文章为内联 CSS HTML 与一键复制排版台")
    p_ren.add_argument("--case", required=True, help="目标选题目录名")
    p_ren.add_argument("--theme", default="", help="覆盖配色主题名（对应内置或工作区 themes/*.json）")
    p_ren.add_argument("--prefix", default="", help="覆盖连载铭牌前缀")
    p_ren.set_defaults(func=cmd_render)

    p_pad = sub.add_parser("pad-cover", help="将 AI 封面原画无痕镜像扩边至标准 1410x600 横幅")
    p_pad.add_argument("--input", required=True, help="AI 原始封面图片路径")
    p_pad.add_argument("--output", required=True, help="输出 1410x600 PNG 成品路径")
    p_pad.add_argument("--case", default="", help="可选：同步更新指定选题 case.json")
    p_pad.add_argument("--ep", type=int, default=0, help="可选：对应期数序号")
    p_pad.add_argument("--width", type=int, default=1410, help="目标像素宽度（默认 1410）")
    p_pad.add_argument("--height", type=int, default=600, help="目标像素高度（默认 600）")
    p_pad.set_defaults(func=cmd_pad_cover)

    p_pub = sub.add_parser(
        "publish-draft",
        help="【可选环节】上传封面与正文插图并将指定期数推送至微信公众号草稿箱（未配置公众号 API 时自动跳过）",
    )
    p_pub.add_argument("--case", default="", help="目标选题目录名")
    p_pub.add_argument("--ep", type=int, default=1, help="要推送的期数序号（默认 1）")
    p_pub.add_argument("--cover", default="", help="封面 PNG 路径（省略时读取 case.json 中该期 cover）")
    p_pub.add_argument("--author", default="", help="公众号作者栏署名")
    p_pub.add_argument("--verify-only", action="store_true", help="仅验证 OpenAPI 凭据、IP 白名单与草稿箱权限")
    p_pub.add_argument("--skip-if-unconfigured", action="store_true", help="未配置公众号 API 时提示并安全退出（exit 0）")
    p_pub.set_defaults(func=cmd_publish_draft)

    p_sta = sub.add_parser("status", help="查看工作目录选题的各阶段完成状态")
    p_sta.add_argument("--case", default="", help="指定选题目录名（省略时列出全部选题）")
    p_sta.set_defaults(func=cmd_status)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
