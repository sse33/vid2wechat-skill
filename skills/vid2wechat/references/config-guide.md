# Vid2WeChat 环境与三项核心配置指南

配置文件可放在以下任一位置（优先级从高到低）：
1. 进程环境变量（`export ...`）
2. 当前选题工作目录 `./.env`
3. 全局用户配置 `~/.config/vid2wechat/.env`（**推荐，安装脚本或首次运行 `doctor` 会自动创建并设为 `chmod 600`**，一次配置全项目通用）

支持一键命令行/对话式写入配置（无需手动编辑文件）：
```bash
# 自动创建配置目录与模板（已有文件不会覆盖）
bash "<SKILL_DIR>/scripts/run.sh" init-config

# 按需写入指定字段（如 Gemini Key、切换国内搜索源、代理、可选公众号凭据）
bash "<SKILL_DIR>/scripts/run.sh" init-config --gemini-key "AIzaSy..." --search-source bilibili
bash "<SKILL_DIR>/scripts/run.sh" init-config --wechat-appid "wx..." --wechat-secret "..." --wechat-author "署名"
```

配置完成后，运行自检确认：
```bash
bash "<SKILL_DIR>/scripts/run.sh" doctor --check-network
```

---

## 一、必填：Gemini 账号认证（首选 `agy` CLI，备选 `GEMINI_API_KEY`）

本流水线的 **多模态音视频分析（`analyze`）** 与 **AI 封面创作（`gen-cover`）** 依赖 Gemini 模型。默认策略 `GEMINI_BACKEND=auto` 按 **`agy` CLI →（静默兼容已装 `gemini` CLI）→ `GEMINI_API_KEY`** 顺序自动探测：

### 方式 A：安装并登录 `agy` CLI（首选 · 免 API Key，一站覆盖分析与封面生图）
1. 一行安装：
   - **macOS / Linux**：
     ```bash
     curl -fsSL https://antigravity.google/cli/install.sh | bash
     ```
   - **Windows (PowerShell)**：
     ```powershell
     irm https://antigravity.google/cli/install.ps1 | iex
     ```
2. 终端执行一次 `agy`，按提示完成 Google / Gemini 账号浏览器登录，验证 `agy --version` 即可。

### 方式 B：使用 `GEMINI_API_KEY`（备选 · 无桌面登录 / 服务器 / 不装 CLI 时推荐）
1. 使用你的 Gemini 账号登录 [Google AI Studio](https://aistudio.google.com/apikey) 创建 API Key；
2. 通过 `init-config --gemini-key "AIzaSy..."` 自动写入 `~/.config/vid2wechat/.env`（或手写如下配置）：
   ```dotenv
   GEMINI_API_KEY=AIzaSy...
   # 如需强制走 API 模式：
   # GEMINI_BACKEND=api
   # 如国内环境访问 Google API 需代理：
   # GEMINI_PROXY=http://127.0.0.1:7890
   ```
   引擎采用纯 Python 标准库直连 Gemini Files API 与 `generateContent`（同时覆盖多模态音视频上传与原生封面生图），无需安装额外 SDK。

> *(注：若本机此前已安装 Google 官方 `gemini` CLI，引擎可自动复用其执行 `analyze`，但封面生图仍需安装 `agy` CLI 或补充 `GEMINI_API_KEY`；若直接在 Antigravity 桌面 App 内使用且暂不装 `agy` CLI / 不配 Key，亦可由宿主原生多模态能力与内置 `image-generator` 接管。)*

---

## 二、搜索源配置（默认 YouTube，无外网时按需自定义）

默认搜索源为 `SEARCH_SOURCE=youtube`。若你的网络环境无法直连 YouTube / Google，请任选以下一种方式：

### 选项 1：配置网络代理继续使用 YouTube
```dotenv
SEARCH_SOURCE=youtube
YTDLP_PROXY=http://127.0.0.1:7890
```

### 选项 2：切换为国内可直连的 B 站搜索源
```dotenv
SEARCH_SOURCE=bilibili
```
或在单次命令临时覆盖：`search --source bilibili -q "关键词" --long-form`。

### 选项 3：接入任意自定义搜索源（`SEARCH_SOURCE=custom`）
- **子方式 3a（自定义 yt-dlp 搜索前缀）**：
  ```dotenv
  SEARCH_SOURCE=custom
  SEARCH_SOURCE_PREFIX=scsearch
  ```
- **子方式 3b（自定义外部脚本 / 第三方搜索 API，如 Tavily、SearXNG、博查、自建索引）**：
  ```dotenv
  SEARCH_SOURCE=custom
  SEARCH_CUSTOM_CMD=python3 /abs/path/to/my_search.py --q {query} --limit {limit}
  ```
  命令会收到 `{query}`（已 shell 转义）、`{limit}` 以及环境变量 `VID2WECHAT_SEARCH_QUERY` / `VID2WECHAT_SEARCH_LIMIT`，只需向 `stdout` 输出标准 JSON 数组（或 `{"results": [...]}`），每条对象字段如下：
  ```json
  [
    {
      "id": "unique_id",
      "title": "视频或播客标题",
      "url": "https://example.com/video/123",
      "duration": 2700,
      "channel": "频道名",
      "upload_date": "20261201",
      "description": "可选简介"
    }
  ]
  ```

### 选项 4：跳过在线检索（直链 / 本地文件模式）
设置 `SEARCH_SOURCE=direct`，直接向 `extract` 传入 `--source-url <URL>`（支持 B 站、小宇宙、微信图文等 `yt-dlp` 支持的任意站点）或 `--file /path/to/local.mp4`。

---

## 三、可选：微信公众号 OpenAPI 配置

**不配置完全不影响主流程**——流水线会自动止步于 `cases/<slug>/html/index.html` 一键复制排版台，打开浏览器即可点击复制并粘贴到公众号或任意富文本平台。

若你已开通微信公众号开发接口并希望自动推送至草稿箱：
1. 登录 [微信开发者平台](https://developers.weixin.qq.com/platform/) → `我的业务 → 公众号 → 基础信息`，获取 `AppID` 与 `AppSecret`；
2. 将当前本机国内直连出口 IPv4（可通过 `curl --noproxy '*' -4 cip.cc` 查询）添加到「API IP 白名单」；
3. 在 `~/.config/vid2wechat/.env` 或项目 `.env` 中填入：
   ```dotenv
   WECHAT_MP_APP_ID=wx...
   WECHAT_MP_APP_SECRET=...
   WECHAT_DEFAULT_AUTHOR=你的署名
   ```
4. 执行 `bash "<SKILL_DIR>/scripts/run.sh" publish-draft --verify-only` 验证连通性即可。
