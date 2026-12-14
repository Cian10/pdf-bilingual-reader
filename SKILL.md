---
name: pdf-bilingual-reader
description: >-
  Convert academic PDF papers into a unified-style, offline single-file HTML
  bilingual reader with paragraph-by-paragraph Chinese translations immediately
  following each original paragraph, while keeping figures, tables, equations,
  and references untranslated. Use this skill whenever the user asks to convert
  a PDF paper or document into an HTML reader, translate a PDF paper paragraph
  by paragraph into HTML, or produce a bilingual reading page ("PDF转HTML",
  "文献转HTML", "双语阅读", "逐段翻译PDF", "论文双语网页", "bilingual HTML reader",
  "PDF to bilingual HTML").
---

# PDF Bilingual Reader — 学术文献 PDF 转统一风格双语 HTML（高速零复述管线）

将 PDF 格式学术文献转化为**风格统一、双击即可离线打开的单文件 HTML 双语精读页**：每段原文下方紧跟对应中文译文，图表、表格、公式与参考文献完整保留原文不翻译。

## 核心铁律

1. **统一风格唯一来源**：所有 HTML 必须由 [scripts/render_html.py](./scripts/render_html.py) 套用 [resources/template.html](./resources/template.html) 生成。**严禁**手写独立 HTML/CSS；视觉规范见 [references/style-spec.md](./references/style-spec.md)。
2. **零原文复述（速度核心）**：英文正文段落与参考文献由 [scripts/extract_pdf.py](./scripts/extract_pdf.py) 直接生成带 ID 的 `skeleton.json`。**严禁**让模型重新复述英文原文或参考文献——模型只产出轻量的 ID 映射译文 JSON（`{"p_001": "中文译文..."}`）及少量结构补丁，由渲染器按 ID 合并。
3. **逐段完整 + 不翻译边界（强制）**：
   - 摘要、正文段落与列表项必须逐段完整翻译，严禁概括替代或漏段。
   - **严禁翻译**：插图（Figure 图像与英文 Figure Caption）、表格（Table 标题/表头/数据/表注）、独立公式（Equation）、全部参考文献（References）。
4. **100% 离线单文件（保留 DOI 超链接）**：禁止加载外部资源（外链脚本、样式、字体或图片），所有插图自动转为 `base64` 内嵌；**允许并保留**正文/题头/参考文献中的可点击超链接（如 `<a href="https://doi.org/...">` 或 PDF 原有的文献跳转链接），不影响离线打开。
5. **低消耗与回合预算铁律（跨 Agent 强制，防 Token 与耗时爆炸）**：
   - **全文看图总数 ≤ 2 次**：只看 `floats_overview.png`（核对坐标）和 `figures_preview.png`（验收）；**严禁**逐页打开 `page_XX.png` 撑爆上下文。
   - **严禁多余探测脚本与翻读渲染器源码**：
     - **严禁**手写 `pdfplumber` 脚本反复探测坐标——直接基于自动生成的 `crop_spec_draft.json` + `floats_overview.png` 一次定稿 `crop_spec.json`。
     - **严禁**读取/grep `scripts/render_html.py` 或 `resources/template.html` 源码——`patch.json` 字段与路径规则已在 [references/schema.md](./references/schema.md) 写明（`image_path` 相对 `skeleton.json` 所在目录解析，如 `figures/fig_1.png`）。
     - **严禁**分页打印 `skeleton.json` 或回读 PDF 首页——主代理只读 1 次 `skeleton_index.txt`（已含首页作者/单位/关键词原文、每段 `[refs: ...]` 引用提示与 `[SHORT]` 标记）即可一次性写出 `patch.json` 与术语表。
     - 读翻译批次直接读折行版 `batches/batch_XX.md`，**严禁**用 `jq .[0]`/`jq .[1]` 逐项查询或触发 `rtk recall` 循环。
   - **子代理并发上限 ≤ 3 且严禁空转**：优先用原生文件读取工具或一次完整读出（设置足够 `max_output_tokens`），每个翻译子代理必须在 **2–3 个回合内结束**（读 `batch_XX.md` → 写 `translations_XX.json` → 校验 JSON 合法性即退出）。
6. **独立公式一律图片化（强制）**：论文中所有独立编号公式（含分式、根号、求和、多行回归方程等）必须与图表一起通过 `crop-batch`（`dpi: 240`）裁切为高清 PNG，并在 `patch.json` 中使用 `{"type": "equation", "image_path": "figures/eq_1.png", "number": "(1)"}` 内嵌（同时把 `skeleton.json` 中对应被切碎的公式乱码段落 ID 加入 `drop_ids`），严禁将复杂公式降级为纯文本。

---

## 高速执行流程（5 步）

### Step 1：一键抽取骨架、网格拼图、索引与翻译批次

定位本 Skill 目录（下文记为 `<SKILL_DIR>`）。若用户通过聊天附件直接上传 PDF 而未提供路径，先检查当前会话 artifact 目录下的 `.user_uploaded/` 寻找原 PDF 文件。随后运行：

```bash
python3 <SKILL_DIR>/scripts/extract_pdf.py extract "<input.pdf>" \
  --out "<workdir>" --batch-chars 24000
```

脚本一次自动产出：
- `<workdir>/skeleton.json`：已自动修复 `(cid:0)` 负号与连字、**剥离页底/栏底脚注与表格 `Note:` 表注**、合并多行标题与跨栏/跨页断段，生成唯一 ID 章节/段落与带 PDF 超链接的 `references` 数组（LLM 无需触碰参考文献）。
- `<workdir>/skeleton_index.txt`：约 10–16KB 的全篇结构索引（含**第 1 页完整作者/单位/关键词原文**、每段正文 `[refs: Table/Fig/Eq]` 引用提示、`[SHORT]` 标记与图注/公式列表）——**主代理只读这一份文件即可定位全部 `meta_patch` / `drop_ids` / `merge_into` / `after_id`**，严禁多次脚本翻 `skeleton.json` 或 PDF 首页。
- `<workdir>/floats_overview.png`：将所有含图/表/独立公式/横向页自动叠加 **0.1 归一化坐标网格** 合成的 **1 张总览拼图**（无需 `--render-pages`）。
- `<workdir>/crop_spec_draft.json`：基于几何线与公式位置自动生成的初始裁切草案（含图/表/公式）。
- `<workdir>/batches/batch_01.md`（及 `.json`）：按 ~24,000 字符均衡切分并自动 100 列折行的待译批次（20 页论文仅 3–5 批，规避单行 JSON 被截断或折叠）。

### Step 2：1 次看图微调草案 + 批量裁切图表与公式 + 1 次拼图验收

1. **1 次读图 + 读草案**：读取 `<workdir>/floats_overview.png` 与 `<workdir>/crop_spec_draft.json`，对照图上 0.1 红色标尺微调草案中图、表、**独立公式**（`dpi: 240`）的 `[x0, y0, x1, y1]`（若跨页续表则合并为 `parts`），直接写出 `<workdir>/crop_spec.json`。**严禁另写 `pdfplumber` 脚本探测坐标，严禁逐页查看单页图片**。
2. 运行批量裁切：

```bash
python3 <SKILL_DIR>/scripts/extract_pdf.py crop-batch "<input.pdf>" \
  --spec "<workdir>/crop_spec.json" \
  --out-dir "<workdir>/figures"
```

3. **1 次验收**：仅用 **1 次读图**检查 `<workdir>/figures_preview.png`，确认全部图、表、公式无截断、无多余正文；如个别偏差，仅微调该条坐标重跑一次。
   - 表格与公式策略：宽幅/多 Panel/回归表与**全部独立公式**一律用 `crop-batch` 高清裁切内嵌（支持点击灯箱放大），保证 100% 数值与排版零失真；纯文字简单定义表可用结构化 HTML 三线表。

### Step 3：少批高速翻译（仅输出译文 JSON，零原文复述）

先基于 `<workdir>/skeleton_index.txt`（及 `batch_01.md` 开头）确定 **5–10 个高频核心术语译法**，再按批次数量执行：

- **短/中篇（`batches/` ≤ 2 批）**：主 Agent 直接顺序读取 `batch_01.md`（及 `batch_02.md`），直接写出 `<workdir>/translations_01.json`…，**无需启动子代理**（省去子代理冷启动上下文开销）。
- **长篇（`batches/` ≥ 3 批）**：并行启动子代理，**严格控制同时运行 ≤ 3 个**（超出则分两波或由主 Agent 顺手译 1 批，避免触发并发上限与限流）。给每个子代理的 Prompt 必须包含：
  1. 对应 `batch_XX.md` 路径与输出路径 `<workdir>/translations_XX.json`；
  2. 统一术语表；
  3. **硬性回合约束**：`一次读取完整 batch_XX.md（优先用文件读取工具；若用 shell 必须一次读完，禁止 jq 逐条读取、禁止分段试探）→ 直接一次性写出纯译文 JSON {"p_001": "..."}（严禁复述英文原文）→ 用 python3 -m json.tool 验完即结束。`

同时，主 Agent 依据 `<workdir>/skeleton_index.txt` 一次性写出 `<workdir>/patch.json`（无需重写英文正文，无需重洗 `skeleton.json`）：
- `meta_patch`：补齐期刊、年份、DOI（若脚本未自动嗅探到）、作者单位、关键词。
- `drop_ids` / `merge_into`：清理索引中标出 `[SHORT]` 的残片或合并跨页断段。
- `insert_blocks`：在对应段落 ID 后插入 `figure`、`table`、`equation` 块。

**翻译准则**：
- 忠实准确，不删减实验条件、限定词、数值与文献引用标记（如 `[12]`、`(Smith et al., 2020)`）。
- 拆解英文长难句使中文学术表达自然流畅；核心术语全文统一，模型名与指标缩写（如 Transformer、PEG、WACC、CAPM）保留英文。

### Step 4：零拷贝合并渲染与自动校验

所有批次译文完成后，一键合并 `skeleton.json` + `patch.json` + 全部 `translations_*.json` 渲染为单文件 HTML 并自动校验：

```bash
python3 <SKILL_DIR>/scripts/render_html.py "<workdir>/skeleton.json" \
  --translations "<workdir>/patch.json" "<workdir>/translations_01.json" ... \
  --out "<output_dir>/<slug>-bilingual.html"
```

内置 [scripts/validate_html.py](./scripts/validate_html.py) 自动校验：
- 零外部资源加载（100% 离线打开，允许 DOI/文献 `<a href>` 点击跳转）与目录锚点完整性
- 每个 `.para-pair` 均含非空英文原文与有效中文译文（无遗漏/占位符）
- 图表、表格与参考文献内部严禁出现 `.para-zh`
- 所有图片均为合法非空 `base64`

若校验报错，按提示修正对应 `translations_XX.json` 或 `patch.json` 后重跑，直到输出 `VALIDATED PASS`。

### Step 5：交付结果

- 给出生成 HTML 文件的可点击路径链接。
- 用 2–3 行汇报：解析页数、双语段落数、图表/表格数、参考文献条数及离线交互能力。

---

## 风格自定义

本 Skill 全部视觉样式集中在 [resources/template.html](./resources/template.html) 顶部 CSS 变量中。如需全量修改后续文献的配色、字体或译文块样式，只编辑该模板即可统一生效。
