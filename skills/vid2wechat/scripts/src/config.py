"""Vid2WeChat 统一路径解析、环境变量加载与可选能力探测模块。

核心设计原则（支持本仓库开发 + 跨工具全局 Skill 独立部署）：
1. 分离「Skill/代码目录（SKILL_ROOT）」与「用户选题工作目录（WORK_DIR）」；
2. 强约束 Gemini 账号可用性（优先本地 agy / gemini CLI，回退 GEMINI_API_KEY）；
3. 微信公众号 OpenAPI 完全可选（未配置时流水线优雅止步于 HTML 预览与一键复制排版台）；
4. 搜索源默认 YouTube，支持 Bilibili、自定义 yt-dlp 前缀或外部自定义检索命令。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
GLOBAL_CONFIG_ENV = Path.home() / ".config" / "vid2wechat" / ".env"


def get_global_config_env() -> Path:
    """动态解析全局配置路径 ~/.config/vid2wechat/.env（响应环境变量 HOME 变化）。"""
    return Path.home() / ".config" / "vid2wechat" / ".env"

DEFAULT_SEARCH_SOURCE = "youtube"
DEFAULT_API_ANALYSIS_MODEL = "gemini-2.5-pro"
DEFAULT_API_IMAGE_MODEL = "gemini-3.1-flash-image-preview"
DEFAULT_AGY_ANALYSIS_MODEL = "gemini-4-argon-low"
DEFAULT_AGY_COVER_MODEL = "gemini-3.8-flash-low"


def detect_skill_root() -> Path:
    """定位静态资源（assets/themes 或 themes）所在的根目录。"""
    # Skill 包结构：skills/vid2wechat/scripts/src/config.py -> parent.parent.parent = skills/vid2wechat/
    candidate_skill = PACKAGE_ROOT.parent
    if (candidate_skill / "assets" / "themes").is_dir() or (candidate_skill / "SKILL.md").is_file():
        return candidate_skill
    return PACKAGE_ROOT


SKILL_ROOT = detect_skill_root()


def is_repo_mode() -> bool:
    """判断当前是否运行在原生 Vid2WeChat 开发仓库中（非独立 Skill 包模式）。"""
    return (PACKAGE_ROOT / "themes").is_dir() and (PACKAGE_ROOT / "cases").is_dir() and SKILL_ROOT == PACKAGE_ROOT


def resolve_workdir(explicit_workdir: str | Path | None = None) -> Path:
    """解析用户工作目录（用于存放 cases/、topics/ 与项目级 .env）。

    优先级：
    1. CLI 参数 --workdir
    2. 环境变量 VID2WECHAT_WORKDIR
    3. 原生仓库模式下（且当前 cwd 位于仓库内）保持仓库根目录，100% 兼容既有工作流
    4. 其余情况（Claude Code / Codex 全局 Skill 场景）使用当前工作目录 Path.cwd()
    """
    if explicit_workdir:
        return Path(explicit_workdir).expanduser().resolve()

    env_wd = os.environ.get("VID2WECHAT_WORKDIR", "").strip()
    if env_wd:
        return Path(env_wd).expanduser().resolve()

    cwd = Path.cwd().resolve()
    if is_repo_mode():
        try:
            cwd.relative_to(PACKAGE_ROOT.resolve())
            return PACKAGE_ROOT.resolve()
        except ValueError:
            pass
    return cwd


def _parse_dotenv(path: Path) -> dict[str, str]:
    loaded: dict[str, str] = {}
    if not path.is_file():
        return loaded
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip("'\"")
        if key:
            loaded[key] = val
    return loaded


def resolve_env_example_path() -> Path | None:
    """定位内置 .env.example 模板文件（兼容 Skill 包与原生仓库）。"""
    candidates = [
        SKILL_ROOT / ".env.example",
        PACKAGE_ROOT / ".env.example",
        PACKAGE_ROOT / "skills" / "vid2wechat" / ".env.example",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _default_env_template_text() -> str:
    tpl = resolve_env_example_path()
    if tpl is not None:
        return tpl.read_text(encoding="utf-8")
    return (
        "# Vid2WeChat 配置文件\n"
        "GEMINI_BACKEND=auto\n"
        "GEMINI_API_KEY=\n"
        "SEARCH_SOURCE=youtube\n"
        "WECHAT_MP_APP_ID=\n"
        "WECHAT_MP_APP_SECRET=\n"
        "WECHAT_DEFAULT_AUTHOR=\n"
    )


def ensure_config_file(target_path: Path | None = None, force: bool = False) -> tuple[Path, bool]:
    """自动创建配置目录与 .env 模板文件（不覆盖已有文件，除非 force=True），并设 600 权限。

    Returns:
        (config_path, created_or_overwritten)
    """
    dest = (target_path or get_global_config_env()).expanduser().resolve()
    if dest.is_file() and not force:
        return dest, False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(_default_env_template_text(), encoding="utf-8")
    try:
        os.chmod(dest, 0o600)
    except OSError:
        pass
    return dest, True


def update_env_file(target_path: Path, updates: dict[str, str]) -> Path:
    """安全更新 .env 文件中的指定键值（保留注释与其他配置项，并确保 600 权限）。"""
    dest, _ = ensure_config_file(target_path=target_path, force=False)
    clean_updates = {k.strip(): str(v).strip() for k, v in updates.items() if k and k.strip()}
    if not clean_updates:
        return dest

    lines = dest.read_text(encoding="utf-8").splitlines()
    applied: set[str] = set()
    new_lines: list[str] = []

    def _format_val(v: str) -> str:
        if any(ch in v for ch in (" ", "#", '"', "'")) and not (v.startswith('"') and v.endswith('"')):
            escaped = v.replace("\\", "\\\\").replace('"', '\\"')
            return f'"{escaped}"'
        return v

    for raw_line in lines:
        stripped = raw_line.strip()
        matched_key = None
        for key in clean_updates:
            # 匹配活跃行 KEY=... 或被注释的模板行 # KEY=...
            if stripped.startswith(f"{key}=") or stripped.startswith(f"# {key}=") or stripped.startswith(f"#{key}="):
                matched_key = key
                break
        if matched_key and matched_key not in applied:
            new_lines.append(f"{matched_key}={_format_val(clean_updates[matched_key])}")
            applied.add(matched_key)
        else:
            new_lines.append(raw_line)

    remaining = [k for k in clean_updates if k not in applied]
    if remaining:
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        for key in remaining:
            new_lines.append(f"{key}={_format_val(clean_updates[key])}")

    dest.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")
    try:
        os.chmod(dest, 0o600)
    except OSError:
        pass
    return dest


def load_env_cascade(
    workdir: Path | None = None,
    explicit_dotenv: Path | None = None,
) -> list[Path]:
    """按优先级级联加载 .env（不覆盖进程已有环境变量）。

    优先级（从高到低）：
    1. 进程环境变量（os.environ）
    2. 显式指定的 explicit_dotenv
    3. 当前工作目录 workdir/.env
    4. 全局用户配置 ~/.config/vid2wechat/.env
    5. Skill 目录或仓库根目录 .env
    """
    candidates: list[Path] = []
    if explicit_dotenv is not None:
        candidates.append(explicit_dotenv)
    wd = workdir or resolve_workdir()
    candidates.extend(
        [
            wd / ".env",
            get_global_config_env(),
            SKILL_ROOT / ".env",
            PACKAGE_ROOT / ".env",
        ]
    )

    loaded_files: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        resolved = path.expanduser().resolve()
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        pairs = _parse_dotenv(resolved)
        for k, v in pairs.items():
            os.environ.setdefault(k, v)
        loaded_files.append(resolved)
    return loaded_files


def resolve_theme_path(theme_name: str, workdir: Path | None = None) -> Path:
    """按「工作区自定义主题 -> Skill 内置主题 -> 仓库主题」顺序解析主题 JSON。"""
    p = Path(theme_name)
    if p.is_file():
        return p

    filename = theme_name if theme_name.endswith(".json") else f"{theme_name}.json"
    wd = workdir or resolve_workdir()
    candidates = [
        wd / "themes" / filename,
        SKILL_ROOT / "assets" / "themes" / filename,
        PACKAGE_ROOT / "themes" / filename,
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    searched = "\n  - ".join(str(c) for c in candidates)
    raise FileNotFoundError(f"未找到主题配置文件 '{theme_name}'，已检索路径：\n  - {searched}")


def list_available_themes(workdir: Path | None = None) -> list[str]:
    """列出当前可用的全部排版主题名。"""
    wd = workdir or resolve_workdir()
    dirs = [
        wd / "themes",
        SKILL_ROOT / "assets" / "themes",
        PACKAGE_ROOT / "themes",
    ]
    names: set[str] = set()
    for d in dirs:
        if d.is_dir():
            for f in d.glob("*.json"):
                names.add(f.stem)
    return sorted(names)


def get_default_author(workdir: Path | None = None) -> str:
    """获取默认作者署名（去私有化：从 WECHAT_DEFAULT_AUTHOR 读取，未配时返回空串）。"""
    load_env_cascade(workdir=workdir)
    return os.environ.get("WECHAT_DEFAULT_AUTHOR", "").strip()


def is_wechat_configured(workdir: Path | None = None) -> bool:
    """判断微信公众号 OpenAPI 是否已配置并启用。"""
    load_env_cascade(workdir=workdir)
    toggle = os.environ.get("WECHAT_PUBLISH_ENABLED", "").strip().lower()
    if toggle in {"0", "false", "no", "off"}:
        return False
    app_id = os.environ.get("WECHAT_MP_APP_ID", "").strip()
    app_secret = os.environ.get("WECHAT_MP_APP_SECRET", "").strip()
    return bool(app_id and app_secret)


@dataclass(frozen=True)
class SearchConfig:
    source: str
    custom_prefix: str
    custom_cmd: str
    proxy: str
    cookies_from_browser: str


def get_search_config(workdir: Path | None = None) -> SearchConfig:
    """读取搜索源配置（默认 youtube，可切换 bilibili / custom / direct）。"""
    load_env_cascade(workdir=workdir)
    return SearchConfig(
        source=(os.environ.get("SEARCH_SOURCE", DEFAULT_SEARCH_SOURCE).strip().lower() or DEFAULT_SEARCH_SOURCE),
        custom_prefix=os.environ.get("SEARCH_SOURCE_PREFIX", "").strip(),
        custom_cmd=os.environ.get("SEARCH_CUSTOM_CMD", "").strip(),
        proxy=os.environ.get("YTDLP_PROXY", "").strip(),
        cookies_from_browser=os.environ.get("YTDLP_COOKIES_FROM_BROWSER", "").strip(),
    )


@dataclass(frozen=True)
class GeminiConfig:
    backend: str
    api_key: str
    api_base: str
    analysis_model: str
    image_model: str
    proxy: str


def get_gemini_config(workdir: Path | None = None) -> GeminiConfig:
    """读取 Gemini 账号与调用后端配置（默认 auto：本地 CLI 优先，回退 GEMINI_API_KEY）。"""
    load_env_cascade(workdir=workdir)
    backend = (os.environ.get("GEMINI_BACKEND", "auto").strip().lower() or "auto")
    api_key = (
        os.environ.get("GEMINI_API_KEY", "").strip()
        or os.environ.get("GOOGLE_API_KEY", "").strip()
    )
    api_base = os.environ.get(
        "GEMINI_API_BASE", "https://generativelanguage.googleapis.com"
    ).strip().rstrip("/")
    analysis_model = os.environ.get("GEMINI_ANALYSIS_MODEL", "").strip()
    image_model = os.environ.get("GEMINI_IMAGE_MODEL", "").strip()
    proxy = os.environ.get("GEMINI_PROXY", "").strip()
    return GeminiConfig(
        backend=backend,
        api_key=api_key,
        api_base=api_base,
        analysis_model=analysis_model,
        image_model=image_model,
        proxy=proxy,
    )
