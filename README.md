# PDF Bilingual Reader

> 一键将英文学术 PDF 论文转化为**期刊级排版、100% 离线单文件 HTML 双语精读页**的 AI Agent Skill。  
> *An Agent Skill that converts academic PDF papers into unified-style, offline single-file bilingual HTML readers.*

[![Offline HTML](https://img.shields.io/badge/Output-Single--File%20Offline%20HTML-8B1E1E)](#核心特性)
[![Agent Skill](https://img.shields.io/badge/Agent%20Skill-Claude%20Code%20%7C%20Antigravity%20%7C%20Codex-1E5670)](#安装与使用)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB)](#环境依赖)

---

## 为什么做这个 Skill？

用传统方式读英文论文或让大模型翻译 PDF，通常会遇到几个痛点：

- **Token 浪费、速度慢**：大模型反复复述整篇英文原文和几十条参考文献，长论文极易截断或超时。
- **版式错乱**：双栏 PDF 段落错行、页眉页脚和脚注混进正文、跨页表格被切碎、复杂公式变成乱码。
- **风格不统一**：每次生成的网页样式随机，难以长期沉淀为个人文献库。
- **依赖网络或插件**：外链字体/脚本导致离线打不开，不方便归档与分享。

**PDF Bilingual Reader** 通过 **Python 结构化抽取 + 轻量 ID 映射翻译 + 统一模板零拷贝渲染** 管线，彻底解决以上问题。

---

## 核心特性

### 1. 零原文复述高速管线（Zero-Echo Pipeline）
- `extract_pdf.py` 自动完成双栏/单栏重排、连字与 `(cid:0)` 负号修复、页脚/脚注剥离、跨栏断段合并与参考文献抽取，生成带唯一 ID 的 `skeleton.json` 与均衡翻译批次。
- 大模型**只输出轻量译文 JSON**（`{"p_001": "中文译文..."}`），严禁复述英文原文与参考文献，大幅节省 Token 并支持长论文分批并行翻译。

### 2. 严格的翻译与不翻译边界
| 论文元素 | 处理策略 |
| :--- | :--- |
| 论文标题 / 章节标题 | 保留英文原文 + 附中文译名 |
| 摘要 / 正文段落 / 列表项 | **逐段完整翻译**，紧跟对应英文段下方，不概括、不漏段 |
| 插图（Figure 图像与图注） | **不翻译**，高清裁切并以 `base64` 内嵌 |
| 表格（Table 标题、数据、表注） | **不翻译**，复杂回归表/多 Panel 表高清裁切防失真，简单表支持学术三线表 |
| 独立公式（Equation） | **不翻译**，统一 240 DPI 高清图片化内嵌，杜绝公式乱码 |
| 参考文献（References） | **不翻译**，自动悬挂缩进排版并保留 DOI / PDF 原生跳转链接 |

### 3. 期刊级排版与丰富交互（100% 离线单文件）
- **零外部依赖**：所有样式、脚本、图片全部内嵌于单个 `.html` 文件，双击即可离线阅读、归档或分享。
- **三套内置主题**：
  - **期刊典藏（`paper`，默认）**：米白纸刊底色 + 宋体译文 + 深红强调线
  - **纯白（`white`）**：清爽白底 + 淡灰译文块
  - **夜读（`dark`）**：深墨底色 + 暖金强调，适合夜间精读
- **内置阅读工具栏**：双语 / 仅英文 / 仅中文一键切换、字号 `A-`/`A+` 调节、左侧目录滚动联动、图表点击灯箱放大、支持打印 / 另存 PDF。

### 4. 自动质量校验
渲染完成后自动运行 `validate_html.py`，强制校验：
- 零外部资源请求（允许 DOI 外跳链接）与目录锚点完整
- 每个双语段落均包含非空英文与有效中文译文（无漏译/占位符）
- 图表、表格与参考文献内部绝不出现译文污染
- 所有内嵌 `base64` 图片合法非空

---

## 工作流一览

```mermaid
flowchart LR
    A["Academic PDF"] --> B["extract_pdf.py<br/>骨架 + 索引 + 坐标网格 + 翻译批次"]
    B --> C["视觉核对 & crop-batch<br/>高清裁切图/表/公式"]
    B --> D["LLM 分批翻译<br/>仅输出 {id: 译文} JSON"]
    C --> E["render_html.py<br/>套用统一模板零拷贝合并"]
    D --> E
    E --> F["validate_html.py<br/>自动校验"]
    F --> G["Single-File Bilingual HTML"]
```

---

## 安装与使用

### 环境依赖

需要 Python 3.10+ 及以下两个依赖包：

```bash
pip install pdfplumber pillow
```

### 安装为 Agent Skill

将本仓库克隆到你的 AI Agent 技能目录中即可自动识别（不同工具路径如下）：

```bash
# Claude Code
git clone https://github.com/Cian10/pdf-bilingual-reader.git ~/.claude/skills/pdf-bilingual-reader

# Antigravity / Gemini
git clone https://github.com/Cian10/pdf-bilingual-reader.git ~/.gemini/config/skills/pdf-bilingual-reader

# Codex
git clone https://github.com/Cian10/pdf-bilingual-reader.git ~/.codex/skills/pdf-bilingual-reader
```

### 触发方式

在对话中直接提供论文 PDF 路径（或上传 PDF 附件），使用自然语言触发：

- `帮我把 paper.pdf 转成双语阅读 HTML`
- `用 pdf-bilingual-reader 逐段翻译这篇论文并生成离线网页`
- `/pdf-bilingual-reader path/to/paper.pdf`

---

## 仓库结构

```text
pdf-bilingual-reader/
├── SKILL.md                   # Skill 主指令与 5 步执行规范
├── references/
│   ├── schema.md              # skeleton.json / patch.json / translations.json 数据协议
│   └── style-spec.md          # 统一 HTML 视觉与交互规范
├── resources/
│   └── template.html          # 离线单文件 HTML 模板（含 3 套主题与交互脚本）
└── scripts/
    ├── extract_pdf.py         # PDF 抽取、网格拼图生成、批量裁切工具
    ├── render_html.py         # 零拷贝合并渲染器
    └── validate_html.py       # 自动化质量校验器
```

---

## 自定义风格

所有视觉变量（底色、字体、译文竖线、强调色等）均集中在 [`resources/template.html`](./resources/template.html) 顶部的 CSS 变量中。只需修改该模板文件，即可让之后生成的所有双语文献统一生效。
