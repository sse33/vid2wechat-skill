# Vid2WeChat Skill（视界成文）

跨工具便携 **Agent Skill**（支持 **Codex、Claude Code、Antigravity、Cursor**）：将长视频、播客、微信公众号图文或本地音视频一键转化为深度中文商业特稿 / 连载专栏，生成 100% 微信兼容内联 CSS HTML 排版台、原片关键帧混排、Gemini `1410×600` 无痕扩边封面，并可选自动推送至微信公众号草稿箱。

---

## 一键在线安装（推荐 · 非交互参数免卡住）

```bash
# 全局非交互安装或同步更新本机全部 AI 工具（推荐，不覆盖 ~/.config/vid2wechat/.env 与隔离 venv 缓存）
npx skills add sse33/vid2wechat-skill -g -y

# 仅安装/更新单个工具（注意：会把该工具目录写为独立拷贝，~/.agents/skills/ 下其他工具仍停留在旧版）
npx skills add sse33/vid2wechat-skill -a claude-code -g -y
```

> **已知说明**：
> - 使用 `-g -y` 全局安装时，`npx skills` 若在 `PromptScript` 目录报错属该工具兼容问题，不影响 Claude Code / Codex / Antigravity / Cursor 的正常安装与运行；
> - 日常升级推荐直接跑 `npx skills add sse33/vid2wechat-skill -g -y` 保持多工具版本同步，避免 `-a` 单工具更新导致不同工具版本不一致。

### 对话式安装话术（直接发给 Codex / Claude Code / Antigravity）

> 帮我从 `https://github.com/sse33/vid2wechat-skill` 在线安装 `vid2wechat` skill（执行 `npx skills add sse33/vid2wechat-skill -g -y`，如只想装到当前工具可加 `-a`），安装完成后运行它的 `doctor --check-network` 自检并告诉我当前环境状态。

---

## 核心特性与前置要求

1. **强依赖 Gemini 账号（必填）**：关键多模态音视频分析（`analyze`）与系列封面生成（`gen-cover`）使用 Gemini 模型。首选按官方文档（`https://antigravity.google/docs/getting-started`）安装登录 `agy` CLI（免 Key，一次登录全覆盖），备选由用户本人编辑 `~/.config/vid2wechat/.env` 填入 `GEMINI_API_KEY`。
2. **微信公众号 OpenAPI 完全可选**：配置 `WECHAT_MP_APP_ID` / `WECHAT_MP_APP_SECRET` 后自动启用草稿箱投递；未配置时流水线优雅止步于本地 HTML 预览排版台（`cases/<slug>/html/index.html`）与 `1410×600` 封面成品。
3. **搜索源默认 YouTube，支持自定义切换**：底层基于 `yt-dlp`，支持 YouTube 原生筛选 URL 透传；无外网环境可通过 `init-config` 配置代理 `YTDLP_PROXY`、切换 `SEARCH_SOURCE=bilibili`、接入自定义检索脚本或导入本地视频文件。
4. **全自动配置与隔离环境**：首次运行自动创建隔离 Python `.venv`（`~/.cache/vid2wechat-skill-venv`）与 `chmod 600` 全局配置模板（`~/.config/vid2wechat/.env`）。绝不读取浏览器 Cookie 数据库，也不通过命令行参数接收敏感密钥。

详细安装与使用规范见 [skills/vid2wechat/INSTALL.md](skills/vid2wechat/INSTALL.md) 与 [skills/vid2wechat/SKILL.md](skills/vid2wechat/SKILL.md)。
