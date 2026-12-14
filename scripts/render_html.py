#!/usr/bin/env python3
"""Render a structured paper.json (or skeleton.json + ID-based translation JSONs)
into a unified offline single-file HTML reader.

Usage:
  # Direct full JSON mode (backwards-compatible):
  python3 render_html.py paper.json --out paper-bilingual.html

  # Fast zero-copy mode (skeleton.json + one or more lightweight translation/patch JSONs):
  python3 render_html.py skeleton.json --translations tr_01.json tr_02.json --out paper-bilingual.html
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import mimetypes
import re
import sys
from pathlib import Path
from typing import Any

from validate_html import validate_html_file


ALLOWED_INLINE_TAGS = {"em", "i", "strong", "b", "sup", "sub", "code", "br"}
TAG_TOKEN_RE = re.compile(r"<(/?)([a-zA-Z0-9]+)(\s*/?)>")
URL_OR_DOI_RE = re.compile(
    r"(?P<url>https?://[^\s<>\"']+)|(?P<doi>\bdoi\s*:\s*10\.\d{4,9}/[^\s<>\"']+)",
    re.IGNORECASE,
)


def _trim_trailing_punct(token: str) -> tuple[str, str]:
    """Separate trailing sentence punctuation from a URL or DOI token."""
    suffix = ""
    while token:
        last = token[-1]
        if last in ".,;:":
            suffix = last + suffix
            token = token[:-1]
        elif last == ")" and token.count(")") > token.count("("):
            suffix = last + suffix
            token = token[:-1]
        elif last == "]" and token.count("]") > token.count("["):
            suffix = last + suffix
            token = token[:-1]
        else:
            break
    return token, suffix


def linkify_reference(escaped_html: str) -> tuple[str, set[str]]:
    """Turn plaintext URLs and doi:10.xxxx/... tokens into clickable external links."""
    linked_hrefs: set[str] = set()

    def _replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        core, tail = _trim_trailing_punct(raw)
        if not core:
            return raw
        if match.group("url"):
            href = html.unescape(core)
        else:
            doi_val = re.sub(r"^doi\s*:\s*", "", html.unescape(core), flags=re.IGNORECASE)
            href = f"https://doi.org/{doi_val}"
        linked_hrefs.add(href)
        href_attr = html.escape(href, quote=True)
        return (
            f'<a class="ref-link" href="{href_attr}" target="_blank" '
            f'rel="noopener noreferrer">{core}</a>{tail}'
        )

    return URL_OR_DOI_RE.sub(_replace, escaped_html), linked_hrefs


def normalize_doi_href(raw_doi: str) -> tuple[str, str]:
    """Return (display_text, https_href) for a DOI value or DOI URL."""
    s = raw_doi.strip()
    if re.match(r"^https?://", s, re.IGNORECASE):
        display = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", s, flags=re.IGNORECASE)
        return display or s, s
    clean = re.sub(r"^doi\s*:\s*", "", s, flags=re.IGNORECASE).strip()
    return clean, f"https://doi.org/{clean}"


def sanitize_inline(text: str) -> str:
    """Escape HTML safely while preserving a strict allowlist of inline formatting tags."""
    if not text:
        return ""
    placeholders: list[str] = []

    def _stash(match: re.Match[str]) -> str:
        slash, name = match.group(1), match.group(2).lower()
        if name in ALLOWED_INLINE_TAGS:
            token = f"@@INLINE_TAG_{len(placeholders)}@@"
            tag = "<br />" if name == "br" else f"<{slash}{name}>"
            placeholders.append(tag)
            return token
        return match.group(0)

    masked = TAG_TOKEN_RE.sub(_stash, text)
    escaped = html.escape(masked, quote=True)
    for idx, tag in enumerate(placeholders):
        escaped = escaped.replace(f"@@INLINE_TAG_{idx}@@", tag)
    return escaped


def to_data_uri(image_path: str, base_dir: Path) -> str:
    """Read a local image file and encode it as an inline base64 data URI."""
    p = Path(image_path)
    if not p.is_absolute():
        p = (base_dir / p).resolve()
    if not p.exists():
        raise FileNotFoundError(f"Figure/table image not found: {p}")
    mime, _ = mimetypes.guess_type(str(p))
    if not mime or not mime.startswith("image/"):
        mime = "image/png"
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def slugify_id(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw.strip().lower()).strip("-")
    return cleaned or fallback


def apply_translations_and_patches(data: dict[str, Any], patch_paths: list[Path]) -> dict[str, Any]:
    """Merge lightweight ID-keyed translation JSONs & optional structural patches into skeleton."""
    tr_map: dict[str, str] = {}
    drop_ids: set[str] = set()
    merge_into: dict[str, str] = {}
    meta_patch: dict[str, Any] = {}
    insert_after: dict[str, list[dict[str, Any]]] = {}

    for p in patch_paths:
        obj = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(obj, dict):
            raise ValueError(f"Translation file must be a JSON object: {p}")

        # Support both flat {"p_001": "..."} and structured {"translations": {...}, "drop_ids": [...]}
        nested = obj.get("translations")
        if isinstance(nested, dict):
            for k, v in nested.items():
                if isinstance(v, str):
                    tr_map[k] = v
        for k, v in obj.items():
            if k in {"translations", "drop_ids", "merge_into", "meta_patch", "insert_blocks"}:
                continue
            if isinstance(v, str):
                tr_map[k] = v

        for did in obj.get("drop_ids") or []:
            drop_ids.add(str(did))
        for src, dst in (obj.get("merge_into") or {}).items():
            merge_into[str(src)] = str(dst)
        if isinstance(obj.get("meta_patch"), dict):
            meta_patch.update(obj["meta_patch"])
        for ins in obj.get("insert_blocks") or []:
            after_id = str(ins.get("after_id") or "")
            blk = ins.get("block")
            if after_id and isinstance(blk, dict):
                insert_after.setdefault(after_id, []).append(blk)

    # 1. Meta patches & title_zh
    meta = data.setdefault("meta", {})
    meta.update(meta_patch)
    if "title_zh" in tr_map and tr_map["title_zh"].strip():
        meta["title_zh"] = tr_map["title_zh"].strip()

    # 2. Index all paragraph-like items by id for merge_into
    id_index: dict[str, dict[str, Any]] = {}
    for p in data.get("abstract") or []:
        if p.get("id"):
            id_index[p["id"]] = p
    for sec in data.get("sections") or []:
        for blk in sec.get("blocks") or []:
            if blk.get("id"):
                id_index[blk["id"]] = blk

    for src_id, dst_id in merge_into.items():
        if src_id in id_index and dst_id in id_index:
            id_index[dst_id]["en"] = (id_index[dst_id].get("en", "").rstrip() + " " + id_index[src_id].get("en", "").lstrip()).strip()
            drop_ids.add(src_id)

    # 3. Apply drop_ids + translations to abstract
    new_abs: list[dict[str, Any]] = []
    for p in data.get("abstract") or []:
        pid = p.get("id")
        if pid and pid in drop_ids:
            continue
        if pid and pid in tr_map:
            p["zh"] = tr_map[pid]
        new_abs.append(p)
    data["abstract"] = new_abs

    # 4. Apply drop_ids + translations + insert_blocks to sections
    new_sections: list[dict[str, Any]] = []
    for sec in data.get("sections") or []:
        sid = sec.get("id")
        if sid and sid in drop_ids:
            continue
        if sid and sid in tr_map:
            sec["title_zh"] = tr_map[sid]

        new_blocks: list[dict[str, Any]] = []
        if sid and sid in insert_after:
            new_blocks.extend(insert_after[sid])

        for blk in sec.get("blocks") or []:
            bid = blk.get("id")
            if bid and bid in drop_ids:
                continue
            if blk.get("type") == "paragraph" and bid and bid in tr_map:
                blk["zh"] = tr_map[bid]
            elif blk.get("type") == "list":
                for item in blk.get("items") or []:
                    iid = item.get("id")
                    if iid and iid in tr_map:
                        item["zh"] = tr_map[iid]
            new_blocks.append(blk)
            if bid and bid in insert_after:
                new_blocks.extend(insert_after[bid])

        sec["blocks"] = new_blocks
        new_sections.append(sec)
    data["sections"] = new_sections
    return data


def render_paper_header(meta: dict[str, Any]) -> str:
    parts = ['      <header class="paper-header">']
    venue = (meta.get("venue") or "").strip()
    year = str(meta.get("year") or "").strip()
    badge = " · ".join(x for x in [venue, year] if x)
    if badge:
        parts.append(f'        <div class="paper-venue">{html.escape(badge)}</div>')

    title_en = meta.get("title_en") or "Untitled Paper"
    parts.append(f'        <h1 class="paper-title-en">{sanitize_inline(title_en)}</h1>')
    if meta.get("title_zh"):
        parts.append(f'        <p class="paper-title-zh">{sanitize_inline(meta["title_zh"])}</p>')

    authors = meta.get("authors") or []
    if isinstance(authors, list) and authors:
        author_str = ", ".join(str(a) for a in authors)
    elif isinstance(authors, str):
        author_str = authors
    else:
        author_str = ""
    if author_str:
        parts.append(f'        <p class="paper-authors">{html.escape(author_str)}</p>')

    if meta.get("affiliations"):
        parts.append(f'        <p class="paper-affiliations">{html.escape(str(meta["affiliations"]))}</p>')

    meta_items: list[str] = []
    if meta.get("doi"):
        doi_display, doi_href = normalize_doi_href(str(meta["doi"]))
        meta_items.append(
            f'<span>DOI: <a class="doi-link" href="{html.escape(doi_href, quote=True)}" '
            f'target="_blank" rel="noopener noreferrer">{html.escape(doi_display)}</a></span>'
        )
    if meta.get("source_pdf"):
        meta_items.append(f"<span>Source: {html.escape(str(meta['source_pdf']))}</span>")
    if meta_items:
        parts.append(f'        <div class="paper-meta-row">{"".join(meta_items)}</div>')

    keywords = meta.get("keywords") or []
    if keywords:
        kw_str = ", ".join(str(k) for k in keywords) if isinstance(keywords, list) else str(keywords)
        parts.append(
            f'        <div class="paper-keywords"><strong>Keywords:</strong> {html.escape(kw_str)}</div>'
        )
    parts.append("      </header>")
    return "\n".join(parts)


def render_para_pair(en: str, zh: str) -> str:
    return (
        '        <div class="para-pair">\n'
        f'          <p class="para-en">{sanitize_inline(en)}</p>\n'
        f'          <p class="para-zh">{sanitize_inline(zh)}</p>\n'
        "        </div>"
    )


def render_block(block: dict[str, Any], base_dir: Path) -> str:
    btype = block.get("type")

    if btype == "paragraph":
        return render_para_pair(block.get("en", ""), block.get("zh", ""))

    if btype == "list":
        tag = "ol" if block.get("ordered") else "ul"
        items_html: list[str] = []
        for item in block.get("items") or []:
            items_html.append(
                "          <li>\n"
                '            <div class="para-pair">\n'
                f'              <p class="para-en">{sanitize_inline(item.get("en", ""))}</p>\n'
                f'              <p class="para-zh">{sanitize_inline(item.get("zh", ""))}</p>\n'
                "            </div>\n"
                "          </li>"
            )
        return f'        <{tag} class="bilingual-list">\n' + "\n".join(items_html) + f"\n        </{tag}>"

    if btype == "figure":
        data_uri = block.get("data_uri") or to_data_uri(block["image_path"], base_dir)
        label = (block.get("label") or "").strip()
        caption = (block.get("caption") or "").strip()
        alt = html.escape(label or caption or "Paper figure", quote=True)
        label_span = f'<span class="fig-label">{html.escape(label)}</span>' if label else ""
        cap_html = (
            f"          <figcaption>{label_span}{sanitize_inline(caption)}</figcaption>\n"
            if (label or caption)
            else ""
        )
        return (
            '        <figure class="paper-figure">\n'
            f'          <img src="{data_uri}" alt="{alt}" loading="lazy" />\n'
            f"{cap_html}"
            "        </figure>"
        )

    if btype == "table":
        label = (block.get("label") or "").strip()
        caption = (block.get("caption") or "").strip()
        label_span = f'<span class="table-label">{html.escape(label)}</span>' if label else ""
        parts = ['        <div class="table-card">']
        if label or caption:
            parts.append(f'          <p class="table-caption">{label_span}{sanitize_inline(caption)}</p>')

        if block.get("image_path") or block.get("data_uri"):
            data_uri = block.get("data_uri") or to_data_uri(block["image_path"], base_dir)
            alt = html.escape(label or "Table", quote=True)
            parts.append(
                '          <figure class="paper-figure" style="margin:0;border:none;box-shadow:none;padding:0;">\n'
                f'            <img src="{data_uri}" alt="{alt}" loading="lazy" />\n'
                "          </figure>"
            )
        else:
            headers = block.get("headers") or []
            rows = block.get("rows") or []
            parts.append('          <div class="table-scroll">')
            parts.append('            <table class="academic-table">')
            if headers:
                th = "".join(f"<th>{sanitize_inline(str(h))}</th>" for h in headers)
                parts.append(f"              <thead><tr>{th}</tr></thead>")
            parts.append("              <tbody>")
            for row in rows:
                td = "".join(f"<td>{sanitize_inline(str(c))}</td>" for c in row)
                parts.append(f"                <tr>{td}</tr>")
            parts.append("              </tbody>")
            parts.append("            </table>")
            parts.append("          </div>")

        if block.get("notes"):
            parts.append(f'          <p class="table-notes">{sanitize_inline(block["notes"])}</p>')
        parts.append("        </div>")
        return "\n".join(parts)

    if btype == "equation":
        num = (block.get("number") or "").strip()
        num_html = f'<span class="equation-num">{html.escape(num)}</span>' if num else ""
        if block.get("image_path") or block.get("data_uri"):
            data_uri = block.get("data_uri") or to_data_uri(block["image_path"], base_dir)
            alt = html.escape(f"Equation {num}".strip() or "Equation", quote=True)
            return (
                '        <div class="equation-block equation-img">\n'
                f'          <div class="equation-body"><img src="{data_uri}" alt="{alt}" loading="lazy" /></div>\n'
                f"          {num_html}\n"
                "        </div>"
            )
        eq_text = sanitize_inline(block.get("text", ""))
        return (
            '        <div class="equation-block">\n'
            f'          <div class="equation-body">{eq_text}</div>\n'
            f"          {num_html}\n"
            "        </div>"
        )

    raise ValueError(f"Unsupported block type: {btype!r}")


def render_document(data: dict[str, Any], template_text: str, base_dir: Path) -> str:
    meta = data.get("meta") or {}
    title_en = str(meta.get("title_en") or "Untitled Paper")

    toc_items: list[str] = []
    body_sections: list[str] = []

    abstract = data.get("abstract") or []
    if abstract:
        toc_items.append('        <li><a href="#sec-abstract">Abstract / 摘要</a></li>')
        abs_blocks = "\n".join(render_para_pair(p.get("en", ""), p.get("zh", "")) for p in abstract)
        body_sections.append(
            '      <section class="abstract-section" id="sec-abstract">\n'
            '        <h2 class="sec-heading">Abstract<span class="heading-zh">摘要</span></h2>\n'
            f"{abs_blocks}\n"
            "      </section>"
        )

    used_ids = {"sec-abstract", "sec-references"}
    for idx, sec in enumerate(data.get("sections") or [], start=1):
        raw_id = sec.get("id") or f"sec-{idx}"
        sec_id = slugify_id(raw_id, f"sec-{idx}")
        while sec_id in used_ids:
            sec_id = f"{sec_id}-{idx}"
        used_ids.add(sec_id)

        level = int(sec.get("level") or 2)
        t_en = str(sec.get("title_en") or f"Section {idx}")
        t_zh = str(sec.get("title_zh") or "").strip()

        toc_label = html.escape(t_en)
        cls_attr = ' class="toc-sub"' if level >= 3 else ""
        toc_items.append(f'        <li><a href="#{sec_id}"{cls_attr}>{toc_label}</a></li>')

        zh_span = f'<span class="heading-zh">{sanitize_inline(t_zh)}</span>' if t_zh else ""
        if level >= 3:
            heading_html = f'        <h3 class="sub-heading">{sanitize_inline(t_en)}{zh_span}</h3>'
        else:
            heading_html = f'        <h2 class="sec-heading">{sanitize_inline(t_en)}{zh_span}</h2>'

        blocks_html = "\n".join(render_block(b, base_dir) for b in (sec.get("blocks") or []))
        body_sections.append(
            f'      <section class="paper-section" id="{sec_id}">\n'
            f"{heading_html}\n"
            f"{blocks_html}\n"
            "      </section>"
        )

    refs = data.get("references") or []
    if refs:
        toc_items.append('        <li><a href="#sec-references">References</a></li>')
        ref_lines: list[str] = []
        for ref in refs:
            if isinstance(ref, str):
                linked_txt, _ = linkify_reference(sanitize_inline(ref))
                ref_lines.append(f"          <li>{linked_txt}</li>")
            else:
                tag = (ref.get("tag") or "").strip()
                txt = ref.get("text") or ""
                ref_url = (ref.get("url") or "").strip()
                tag_html = f'<span class="ref-tag">{html.escape(tag)}</span>' if tag else ""
                linked_txt, existing_hrefs = linkify_reference(sanitize_inline(txt))
                badge_html = ""
                if (
                    ref_url
                    and re.match(r"^https?://", ref_url, re.IGNORECASE)
                    and ref_url not in existing_hrefs
                ):
                    label = "DOI ↗" if "doi.org/" in ref_url.lower() else "Link ↗"
                    href_attr = html.escape(ref_url, quote=True)
                    badge_html = (
                        f' <a class="ref-link ref-badge" href="{href_attr}" '
                        f'target="_blank" rel="noopener noreferrer" title="{href_attr}">{label}</a>'
                    )
                ref_lines.append(f"          <li>{tag_html}{linked_txt}{badge_html}</li>")
        body_sections.append(
            '      <section class="references-section" id="sec-references">\n'
            '        <h2 class="sec-heading">References</h2>\n'
            '        <ol class="ref-list">\n'
            + "\n".join(ref_lines)
            + "\n        </ol>\n"
            "      </section>"
        )

    source_info = html.escape(str(meta.get("source_pdf") or "Academic Paper"))
    return (
        template_text
        .replace("{{TITLE}}", html.escape(title_en, quote=True))
        .replace("{{TOC_ITEMS}}", "\n".join(toc_items))
        .replace("{{PAPER_HEADER}}", render_paper_header(meta))
        .replace("{{ARTICLE_BODY}}", "\n\n".join(body_sections))
        .replace("{{SOURCE_INFO}}", source_info)
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Render paper.json/skeleton.json to unified offline bilingual HTML.")
    parser.add_argument("input_json", help="Path to paper.json or skeleton.json")
    parser.add_argument(
        "--translations",
        nargs="+",
        default=[],
        help="Optional one or more ID-keyed translation/patch JSON files to merge into skeleton",
    )
    parser.add_argument("--out", required=True, help="Output HTML file path")
    parser.add_argument(
        "--template",
        default=str(Path(__file__).resolve().parent.parent / "resources" / "template.html"),
        help="Optional custom HTML template path",
    )
    parser.add_argument("--skip-validate", action="store_true", help="Skip automatic validation")
    args = parser.parse_args()

    json_path = Path(args.input_json).resolve()
    out_path = Path(args.out).resolve()
    tpl_path = Path(args.template).resolve()

    data = json.loads(json_path.read_text(encoding="utf-8"))
    if args.translations:
        patch_paths = [Path(p).resolve() for p in args.translations]
        data = apply_translations_and_patches(data, patch_paths)

    template_text = tpl_path.read_text(encoding="utf-8")
    html_output = render_document(data, template_text, base_dir=json_path.parent)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_output, encoding="utf-8")
    print(f"RENDERED: {out_path} ({out_path.stat().st_size:,} bytes)")

    if not args.skip_validate:
        errors, warnings, stats = validate_html_file(out_path)
        for w in warnings:
            print(f"WARN:  {w}")
        for e in errors:
            print(f"ERROR: {e}")
        if errors:
            print(f"VALIDATION FAILED: {len(errors)} error(s)")
            return 1
        print(
            f"VALIDATED PASS: paragraphs={stats['paragraphs']}, figures={stats['figures']}, "
            f"tables={stats['tables']}, references={stats['references']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
