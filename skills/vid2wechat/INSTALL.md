# Vid2WeChat Skill 安装与对话式使用说明

本目录（`vid2wechat/`）是一个完全自包含的跨工具 **Agent Skill**，支持 **Codex、Claude Code、Antigravity、Cursor** 等主流 AI 工具。

## 一、 面向用户的对话式安装话术（免敲命令，直接发给 AI）

> **非交互参数提示**：在 AI 无 TTY 终端执行 `npx skills add` 时，**务必携带 `-g -y`** 避免弹出交互提问卡住；如只想安装到单个工具（不覆盖本机其他工具目录），可追加 `-a <agent>`（如 `-a claude-code`）。

- **首次在线安装（全工具全局安装）**：
  > 帮我从 `https://github.com/sse33/vid2wechat-skill` 在线安装 `vid2wechat` skill（执行 `npx skills add sse33/vid2wechat-skill -g -y`），安装完成后运行它的 `doctor --check-network` 自检，告诉我当前环境状态和缺失项。
- **仅安装到指定 AI 工具（如 Claude Code，不覆盖本机 Codex 等其他工具）**：
  > 帮我通过 `npx skills add sse33/vid2wechat-skill -a claude-code -g -y` 安装 `vid2wechat` skill，安装后运行 `doctor --check-network` 自检。
- **离线压缩包安装**（把 `vid2wechat-skill-*.tar.gz` 交给 AI）：
  > 帮我解压并安装这个 `vid2wechat` skill 压缩包（执行 `vid2wechat/scripts/install.sh`），完成后把 `doctor` 自检结果告诉我。
- **更新到最新版**（更新后需新开一轮对话生效）：
  > 帮我把 `vid2wechat` skill 更新到 `sse33/vid2wechat-skill` 最新版（执行 `npx skills add sse33/vid2wechat-skill -g -y`）。

## 二、 命令行安装与更新

### 方式 A：GitHub 在线安装 / 更新（推荐 · 公开仓免鉴权）
```bash
# 全局非交互安装或覆盖更新（不覆盖 ~/.config/vid2wechat/.env 与隔离 venv 缓存）
npx skills add sse33/vid2wechat-skill -g -y

# 仅安装到单个工具（避免覆盖本机其他工具目录，例如仅装 Claude Code）
npx skills add sse33/vid2wechat-skill -a claude-code -g -y
```
> **已知兼容与多工具版本说明**：
> - 使用 `-g -y` 全局安装时，`npx skills` 对 `PromptScript` 目标可能报安装错误，属第三方工具目录兼容问题，不影响 Claude Code、Codex、Antigravity、Cursor 的正常安装与使用；
> - 若使用 `-a claude-code -g -y` 仅更新单个工具，会把 `~/.claude/skills/vid2wechat` 写为独立拷贝，而 `~/.agents/skills/vid2wechat`（供 Codex 等其他工具使用）会停留在旧版。**日常升级建议优先执行不带 `-a` 的 `npx skills add sse33/vid2wechat-skill -g -y`，保证本机全部 AI 工具版本一致。**

### 方式 B：离线压缩包 / 本地文件夹一键安装
```bash
# 自动探测本机已安装的 AI 工具目录全部安装 + 自动创建 ~/.config/vid2wechat/.env + 运行自检
bash vid2wechat/scripts/install.sh

# 或显式指定单个工具（claude / codex / antigravity / cursor / all）
bash vid2wechat/scripts/install.sh --target claude
bash vid2wechat/scripts/install.sh --target codex
```

## 三、 前置环境与安全配置说明

1. **系统工具**：`ffmpeg`、`ffprobe`、`Python >= 3.10`（可选 `uv` 加速依赖初始化）、建议 `Node.js`（`yt-dlp` 由 `run.sh` 在隔离 `.venv` 中自动安装）。
2. **Gemini 账号（必填）**：
   - **首选（免 Key，一次登录同时覆盖分析与封面生图）**：参照官方页面 `https://antigravity.google/docs/getting-started` 安装 `agy` CLI，随后在终端运行一次 `agy` 完成 Google / Gemini 账号登录。
   - **备选（全平台/服务器通用）**：登录 Google AI Studio (`https://aistudio.google.com/apikey`) 获取 `GEMINI_API_KEY`，并**由你本人直接编辑 `~/.config/vid2wechat/.env` 填入**（或设为环境变量），切勿在聊天或命令行参数中明文粘贴密钥。
3. **非敏感偏好配置**（首次 `install.sh` 或 `doctor` 会自动创建 `~/.config/vid2wechat/.env`，权限 `600`）：
   ```bash
   # 无外网访问 YouTube 时切换为 B 站搜索源或配置代理
   bash <SKILL_DIR>/scripts/run.sh init-config --search-source bilibili
   # 或：bash <SKILL_DIR>/scripts/run.sh init-config --proxy "http://127.0.0.1:7890"

   # （可选）填写公众号 AppID 与作者署名（WECHAT_MP_APP_SECRET 请由你本人直接编辑 ~/.config/vid2wechat/.env 填入）
   bash <SKILL_DIR>/scripts/run.sh init-config --wechat-appid "wx..." --wechat-author "署名"
   ```
