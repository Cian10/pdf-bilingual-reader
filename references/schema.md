# 数据结构规范（Skeleton、Translations Patch 与 Crop Spec）

本 Skill 支持两种渲染模式：
1. **高速零复述模式（推荐）**：`render_html.py skeleton.json --translations patch.json translations_01.json ... --out out.html`
2. **单文件直出模式（兼容）**：`render_html.py paper.json --out out.html`

---

## 1. `skeleton.json` 与配套产物（由 `extract_pdf.py extract` 自动生成）

运行 `extract_pdf.py extract <pdf> --out <workdir>`（默认 `--batch-chars 24000`）一次产出：
- `skeleton.json`：结构与完整 `paper.json` 一致，已清理 `(cid:0)` 与表格区脏段，每个待译段落自带唯一 `id`（如 `p_001`），`references` 含原 PDF 超链接（LLM 无需触碰）。
- `skeleton_index.txt`：全篇精简目录、第 1 页完整元信息原文、段落 `[refs: ...]` 引用提示与首行索引（约 10–16KB），供主代理一次读完以定位 `meta_patch`/`drop_ids`/`merge_into`/`after_id`。
- `floats_overview.png`：所有含图/表/独立公式/横向页叠加 0.1 归一化标尺网格的单张拼图，供 1 次看图核对全部裁切 `bbox`。
- `crop_spec_draft.json`：自动生成的图/表/公式初始裁切草案，核对后保存为 `crop_spec.json` 即可。
- `batches/batch_XX.md`（及 `.json`）：100 列软折行的 Markdown 待译批次，防止单行 JSON 触发 shell 截断或折叠。

```json
{
  "meta": {
    "title_en": "Paper Title",
    "title_zh": "",
    "authors": ["Author A", "Author B"],
    "affiliations": "",
    "venue": "",
    "year": "",
    "doi": "",
    "keywords": [],
    "source_pdf": "paper.pdf"
  },
  "abstract": [
    { "id": "p_001", "en": "Original abstract...", "zh": "" }
  ],
  "sections": [
    {
      "id": "sec-1",
      "title_en": "1. Introduction",
      "title_zh": "",
      "level": 2,
      "blocks": [
        { "type": "paragraph", "id": "p_002", "page": 1, "en": "Original text...", "zh": "" }
      ]
    }
  ],
  "references": [
    "Aboody, D., Lev, B., 2000. Information asymmetry... https://doi.org/10.xxxx/...",
    { "text": "Dhaliwal, D.S., et al., 2011. Voluntary nonfinancial disclosure...", "url": "https://doi.org/10.xxxx/..." }
  ]
}
```

---

## 2. 轻量译文文件 `translations_XX.json`（LLM / 子代理产出）

只写 `id -> 中文译文` 键值映射，**禁止复述英文原文**：

```json
{
  "title_zh": "中文标题译名",
  "sec-1": "1. 引言",
  "p_001": "摘要中文译文……",
  "p_002": "正文第一段中文译文……"
}
```

---

## 3. 结构补丁 `patch.json`（可选，可与译文一起传给 `--translations`）

用于在不重写英文正文的前提下补齐元信息、修正切段、插入图表/表格/公式：

```json
{
  "meta_patch": {
    "venue": "Research Policy 56 (2027) 105661",
    "year": "2027",
    "doi": "10.1016/j.respol.2026.105661",
    "affiliations": "University A; University B",
    "keywords": ["Keyword 1", "Keyword 2"]
  },
  "drop_ids": ["p_042"],
  "merge_into": {
    "p_018": "p_017"
  },
  "insert_blocks": [
    {
      "after_id": "p_012",
      "block": {
        "type": "figure",
        "label": "Fig. 1.",
        "caption": "Original English figure caption (untranslated).",
        "image_path": "figures/fig_1.png"
      }
    },
    {
      "after_id": "p_025",
      "block": {
        "type": "table",
        "label": "Table 2",
        "caption": "Original English table caption (untranslated).",
        "image_path": "figures/table_2.png",
        "notes": "Original English table notes."
      }
    },
    {
      "after_id": "p_030",
      "block": {
        "type": "equation",
        "image_path": "figures/eq_1.png",
        "number": "(1)"
      }
    }
  ]
}
```

- **路径基准规则（无需翻源码）**：所有 `figure` / `table` / `equation` 中的相对 `image_path`（如 `"figures/fig_1.png"`）一律相对于传入 `render_html.py` 的 `skeleton.json` 所在目录解析，自动转为 `base64` 内嵌；支持多个 `insert_blocks` 共享同一个 `after_id`（按数组顺序依次插入）。
- `meta_patch`：直接 `dict.update()` 合并进 `skeleton.meta`，支持 `venue`、`year`、`doi`、`authors`（数组或字符串）、`affiliations`、`keywords`、`title_en`、`title_zh`。
- `drop_ids`：删除误切出的噪声段落、公式残片或空节 ID。
- `merge_into`：`{"源段落ID": "目标段落ID"}`，将源段落的英文文本自动拼到目标段落末尾并移除源段落。
- `insert_blocks`：在指定段落 ID（或章节 `sec-X` 开头）之后插入 `figure` / `table` / `equation` / `list` 块。

---

## 4. 批量裁切清单 `crop_spec.json`（供 `extract_pdf.py crop-batch` 使用）

```json
[
  {
    "name": "fig_1.png",
    "page": 5,
    "bbox": [0.095, 0.292, 0.905, 0.629],
    "normalized": true,
    "dpi": 220
  },
  {
    "name": "table_2_panel_b.png",
    "normalized": true,
    "dpi": 200,
    "parts": [
      { "page": 8, "bbox": [0.055, 0.092, 0.945, 0.112] },
      { "page": 8, "bbox": [0.055, 0.545, 0.945, 0.916] },
      { "page": 9, "bbox": [0.055, 0.099, 0.945, 0.172] }
    ]
  }
]
```

---

## 5. `blocks` 支持的类型与内联标签白名单

- `paragraph`：`{"type": "paragraph", "id": "...", "en": "...", "zh": "..."}`
- `list`：`{"type": "list", "ordered": false, "items": [{"en": "...", "zh": "..."}]}`
- `figure`（不翻译）：`{"type": "figure", "label": "...", "caption": "...", "image_path": "..."}`
- `table`（不翻译）：支持结构化 `headers` + `rows`（渲染学术三线表）或复杂表 `image_path`，可选 `notes`。
- `equation`（不翻译）：**推荐图片模式** `{"type": "equation", "image_path": "figures/eq_1.png", "number": "(1)"}`（高清 base64 内嵌 + 点击放大，若截图已含右侧编号可省略 `number`）；极简纯文本兼容 `{"type": "equation", "text": "...", "number": "(1)"}`。

文本字段默认自动 HTML 转义，仅保留白名单内联标签：`<em>`, `<i>`, `<strong>`, `<b>`, `<sup>`, `<sub>`, `<code>`, `<br>`。
