#!/usr/bin/env python3
"""Validate generated single-file bilingual academic HTML against skill rules.

Checks:
1. 100% offline self-containment (no external http/https resource loading: script, stylesheet,
   @import, or img; clickable hyperlinks <a href="https://doi.org/..."> are allowed).
2. Document completeness (<title>, main.article) and TOC anchor integrity.
3. Bilingual paragraph coverage: every .para-pair has non-empty .para-en and .para-zh
   (with Chinese text and no placeholder markers).
4. Untranslated boundary enforcement: no .para-zh inside figures, tables, or references.
5. Embedded image integrity: all content <img> tags use non-empty data:image/...;base64,...
"""

from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path


EXTERNAL_REF_PATTERNS = [
    (r'<script[^>]+src=["\']https?://', "External <script src> violates offline self-containment"),
    (r'<link[^>]+href=["\']https?://', "External <link href> violates offline self-containment"),
    (r'@import\s+url\(["\']?https?://', "External CSS @import violates offline self-containment"),
    (r'<img[^>]+src=["\']https?://', "External <img src> violates offline self-containment"),
]

PLACEHOLDER_RE = re.compile(r"\b(TODO|TBD|FIXME)\b|\[待翻译\]|\[翻译\]|\[译文\]", re.IGNORECASE)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


VOID_TAGS = {"img", "br", "hr", "meta", "link", "input"}


class BilingualDocValidator(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.toc_hrefs: list[str] = []
        self.title = ""
        self.has_article = False

        self.stack: list[tuple[str, set[str]]] = []
        self.in_title = False
        self.in_toc = False

        # Paragraph tracking
        self.current_pair: dict[str, str] | None = None
        self.active_text_slot: str | None = None
        self.pairs: list[dict[str, str]] = []

        # Boundary & image checks
        self.forbidden_zh_locations: list[str] = []
        self.bad_images: list[str] = []
        self.figure_count = 0
        self.table_count = 0
        self.equation_count = 0
        self.ref_count = 0

    def _in_class(self, cls: str) -> bool:
        return any(cls in classes for _, classes in self.stack)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        classes = set((attr_map.get("class") or "").split())
        elem_id = attr_map.get("id") or ""
        if elem_id:
            self.ids.add(elem_id)

        if tag == "main" and "article" in classes:
            self.has_article = True
        if tag == "nav" and "toc" in classes:
            self.in_toc = True
        if self.in_toc and tag == "a":
            href = attr_map.get("href") or ""
            if href.startswith("#"):
                self.toc_hrefs.append(href[1:])
        if tag == "title":
            self.in_title = True

        if tag == "figure" and "paper-figure" in classes:
            self.figure_count += 1
        if tag == "table" and "academic-table" in classes:
            self.table_count += 1
        if tag == "div" and "equation-block" in classes:
            self.equation_count += 1
        if tag == "li" and self._in_class("ref-list"):
            self.ref_count += 1

        if "para-pair" in classes:
            self.current_pair = {"en": "", "zh": ""}
        elif "para-en" in classes and self.current_pair is not None:
            self.active_text_slot = "en"
        elif "para-zh" in classes:
            if self._in_class("paper-figure"):
                self.forbidden_zh_locations.append("figure")
            if self._in_class("table-card"):
                self.forbidden_zh_locations.append("table")
            if self._in_class("equation-block"):
                self.forbidden_zh_locations.append("equation")
            if self._in_class("references-section"):
                self.forbidden_zh_locations.append("references")
            if self.current_pair is not None:
                self.active_text_slot = "zh"

        if tag == "img" and elem_id != "lightbox-img":
            src = (attr_map.get("src") or "").strip()
            if not re.match(r"^data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]{32,}$", src):
                self.bad_images.append(src[:60] or "<empty src>")

        if tag not in VOID_TAGS:
            self.stack.append((tag, classes))

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_TAGS:
            return
        if tag == "title":
            self.in_title = False
        if tag == "nav" and self.in_toc:
            self.in_toc = False

        if self.stack:
            popped_tag, popped_classes = self.stack.pop()
            if "para-en" in popped_classes or "para-zh" in popped_classes:
                self.active_text_slot = None
            if "para-pair" in popped_classes and self.current_pair is not None:
                self.pairs.append(self.current_pair)
                self.current_pair = None

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title += data
        if self.current_pair is not None and self.active_text_slot:
            self.current_pair[self.active_text_slot] += data


def validate_html_file(path: Path) -> tuple[list[str], list[str], dict[str, int]]:
    html_text = path.read_text(encoding="utf-8")
    errors: list[str] = []
    warnings: list[str] = []

    for pattern, msg in EXTERNAL_REF_PATTERNS:
        if re.search(pattern, html_text, re.IGNORECASE):
            errors.append(msg)

    scanner = BilingualDocValidator()
    scanner.feed(html_text)

    if not scanner.title.strip():
        errors.append("Missing or empty <title>")
    if not scanner.has_article:
        errors.append("Missing <main class='article'> container")
    for target in scanner.toc_hrefs:
        if target not in scanner.ids:
            errors.append(f"Broken TOC link: #{target} has no matching element id")

    if not scanner.pairs:
        errors.append("No bilingual paragraph pairs (.para-pair) found")

    for idx, pair in enumerate(scanner.pairs, start=1):
        en = pair["en"].strip()
        zh = pair["zh"].strip()
        if not en:
            errors.append(f"Paragraph pair #{idx} has empty English original (.para-en)")
        if not zh:
            errors.append(f"Paragraph pair #{idx} is missing Chinese translation (.para-zh)")
        else:
            if PLACEHOLDER_RE.search(zh):
                errors.append(f"Paragraph pair #{idx} contains untranslated placeholder text")
            if not CJK_RE.search(zh):
                warnings.append(f"Paragraph pair #{idx} translation contains no Chinese characters")

    for loc in scanner.forbidden_zh_locations:
        errors.append(f"Forbidden Chinese translation (.para-zh) found inside untranslated {loc} block")

    for bad in scanner.bad_images:
        errors.append(f"Invalid or non-base64 image source: {bad}")

    stats = {
        "paragraphs": len(scanner.pairs),
        "figures": scanner.figure_count,
        "tables": scanner.table_count,
        "equations": scanner.equation_count,
        "references": scanner.ref_count,
    }
    return errors, warnings, stats


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python3 validate_html.py <output.html>", file=sys.stderr)
        return 2

    target = Path(sys.argv[1]).resolve()
    if not target.exists():
        print(f"ERROR: file not found: {target}", file=sys.stderr)
        return 2

    errors, warnings, stats = validate_html_file(target)
    for w in warnings:
        print(f"WARN:  {w}")
    for e in errors:
        print(f"ERROR: {e}")

    summary = (
        f"paragraphs={stats['paragraphs']}, figures={stats['figures']}, "
        f"tables={stats['tables']}, references={stats['references']}"
    )
    if errors:
        print(f"FAILED: {len(errors)} error(s), {len(warnings)} warning(s) [{summary}]")
        return 1
    print(f"PASS: 0 errors, {len(warnings)} warning(s) [{summary}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
