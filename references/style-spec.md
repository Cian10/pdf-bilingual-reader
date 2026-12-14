# 统一 HTML 风格规范（Academic Reader Style Spec）

所有通过本 Skill 生成的双语文献 HTML 必须经由 [template.html](../resources/template.html) 与 [render_html.py](../scripts/render_html.py) 生成，**禁止**手写独立 CSS 覆盖视觉体系。

如需全局调整风格，只修改 `resources/template.html` 中的 CSS 变量即可对所有后续文献统一生效。

## 1. 视觉基调与配色

提供三套内置主题，默认 **期刊典藏（`paper`）**：仿纸刊排版，中文宋体、小型大写章节标题配深红短线、摘要/图表/表格用上下细线代替卡片、译文仅留 1px 细竖线无底色。**夜读（`dark`）**：深墨底 + 暖金强调，译文底色渐隐，中文用黑体。

| Token | 典藏（默认） | 纯白（`white`） | 夜读（`dark`） | 用途 |
| :--- | :--- | :--- | :--- | :--- |
| `--bg` | `#FDFCF9` | `#FFFFFF` | `#16181D` | 页面底色 |
| `--surface` | `#FFFFFF` | `#FFFFFF` | `#1E2128` | 卡片底色 |
| `--zh-bg` | `transparent` | `#F6F8FA` | 暖金渐隐 | 中文译文块背景 |
| `--zh-border` | `#C9B8A8`（1px） | `#1E5670`（3px） | `#E0B872`（2px） | 中文译文块左竖线 |
| `--ink` | `#1A1A1A` | `#181A1F` | `#D9D4C7` | 英文正文主字色 |
| `--ink-zh` | `#3D3D3D` | `#262A30` | `#BFC6CF` | 中文译文字色 |
| `--accent` | `#8B1E1E` | `#1E5670` | `#E0B872` | 目录高亮、进度条、强调色 |
| `--font-zh-read` | 宋体 | 宋体 | 黑体 | 译文与中文标题字体 |

## 2. 字体与排版层级

- **英文原文（`.para-en`, `h1`, `.sec-heading`）**：学术衬线体（Charter / Iowan Old Style / Georgia / Times New Roman），正文 `1rem`（基准 `16.5px`），行高 `1.72`，两端对齐。
- **中文译文（`.para-zh`）**：字体取 `--font-zh-read`（典藏/纯白为宋体 Songti SC / 思源宋体，夜读为黑体），字号 `0.935rem`，行高 `1.82`，紧贴对应英文段下方，左竖线宽度、底色与内边距由主题变量 `--zh-border-w` / `--zh-bg` / `--zh-pad` 控制。
- **主阅读区宽度**：`max-width: 760px`，单行约 75–90 英文字符 / 36–42 中文字符，避免宽屏过长导致串行。

## 3. 翻译与不翻译边界

| 元素 | 是否翻译 | 渲染组件 |
| :--- | :--- | :--- |
| 论文标题 | 保留英文 + 附中文副标题 | `h1.paper-title-en` + `.paper-title-zh` |
| 摘要、正文段落、列表项 | **必须逐段翻译** | `.para-pair`（`.para-en` + `.para-zh`） |
| 一级/二级章节标题 | 保留英文 + 附中文译名 | `.sec-heading` / `h3.sub-heading` |
| 图表（Figure 图片与图注） | **不翻译** | `figure.paper-figure`（base64 图片 + 原文 `figcaption`） |
| 表格（Table 标题、表头、数据、表注） | **不翻译** | `.table-card` + `table.academic-table`（学术三线表） |
| 独立公式 | **不翻译** | `.equation-block` |
| 参考文献（References） | **不翻译** | `section.references-section` + `.ref-list`（悬挂缩进） |

## 4. 离线与交互要求

- **100% 离线单文件（保留 DOI 超链接）**：严禁任何 `http://` 或 `https://` 外部资源加载（脚本、样式、字体或图片），所有提取的图均以 `data:image/png;base64,...` 内嵌；题头 DOI 与参考文献中的明文 DOI/URL 及 PDF 原生超链接渲染为可点击 `<a href="..." target="_blank">` 外跳链接，不阻塞离线打开。
- **内置交互**：双语 / 仅英文 / 仅中文切换、典藏 / 纯白 / 夜读切换、字号 `A-`/`A+`、滚动目录联动、图片点击灯箱放大、打印 / 另存 PDF 样式。
