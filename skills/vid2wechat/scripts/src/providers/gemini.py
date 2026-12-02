"""统一 Gemini 多模态与生图 Provider（跨工具兼容层）。

调度优先级（GEMINI_BACKEND=auto，默认）：
  1. 多模态音视频分析（analyze）：
     本地 agy CLI -> 本地 gemini CLI -> GEMINI_API_KEY（纯 Python 标准库 REST + Files API）
  2. 系列封面 AI 生图（gen-cover）：
     本地 agy CLI（内置 image-generator）-> GEMINI_API_KEY（纯 Python 标准库 Gemini Image REST API）

支持通过环境变量 GEMINI_BACKEND=auto|agy|gemini-cli|api 显式锁定后端。
无论在 Antigravity、Claude Code 还是 Codex 中运行，均强制校验用户具备可用 Gemini 账号。
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import shutil
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from src.config import (
    DEFAULT_AGY_ANALYSIS_MODEL,
    DEFAULT_AGY_COVER_MODEL,
    DEFAULT_API_ANALYSIS_MODEL,
    DEFAULT_API_IMAGE_MODEL,
    get_gemini_config,
)


class GeminiAuthError(RuntimeError):
    """未检测到可用的 Gemini 账号认证（本地 CLI 与 GEMINI_API_KEY 均缺失）。"""


@dataclass(frozen=True)
class GeminiCapabilities:
    agy_bin: Path | None
    gemini_cli_bin: Path | None
    has_api_key: bool
    configured_backend: str
    effective_analyze_backend: str
    effective_cover_backend: str


def _build_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs() and Path("/etc/ssl/cert.pem").is_file():
        ctx.load_verify_locations(cafile="/etc/ssl/cert.pem")
    return ctx


def _build_url_opener(proxy: str = "") -> urllib.request.OpenerDirector:
    handlers: list[urllib.request.BaseHandler] = [
        urllib.request.HTTPSHandler(context=_build_ssl_context())
    ]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def locate_agy_binary() -> Path | None:
    """定位本机已安装的 Antigravity CLI (agy)。"""
    env_path = shutil.which("agy")
    if env_path:
        return Path(env_path)
    fallback = Path.home() / ".local" / "bin" / "agy"
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return fallback
    return None


def locate_gemini_cli_binary() -> Path | None:
    """定位本机已安装的 Google 官方 Gemini CLI (gemini)。"""
    env_path = shutil.which("gemini")
    if env_path:
        return Path(env_path)
    return None


def probe_gemini_capabilities(workdir: Path | None = None) -> GeminiCapabilities:
    """探测当前宿主机可用的 Gemini 后端能力（用于 doctor 自检与路由决策）。"""
    cfg = get_gemini_config(workdir=workdir)
    agy_bin = locate_agy_binary()
    gemini_bin = locate_gemini_cli_binary()
    has_key = bool(cfg.api_key)

    def _pick_analyze() -> str:
        if cfg.backend == "agy":
            return "agy" if agy_bin else "missing"
        if cfg.backend == "gemini-cli":
            return "gemini-cli" if gemini_bin else "missing"
        if cfg.backend == "api":
            return "api" if has_key else "missing"
        # auto: CLI 优先（agy -> gemini-cli），回退 GEMINI_API_KEY
        if agy_bin:
            return "agy"
        if gemini_bin:
            return "gemini-cli"
        if has_key:
            return "api"
        return "missing"

    def _pick_cover() -> str:
        if cfg.backend == "agy":
            return "agy" if agy_bin else "missing"
        if cfg.backend == "api":
            return "api" if has_key else "missing"
        if cfg.backend == "gemini-cli":
            # gemini-cli 默认不含独立生图子智能体，若配了 API Key 可自动兜底
            return "api" if has_key else "missing"
        # auto: agy 优先 -> GEMINI_API_KEY 回退
        if agy_bin:
            return "agy"
        if has_key:
            return "api"
        return "missing"

    return GeminiCapabilities(
        agy_bin=agy_bin,
        gemini_cli_bin=gemini_bin,
        has_api_key=has_key,
        configured_backend=cfg.backend,
        effective_analyze_backend=_pick_analyze(),
        effective_cover_backend=_pick_cover(),
    )


def _format_missing_gemini_help(purpose: str) -> str:
    return (
        f"当前任务（{purpose}）必须使用 Gemini 模型，但未检测到可用的 Gemini 账号认证。\n"
        "请任选其一完成配置后重试：\n"
        "  方式 1（首选 · 免 Key，一次登录同时覆盖多模态分析与封面生图）：\n"
        "    - 参照官方文档安装 Antigravity CLI (agy)：https://antigravity.google/docs/getting-started\n"
        "    - 安装后运行一次 `agy` 完成 Google / Gemini 账号浏览器登录即可。\n"
        "  方式 2（备选 · 全平台/服务器通用，同样覆盖分析与封面生图）：\n"
        "    - 登录 Google AI Studio (https://aistudio.google.com/apikey) 获取 GEMINI_API_KEY\n"
        "    - 由你自行编辑 ~/.config/vid2wechat/.env（chmod 600）填入 GEMINI_API_KEY=...，或设为环境变量"
    )


def _http_json(
    opener: urllib.request.OpenerDirector,
    req: urllib.request.Request,
    timeout: int = 120,
) -> tuple[dict, dict]:
    try:
        with opener.open(req, timeout=timeout) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip() else {}
            return data, headers
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        if e.code == 429 or "RESOURCE_EXHAUSTED" in err_body:
            raise RuntimeError(
                f"Gemini API 触发配额/限流上限 (HTTP 429 RESOURCE_EXHAUSTED)：\n{err_body[:600]}\n"
                "请遵照防限流护栏停止循环重试，等待配额窗口重置或切换更轻量模型。"
            ) from e
        raise RuntimeError(f"Gemini API 请求失败 (HTTP {e.code}): {err_body[:800]}") from e


def _upload_file_to_gemini_api(
    opener: urllib.request.OpenerDirector,
    api_base: str,
    api_key: str,
    file_path: Path,
    timeout: int = 300,
) -> tuple[str, str, str]:
    """通过 Gemini Files API 断点上传音视频文件，等待状态 ACTIVE 后返回 (file_name, file_uri, mime_type)。"""
    mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    if file_path.suffix.lower() == ".mp3":
        mime_type = "audio/mpeg"
    elif file_path.suffix.lower() == ".mp4":
        mime_type = "video/mp4"

    file_size = file_path.stat().st_size
    start_url = f"{api_base}/upload/v1beta/files?key={urllib.parse.quote(api_key)}"
    meta_bytes = json.dumps({"file": {"display_name": file_path.name}}).encode("utf-8")
    start_req = urllib.request.Request(
        start_url,
        data=meta_bytes,
        headers={
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(file_size),
            "X-Goog-Upload-Header-Content-Type": mime_type,
            "Content-Type": "application/json; charset=utf-8",
        },
        method="POST",
    )
    _, start_headers = _http_json(opener, start_req, timeout=60)
    upload_url = start_headers.get("x-goog-upload-url", "")
    if not upload_url:
        raise RuntimeError("Gemini Files API 未返回 x-goog-upload-url")

    file_bytes = file_path.read_bytes()
    upload_req = urllib.request.Request(
        upload_url,
        data=file_bytes,
        headers={
            "Content-Length": str(file_size),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        },
        method="POST",
    )
    upload_data, _ = _http_json(opener, upload_req, timeout=timeout)
    file_obj = upload_data.get("file", upload_data)
    file_name = str(file_obj.get("name", ""))
    file_uri = str(file_obj.get("uri", ""))
    state = str(file_obj.get("state", "ACTIVE"))

    if not file_uri:
        raise RuntimeError(f"Gemini Files API 上传返回异常：{upload_data}")

    # 视频文件需要短暂服务端处理，轮询至 ACTIVE
    deadline = time.time() + min(timeout, 180)
    while state == "PROCESSING" and time.time() < deadline:
        time.sleep(3)
        poll_url = f"{api_base}/v1beta/{file_name}?key={urllib.parse.quote(api_key)}"
        poll_req = urllib.request.Request(poll_url, method="GET")
        poll_data, _ = _http_json(opener, poll_req, timeout=30)
        state = str(poll_data.get("state", ""))
        if state == "FAILED":
            raise RuntimeError(f"Gemini Files API 媒体转码失败：{poll_data}")
    if state != "ACTIVE":
        raise TimeoutError(f"等待 Gemini 媒体文件处理超时（当前状态：{state}）")

    return file_name, file_uri, mime_type


def _delete_gemini_api_file(
    opener: urllib.request.OpenerDirector,
    api_base: str,
    api_key: str,
    file_name: str,
) -> None:
    if not file_name:
        return
    try:
        del_url = f"{api_base}/v1beta/{file_name}?key={urllib.parse.quote(api_key)}"
        req = urllib.request.Request(del_url, method="DELETE")
        opener.open(req, timeout=20).close()
    except Exception:
        pass


def _clean_markdown_output(raw_text: str) -> str:
    clean = re.sub(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])", "", raw_text).strip()
    h1_idx = clean.find("# ")
    if h1_idx != -1:
        clean = clean[h1_idx:]
    return clean


def analyze_media_with_gemini(
    *,
    prompt: str,
    media_path: Path,
    workdir: Path,
    extra_text_files: list[tuple[str, Path]] | None = None,
    backend: str = "",
    model: str = "",
    timeout_sec: int = 600,
) -> tuple[str, str, str]:
    """统一执行多模态音视频分析，返回 (markdown_text, used_backend, used_model)。"""
    cfg = get_gemini_config(workdir=workdir)
    caps = probe_gemini_capabilities(workdir=workdir)
    chosen_backend = (backend or "").strip().lower() or caps.effective_analyze_backend

    if chosen_backend == "missing":
        raise GeminiAuthError(_format_missing_gemini_help("多模态音视频分析"))

    if chosen_backend == "agy":
        agy_bin = caps.agy_bin
        if not agy_bin:
            raise GeminiAuthError("已指定 backend=agy，但本机未找到 agy 命令。")
        eff_model = (model or cfg.analysis_model or DEFAULT_AGY_ANALYSIS_MODEL).strip()
        print("正在启动本地 agy CLI 进行音视频多模态深度分析...")
        print(f"  后端引擎 : agy ({agy_bin})")
        print(f"  调用模型 : {eff_model or '(agy 本机默认模型)'}")
        cmd = [
            str(agy_bin),
            "-p",
            prompt,
            "--mode",
            "plan",
            "--print-timeout",
            f"{timeout_sec}s",
        ]
        if eff_model:
            cmd.extend(["--model", eff_model])
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(workdir),
                capture_output=True,
                text=True,
                timeout=timeout_sec + 30,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(
                f"agy CLI 分析超时（>{timeout_sec} 秒）。请检查网络或更换更轻量的模型。"
            ) from exc

        stdout = proc.stdout.strip()
        stderr = proc.stderr.strip()
        if proc.returncode != 0 or not stdout:
            err_msg = stderr or stdout or f"退出码 {proc.returncode}"
            if _is_quota_exhausted_text(err_msg):
                raise RuntimeError(
                    f"模型 {eff_model or 'agy-default'} 触发配额上限 (429 RESOURCE_EXHAUSTED)。\n错误详情：{err_msg}"
                )
            raise RuntimeError(f"agy CLI 分析执行失败 (code {proc.returncode}):\n{err_msg}")
        if _is_quota_exhausted_text(stdout) and "# " not in stdout:
            raise RuntimeError(
                f"模型 {eff_model or 'agy-default'} 触发配额上限 (agy 返回码 0 但未产出分析报告)：\n{stdout[:1200]}"
            )
        return _clean_markdown_output(stdout), "agy", (eff_model or "agy-default")

    if chosen_backend == "gemini-cli":
        gemini_bin = caps.gemini_cli_bin
        if not gemini_bin:
            raise GeminiAuthError("已指定 backend=gemini-cli，但本机未找到 gemini 命令。")
        eff_model = model or cfg.analysis_model or ""
        print("正在启动本地 Google Gemini CLI 进行音视频多模态深度分析...")
        print(f"  后端引擎 : gemini-cli ({gemini_bin})")
        print(f"  调用模型 : {eff_model or '(CLI 默认模型)'}")
        cmd = [
            str(gemini_bin),
            "-p",
            prompt,
            "--approval-mode",
            "plan",
            "-o",
            "text",
        ]
        if eff_model:
            cmd.extend(["-m", eff_model])
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(workdir),
                capture_output=True,
                text=True,
                timeout=timeout_sec + 30,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"gemini CLI 分析超时（>{timeout_sec} 秒）。") from exc

        stdout = proc.stdout.strip()
        stderr = proc.stderr.strip()
        if proc.returncode != 0 or not stdout:
            err_msg = stderr or stdout or f"退出码 {proc.returncode}"
            if "RESOURCE_EXHAUSTED" in err_msg or "429" in err_msg:
                raise RuntimeError(f"gemini CLI 触发配额上限 (429)：\n{err_msg}")
            raise RuntimeError(f"gemini CLI 分析执行失败 (code {proc.returncode}):\n{err_msg}")
        return _clean_markdown_output(stdout), "gemini-cli", (eff_model or "gemini-cli-default")

    if chosen_backend == "api":
        if not cfg.api_key:
            raise GeminiAuthError(_format_missing_gemini_help("多模态音视频分析（GEMINI_API_KEY）"))
        eff_model = model or cfg.analysis_model or DEFAULT_API_ANALYSIS_MODEL
        print("正在通过 Gemini REST API（Files API + generateContent）进行多模态深度分析...")
        print(f"  后端引擎 : gemini-api ({cfg.api_base})")
        print(f"  调用模型 : {eff_model}")
        opener = _build_url_opener(proxy=cfg.proxy)
        file_name = ""
        try:
            file_name, file_uri, mime_type = _upload_file_to_gemini_api(
                opener=opener,
                api_base=cfg.api_base,
                api_key=cfg.api_key,
                file_path=media_path,
                timeout=timeout_sec,
            )
            parts: list[dict] = [
                {"file_data": {"mime_type": mime_type, "file_uri": file_uri}},
            ]
            # 附加字幕/公众号节选/线索文本上下文
            context_blocks: list[str] = []
            for label, path in extra_text_files or []:
                if path.is_file():
                    text = path.read_text(encoding="utf-8", errors="ignore").strip()
                    if text:
                        # 防止超大文本撑爆单次请求
                        clipped = text[:80000]
                        context_blocks.append(f"=== {label} ({path.name}) ===\n{clipped}")
            full_prompt = prompt
            if context_blocks:
                full_prompt += "\n\n【附加文本参考素材】：\n\n" + "\n\n".join(context_blocks)
            parts.append({"text": full_prompt})

            gen_url = (
                f"{cfg.api_base}/v1beta/models/{urllib.parse.quote(eff_model)}:generateContent"
                f"?key={urllib.parse.quote(cfg.api_key)}"
            )
            payload = {"contents": [{"role": "user", "parts": parts}]}
            req = urllib.request.Request(
                gen_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            data, _ = _http_json(opener, req, timeout=timeout_sec)
            candidates = data.get("candidates") or []
            out_chunks: list[str] = []
            for cand in candidates:
                for p in (cand.get("content") or {}).get("parts") or []:
                    if "text" in p:
                        out_chunks.append(p["text"])
            final_text = "\n".join(out_chunks).strip()
            if not final_text:
                raise RuntimeError(f"Gemini API 未返回文本内容：{json.dumps(data, ensure_ascii=False)[:600]}")
            return _clean_markdown_output(final_text), "api", eff_model
        finally:
            _delete_gemini_api_file(opener, cfg.api_base, cfg.api_key, file_name)

    raise ValueError(f"不支持的 GEMINI_BACKEND 值：{chosen_backend}（可选：auto / agy / gemini-cli / api）")


_QUOTA_PATTERNS = (
    "resource_exhausted",
    "quota_exhausted",
    "rate_limit_exceeded",
    "quota reached",
    "http 429",
    "429 ",
    "配额上限",
    "配额耗尽",
    "达到配额",
    "未生成图片",
    "已完成 0 张",
    "已完成0张",
)


def _is_quota_exhausted_text(text: str) -> bool:
    low = (text or "").lower()
    return any(pat in low for pat in _QUOTA_PATTERNS)


def _find_agy_generated_image(
    stdout: str,
    *,
    min_mtime: float = 0.0,
    exclude_paths: set[Path] | None = None,
) -> Path | None:
    """定位本次 agy 调用新生成的图片文件（严格校验 mtime >= min_mtime，绝不复用历史会话旧图）。"""
    excluded = {p.resolve() for p in (exclude_paths or set()) if p}
    cutoff = (min_mtime - 2.0) if min_mtime > 0 else 0.0

    def _is_fresh_output(p: Path) -> bool:
        if not p.is_file():
            return False
        try:
            resolved = p.resolve()
            if resolved in excluded:
                return False
            if cutoff > 0 and p.stat().st_mtime < cutoff:
                return False
            return True
        except OSError:
            return False

    matches = re.findall(r"(/[^\s`\*\"\'\)]+\.(?:jpg|jpeg|png))", stdout)
    for m in reversed(matches):
        p = Path(m)
        if _is_fresh_output(p):
            return p

    cli_brain = Path.home() / ".gemini" / "antigravity-cli" / "brain"
    if cli_brain.is_dir():
        fresh_images = [
            f
            for ext in ("*.jpg", "*.jpeg", "*.png")
            for f in cli_brain.rglob(ext)
            if _is_fresh_output(f)
        ]
        if fresh_images:
            fresh_images.sort(key=lambda x: x.stat().st_mtime, reverse=True)
            return fresh_images[0]
    return None


def generate_cover_image_with_gemini(
    *,
    design_brief: str,
    dest_path: Path,
    workdir: Path,
    reference_image: Path | None = None,
    backend: str = "",
    model: str = "",
    timeout_sec: int = 300,
) -> tuple[Path, str, str]:
    """统一执行封面 AI 生图，返回 (saved_image_path, used_backend, used_model)。"""
    cfg = get_gemini_config(workdir=workdir)
    caps = probe_gemini_capabilities(workdir=workdir)
    chosen_backend = (backend or "").strip().lower() or caps.effective_cover_backend

    if chosen_backend == "missing":
        raise GeminiAuthError(_format_missing_gemini_help("AI 封面生成"))

    dest_path.parent.mkdir(parents=True, exist_ok=True)

    if chosen_backend == "agy":
        agy_bin = caps.agy_bin
        if not agy_bin:
            raise GeminiAuthError("已指定 backend=agy，但本机未找到 agy 命令。")
        eff_model = (
            model
            or os.environ.get("GEMINI_AGY_COVER_MODEL", "").strip()
            or DEFAULT_AGY_COVER_MODEL
        ).strip()
        ref_note = ""
        if reference_image and reference_image.is_file():
            ref_note = (
                f" Note: Maintain 100% strict stylistic, typographic, paper texture, and palette consistency "
                f"with reference cover `{reference_image}`."
            )
        prompt = (
            f"Use the image-generator subagent to generate an editorial cover illustration based on the following brief:\n\n"
            f"\"{design_brief}{ref_note}\"\n\n"
            f"CRITICAL: Once the image-generator subagent completes the generation, output the absolute file path of the saved image file."
        )
        print("正在通过本地 agy CLI 启动 image-generator 生成封面底稿...")
        print(f"  后端引擎 : agy ({agy_bin})")
        print(f"  调度模型 : {eff_model or '(agy 本机默认模型)'}")
        cmd = [
            str(agy_bin),
            "-p",
            prompt,
            "--print-timeout",
            f"{timeout_sec}s",
        ]
        if eff_model:
            cmd.extend(["--model", eff_model])
        started_at = time.time()
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(workdir),
                capture_output=True,
                text=True,
                timeout=timeout_sec + 30,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"agy 生图执行超时（>{timeout_sec} 秒）。") from exc

        stdout = proc.stdout.strip()
        stderr = proc.stderr.strip()
        combined = "\n".join(part for part in (stdout, stderr) if part).strip()

        if proc.returncode != 0:
            err_msg = stderr or stdout or f"退出码 {proc.returncode}"
            if _is_quota_exhausted_text(err_msg):
                raise RuntimeError(
                    f"生图模型触发配额上限 (429 QUOTA_EXHAUSTED)。\n错误详情：{err_msg}\n"
                    "请遵照防限流护栏停止重试，等待滚动配额重置。"
                )
            raise RuntimeError(f"agy 生图执行失败 (code {proc.returncode}):\n{err_msg}")

        excluded = {dest_path}
        if reference_image:
            excluded.add(reference_image)
        gen_img = _find_agy_generated_image(stdout, min_mtime=started_at, exclude_paths=excluded)
        if not gen_img or not gen_img.is_file():
            if _is_quota_exhausted_text(combined):
                raise RuntimeError(
                    f"生图模型触发配额上限 (429 QUOTA_EXHAUSTED；agy 返回码 0 但未生成新图片)。\n"
                    f"原始反馈：\n{combined[:1200]}\n"
                    "请遵照防限流护栏停止重试，等待滚动配额重置后再执行 gen-cover。"
                )
            raise FileNotFoundError(
                f"本次 agy 生图未产出新图片（已启用时间围栏，拒绝复用历史旧图）：\n{combined[:1200]}"
            )
        if gen_img.resolve() != dest_path.resolve():
            shutil.copy2(gen_img, dest_path)
        return dest_path, "agy", (eff_model or "agy-default")

    if chosen_backend == "api":
        if not cfg.api_key:
            raise GeminiAuthError(_format_missing_gemini_help("AI 封面生成（GEMINI_API_KEY）"))
        eff_model = model or cfg.image_model or DEFAULT_API_IMAGE_MODEL
        print("正在通过 Gemini Image REST API 生成封面底稿...")
        print(f"  后端引擎 : gemini-api ({cfg.api_base})")
        print(f"  生图模型 : {eff_model}")
        opener = _build_url_opener(proxy=cfg.proxy)

        parts: list[dict] = []
        prompt_text = design_brief
        if reference_image and reference_image.is_file():
            ref_mime = mimetypes.guess_type(reference_image.name)[0] or "image/jpeg"
            ref_b64 = base64.b64encode(reference_image.read_bytes()).decode("ascii")
            parts.append({"inline_data": {"mime_type": ref_mime, "data": ref_b64}})
            prompt_text = (
                f"{design_brief}\n\n"
                "CRITICAL STYLE ANCHOR: Strictly match the visual style, hand-drawn texture, "
                "background parchment color, typography weight, badge placement, and center safe-zone "
                "proportions of the attached reference cover image."
            )
        parts.append({"text": prompt_text})

        gen_url = (
            f"{cfg.api_base}/v1beta/models/{urllib.parse.quote(eff_model)}:generateContent"
            f"?key={urllib.parse.quote(cfg.api_key)}"
        )
        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "responseModalities": ["IMAGE", "TEXT"],
            },
        }
        req = urllib.request.Request(
            gen_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        data, _ = _http_json(opener, req, timeout=timeout_sec)

        img_bytes: bytes | None = None
        for cand in data.get("candidates") or []:
            for p in (cand.get("content") or {}).get("parts") or []:
                inline = p.get("inlineData") or p.get("inline_data")
                if inline and inline.get("data"):
                    img_bytes = base64.b64decode(inline["data"])
                    break
            if img_bytes:
                break

        if not img_bytes:
            raise RuntimeError(
                f"Gemini Image API ({eff_model}) 未返回图片数据：{json.dumps(data, ensure_ascii=False)[:600]}"
            )
        dest_path.write_bytes(img_bytes)
        return dest_path, "api", eff_model

    raise ValueError(f"不支持的封面生图后端：{chosen_backend}（支持：agy / api）")
