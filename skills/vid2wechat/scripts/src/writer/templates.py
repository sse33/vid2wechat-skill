"""微信公众号单篇与连载文章 Markdown 标准模板及 AI 改写提示词。"""

from __future__ import annotations

ARTICLE_MARKDOWN_TEMPLATE = """# {series_prefix}（{cn_ep}）：{episode_subtitle}

> **备选标题 1**：{alt_title_1}
> **备选标题 2**：{alt_title_2}
> **公众号摘要（Digest）**：{digest}

---

*编者按：{editor_note}*

---

正文导语段落……

---

## 一、 第一小节标题（严禁携带 MM:SS 时间码）

正文内容（采用地道中文商业特稿叙事，严禁穿插 `00:00 - 03:20` 等时间码、严禁普通词汇括号夹注英文、严禁在句子中夹带 `figures/xxx.jpg` 文件名；支持**重点加粗**、单段式列表、引用块与独立行正文插图）：

![关键画面或 PPT 展示说明（不带图号与时间码，原版英文画面配合中文图注与正文解读即可）](figures/ep01_01m15s.jpg)

> “经母语化提炼的核心原话引用（保留说话人语气与锋芒，去除生硬翻译腔与括号英文原词）……”

---

### 【本期小结 & 下期预告】

本期核心观点收束……

**下一期预告 · 《{series_prefix}（{next_cn_ep}）：……》**：下期悬念钩子……
"""


def build_series_rewrite_prompt(
    series_prefix: str,
    total_episodes: int,
    source_desc: str,
) -> str:
    return (
        f"请将提供的音视频多模态内容（{source_desc}）深度拆解为 {total_episodes} 篇微信公众号连载文章。\n"
        f"1. 标题规范：每篇主标题统一以「{series_prefix}（一）~（{total_episodes}）：」作为前缀，并提供 2 个备选标题与 1 段公众号分享摘要（Digest，控制在 115 字以内）。\n"
        f"2. 结构规范：顶部含《编者按》交代连载背景与期数；正文分为 3~5 个二级标题（`## 一、 ...`），穿插关键画面/PPT 截图（独立行 `![中文图注](figures/xxx.jpg)`，直接使用原版英文帧配合中文文字解读即可，无需重绘汉化）与金句引用块（`>`）；底部包含 `### 【本期小结 & 下期预告】`（最后一期为全系列收官结语）。\n"
        f"3. 「暗轴明文」零时间码铁律（保障阅读与微信『听文章』TTS 体验）：时间轴仅在后台分析报告与抽帧定位时使用；面向读者的 Markdown 成稿（含小标题、正文、引语、图注）**严禁出现任何 `MM:SS` 或 `01:32 - 02:06` 时间点标记**，一律改用“对谈刚一开场”、“话锋一转”、“对话接近尾声”等自然中文叙事过渡。\n"
        f"4. 母语特稿化与去 AI 转译腔铁律：\n"
        f"   - 严禁顺着字幕逐句直译拼凑，必须吃透整段交锋逻辑后按中文深度商业特稿（如《晚点 LatePost》/《财新》风格）自然重述；\n"
        f"   - 严禁在普通口语、形容词、惯用语后加括号贴英文原词（如 `挺酷的（kind of cool）`、`大宗商品（commodity）`），仅保留必要的核心专有名词；\n"
        f"   - 金额、比例与季度统一采用自然中文表述（如“3.76 亿美元”、“2026 年第三季度”，禁止 `\\$3.76 亿`、`$0.4B`、`Q3'26`）；\n"
        f"   - 正文段落中严禁夹带 `（figures/xxx.jpg）` 等文件名，分点论述优先使用单段式列表（`- **核心观点**：展开阐述……`），避免裸 Markdown 表格或多行断行列表。\n"
        f"5. 信息增量：不仅覆盖页面既有节选，更要重点挖掘原片音视频中未公开的细节、神态语气与交锋潜台词。\n"
        f"6. 标准二段式防中断写入：撰写每篇 markdown/*.md 时，禁止在 thinking 中预写正文，固定分 2 次调用 write_file——第 1 次 Overwrite=True 写头部与『## 一、』『## 二、』，第 2 次 Append=True 追加『## 三、』至文末小结。"
    )


def build_cover_design_prompt(
    series_prefix: str,
    ep_idx: int,
    subtitle_cn: str,
    visual_metaphor: str,
    bg_hex: str = "#F7F0E2",
    accent_hex: str = "#C96442",
) -> str:
    """构建 AI 介入点 ②（封面视觉策划与生成）的标准生图 Prompt，确保系列专栏视觉一致性与微信双尺寸裁切安全。"""
    return (
        f"Editorial illustration in warm minimalist hand-drawn ink and watercolor style on ONE single uniform seamless matte background ({bg_hex}) from edge to edge. "
        f"CRITICAL BACKGROUND RULE: Do NOT draw any inner square card, box, frame, border, drop shadow, or lighter/darker tint behind the center area — the background color and subtle paper grain MUST remain 100% uniform and continuous across the entire canvas. "
        f"COMPOSITION SAFE-ZONE (invisible layout boundary only): Keep all badges, typography, and illustration elements centered within the middle 42% of the canvas width, "
        f"leaving >28% empty uniform {bg_hex} background on both left and right sides for seamless 2.35:1 banner padding: "
        f"1) Top center: a small rounded pill badge in {accent_hex} with crisp white sans-serif text '{series_prefix.upper()} | 第 {ep_idx:02d} 期'. "
        f"2) Directly below the pill badge: bold ink-black Chinese serif title '{subtitle_cn}' (9-11 pure Chinese characters, balanced kerning). "
        f"3) Below the title in the center: {visual_metaphor}. "
        f"Clean editorial aesthetic, no frames, no cards, no borders, no clutter outside the central composition."
    )
