"""标准化公域音视频检索与选题资料搜集模块（默认 YouTube，支持可插拔搜索源）。

搜索源配置（通过 --source 或 .env 中 SEARCH_SOURCE 控制）：
  - youtube（默认）：使用 yt-dlp 的 ytsearchN: 检索；若宿主机无法访问 YouTube/Google，
    自动给出明确诊断提示，引导配置 YTDLP_PROXY、切换国内源或配置自定义搜索源。
  - bilibili：使用 yt-dlp 原生 bilisearchN: 检索 B 站（国内网络可直连）。
  - custom：支持用户自定义搜索源：
      1) SEARCH_SOURCE_PREFIX（如 "bilisearch"、"scsearch" 或自定义 yt-dlp 搜索前缀）；
      2) SEARCH_CUSTOM_CMD（自定义外部检索命令模板，支持 {query} 与 {limit} 占位符，
         标准输出返回 JSON 数组或 {"results": [...]}，适配 Tavily / SearXNG / 博查 / 自建源）。
  - direct：禁用在线检索，提示直接传入视频直链 URL 或 --file 本地音视频。
"""

from __future__ import annotations

import json
import os
import re
import shlex
import ssl
import subprocess
import sys
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from src.config import get_search_config, load_env_cascade
from src.extractor.public_video import (
    _find_node_runtime,
    _parse_timestamp_sec,
    format_duration_hms,
)

KNOWN_YTDLP_PREFIXES = ("ytsearch", "bilisearch", "scsearch", "nicosearch", "gvsearch")


class SearchSourceUnavailableError(RuntimeError):
    """默认搜索源（如 YouTube）网络不可达或自定义搜索源未正确配置。"""


@dataclass
class VideoSearchResult:
    """单条公域视频检索结果标准结构。"""

    video_id: str
    title: str
    url: str
    duration_sec: int = 0
    duration_str: str = ""
    channel: str = ""
    upload_date: str = ""
    view_count: int = 0
    description: str = ""
    query: str = ""
    chapters_count: int = 0
    matched_chapters: list[str] = field(default_factory=list)
    subtitles: list[str] = field(default_factory=list)
    source: str = "youtube"


def parse_duration_spec(spec: str | int | float) -> int:
    """将时长规格（如 '20m'、'1h30m'、'15:00'、'900'）解析为秒数。"""
    if isinstance(spec, (int, float)):
        return max(0, int(spec))
    s = str(spec or "").strip().lower()
    if not s:
        return 0
    if re.match(r"^\d+$", s):
        return int(s)

    m_hms = re.match(r"^(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(?:(\d+(?:\.\d+)?)s)?$", s)
    if m_hms and any(m_hms.groups()):
        h = float(m_hms.group(1) or 0)
        m = float(m_hms.group(2) or 0)
        sec = float(m_hms.group(3) or 0)
        return int(round(h * 3600 + m * 60 + sec))

    if ":" in s:
        return int(round(_parse_timestamp_sec(s)))

    raise ValueError(f"无法解析时长过滤参数: {spec}（支持示例：20m、1h、25:00、1200）")


def check_youtube_reachability(proxy: str = "", timeout: float = 5.0) -> tuple[bool, str]:
    """轻量探测当前网络是否可访问 YouTube（用于 doctor 预检与失败诊断）。"""
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs() and Path("/etc/ssl/cert.pem").is_file():
        ctx.load_verify_locations(cafile="/etc/ssl/cert.pem")
    handlers: list[urllib.request.BaseHandler] = [urllib.request.HTTPSHandler(context=ctx)]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(
        "https://www.youtube.com/generate_204",
        headers={"User-Agent": "Mozilla/5.0"},
        method="HEAD",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            return (resp.status < 400), f"HTTP {resp.status}"
    except Exception as exc:
        return False, str(exc)


def _format_search_unavailable_guidance(source: str, detail: str = "") -> str:
    extra = f"\n原始错误信息：{detail[:300]}" if detail else ""
    return (
        f"当前默认搜索源（{source}）访问失败，可能由于当前网络环境无法访问 YouTube / Google。{extra}\n"
        "请任选以下一种方案后重试：\n"
        "  1. 配置可用网络代理：在 .env 中设置 YTDLP_PROXY=http://127.0.0.1:7890（或传 --proxy）\n"
        "  2. 切换国内可直连搜索源：设置 SEARCH_SOURCE=bilibili（或传 --source bilibili）\n"
        "  3. 接入自定义搜索源：设置 SEARCH_SOURCE=custom 并配置 SEARCH_CUSTOM_CMD 或 SEARCH_SOURCE_PREFIX\n"
        "  4. 跳过搜索直接提取：直接传已知视频 URL（extract --source-url <URL>）或本地文件（extract --file <path>）"
    )


def _build_ytdlp_base_cmd(
    proxy: str = "",
    cookies_file: str = "",
    workdir: Path | None = None,
) -> list[str]:
    load_env_cascade(workdir=workdir)
    eff_proxy = proxy or os.environ.get("YTDLP_PROXY", "").strip()
    eff_cookies = cookies_file or os.environ.get("YTDLP_COOKIES_FILE", "").strip()

    cmd = [sys.executable, "-m", "yt_dlp", "--no-warnings"]
    node_bin = _find_node_runtime()
    if node_bin:
        cmd.extend(["--js-runtimes", f"node:{node_bin}"])
    if eff_proxy:
        cmd.extend(["--proxy", eff_proxy])
    if eff_cookies:
        cmd.extend(["--cookies", eff_cookies])
    return cmd


def _resolve_ytdlp_search_target(query: str, limit: int, source: str, custom_prefix: str = "") -> str:
    if query.startswith(KNOWN_YTDLP_PREFIXES) or query.startswith(("http://", "https://")):
        return query
    if source == "youtube":
        return f"ytsearch{limit}:{query}"
    if source == "bilibili":
        return f"bilisearch{limit}:{query}"
    if source == "custom" and custom_prefix:
        prefix = custom_prefix.rstrip(":")
        # 若前缀本身未含数量，附加 limit
        if re.search(r"\d+$", prefix):
            return f"{prefix}:{query}"
        return f"{prefix}{limit}:{query}"
    # 允许用户直接传 yt-dlp 支持的前缀名（如 scsearch）
    if source.endswith("search"):
        return f"{source}{limit}:{query}"
    raise SearchSourceUnavailableError(
        f"未识别的搜索源 '{source}'。请设置为 youtube / bilibili / custom，或在 custom 模式下配置 SEARCH_CUSTOM_CMD / SEARCH_SOURCE_PREFIX。"
    )


def _infer_entry_url(entry: dict, vid: str, source: str) -> str:
    url = str(entry.get("webpage_url") or entry.get("url") or "").strip()
    if url.startswith(("http://", "https://")):
        return url
    if source == "bilibili" or vid.upper().startswith("BV"):
        return f"https://www.bilibili.com/video/{vid}"
    if source == "youtube":
        return f"https://www.youtube.com/watch?v={vid}"
    return url or vid


def _run_custom_search_cmd(
    cmd_template: str,
    query: str,
    limit: int,
) -> list[dict]:
    """执行用户自定义的外部搜索命令（安全参数数组模式 shell=False，JSON stdout 协议）。

    命令模板支持 {query} 和 {limit} 占位符（按参数切分替换，不经 Shell 解释以杜绝注入），
    并同步注入环境变量 VID2WECHAT_SEARCH_QUERY 与 VID2WECHAT_SEARCH_LIMIT。
    """
    tokens = shlex.split(cmd_template)
    if not tokens:
        raise SearchSourceUnavailableError("SEARCH_CUSTOM_CMD 不能为空")
    argv = [
        tok.replace("{query}", query).replace("{limit}", str(limit))
        for tok in tokens
    ]
    env = os.environ.copy()
    env["VID2WECHAT_SEARCH_QUERY"] = query
    env["VID2WECHAT_SEARCH_LIMIT"] = str(limit)
    proc = subprocess.run(
        argv,
        shell=False,
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    if proc.returncode != 0:
        raise SearchSourceUnavailableError(
            f"自定义搜索命令执行失败 (code {proc.returncode})：\n{proc.stderr.strip() or proc.stdout.strip()}"
        )
    raw = proc.stdout.strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SearchSourceUnavailableError(
            f"自定义搜索命令必须输出合法 JSON 数组或 {{\"results\": [...]}}，实际输出：{raw[:300]}"
        ) from exc
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        items = data.get("results") or data.get("entries") or data.get("items") or []
        return [x for x in items if isinstance(x, dict)]
    return []


def search_public_videos(
    queries: list[str],
    limit_per_query: int = 10,
    min_duration_sec: int = 0,
    max_duration_sec: int = 0,
    exclude_live: bool = True,
    enrich_top: int = 0,
    proxy: str = "",
    cookies_file: str = "",
    source: str = "",
    workdir: Path | None = None,
) -> list[VideoSearchResult]:
    """执行多关键词公域视频检索、去重、时长过滤与可选深度元数据富化。"""
    clean_queries = [q.strip() for q in queries if q and q.strip()]
    if not clean_queries:
        raise ValueError("至少需要提供 1 个搜索关键词（query）")

    cfg = get_search_config(workdir=workdir)
    eff_source = (source or cfg.source or "youtube").strip().lower()
    eff_proxy = proxy or cfg.proxy

    if eff_source == "direct":
        raise SearchSourceUnavailableError(
            "当前搜索源配置为 SEARCH_SOURCE=direct（直链模式）。请直接提供目标视频 URL 或本地文件给 extract 命令，"
            "或改设 SEARCH_SOURCE=youtube / bilibili / custom。"
        )

    use_custom_cmd = eff_source == "custom" and bool(cfg.custom_cmd)
    if eff_source == "custom" and not cfg.custom_cmd and not cfg.custom_prefix:
        raise SearchSourceUnavailableError(
            "已选择 SEARCH_SOURCE=custom，但尚未配置 SEARCH_CUSTOM_CMD 或 SEARCH_SOURCE_PREFIX。\n"
            "请在 .env 中配置自定义检索命令或 yt-dlp 搜索前缀（详见 references/config-guide.md）。"
        )

    base_cmd = _build_ytdlp_base_cmd(
        proxy=eff_proxy,
        cookies_file=cookies_file,
        workdir=workdir,
    )
    seen_ids: set[str] = set()
    results: list[VideoSearchResult] = []
    errors: list[str] = []

    for q in clean_queries:
        entries: list[dict] = []
        if use_custom_cmd:
            entries = _run_custom_search_cmd(cfg.custom_cmd, q, limit_per_query)
        else:
            search_target = _resolve_ytdlp_search_target(
                query=q,
                limit=limit_per_query,
                source=eff_source,
                custom_prefix=cfg.custom_prefix,
            )
            cmd = [*base_cmd, "--flat-playlist"]
            # 当 -q 直接透传原生 URL（如 YouTube 带 sp= 时间筛选搜索页、频道页或播放列表）时，
            # 自动限制 --playlist-end 防止无限翻页拖慢检索。
            if search_target.startswith(("http://", "https://")) and limit_per_query > 0:
                cmd.extend(["--playlist-end", str(limit_per_query)])
            cmd.extend(["-J", search_target])
            proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
            if proc.returncode != 0 or not proc.stdout.strip():
                err_txt = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
                errors.append(err_txt)
                continue
            try:
                payload = json.loads(proc.stdout)
            except json.JSONDecodeError:
                errors.append("yt-dlp 返回非 JSON 内容")
                continue
            entries = [e for e in (payload.get("entries") or []) if isinstance(e, dict)]

        for idx_e, entry in enumerate(entries):
            url_raw = str(entry.get("url") or entry.get("webpage_url") or "").strip()
            vid = str(entry.get("id") or entry.get("video_id") or "").strip()
            if not vid:
                vid = f"{eff_source}_{idx_e + 1}" if url_raw else ""
            if not vid or vid in seen_ids:
                continue

            live_status = str(entry.get("live_status") or "").strip()
            if exclude_live and live_status in {"is_live", "is_upcoming"}:
                continue

            raw_dur = entry.get("duration") if entry.get("duration") is not None else entry.get("duration_sec")
            dur_sec = 0
            if isinstance(raw_dur, (int, float)):
                dur_sec = int(round(float(raw_dur)))
            elif isinstance(raw_dur, str) and raw_dur.strip():
                try:
                    dur_sec = parse_duration_spec(raw_dur)
                except ValueError:
                    dur_sec = 0

            if exclude_live and dur_sec <= 0 and min_duration_sec > 0 and not use_custom_cmd:
                continue
            if min_duration_sec > 0 and dur_sec > 0 and dur_sec < min_duration_sec:
                continue
            if max_duration_sec > 0 and dur_sec > 0 and dur_sec > max_duration_sec:
                continue

            seen_ids.add(vid)
            url = _infer_entry_url(entry, vid, eff_source)
            channel = str(entry.get("channel") or entry.get("uploader") or entry.get("author") or "").strip()
            view_count = (
                int(entry.get("view_count") or 0)
                if isinstance(entry.get("view_count"), (int, float))
                else 0
            )
            desc = str(entry.get("description") or entry.get("snippet") or "").strip()

            results.append(
                VideoSearchResult(
                    video_id=vid,
                    title=str(entry.get("title") or "").strip(),
                    url=url,
                    duration_sec=dur_sec,
                    duration_str=format_duration_hms(dur_sec) if dur_sec > 0 else "LIVE/NA",
                    channel=channel,
                    upload_date=str(entry.get("upload_date") or entry.get("published_at") or "").strip(),
                    view_count=view_count,
                    description=desc,
                    query=q,
                    source=eff_source,
                )
            )

    if not results and errors:
        # 特别是默认 YouTube 源无法访问时，给用户清晰的自救配置指引
        raise SearchSourceUnavailableError(
            _format_search_unavailable_guidance(eff_source, detail=" | ".join(errors[:2]))
        )

    if enrich_top > 0 and results and not use_custom_cmd:
        for item in results[:enrich_top]:
            if not item.url.startswith(("http://", "https://")):
                continue
            enrich_cmd = [*base_cmd, "--skip-download", "-J", item.url]
            proc = subprocess.run(enrich_cmd, check=False, capture_output=True, text=True)
            if proc.returncode != 0 or not proc.stdout.strip():
                continue
            try:
                info = json.loads(proc.stdout)
            except json.JSONDecodeError:
                continue
            if not item.channel:
                item.channel = str(info.get("channel") or info.get("uploader") or "").strip()
            if not item.upload_date:
                item.upload_date = str(info.get("upload_date") or "").strip()
            if not item.duration_sec and isinstance(info.get("duration"), (int, float)):
                item.duration_sec = int(round(float(info["duration"])))
                item.duration_str = format_duration_hms(item.duration_sec)
            if isinstance(info.get("view_count"), (int, float)):
                item.view_count = int(info["view_count"])
            full_desc = str(info.get("description") or "").strip()
            if full_desc:
                item.description = re.sub(r"\s+", " ", full_desc)[:360]
            chapters = info.get("chapters") or []
            if isinstance(chapters, list):
                item.chapters_count = len(chapters)
                q_tokens = [
                    tok.lower()
                    for q_str in clean_queries
                    for tok in re.split(r"\s+", q_str)
                    if len(tok) >= 2
                ]
                ch_lines: list[str] = []
                for ch in chapters:
                    if not isinstance(ch, dict):
                        continue
                    ch_title = str(ch.get("title") or "").strip()
                    st = format_duration_hms(int(ch.get("start_time") or 0))
                    et = format_duration_hms(int(ch.get("end_time") or 0))
                    ch_entry = f"{st}-{et} {ch_title}"
                    if any(tok in ch_title.lower() for tok in q_tokens):
                        ch_lines.insert(0, f"★ {ch_entry}")
                    else:
                        ch_lines.append(ch_entry)
                item.matched_chapters = ch_lines[:8]
            subs = list((info.get("subtitles") or {}).keys()) + list(
                (info.get("automatic_captions") or {}).keys()
            )
            item.subtitles = sorted({s for s in subs if s.startswith(("en", "zh"))})[:6]

    return results


def derive_queries_from_case_clues(case_dir: Path) -> list[str]:
    """从选题目录 raw/clues/clues_summary.json 或 case.json 自动推导公域溯源搜索词。"""
    clues_path = case_dir / "raw" / "clues" / "clues_summary.json"
    queries: list[str] = []
    if clues_path.is_file():
        try:
            clues = json.loads(clues_path.read_text(encoding="utf-8"))
            title = str(clues.get("article_title") or "").strip()
            if title:
                queries.append(title)
            for card in clues.get("videosnap_cards") or []:
                desc = str(card.get("desc") or "").strip()
                nick = str(card.get("nickname") or "").strip()
                if desc:
                    queries.append(re.sub(r"#\S+", "", desc).strip()[:60])
                if nick and desc:
                    queries.append(f"{nick} {desc[:40]}")
        except Exception:
            pass

    case_json = case_dir / "case.json"
    if not queries and case_json.is_file():
        try:
            meta = json.loads(case_json.read_text(encoding="utf-8"))
            for key in ("title", "series_prefix"):
                val = str(meta.get(key) or "").strip()
                if val:
                    queries.append(val)
        except Exception:
            pass
    return [q for q in queries if q]


def format_search_results_markdown(
    results: list[VideoSearchResult],
    queries: list[str],
    min_duration_sec: int = 0,
    max_duration_sec: int = 0,
    title: str = "公域音视频检索与选题素材台账",
    source: str = "youtube",
) -> str:
    """将检索结果格式化为结构化 Markdown 报告（可直接存入 cases/<slug>/raw/ 或 topics/）。"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    filter_parts = []
    if min_duration_sec > 0:
        filter_parts.append(f"最小时长 >= {format_duration_hms(min_duration_sec)}")
    if max_duration_sec > 0:
        filter_parts.append(f"最大时长 <= {format_duration_hms(max_duration_sec)}")
    filter_desc = "，".join(filter_parts) if filter_parts else "无时长过滤"

    lines = [
        f"# {title}",
        "",
        f"- **检索时间**：`{now_str}`",
        f"- **搜索源**：`{source}`",
        f"- **检索关键词**：" + " / ".join(f"`{q}`" for q in queries),
        f"- **过滤条件**：{filter_desc}（共命中 **{len(results)}** 条去重视频）",
        "",
        "## 一、 候选视频总览表",
        "",
        "| 序号 | 视频 ID | 时长 | 发布日期 | 频道 / 来源 | 标题 | 命中关键词 |",
        "| :---: | :---: | :---: | :---: | :--- | :--- | :--- |",
    ]
    for idx, r in enumerate(results, 1):
        safe_title = r.title.replace("|", "｜")
        safe_ch = (r.channel or "NA").replace("|", "｜")
        date_str = r.upload_date or "--"
        lines.append(
            f"| **{idx:02d}** | [{r.video_id}]({r.url}) | `{r.duration_str}` | `{date_str}` | {safe_ch} | {safe_title} | `{r.query}` |"
        )

    enriched = [r for r in results if r.description or r.chapters_count or r.subtitles]
    if enriched:
        lines.extend(["", "## 二、 重点候选视频详情摘要", ""])
        for idx, r in enumerate(enriched, 1):
            lines.append(f"### {idx}. {r.title} (`{r.video_id}` · `{r.duration_str}`)")
            lines.append(f"- **直链**：{r.url}")
            meta_items = [f"频道：`{r.channel or 'NA'}`"]
            if r.upload_date:
                meta_items.append(f"发布日期：`{r.upload_date}`")
            if r.view_count:
                meta_items.append(f"播放量：`{r.view_count:,}`")
            if r.chapters_count:
                meta_items.append(f"内置章节：`{r.chapters_count}` 个")
            if r.subtitles:
                meta_items.append(f"中英字幕：`{', '.join(r.subtitles)}`")
            lines.append("- " + " ｜ ".join(meta_items))
            if r.description:
                lines.append(f"- **内容简介**：{r.description}")
            if r.matched_chapters:
                lines.append("- **命中/核心章节**：" + " ； ".join(f"`{c}`" for c in r.matched_chapters[:5]))
            lines.append(
                f"- **一键提取命令**：`extract --case <slug> --source-url \"{r.url}\" --prefer-small`"
            )
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def save_search_artifacts(
    results: list[VideoSearchResult],
    queries: list[str],
    min_duration_sec: int = 0,
    max_duration_sec: int = 0,
    case_dir: Path | None = None,
    output_path: Path | None = None,
    append: bool = False,
    source: str = "youtube",
) -> tuple[Path | None, Path | None]:
    """保存检索结果为 JSON 与 Markdown 台账（支持流水线 case 目录归档或独立文件输出）。"""
    md_path: Path | None = None
    json_path: Path | None = None

    title = f"公域音视频检索台账：{case_dir.name}" if case_dir else "公域音视频检索与选题素材台账"
    md_text = format_search_results_markdown(
        results=results,
        queries=queries,
        min_duration_sec=min_duration_sec,
        max_duration_sec=max_duration_sec,
        title=title,
        source=source,
    )
    payload = {
        "searched_at": datetime.now().isoformat(),
        "source": source,
        "queries": queries,
        "min_duration_sec": min_duration_sec,
        "max_duration_sec": max_duration_sec,
        "count": len(results),
        "results": [asdict(r) for r in results],
    }

    if case_dir is not None:
        raw_dir = case_dir / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        json_path = raw_dir / "search_results.json"
        md_path = raw_dir / "search_results.md"
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        md_path.write_text(md_text, encoding="utf-8")

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.suffix.lower() == ".json":
            output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            json_path = output_path
        else:
            if append and output_path.is_file():
                existing = output_path.read_text(encoding="utf-8")
                output_path.write_text(existing.rstrip() + "\n\n---\n\n" + md_text, encoding="utf-8")
            else:
                output_path.write_text(md_text, encoding="utf-8")
            md_path = output_path

    return md_path, json_path
