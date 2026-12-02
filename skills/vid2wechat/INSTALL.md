# Vid2WeChat Skill 安装与对话式使用说明

本目录（`vid2wechat/`）是一个完全自包含的跨工具 **Agent Skill**，支持 **Codex、Claude Code、Antigravity、Cursor** 等主流 AI 工具。

## 一、 面向用户的对话式安装话术（免敲命令，直接发给 AI）

- **首次在线安装**：
  > 帮我从 `https://github.com/sse33/vid2wechat-skill` 在线安装 `vid2wechat` skill（优先执行 `npx skills add sse33/vid2wechat-skill`），安装完成后运行它的 `doctor --check-network` 自检，如有缺失的系统工具或 `agy` CLI 请先问我确认后再帮我安装。
- **离线压缩包安装**（把 `vid2wechat-skill-*.tar.gz` 交给 AI）：
  > 帮我解压并安装这个 `vid2wechat` skill 压缩包（执行 `vid2wechat/scripts/install.sh`），完成后把 `doctor` 自检结果告诉我。
- **更新到最新版**（更新后需新开一轮对话生效）：
  > 帮我把 `vid2wechat` skill 更新到 `sse33/vid2wechat-skill` 最新版（执行 `npx skills add sse33/vid2wechat-skill -g -y`）。

## 二、 命令行安装与更新

### 方式 A：GitHub 在线安装 / 更新（推荐 · 公开仓免鉴权）
```bash
# 首次安装
npx skills add sse33/vid2wechat-skill

# 后续拉取最新版覆盖更新（不覆盖 ~/.config/vid2wechat/.env 与隔离 venv 缓存）
npx skills add sse33/vid2wechat-skill -g -y
```

### 方式 B：离线压缩包 / 本地文件夹一键安装
```bash
# 自动探测本机已安装的 AI 工具目录全部安装 + 自动创建 ~/.config/vid2wechat/.env + 运行自检
bash vid2wechat/scripts/install.sh

# 或显式指定单个工具（claude / codex / antigravity / cursor / all）
bash vid2wechat/scripts/install.sh --target claude
bash vid2wechat/scripts/install.sh --target codex
```

## 三、 前置环境与配置（支持 AI 自动检测补装）

1. **系统工具**：`ffmpeg`、`ffprobe`、`Python >= 3.10`（推荐 `uv`）、建议 `Node.js`（`yt-dlp` 由 `run.sh` 全自动隔离安装）。缺失时可由 AI 按系统包管理器（`brew` / `apt` / `winget`）代装。
2. **Gemini 账号（必填）**：
   - **首选（免 Key，一次登录同时覆盖分析与封面生图）**：安装 `agy` CLI 并执行一次 `agy` 完成 Google 账号登录：
     - macOS / Linux：`curl -fsSL https://antigravity.google/cli/install.sh | bash`
     - Windows (PowerShell)：`irm https://antigravity.google/cli/install.ps1 | iex`
   - **备选（全平台/服务器通用）**：配置 `GEMINI_API_KEY`：
     ```bash
     bash <SKILL_DIR>/scripts/run.sh init-config --gemini-key "AIzaSy..."
     ```
3. **搜索源与可选公众号配置**（首次 `install.sh` 或 `doctor` 会自动创建 `~/.config/vid2wechat/.env`，权限 `600`）：
   ```bash
   # 无外网访问 YouTube 时切换为 B 站搜索源或配置代理
   bash <SKILL_DIR>/scripts/run.sh init-config --search-source bilibili
   # 或：bash <SKILL_DIR>/scripts/run.sh init-config --proxy "http://127.0.0.1:7890"

   # （可选）开通公众号 API 后启用草稿箱自动投递；不配则止步于 HTML 预览与封面输出
   bash <SKILL_DIR>/scripts/run.sh init-config --wechat-appid "wx..." --wechat-secret "..." --wechat-author "署名"
   ```
