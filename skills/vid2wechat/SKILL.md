---
name: vid2wechat
description: >-
  Portable cross-tool pipeline (Codex / Claude Code / Antigravity / Cursor) that turns
  long-form videos, podcasts, WeChat articles, or local media into deeply researched
  Chinese feature articles or serialized columns with inline-CSS HTML preview,
  optional Gemini AI covers (1410x600), and optional WeChat Official Account draft delivery.
  Requires a Gemini account (local agy/gemini CLI or GEMINI_API_KEY) for multimodal media
  analysis and cover generation; defaults to YouTube search with pluggable fallback sources.
---

# Vid2WeChat（视界成文）— 跨工具便携内容生产流水线

本 Skill 将「多源视频提取 → Gemini 多模态深度拆解 → 中文商业特稿撰稿与关键帧混排 → 100% 内联 CSS HTML 预览排版台 →（可选）Gemini 系列封面创作 →（可选）微信公众号草稿箱投递」封装为独立自包含的跨工具流水线，可在 **Codex、Claude Code、Antigravity、Cursor** 等任意支持 Agent Skills 的 AI 工具中直接调用。

> **执行命令约定**：本 Skill 内置自举启动脚本 `scripts/run.sh`（首次运行自动初始化隔离 Python `.venv` 并安装 `yt-dlp`，无需污染宿主机环境）。下文用 `$SKILL_RUN` 代表本 Skill 目录下的 `<path-to-vid2wechat-skill>/scripts/run.sh`。所有选题产出默认写入用户当前工作目录的 `cases/<slug>/`（亦可通过 `--workdir <dir>` 指定）。

---

## 三项前置约束与兼容规则（开工前必检）

在执行任何选题任务前，**必须先运行环境自检**（若本机尚无任何 `.env` 配置文件，`doctor` 会自动创建 `~/.config/vid2wechat/.env` 模板并设 `600` 权限，无需用户手工建目录）：

```bash
bash "$SKILL_RUN" doctor --json
```

> **对话式自动写配置（免手改文件）**：当用户口头提供 Gemini Key、代理地址、搜索源偏好或可选的微信公众号 AppID/AppSecret 时，直接调用 `init-config` 安全落盘，无需让用户手动编辑隐藏文件：
> ```bash
> bash "$SKILL_RUN" init-config --gemini-key "..." --search-source bilibili --proxy "..."
> bash "$SKILL_RUN" init-config --wechat-appid "wx..." --wechat-secret "..." --wechat-author "署名"
> ```

根据返回的 JSON 严格执行以下三条契约：

1. **【强制要求】系统工具自动检测补装 + 必须具备可用 Gemini 账号**
   - **系统基础工具自动检测与补齐**：若 `doctor --json` 显示 `dependencies.ffmpeg` / `ffprobe` / `node` 为 `false`（或 `run.sh` 提示缺少 Python >= 3.10 / `uv`），**先向用户确认一次**，随后按当前操作系统自动安装缺失项并重跑 `doctor --json`：
     - macOS：`brew install ffmpeg node uv`（按实际缺失项安装）
     - Ubuntu / Debian：`sudo apt-get update && sudo apt-get install -y ffmpeg nodejs`（可选 `curl -LsSf https://astral.sh/uv/install.sh | sh`）
     - Windows：`winget install Gyan.FFmpeg OpenJS.NodeJS.LTS astral-sh.uv`
   - **Gemini 账号强约束（关键节点 `analyze` 与 `gen-cover` 必用）**：
     - 自动探测优先级：**本地 CLI 优先（`agy` → 已装 `gemini` CLI），未安装时回退 `GEMINI_API_KEY`**。
     - 若 `gemini.ready_for_analyze == false` 或 `gemini.ready_for_cover == false`，**立即停止主流程并引导用户二选一补齐**：
       1. **首选（免 Key，一次登录同时覆盖分析与封面生图）**：征得用户确认后自动安装 `agy` CLI：
          - macOS / Linux：`curl -fsSL https://antigravity.google/cli/install.sh | bash`
          - Windows (PowerShell)：`irm https://antigravity.google/cli/install.ps1 | iex`
          装完后**暂停提示用户在终端运行一次 `agy` 完成 Google / Gemini 账号浏览器登录**，登录完成后重跑 `doctor --json` 验证通过即可继续。
       2. **备选（不装 CLI / 服务器无浏览器环境）**：请用户到 Google AI Studio 获取 `GEMINI_API_KEY`，拿到后用 `init-config --gemini-key "<Key>"` 自动写入（同样全覆盖分析与封面生图）。
     - *(宿主特例：仅当当前运行环境本身就是 **Antigravity App** 且用户明确暂不想装 `agy` CLI 也不配 Key 时，经用户确认后可跳过无头 `analyze` / `gen-cover`，改用 Antigravity 宿主原生多模态读取 `raw/wx_audio.mp3` 写 `raw/analysis.md` 并调用内置 `image-generator` 生图接 `pad-cover` 扩边。)*
     - 详见 [references/config-guide.md](references/config-guide.md)。

2. **【可选流程】微信公众号 OpenAPI 投递（未配置则止步于 HTML 预览）**
   - 检查 `wechat_publish.enabled`：
     - **`false`（未配置公众号 API）**：**跳过 Step 5**！流水线在产出内联 CSS 单篇 HTML 与一站式「一键复制排版台」（`cases/<slug>/html/index.html`，附可选封面 PNG）后优雅收口，直接交付本地预览文件路径。**不要**强求用户填写微信密钥。
     - **`true`（已配置 `WECHAT_MP_APP_ID` + `WECHAT_MP_APP_SECRET`）**：将 Step 5 纳入标准流水线，执行 `publish-draft --verify-only` 校验并在成稿/封面就绪后自动上传正文插图图床、永久封面并推入草稿箱。

3. **【默认 YouTube · 原语透传 + 可自定义搜索源】公域视频检索**
   - 默认搜索源为 `SEARCH_SOURCE=youtube`，底层直接基于 `yt-dlp` 调用 YouTube 原生检索接口：
     - 普通关键词（`-q "关键词"`）默认走 `ytsearchN:`（按相关性排序）；
     - **原语透传（无需死板参数）**：`-q` 支持直接传入 **YouTube 原生带筛选参数的搜索 URL**（例如按今天/本周/上传时间过滤的 `https://www.youtube.com/results?search_query=...&sp=...`）、频道视频页或播放列表 URL，`search` 会自动附加 `--playlist-end` 并原样透传给 `yt-dlp` 完成去重、时长过滤与归档；
     - 遇到强时效问题（如「今天最新动态」），也可直接结合宿主工具的联网搜索锁定一手视频链接后直接进入 `extract --source-url <URL>`。
   - 当宿主机**无法访问 YouTube / Google** 时（`doctor --check-network` 不可达或 `search` 报错提示不可用）：**立即提示用户按需配置替代方案**（三选一，详见 [references/config-guide.md](references/config-guide.md)）：
     1. 配置代理：`YTDLP_PROXY=http://127.0.0.1:7890`；
     2. 切换国内或自定义搜索源：`SEARCH_SOURCE=bilibili`、`SEARCH_SOURCE=custom`（配 `SEARCH_SOURCE_PREFIX` 或 `SEARCH_CUSTOM_CMD`）；
     3. 跳过搜索，直接提供目标音视频 URL 或本地音视频文件（`extract --file <path>`）。

---

## 标准执行流程（SOP）

### Step 0：环境自检与（可选）公域音视频检索

```bash
# 1. 环境与能力自检（检查 Gemini / ffmpeg / yt-dlp / 搜索源 / 公众号可选状态）
bash "$SKILL_RUN" doctor --json

# 2. 若需检索长视频素材或溯源（默认 YouTube，可用 --source bilibili / custom 覆盖）
bash "$SKILL_RUN" search -q "关键词1" -q "关键词2" --long-form --output topics/search_notes.md
```

- **检索汇报铁律（防源头漂移 & 优先横屏原片）**：向用户展示 `search` 候选清单时，**必须保留原始视频条目（序号、标题、时长、频道、视频直链 URL）**供用户点选具体视频；优先选取完整横屏访谈/发布会/课程原片（避免默认挑 60 秒以内的 YouTube Shorts 竖屏切片，除非用户明确指定）；文字博文或官方公告仅可作为补充核对材料附注，**严禁把视频结果改写成纯文字新闻列表并丢弃视频链接**。

### Step 1：初始化选题与多源提取

> **视频主链路强约束（禁止静默降级）**：本 Skill 的核心流水线为 `extract（提取音视频）→ analyze（Gemini 多模态听写与拆解）→ extract-frames（原片抽帧）`。只要存在目标视频 URL（或可通过 `search` 命中一手视频），**必须完整执行 Step 1 与 Step 2.1，严禁静默跳过视频提取直接用网页文字成稿**。仅当全网确实无一手视频、只能走纯文字源时，须在【卡点 A】明确告知用户「本次将跳过视频提取与 Gemini 音视频分析，改为纯文字源」并获确认后再继续。

```bash
# 初始化工作目录下的 cases/<slug>/
bash "$SKILL_RUN" init-case <slug> \
  --url "<video_or_wechat_url>" \
  --prefix "<系列前缀>" \
  --theme tech_clean   # 可选内置主题：anthropic_warm / tech_clean（或工作区 themes/*.json）

# 模式 A：全量提取（适用于常规 15~60 分钟视频/播客/公众号图文）
bash "$SKILL_RUN" extract --case <slug> --mode full --prefer-small

# 模式 B：区间切片提取（适用于 2~12+ 小时超长大课，先零下载探测章节表）
bash "$SKILL_RUN" inspect-media --url "<public_video_url>"
bash "$SKILL_RUN" extract --case <slug> --source-url "<public_video_url>" --mode section --section "*00:00:00-00:45:00" --prefer-small

# 兜底通道：直接导入本地音视频文件（无需访问外网）
bash "$SKILL_RUN" extract --case <slug> --file "/path/to/local_video.mp4"
```

- 若输入的是**嵌套微信视频号卡片的公众号文章**，`extract` 会自动保存线索包至 `raw/clues/clues_summary.json`；此时通过 `search --case <slug> --long-form` 定位公域一手原片 URL，再执行 `extract --case <slug> --source-url "<first_hand_url>" --prefer-small`。

### Step 2：Gemini 多模态深度拆解与特稿撰稿

1. **调用 Gemini 执行多模态音视频听写与分析**（产出 `cases/<slug>/raw/analysis.md`）：
   ```bash
   bash "$SKILL_RUN" analyze --case <slug>
   ```
2. **【人工卡点 A：高保真大纲与选题确认（必停）】**：
   - **高保真继承 `raw/analysis.md` 骨架（严禁扁平化砍料）**：单篇覆盖 20 分钟以上长视频时，**必须完整沿用 `raw/analysis.md` 的全片章节脉络与第五节编排方案**（常规 3~5 个二级章节、3,500~5,500 字），**严禁抛弃原片前半段的认知框架、历史纵深与核心案例，擅自裁剪降维成泛化的 “1-2-3 实操清单”**。
   - 向用户汇报时必须明确列出：① 原片出处与总时长；② 建议拆分的期数（单篇或连载）与推荐主题（`anthropic_warm` / `tech_clean`）；③ 各章节小标题及拟保留的**原片核心概念/模型、标志性人物案例与反常识原话**；④ 对照 `analysis.md` 第四节拟抽取的原片核心图表/画面清单。
   - 等待用户确认后再动笔成稿。
3. **【正文配图规范：一手真实画面与图表优先，严禁自制文字卡片充数】与无损音频复听切片**：
   - **有视频源（存在 `raw/wx_video.mp4`）**：**默认必须执行 `extract-frames`** 抽取 **3~6 张**原片关键画面存入 `cases/<slug>/figures/`，并在正文对应章节用独立行 `![中文图注](figures/xxx.jpg)` 图文混排：
     - **图表优先原则**：抽帧时间戳**必须优先对齐 `raw/analysis.md` 第四节列出的视觉线索**，优先抽取原片里的真实数据图表、PPT、理论模型图与演示界面，避免全部截取主讲人纯口播大头照（保留原版英文画面配合中文图注与文字拆解即可）。
     ```bash
     # 按时间戳点穴抽帧至 cases/<slug>/figures/
     bash "$SKILL_RUN" extract-frames --case <slug> --timestamps "01:15=slide_arch,08:40" --label ep01
     # 或按场景/PPT 翻页自动检测
     bash "$SKILL_RUN" extract-frames --case <slug> --scene 0.35 --start 00:00 --end 15:00 --label ep01

     # 跨段合流时切出轻量 MP3 片段二次核对
     bash "$SKILL_RUN" slice-audio --case <slug> --start 17:20 --end 24:30 --label ep01
     ```
   - **纯图文新闻 / 纯音频播客（无 `raw/wx_video.mp4`）**：
     1. 优先用 `search` 查找该事件的真实采访/发布会视频，拉取后走 `extract-frames` 获取一手真实画面，或直接引用原文自带的真实官方配图/数据图；
     2. **严禁擅自用脚本/HTML/SVG/Pillow 拼凑中文纯文字信息卡片（如“原计划 → 调整后”文字框）充当正文插图**；
     3. 若确实不存在任何真实视频帧或官方原图，正文保持**宁缺毋滥（不强行塞假图）**，交付 Step 4 生成的 `1410×600` 封面图 + 排版正文，并在交付说明中如实告知用户（可按需由用户补图或单独要求 Gemini 生成概念插画）。
4. **撰写结构化 Markdown 成稿**（存入 `cases/<slug>/markdown/01_<标题>.md` ~ `0N_<标题>.md`）：
   - **动笔前必读 [references/writing-style.md](references/writing-style.md)**，严格遵守：
     - **「暗轴明文」零前台时间码**：读者可见的 Markdown 标题、正文、引语、图注中严禁出现 `MM:SS` 时间码；
     - **母语商业特稿文风与排版节奏**：拒绝字幕逐句直译、拒绝“用中文意译就是……”等元解释腔、拒绝普通词汇括号贴英文、数字金额自然中文化；**严禁凭空编造原片未提及的虚构日常案例贯穿全文或画上封面**；每节须保留 `**核心句加粗**`，全文须包含 `2~4` 处 `>` 锋芒原话引用块与结构化列表（严禁通篇均质纯文本墙），并保留 `analysis.md` 第三节的反常识观点与冲突感标题；
     - **图文混排**：使用独立行 `![中文图注](figures/xxx.jpg)` 插入原片关键帧（直接保留原版英文画面配合中文图注解读）；
     - **防长文截断**：撰写 >2,500 字长文时，按固定切点分两次写入（第 1 次写头部 + `## 一、`、`## 二、`；第 2 次追加 `## 三、` 至文末小结）。

### Step 3：编译内联 CSS HTML 预览与一键复制排版台

```bash
bash "$SKILL_RUN" render --case <slug>
```

- 产出文件：
  - 单篇内联样式预览页：`cases/<slug>/html/01_*.html`
  - 一站式「一键复制」排版台：`cases/<slug>/html/index.html`（零外部 CDN 依赖，浏览器打开即可点击复制到任意富文本/公众号编辑器）

### Step 4：【默认必做】Gemini 系列封面创作与 1410×600 无痕扩边

> 只要 `doctor` 返回 `gemini.ready_for_cover == true`，**无论是否配置公众号 OpenAPI，默认均应生成封面成品随 HTML 预览一并交付**（仅当用户明确要求跳过封面，或 `ready_for_cover == false` 时才跳过）。
> 动手前请查阅 [references/cover-guidelines.md](references/cover-guidelines.md)（严格串行逐张生图，遇 `429` 配额耗尽立即熔断不循环重试）。

```bash
# 1. 生成首期封面并自动镜像扩边至 1410x600（2.35:1 头条 + 中央 1:1 转发卡片安全区）
bash "$SKILL_RUN" gen-cover --case <slug> --ep 1

# 2. 【人工卡点 B：首期画风锚点确认】待用户确认首期风格后，逐张串行生成后续期数（自动锚定首期参考图）
bash "$SKILL_RUN" gen-cover --case <slug> --ep 2
```

- **收口分支**：如果 `doctor` 显示 `wechat_publish.enabled == false`，**流程在此完整收口**——向用户一并交付 `cases/<slug>/html/index.html` 排版预览与 `cases/<slug>/covers/*.png` 封面成品，直接跳过 Step 5。

### Step 5：（仅当配置了公众号 OpenAPI 时执行）草稿箱自动投递

> 仅在 `doctor` 返回 `wechat_publish.enabled == true` 时执行；若未配置则直接跳过本步。

```bash
# 1. 预检凭据与 IP 白名单
bash "$SKILL_RUN" publish-draft --verify-only

# 2. 自动上传正文插图至微信图床（带去重缓存）、上传永久封面并推入草稿箱
bash "$SKILL_RUN" publish-draft --case <slug> --ep 1

# 3. 查看选题全链路状态
bash "$SKILL_RUN" status --case <slug>
```
