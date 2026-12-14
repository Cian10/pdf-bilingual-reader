#!/usr/bin/env python3
"""Extract structured bilingual skeleton, translation batches, and figures from academic PDFs.

Subcommands:
  extract     Extract single/two-column text, auto-segment paragraphs & references into
              skeleton.json + balanced batches/batch_XX.json (zero LLM text copying).
  crop        Crop a single figure/table region from one PDF page.
  crop-batch  Crop multiple regions (including multi-page vertical stitches) in one run
              and generate a single labeled contact sheet (figures_preview.png).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import textwrap
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

try:
    import pdfplumber
except ImportError:
    print("ERROR: pdfplumber is required. Install with: pip install pdfplumber", file=sys.stderr)
    sys.exit(1)


CAPTION_RE = re.compile(
    r"^\s*((?:Figure|Fig\.?|Table|Tbl\.?|Appendix\s+\d+)\s*\d*[A-Za-z]?)"
    r"(?:\s*$|[:.\-\u2014]\s*(.*)$|\s+(?:\(continued\)|[A-Z])(.*)$)",
)
SECTION_HEADING_RE = re.compile(
    r"^(?:[1-9]\.\s+[A-Z][^\n]{2,95}|[1-9]\.[1-9]\d?(?:\.[1-9]\d?)?\.?\s+[A-Z][^\n]{2,95}|"
    r"A\s*B\s*S\s*T\s*R\s*A\s*C\s*T|Abstract|References|Bibliography|Acknowledgements?|"
    r"Declaration of competing interest|CRediT authorship contribution statement|"
    r"Data availability|Appendix\s+[A-Z]\.?\s+[^\n]{2,80})$"
)
ABSTRACT_HEADER_RE = re.compile(
    r"^(?:A\s*R\s*T\s*I\s*C\s*L\s*E\s+I\s*N\s*F\s*O\s+)?(?:A\s*B\s*S\s*T\s*R\s*A\s*C\s*T|Abstract)\s*$",
    re.IGNORECASE,
)
REF_HEADER_RE = re.compile(r"^(References|Bibliography)\s*$", re.IGNORECASE)
TABLE_CAPTION_RE = re.compile(r"^(?:Table|Tbl\.?|Appendix\s+\d+)\b", re.IGNORECASE)
FIGURE_CAPTION_RE = re.compile(r"^(?:Figure|Fig\.?)\b", re.IGNORECASE)
LIGATURE_MAP = str.maketrans({
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\ufffd": "-",
})


def clean_pdf_text(text: str) -> str:
    """Normalize common PDF font encoding artifacts (ligatures, cid minus signs)."""
    if not text:
        return ""
    text = text.translate(LIGATURE_MAP)
    text = re.sub(r"\(cid:0\)\s*", "−", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def is_section_heading(text: str) -> bool:
    t = text.strip()
    if not t or len(t) > 105 or t.endswith("."):
        return False
    if len(t.split()) > 16:
        return False
    return bool(SECTION_HEADING_RE.match(t))


PAGE_NUM_RE = re.compile(r"^\s*\d{1,4}\s*$")
RUNNING_HEADER_RE = re.compile(
    r"(?:Contents lists available|journal homepage:|Available online|"
    r"Received \d+|©\s*\d{4}|\(continued on next page\)|creativecommons\.org/licenses/|"
    r"^Article\s+history:|^Keywords:)",
    re.IGNORECASE,
)
CONTINUED_CAPTION_RE = re.compile(
    r"^(?:Table|Tbl\.?|Fig\.?|Figure|Appendix\s+\d+)\s*\d*[A-Za-z]?\s*\(continued\)\s*$",
    re.IGNORECASE,
)
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)")
SENTENCE_END_RE = re.compile(r"(?:[.?!:][\"”’\)\]]?|[.?!][\"”’\)\]]?\d{1,2}|[.?!][*†‡§])\s*$")
FOOTNOTE_START_RE = re.compile(
    r"^\s*(?:[*†‡§]\s*[A-Za-z]|\d{1,2}\s+[A-Z]|Corresponding\s+author|"
    r"E-?mail\s+address|https?://doi\.org/|Received\s+\d|Available\s+online|©\s*\d{4})",
    re.IGNORECASE,
)
TABLE_NOTE_START_RE = re.compile(r"^\s*(?:Notes?:|Sources?:|\*{1,3}\s*p\s*[<≤]|[†‡])", re.IGNORECASE)
RUNIN_HEADING_RE = re.compile(r"^[A-Z][A-Za-z0-9\s,&'\"()/\-–—]{2,65}\.\s+[A-Z]")


def _line_font_size(ln: dict[str, Any]) -> float:
    """Return median font size of non-space characters in a pdfplumber text line."""
    chars = [c for c in (ln.get("chars") or []) if (c.get("text") or "").strip()]
    if not chars:
        return 0.0
    sizes = sorted(round(float(c.get("size", 0.0)), 1) for c in chars)
    return sizes[len(sizes) // 2]


def estimate_body_font_size(pdf: Any) -> float:
    """Estimate document-wide body text font size from portrait body pages."""
    samples: list[float] = []
    pages = list(pdf.pages)
    # Prefer body pages 2..7 so page-1 title/abstract/footer do not skew the median
    candidates = pages[1:8] if len(pages) > 1 else pages[:1]
    for pg in candidates:
        w, h = float(pg.width), float(pg.height)
        if w > h:
            continue
        for ln in (pg.extract_text_lines(return_chars=True) if hasattr(pg, "extract_text_lines") else []):
            top = float(ln["top"])
            if h * 0.12 <= top <= h * 0.85:
                sz = _line_font_size(ln)
                if sz >= 5.0:
                    samples.append(sz)
        if len(samples) >= 120:
            break
    if not samples:
        return 0.0
    samples.sort()
    return samples[len(samples) // 2]


def is_numeric_table_noise(para: str) -> bool:
    """Detect obvious numeric table rows, axis ticks, or tiny formula fragments."""
    t = para.strip()
    if not t:
        return True
    if CONTINUED_CAPTION_RE.match(t):
        return True
    if len(t) > 220:
        return False
    tokens = t.split()
    if not tokens:
        return True
    # Pure numeric / parenthesized column headers / axis ticks like "2010 2011 2012" or "(1) (2) (3)"
    num_like = sum(1 for tok in tokens if re.match(r"^[\(\[\$£€−\-+]?\d[\d.,%*−\-]*[\)\]]?$", tok))
    if len(tokens) >= 3 and (num_like / len(tokens)) >= 0.65:
        return True
    # Very short fragments without at least two alphabetic words (e.g., "2*P0", "−2*β")
    alpha_words = re.findall(r"[A-Za-z]{2,}", t)
    if len(t) < 28 and len(alpha_words) < 2:
        return True
    return False


def detect_float_y_ranges(
    page: Any,
    captions: list[dict[str, Any]],
    body_font_size: float = 0.0,
) -> list[tuple[float, float]]:
    """Detect vertical y-ranges of tables (including bottom Note blocks) and figure plot frames."""
    if not captions:
        return []
    w, h = float(page.width), float(page.height)

    raw_ys: list[float] = []
    for obj in getattr(page, "edges", None) or []:
        ow = float(obj.get("x1", 0.0)) - float(obj.get("x0", 0.0))
        oh = float(obj.get("bottom", 0.0)) - float(obj.get("top", 0.0))
        if ow >= w * 0.45 and oh < 2.5:
            raw_ys.append(float(obj["top"]))
    raw_ys.sort()
    h_rules: list[float] = []
    for y in raw_ys:
        if not h_rules or (y - h_rules[-1]) > 3.5:
            h_rules.append(y)

    page_lines = (
        page.extract_text_lines(return_chars=True) if hasattr(page, "extract_text_lines") else []
    )
    cap_tops = sorted(c["bbox_norm"][1] * h for c in captions)
    ranges: list[tuple[float, float]] = []

    for cap in captions:
        label = cap["label"]
        c_top = cap["bbox_norm"][1] * h
        c_bot = cap["bbox_norm"][3] * h
        next_cap_y = min((y for y in cap_tops if y > c_bot + 10.0), default=h * 0.945)

        if TABLE_CAPTION_RE.match(label):
            # Table rule starts immediately below the table caption
            top_rule = next((y for y in h_rules if c_bot - 4.0 <= y <= c_bot + h * 0.10), None)
            if top_rule is not None:
                bot_candidates = [
                    y for y in h_rules if top_rule + h * 0.04 <= y < next_cap_y - 4.0 and y <= h * 0.945
                ]
                bot_rule = bot_candidates[-1] if bot_candidates else None
                y_end = (bot_rule + 6.0) if bot_rule is not None else (h * 0.945)
                # Extend table exclusion over contiguous smaller-font Note / significance lines below bottom rule
                if bot_rule is not None:
                    note_end = bot_rule
                    in_note = False
                    for ln in page_lines:
                        ltop, lbot = float(ln["top"]), float(ln["bottom"])
                        if ltop < bot_rule - 2.0 or ltop >= next_cap_y - 4.0 or lbot > h * 0.945:
                            continue
                        gap = ltop - note_end
                        if gap > (16.0 if not in_note else 9.0):
                            break
                        ltxt = clean_pdf_text(ln.get("text") or "")
                        if not ltxt or is_section_heading(ltxt):
                            break
                        lsz = _line_font_size(ln)
                        is_small = body_font_size > 0 and 0 < lsz <= body_font_size - 0.35
                        if not in_note:
                            if TABLE_NOTE_START_RE.match(ltxt) or is_small:
                                in_note = True
                                note_end = lbot
                            else:
                                break
                        else:
                            if is_small or TABLE_NOTE_START_RE.match(ltxt):
                                note_end = lbot
                            else:
                                break
                    if in_note:
                        y_end = max(y_end, note_end + 4.0)
                ranges.append((max(0.0, c_top - 4.0), min(h, y_end)))
        elif FIGURE_CAPTION_RE.match(label):
            # Exclude caption line itself and any tightly adjacent horizontal-grid plot box above it
            ranges.append((max(0.0, c_top - 2.0), min(h, c_bot + 2.0)))
            above_rules = [y for y in h_rules if max(h * 0.04, c_top - h * 0.50) <= y <= c_top - 2.0]
            if len(above_rules) >= 2 and (c_top - above_rules[-1]) <= h * 0.10:
                ranges.append((max(0.0, above_rules[0] - 18.0), min(h, c_bot + 2.0)))

    # Merge overlapping intervals
    if not ranges:
        return []
    ranges.sort()
    merged: list[tuple[float, float]] = [ranges[0]]
    for y0, y1 in ranges[1:]:
        if y0 <= merged[-1][1] + 4.0:
            merged[-1] = (merged[-1][0], max(merged[-1][1], y1))
        else:
            merged.append((y0, y1))
    return merged


def fix_hyphenation(text: str) -> str:
    """Join words split across line breaks with hyphens or soft-hyphen artifacts."""
    text = text.replace("\ufffd", "-")
    text = re.sub(r"([A-Za-z])-\s*\n\s*([a-z])", r"\1\2", text)
    text = re.sub(r"([A-Za-z])-\s+([a-z])", r"\1\2", text)
    return text.strip()


def detect_two_column(page: Any) -> bool:
    """Heuristically detect whether a PDF page uses a two-column body layout."""
    if float(page.width) > float(page.height):
        return False  # Landscape pages in papers are almost always wide tables
    words = page.extract_words(use_text_flow=False)
    if len(words) < 40:
        return False

    w, h = float(page.width), float(page.height)
    mid = w * 0.5
    gutter_left = w * 0.46
    gutter_right = w * 0.54

    body_words = [wd for wd in words if h * 0.12 < wd["top"] < h * 0.88]
    if len(body_words) < 30:
        return False

    left_count = sum(1 for wd in body_words if wd["x1"] <= gutter_left)
    right_count = sum(1 for wd in body_words if wd["x0"] >= gutter_right)
    crossing = sum(1 for wd in body_words if wd["x0"] < mid and wd["x1"] > mid)

    total = len(body_words)
    return (
        left_count >= total * 0.25
        and right_count >= total * 0.25
        and crossing <= total * 0.08
    )


def extract_page_hyperlinks(page: Any) -> list[dict[str, Any]]:
    """Extract http/https PDF link annotations with their bounding boxes."""
    links: list[dict[str, Any]] = []
    for lk in getattr(page, "hyperlinks", None) or []:
        uri = (lk.get("uri") or "").strip()
        if not re.match(r"^https?://", uri, re.IGNORECASE):
            continue
        links.append({
            "uri": uri,
            "x0": float(lk.get("x0", 0.0)),
            "x1": float(lk.get("x1", 0.0)),
            "top": float(lk.get("top", 0.0)),
            "bottom": float(lk.get("bottom", 0.0)),
        })
    return links


def _detect_column_footnote_y(
    lines: list[dict[str, Any]],
    col_edges: list[dict[str, Any]],
    col_x0: float,
    col_x1: float,
    page_h: float,
    body_font_size: float,
) -> float | None:
    """Return y-cutoff for column bottom footnotes if a footnote separator rule is present."""
    if not lines or not col_edges:
        return None
    col_w = max(1.0, col_x1 - col_x0)
    upper_x0s = sorted(ln["abs_x0"] for ln in lines if ln["top"] < page_h * 0.75)
    margin_x = upper_x0s[len(upper_x0s) // 6] if upper_x0s else (col_x0 + 30.0)

    cand_ys: list[float] = []
    for e in col_edges:
        ex0, ex1 = float(e.get("x0", 0.0)), float(e.get("x1", 0.0))
        etop, ebot = float(e.get("top", 0.0)), float(e.get("bottom", 0.0))
        ew, eh = ex1 - ex0, abs(ebot - etop)
        if not (15.0 <= ew <= col_w * 0.58 and eh < 2.8):
            continue
        if not (page_h * 0.52 <= etop <= page_h * 0.93):
            continue
        if ex0 < col_x0 - 4.0 or ex1 > col_x1 + 4.0:
            continue
        if abs(ex0 - margin_x) <= 22.0:
            cand_ys.append(etop)

    for rule_y in sorted(cand_ys):
        below = [ln for ln in lines if ln["top"] >= rule_y - 2.0]
        if not below:
            continue
        first_txt = below[0]["text"]
        has_fn_signal = any(
            (body_font_size > 0 and 0 < ln["font_size"] <= body_font_size - 0.35)
            or bool(FOOTNOTE_START_RE.match(ln["text"]))
            for ln in below[:3]
        )
        if has_fn_signal and not is_section_heading(first_txt) and not CAPTION_RE.match(first_txt):
            return rule_y - 2.0
    return None


def _strip_ruleless_footnotes(
    lines: list[dict[str, Any]],
    page_h: float,
    body_font_size: float,
) -> list[dict[str, Any]]:
    """Fallback: strip trailing smaller-font bottom footnotes when no horizontal rule is drawn."""
    if not lines or body_font_size <= 0:
        return lines
    cut = len(lines)
    while cut > 0:
        ln = lines[cut - 1]
        if ln["top"] >= page_h * 0.68 and 0 < ln["font_size"] <= body_font_size - 0.45:
            cut -= 1
        else:
            break
    if cut == len(lines) or cut == 0:
        return lines
    # Require normal body-sized text above so full smaller-font reference columns are never stripped
    above_has_body = any(ln["font_size"] >= body_font_size - 0.25 for ln in lines[:cut])
    first_fn = lines[cut]["text"]
    if (
        above_has_body
        and FOOTNOTE_START_RE.match(first_fn)
        and not is_section_heading(first_fn)
        and not CAPTION_RE.match(first_fn)
    ):
        return lines[:cut]
    return lines


def extract_region_lines(
    region: Any,
    page_h: float,
    col_x0: float,
    page_links: list[dict[str, Any]] | None = None,
    exclude_y_ranges: list[tuple[float, float]] | None = None,
    body_font_size: float = 0.0,
    col_edges: list[dict[str, Any]] | None = None,
    col_x1: float | None = None,
) -> list[dict[str, Any]]:
    """Extract cleaned text lines with layout geometry, hyperlinks, and footnote stripping."""
    raw_lines = region.extract_text_lines(return_chars=True) if hasattr(region, "extract_text_lines") else []
    cleaned: list[dict[str, Any]] = []
    for ln in raw_lines:
        txt = clean_pdf_text(ln.get("text") or "")
        if not txt:
            continue
        abs_x0 = float(ln["x0"])
        abs_x1 = float(ln["x1"])
        top = float(ln["top"])
        bottom = float(ln["bottom"])
        mid_y = (top + bottom) * 0.5
        # Filter running headers / page numbers near top and bottom margins
        if (top < page_h * 0.065 or bottom > page_h * 0.945) and (
            PAGE_NUM_RE.match(txt) or len(txt) < 90
        ):
            continue
        if PAGE_NUM_RE.match(txt):
            continue
        if exclude_y_ranges and any(y0 <= mid_y <= y1 for y0, y1 in exclude_y_ranges):
            continue
        matched_links: list[str] = []
        if page_links:
            for lk in page_links:
                if (
                    min(abs_x1, lk["x1"]) > max(abs_x0, lk["x0"])
                    and min(bottom, lk["bottom"]) > max(top, lk["top"])
                    and lk["uri"] not in matched_links
                ):
                    matched_links.append(lk["uri"])
        cleaned.append({
            "text": txt,
            "abs_x0": abs_x0,
            "x0": abs_x0 - col_x0,
            "x1": abs_x1 - col_x0,
            "top": top,
            "bottom": bottom,
            "height": max(1.0, bottom - top),
            "font_size": _line_font_size(ln),
            "links": matched_links,
        })

    reg_x1 = col_x1 if col_x1 is not None else float(getattr(region, "width", 600.0)) + col_x0
    fn_y = _detect_column_footnote_y(cleaned, col_edges or [], col_x0, reg_x1, page_h, body_font_size)
    if fn_y is not None:
        cleaned = [ln for ln in cleaned if ln["top"] < fn_y]
    else:
        cleaned = _strip_ruleless_footnotes(cleaned, page_h, body_font_size)
    return cleaned


def _pick_primary_ref_url(urls: list[str], ref_text: str) -> str:
    """Pick the most authoritative link annotation not already printed verbatim in ref_text."""
    if not urls:
        return ""
    # Prefer doi.org URLs over publisher redirect hubs
    ordered = sorted(urls, key=lambda u: (0 if "doi.org/" in u.lower() else 1))
    for u in ordered:
        if u not in ref_text:
            return u
    return ""


def group_lines_to_paragraphs(
    lines: list[dict[str, Any]], is_ref_mode: bool = False
) -> list[Any]:
    """Group geometric lines into paragraphs using vertical gaps, indentation, and headings.

    In ref mode, returns either a plain string or {"text": ..., "url": ...}.
    In body mode, returns dicts {"text", "indented", "last_width_ratio", "is_heading"}.
    """
    if not lines:
        return []

    heights = sorted(ln["height"] for ln in lines)
    med_h = heights[len(heights) // 2]
    left_edges = sorted(ln["x0"] for ln in lines)
    base_x0 = left_edges[max(0, len(left_edges) // 5)]
    col_text_w = max(120.0, max((ln["x1"] - base_x0) for ln in lines))

    paras: list[Any] = []
    buf: list[str] = []
    buf_links: list[str] = []
    buf_first_indented = False
    buf_last_x1 = base_x0

    def flush() -> None:
        nonlocal buf_first_indented, buf_last_x1
        if buf:
            joined = "\n".join(buf)
            text = fix_hyphenation(re.sub(r"(?<!-)\n", " ", joined))
            if is_ref_mode:
                url = _pick_primary_ref_url(buf_links, text)
                paras.append({"text": text, "url": url} if url else text)
            else:
                ratio = max(0.0, min(1.2, (buf_last_x1 - base_x0) / col_text_w))
                paras.append({
                    "text": text,
                    "indented": buf_first_indented,
                    "last_width_ratio": ratio,
                    "is_heading": False,
                })
            buf.clear()
            buf_links.clear()
            buf_first_indented = False
            buf_last_x1 = base_x0

    prev: dict[str, Any] | None = None
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        txt = ln["text"]
        if is_ref_mode:
            # Hanging indent: new reference starts near base_x0; continuation is indented
            starts_new = (ln["x0"] <= base_x0 + 4.5) and (
                prev is None
                or (ln["top"] - prev["bottom"]) > med_h * 0.35
                or re.match(r"^(?:\[\d+\]|[A-Z][A-Za-z'\-\u00c0-\u024f]+,\s)", txt)
            )
            if starts_new and buf:
                flush()
            buf.append(txt)
            for u in ln.get("links") or []:
                if u not in buf_links:
                    buf_links.append(u)
            prev = ln
            i += 1
            continue

        is_heading = is_section_heading(txt) or bool(ABSTRACT_HEADER_RE.match(txt))
        if is_heading:
            flush()
            heading_txt = txt
            last_h_ln = ln
            # Merge wrapped continuation line of a multi-line section heading
            if not ABSTRACT_HEADER_RE.match(txt) and i + 1 < n:
                nxt = lines[i + 1]
                nxt_txt = nxt["text"]
                nxt_gap = nxt["top"] - last_h_ln["bottom"]
                nxt_unindented = (nxt["x0"] - base_x0) <= 4.5
                after_breaks = (
                    i + 2 >= n
                    or (lines[i + 2]["top"] - nxt["bottom"]) > med_h * 0.65
                    or (lines[i + 2]["x0"] - base_x0) > 6.5
                )
                if (
                    nxt_gap <= med_h * 0.55
                    and nxt_unindented
                    and len(nxt_txt) < 80
                    and not is_section_heading(nxt_txt)
                    and not SENTENCE_END_RE.search(nxt_txt)
                    and after_breaks
                ):
                    heading_txt = fix_hyphenation(f"{heading_txt} {nxt_txt}")
                    last_h_ln = nxt
                    i += 1
            paras.append({
                "text": heading_txt,
                "indented": False,
                "last_width_ratio": 0.0,
                "is_heading": True,
            })
            prev = last_h_ln
            i += 1
            continue

        if prev is not None and buf:
            gap = ln["top"] - prev["bottom"]
            indented = (ln["x0"] - base_x0) > 6.5
            prev_ends_sent = bool(SENTENCE_END_RE.search(prev["text"]))
            prev_short = (prev["x1"] - base_x0) < col_text_w * 0.68 and prev_ends_sent
            if gap > med_h * 0.72 or (indented and prev_ends_sent) or prev_short:
                flush()

        if not buf:
            buf_first_indented = (ln["x0"] - base_x0) > 6.5
        buf.append(txt)
        buf_last_x1 = ln["x1"]
        prev = ln
        i += 1

    flush()
    return paras


def detect_page1_footer_y(page: Any, body_font_size: float) -> float:
    """Detect full-width Page 1 corresponding-author / DOI footer rule and return y-cutoff."""
    w, h = float(page.width), float(page.height)
    mid = w * 0.5
    cand_ys: list[float] = []
    for e in getattr(page, "edges", None) or []:
        ex0, ex1 = float(e.get("x0", 0.0)), float(e.get("x1", 0.0))
        etop, ebot = float(e.get("top", 0.0)), float(e.get("bottom", 0.0))
        ew, eh = ex1 - ex0, abs(ebot - etop)
        if 15.0 <= ew <= w * 0.45 and eh < 2.8 and ex0 <= w * 0.15 and h * 0.58 <= etop <= h * 0.93:
            cand_ys.append(etop)
    if not cand_ys:
        return h

    raw_lines = page.extract_text_lines(return_chars=True) if hasattr(page, "extract_text_lines") else []
    for rule_y in sorted(cand_ys):
        below = [ln for ln in raw_lines if float(ln["top"]) >= rule_y - 2.0 and float(ln["bottom"]) <= h * 0.96]
        if not below:
            continue
        is_footer_block = any(
            bool(re.search(r"Corresponding\s+author|E-?mail\s+address|https?://doi\.org/|Received\s+\d|©\s*\d{4}", ln.get("text") or "", re.IGNORECASE))
            or (float(ln["x0"]) < mid - 12 and float(ln["x1"]) > mid + 12 and (body_font_size <= 0 or _line_font_size(ln) <= body_font_size - 0.35))
            for ln in below[:5]
        )
        if is_footer_block:
            return rule_y - 2.0
    return h


def sniff_page1_doi(page: Any) -> str:
    """Extract paper DOI from Page 1 hyperlinks or text before any footer stripping."""
    for lk in extract_page_hyperlinks(page):
        u = lk["uri"]
        if "doi.org/" in u.lower():
            m = DOI_RE.search(u)
            if m:
                return m.group(1).rstrip(".,;)")
    for ln in (page.extract_text_lines(return_chars=False) if hasattr(page, "extract_text_lines") else []):
        m = DOI_RE.search(ln.get("text") or "")
        if m:
            return m.group(1).rstrip(".,;)")
    return ""


def _find_abstract_sidebar_gutter(page: Any, y0: float, y1: float) -> float | None:
    """Detect Elsevier-style left sidebar (Keywords) next to Abstract box and return gutter x."""
    w = float(page.width)
    words = [
        wd for wd in page.extract_words(use_text_flow=False)
        if float(wd["top"]) >= y0 and float(wd["bottom"]) <= y1
    ]
    if len(words) < 15:
        return None
    left_max = max((float(wd["x1"]) for wd in words if float(wd["x1"]) < w * 0.36), default=0.0)
    right_min = min((float(wd["x0"]) for wd in words if float(wd["x0"]) > w * 0.28), default=w)
    if left_max > 0 and right_min < w and (right_min - left_max) >= 16.0:
        g = (left_max + right_min) * 0.5
        if w * 0.22 <= g <= w * 0.42:
            left_n = sum(1 for wd in words if float(wd["x1"]) <= g)
            right_n = sum(1 for wd in words if float(wd["x0"]) >= g)
            crossing = sum(1 for wd in words if float(wd["x0"]) < g and float(wd["x1"]) > g)
            if left_n >= 3 and right_n >= 20 and crossing == 0:
                return g
    return None


def extract_page_columns(
    page: Any,
    two_col: bool,
    exclude_y_ranges: list[tuple[float, float]] | None = None,
    page_num: int = 1,
    body_font_size: float = 0.0,
) -> list[list[dict[str, Any]]]:
    """Return ordered column line lists for a page with footnote & sidebar handling."""
    w, h = float(page.width), float(page.height)
    page_links = extract_page_hyperlinks(page)
    page_edges = list(getattr(page, "edges", None) or [])
    page_bottom_y = detect_page1_footer_y(page, body_font_size) if page_num == 1 else h

    if not two_col:
        reg = page.crop((0, 0, w, page_bottom_y)) if page_bottom_y < h else page
        return [extract_region_lines(reg, h, 0.0, page_links, exclude_y_ranges, body_font_size, page_edges, w)]

    words = page.extract_words(use_text_flow=False)
    mid = w * 0.5
    top_scan_limit = min(page_bottom_y, h * (0.65 if page_num == 1 else 0.45))
    # Group words into visual rows (3pt vertical tolerance) and find full-width rows crossing the center gutter
    top_rows: list[list[dict[str, Any]]] = []
    for wd in sorted((wd for wd in words if float(wd["top"]) < top_scan_limit), key=lambda d: (float(d["top"]), float(d["x0"]))):
        if not top_rows or abs(float(wd["top"]) - float(top_rows[-1][0]["top"])) > 3.5:
            top_rows.append([wd])
        else:
            top_rows[-1].append(wd)

    crossing_bottom = 0.0
    for row in top_rows:
        # A row crosses the center gutter if any word straddles mid, or adjacent words straddling mid have normal word spacing (< 10pt)
        straddles = any(float(wd["x0"]) < mid and float(wd["x1"]) > mid for wd in row)
        if not straddles:
            left_x1 = max((float(wd["x1"]) for wd in row if float(wd["x1"]) <= mid), default=-1.0)
            right_x0 = min((float(wd["x0"]) for wd in row if float(wd["x0"]) >= mid), default=w + 1.0)
            if left_x1 > 0 and right_x0 < w and (right_x0 - left_x1) < 10.0:
                straddles = True
        if straddles:
            crossing_bottom = max(crossing_bottom, max(float(wd["bottom"]) for wd in row))

    split_y = min(page_bottom_y, crossing_bottom + 4.0) if crossing_bottom > 0 else 0.0
    cols: list[list[dict[str, Any]]] = []
    if split_y > 15:
        top_handled = False
        if page_num == 1:
            # Split Elsevier-style left Keywords sidebar from right Abstract box
            top_raw = page.crop((0, 0, w, split_y)).extract_text_lines(return_chars=False)
            abs_hdr = next(
                (ln for ln in top_raw if ABSTRACT_HEADER_RE.match(clean_pdf_text(ln.get("text") or ""))),
                None,
            )
            if abs_hdr is not None:
                abs_y0 = float(abs_hdr["bottom"]) + 1.0
                gutter_x = _find_abstract_sidebar_gutter(page, abs_y0, split_y)
                if gutter_x is not None:
                    # Emit clean Abstract header marker + right-hand Abstract box only (skip left Keywords sidebar)
                    abs_lines = extract_region_lines(
                        page.crop((gutter_x, abs_y0, w, split_y)),
                        h,
                        gutter_x,
                        page_links,
                        exclude_y_ranges,
                        body_font_size,
                        [],
                        w,
                    )
                    if abs_lines:
                        marker = {
                            "text": "ABSTRACT",
                            "abs_x0": gutter_x,
                            "x0": 0.0,
                            "x1": 60.0,
                            "top": float(abs_hdr["top"]),
                            "bottom": float(abs_hdr["bottom"]),
                            "height": max(1.0, float(abs_hdr["bottom"]) - float(abs_hdr["top"])),
                            "font_size": body_font_size,
                            "links": [],
                        }
                        cols.append([marker] + abs_lines)
                        top_handled = True
        if not top_handled:
            cols.append(
                extract_region_lines(
                    page.crop((0, 0, w, split_y)), h, 0.0, page_links, exclude_y_ranges, body_font_size, [], w
                )
            )

    # Check if a full-width lower band (e.g., Appendix heading above a full-width table) sits below the 2 columns
    col_bot_y = page_bottom_y
    lower_band_y: float | None = None
    if exclude_y_ranges:
        lower_floats = [y0 for y0, _ in exclude_y_ranges if max(split_y + 20.0, h * 0.45) <= y0 < page_bottom_y]
        if lower_floats:
            yf = lower_floats[0]
            band_top = max(split_y, yf - 60.0)
            left_band = page.crop((0, band_top, mid, yf)).extract_text_lines(return_chars=False)
            for ln in left_band:
                ltxt = clean_pdf_text(ln.get("text") or "")
                if is_section_heading(ltxt):
                    h_top = float(ln["top"])
                    right_below = page.crop((mid, max(split_y, h_top - 4.0), w, yf)).extract_text_lines(return_chars=False)
                    if not right_below:
                        col_bot_y = max(split_y, h_top - 4.0)
                        lower_band_y = col_bot_y
                    break

    if col_bot_y > split_y + 5.0:
        cols.append(
            extract_region_lines(
                page.crop((0, split_y, mid, col_bot_y)), h, 0.0, page_links, exclude_y_ranges, body_font_size, page_edges, mid
            )
        )
        cols.append(
            extract_region_lines(
                page.crop((mid, split_y, w, col_bot_y)), h, mid, page_links, exclude_y_ranges, body_font_size, page_edges, w
            )
        )
    if lower_band_y is not None and page_bottom_y > lower_band_y + 5.0:
        cols.append(
            extract_region_lines(
                page.crop((0, lower_band_y, w, page_bottom_y)),
                h,
                0.0,
                page_links,
                exclude_y_ranges,
                body_font_size,
                page_edges,
                w,
            )
        )
    return cols


def find_captions(page: Any) -> list[dict[str, Any]]:
    """Locate Figure/Table caption lines and their normalized bounding boxes."""
    w, h = float(page.width), float(page.height)
    lines = page.extract_text_lines(return_chars=False) if hasattr(page, "extract_text_lines") else []
    hits: list[dict[str, Any]] = []
    for ln in lines:
        txt = (ln.get("text") or "").strip()
        m = CAPTION_RE.match(txt)
        if m:
            hits.append({
                "label": m.group(1),
                "text": txt,
                "bbox_norm": [
                    round(float(ln["x0"]) / w, 4),
                    round(float(ln["top"]) / h, 4),
                    round(float(ln["x1"]) / w, 4),
                    round(float(ln["bottom"]) / h, 4),
                ],
            })
    return hits


def extract_embedded_images(page: Any, page_num: int, fig_dir: Path, dpi: int) -> list[dict[str, Any]]:
    """Crop large embedded bitmap regions on a page as PNG files."""
    w, h = float(page.width), float(page.height)
    saved: list[dict[str, Any]] = []
    images = getattr(page, "images", []) or []

    idx = 0
    for im in images:
        x0 = max(0.0, float(im.get("x0", 0)))
        top = max(0.0, float(im.get("top", 0)))
        x1 = min(w, float(im.get("x1", 0)))
        bottom = min(h, float(im.get("bottom", 0)))
        if (x1 - x0) < 60 or (bottom - top) < 60:
            continue
        idx += 1
        pad = 4.0
        box = (max(0.0, x0 - pad), max(0.0, top - pad), min(w, x1 + pad), min(h, bottom + pad))
        out_name = f"p{page_num}_img{idx}.png"
        page.crop(box).to_image(resolution=dpi).save(str(fig_dir / out_name), format="PNG")
        saved.append({
            "file": f"figures/{out_name}",
            "page": page_num,
            "bbox_norm": [round(box[0] / w, 4), round(box[1] / h, 4), round(box[2] / w, 4), round(box[3] / h, 4)],
        })
    return saved


def clean_table(raw_table: list[list[str | None]]) -> list[list[str]]:
    cleaned: list[list[str]] = []
    for row in raw_table:
        cells = [re.sub(r"\s+", " ", (c or "").strip()) for c in row]
        if any(cells):
            cleaned.append(cells)
    return cleaned


def _join_continuation(prev_en: str, next_en: str) -> str:
    """Join a paragraph split across column/page boundaries, fixing trailing hyphens."""
    left = prev_en.rstrip()
    right = next_en.lstrip()
    if re.search(r"[A-Za-z]-$", left) and right and right[0].islower():
        return left[:-1] + right
    return left + " " + right


def build_skeleton_and_batches(
    pdf_name: str,
    metadata: dict[str, str],
    all_page_cols: list[tuple[int, bool, list[list[dict[str, Any]]]]],
    batch_chars: int,
    page1_doi: str = "",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Assemble an ID-tagged skeleton.json and balanced translation batches."""
    sections: list[dict[str, Any]] = []
    abstract_paras: list[dict[str, Any]] = []
    references: list[Any] = []
    detected_doi = page1_doi

    # Fallback DOI sniff from page 1 lines if not pre-sniffed
    if not detected_doi and all_page_cols:
        for col_lines in all_page_cols[0][2]:
            for ln in col_lines:
                for u in ln.get("links") or []:
                    m = DOI_RE.search(u)
                    if m and "doi.org/" in u.lower():
                        detected_doi = m.group(1).rstrip(".,;)")
                        break
                if detected_doi:
                    break
                m = DOI_RE.search(ln["text"])
                if m:
                    detected_doi = m.group(1).rstrip(".,;)")
                    break
            if detected_doi:
                break

    # Pre-group all columns so we know whether this document uses first-line paragraph indentation
    grouped_stream: list[tuple[int, bool, list[Any]]] = []
    in_refs_scan = False
    indented_cnt = 0
    body_para_cnt = 0
    for page_num, is_landscape, cols in all_page_cols:
        if is_landscape and not in_refs_scan:
            continue
        for col_lines in cols:
            if not col_lines:
                continue
            ref_split_idx = None
            for idx, ln in enumerate(col_lines):
                if REF_HEADER_RE.match(ln["text"]):
                    ref_split_idx = idx
                    break
            if ref_split_idx is not None:
                chunks = [(col_lines[:ref_split_idx], False), (col_lines[ref_split_idx + 1:], True)]
                in_refs_scan = True
            else:
                chunks = [(col_lines, in_refs_scan)]
            for line_group, ref_flag in chunks:
                paras = group_lines_to_paragraphs(line_group, is_ref_mode=ref_flag)
                grouped_stream.append((page_num, ref_flag, paras))
                if not ref_flag:
                    for item in paras:
                        if not item["is_heading"] and len(item["text"]) >= 80:
                            body_para_cnt += 1
                            if item["indented"]:
                                indented_cnt += 1

    uses_indent = body_para_cnt >= 6 and (indented_cnt / body_para_cnt) >= 0.35

    current_sec: dict[str, Any] | None = None
    in_abstract = False
    p_counter = 0
    sec_counter = 0
    used_sec_ids: set[str] = set()

    def next_pid() -> str:
        nonlocal p_counter
        p_counter += 1
        return f"p_{p_counter:03d}"

    def start_section(title: str, forced_id: str | None = None) -> None:
        nonlocal current_sec, sec_counter
        sec_counter += 1
        m_num = re.match(r"^(\d+(?:\.\d+)*)", title)
        level = 3 if (m_num and "." in m_num.group(1)) else 2
        base_id = forced_id or (f"sec-{m_num.group(1).replace('.', '-')}" if m_num else f"sec-{sec_counter}")
        sec_id = base_id
        suffix = 2
        while sec_id in used_sec_ids:
            sec_id = f"{base_id}-{suffix}"
            suffix += 1
        used_sec_ids.add(sec_id)
        current_sec = {
            "id": sec_id,
            "title_en": title,
            "title_zh": "",
            "level": level,
            "blocks": [],
        }
        sections.append(current_sec)

    for page_num, ref_flag, paras in grouped_stream:
        if ref_flag:
            in_abstract = False
        for item in paras:
            if ref_flag:
                ref_text = item["text"] if isinstance(item, dict) else item
                if len(ref_text) > 15:
                    references.append(item)
                continue

            para = item["text"]
            para_indented = bool(item["indented"])
            para_last_w = float(item["last_width_ratio"])
            para_is_heading = bool(item["is_heading"])

            if not para or (RUNNING_HEADER_RE.search(para) and len(para) < 160):
                continue

            if ABSTRACT_HEADER_RE.match(para):
                in_abstract = True
                continue

            if para_is_heading or is_section_heading(para):
                in_abstract = False
                start_section(para)
                continue

            if is_numeric_table_noise(para):
                continue

            # Merge orphan sentence fragment carried over from previous column/page
            if in_abstract:
                if len(para) < 90 and not para.endswith("."):
                    continue  # Skip Elsevier sidebar article info / keyword labels
                if abstract_paras and not SENTENCE_END_RE.search(abstract_paras[-1]["en"]):
                    abstract_paras[-1]["en"] = _join_continuation(abstract_paras[-1]["en"], para)
                else:
                    abstract_paras.append({"id": next_pid(), "en": para, "zh": ""})
                continue

            if current_sec is None:
                if page_num == 1 and len(para) < 260:
                    continue  # Skip title/author/affiliation/front-matter clutter on page 1
                start_section("Body", forced_id="sec-0")

            blocks = current_sec["blocks"]
            should_merge = False
            if blocks and blocks[-1].get("type") == "paragraph":
                prev_en = blocks[-1]["en"].rstrip()
                prev_last_w = float(blocks[-1].get("_last_w", 0.0))
                unfinished = not SENTENCE_END_RE.search(prev_en)
                if unfinished and (para[0].islower() or para[0] in "(,;:–—-" or not para_indented):
                    should_merge = True
                elif (
                    uses_indent
                    and not para_indented
                    and prev_last_w >= 0.78
                    and not RUNIN_HEADING_RE.match(para)
                ):
                    should_merge = True

            if should_merge:
                blocks[-1]["en"] = _join_continuation(blocks[-1]["en"], para)
                blocks[-1]["_last_w"] = para_last_w
            else:
                blocks.append({
                    "type": "paragraph",
                    "id": next_pid(),
                    "page": page_num,
                    "en": para,
                    "zh": "",
                    "_last_w": para_last_w,
                })

    # Strip internal geometry helper field before writing skeleton.json
    for sec in sections:
        for blk in sec["blocks"]:
            blk.pop("_last_w", None)

    skeleton = {
        "meta": {
            "title_en": metadata.get("Title") or Path(pdf_name).stem,
            "title_zh": "",
            "authors": [a.strip() for a in (metadata.get("Author") or "").split(",") if a.strip()],
            "affiliations": "",
            "venue": "",
            "year": "",
            "doi": detected_doi,
            "keywords": [],
            "source_pdf": pdf_name,
        },
        "abstract": abstract_paras,
        "sections": sections,
        "references": references,
    }

    # Build lightweight translation batches (ID -> English only, zero references)
    items: list[dict[str, str]] = []
    if skeleton["meta"]["title_en"]:
        items.append({"id": "title_zh", "kind": "title", "en": skeleton["meta"]["title_en"]})
    for p in abstract_paras:
        items.append({"id": p["id"], "kind": "abstract", "en": p["en"]})
    for sec in sections:
        items.append({"id": sec["id"], "kind": "heading", "en": sec["title_en"]})
        for blk in sec["blocks"]:
            if blk.get("type") == "paragraph":
                items.append({"id": blk["id"], "kind": "paragraph", "en": blk["en"]})

    batches: list[dict[str, Any]] = []
    cur_items: list[dict[str, str]] = []
    cur_len = 0
    for it in items:
        it_len = len(it["en"])
        if cur_items and cur_len + it_len > batch_chars:
            batches.append({"batch": len(batches) + 1, "char_count": cur_len, "items": cur_items})
            cur_items = []
            cur_len = 0
        cur_items.append(it)
        cur_len += it_len
    if cur_items:
        batches.append({"batch": len(batches) + 1, "char_count": cur_len, "items": cur_items})

    return skeleton, batches


def build_floats_overview(pdf: Any, page_nums: list[int], out_path: Path, dpi: int = 96) -> None:
    """Render all float/table/landscape pages onto ONE grid-ruled PNG so the agent needs only 1 image view."""
    if not page_nums:
        return
    cols = 2 if len(page_nums) > 1 else 1
    rows = math.ceil(len(page_nums) / cols)
    cell_w, cell_h, hdr_h, pad = 560, 720, 28, 12
    sheet = Image.new(
        "RGB",
        (cols * (cell_w + pad) + pad, rows * (cell_h + hdr_h + pad) + pad),
        (242, 240, 235),
    )
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()

    for idx, pno in enumerate(page_nums):
        page = pdf.pages[pno - 1]
        im = page.to_image(resolution=dpi).original.convert("RGB")
        # Draw 0.1-step normalized coordinate grid directly on the page image
        im_draw = ImageDraw.Draw(im)
        iw, ih = im.width, im.height
        for step in range(1, 10):
            frac = step / 10.0
            gx = int(iw * frac)
            gy = int(ih * frac)
            im_draw.line([(gx, 0), (gx, ih)], fill=(195, 220, 235), width=1)
            im_draw.line([(0, gy), (iw, gy)], fill=(195, 220, 235), width=1)
            im_draw.text((gx + 2, 4), f"{frac:.1f}", fill=(190, 40, 40), font=font)
            im_draw.text((4, gy + 2), f"{frac:.1f}", fill=(190, 40, 40), font=font)

        r, c = divmod(idx, cols)
        ox = pad + c * (cell_w + pad)
        oy = pad + r * (cell_h + hdr_h + pad)
        orient = "landscape" if iw > ih else "portrait"
        draw.rectangle([ox, oy, ox + cell_w, oy + hdr_h], fill=(30, 86, 112))
        draw.text((ox + 10, oy + 7), f"Page {pno} ({orient}, norm grid 0.1)", fill=(255, 255, 255), font=font)
        draw.rectangle([ox, oy + hdr_h, ox + cell_w, oy + hdr_h + cell_h], fill=(255, 255, 255), outline=(180, 175, 165))

        thumb = im.copy()
        thumb.thumbnail((cell_w - 10, cell_h - 10), Image.Resampling.LANCZOS)
        tx = ox + (cell_w - thumb.width) // 2
        ty = oy + hdr_h + (cell_h - thumb.height) // 2
        sheet.paste(thumb, (tx, ty))

    sheet.convert("P", palette=Image.ADAPTIVE, colors=64).save(str(out_path), format="PNG", optimize=True)


EQ_NUM_RE = re.compile(r"(?:eq\.?\s*)?\((\d{1,2}[a-z]?)\)\s*$", re.IGNORECASE)
EQ_MATH_RE = re.compile(
    r"[=∑√∫∂÷×±≤≥≠≈βαγεθλμρσφωΔΩ]|(?:\b(?:eq\.|PEG|MPEG|CAPM|WACC|log|ln|exp)\s*=)|(?:\b[a-zA-Z]+_?[it]\s*\+)",
    re.IGNORECASE,
)
FLOAT_REF_RE = re.compile(
    r"\b((?:Table|Fig\.?|Figure|Appendix|Eq\.?|Equation)\s*(?:\(\d+[a-z]?\)|\d+[A-Za-z]?|[A-Z]\b))",
    re.IGNORECASE,
)


def find_equations(
    page: Any,
    two_col: bool = False,
    exclude_y_ranges: list[tuple[float, float]] | None = None,
) -> list[dict[str, Any]]:
    """Locate standalone numbered display equations and estimate normalized crop boxes."""
    w, h = float(page.width), float(page.height)
    regions = [page.crop((0, 0, w * 0.5, h)), page.crop((w * 0.5, 0, w, h))] if two_col else [page]
    hits: list[dict[str, Any]] = []
    seen_nums: set[str] = set()
    for reg in regions:
        lines = reg.extract_text_lines(return_chars=False) if hasattr(reg, "extract_text_lines") else []
        for idx, ln in enumerate(lines):
            txt = clean_pdf_text(ln.get("text") or "")
            if not txt or len(txt) > 190:
                continue
            top, bottom = float(ln["top"]), float(ln["bottom"])
            mid_y = (top + bottom) * 0.5
            if top < h * 0.065 or bottom > h * 0.945:
                continue
            if exclude_y_ranges and any(y0 <= mid_y <= y1 for y0, y1 in exclude_y_ranges):
                continue
            m = EQ_NUM_RE.search(txt)
            if not m:
                continue
            # Also check previous line for multiline regression equations where (n) sits on the last line
            prev_txt = clean_pdf_text(lines[idx - 1].get("text") or "") if idx > 0 else ""
            prev_gap = (top - float(lines[idx - 1]["bottom"])) if idx > 0 else 999.0
            context_txt = f"{prev_txt} {txt}" if prev_gap < 22.0 else txt
            has_eq_word = bool(re.search(r"\beq\.?\s*\(\d", txt, re.IGNORECASE))
            if not has_eq_word and not EQ_MATH_RE.search(context_txt):
                continue
            eq_no = m.group(1)
            if eq_no in seen_nums:
                continue
            seen_nums.add(eq_no)
            # Expand upward if preceding 1-2 lines are part of the same multiline math block
            box_top = top
            box_x0 = float(ln["x0"])
            box_x1 = float(ln["x1"])
            for back in (1, 2):
                if idx - back >= 0:
                    pln = lines[idx - back]
                    ptxt = clean_pdf_text(pln.get("text") or "")
                    if (box_top - float(pln["bottom"])) < 18.0 and EQ_MATH_RE.search(ptxt):
                        box_top = float(pln["top"])
                        box_x0 = min(box_x0, float(pln["x0"]))
                        box_x1 = max(box_x1, float(pln["x1"]))
                    else:
                        break
            x0 = max(0.0, box_x0 - 8.0)
            x1 = min(w, box_x1 + 8.0)
            y0 = max(0.0, box_top - 14.0)
            y1 = min(h, bottom + 14.0)
            hits.append({
                "number": f"({eq_no})",
                "text": txt[:120],
                "bbox_norm": [round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)],
            })
    return hits


def build_crop_spec_draft(pages_info: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build an initial crop_spec_draft.json from detected tables, figures, landscape pages, and equations."""
    draft: list[dict[str, Any]] = []
    used_names: set[str] = set()

    def unique_name(stem: str) -> str:
        clean = re.sub(r"[^a-z0-9]+", "_", stem.lower()).strip("_") or "asset"
        name = f"{clean}.png"
        k = 2
        while name in used_names:
            name = f"{clean}_p{k}.png"
            k += 1
        used_names.add(name)
        return name

    for pg in pages_info:
        pno = pg["page"]
        excl = pg.get("excluded_float_y") or []
        if pg["landscape"]:
            label = pg["captions"][0]["label"] if pg["captions"] else f"page_{pno}_table"
            draft.append({
                "name": unique_name(label),
                "page": pno,
                "bbox": [0.05, 0.06, 0.95, 0.93],
                "normalized": True,
                "dpi": 220,
                "kind": "table",
                "note": "Auto-draft (landscape page); verify against floats_overview.png",
            })
        else:
            for cap in pg["captions"]:
                cy0, cy1 = cap["bbox_norm"][1], cap["bbox_norm"][3]
                is_fig = bool(FIGURE_CAPTION_RE.match(cap["label"]))
                matched_y = next(
                    ([a, b] for a, b in excl if a - 0.02 <= cy0 <= b + 0.02),
                    None,
                )
                if matched_y:
                    y0, y1 = max(0.04, matched_y[0] - 0.008), min(0.95, matched_y[1] + 0.008)
                elif is_fig:
                    y0, y1 = max(0.05, cy0 - 0.36), min(0.95, cy1 + 0.015)
                else:
                    y0, y1 = max(0.05, cy0 - 0.01), min(0.95, cy1 + 0.35)
                draft.append({
                    "name": unique_name(cap["label"]),
                    "page": pno,
                    "bbox": [0.055, round(y0, 4), 0.945, round(y1, 4)],
                    "normalized": True,
                    "dpi": 220,
                    "kind": "figure" if is_fig else "table",
                    "caption": cap["text"],
                })
        for eq in pg.get("equations") or []:
            eq_num = eq["number"].strip("()")
            draft.append({
                "name": unique_name(f"eq_{eq_num}"),
                "page": pno,
                "bbox": eq["bbox_norm"],
                "normalized": True,
                "dpi": 240,
                "kind": "equation",
                "number": eq["number"],
                "note": "Auto-draft equation crop; verify height covers fractions/multiline rows",
            })
    return draft


def write_skeleton_index(
    skeleton: dict[str, Any],
    pages_info: list[dict[str, Any]],
    front_matter_lines: list[str],
    out_path: Path,
) -> None:
    """Write a compact 1-read structural index (~10-16KB) so the agent never paginates skeleton.json."""
    lines: list[str] = [
        f"# Skeleton Index: {skeleton['meta'].get('source_pdf', '')}",
        f"- Title: {skeleton['meta'].get('title_en', '')}",
        f"- DOI: {skeleton['meta'].get('doi', '') or '(not detected)'}",
        f"- References: {len(skeleton.get('references') or [])}",
    ]
    if front_matter_lines:
        lines.append("\n## Page 1 Front-Matter (for meta_patch: authors/affiliations/venue/keywords)")
        for fm in front_matter_lines[:24]:
            lines.append(f"  {fm}")

    lines.append("\n## Abstract")
    for p in skeleton.get("abstract") or []:
        wc = len(p["en"].split())
        lines.append(f"- {p['id']} ({wc}w): {p['en'][:95]}")

    lines.append("\n## Sections & Paragraphs (with inline Fig/Table/Eq reference hints)")
    for sec in skeleton.get("sections") or []:
        blks = sec.get("blocks") or []
        lines.append(f"\n### {sec['id']} [L{sec.get('level', 2)}] {sec['title_en']} ({len(blks)} paras)")
        for b in blks:
            en = b.get("en", "")
            wc = len(en.split())
            flag = " [SHORT]" if wc < 18 else ""
            raw_refs = FLOAT_REF_RE.findall(en)
            uniq_refs: list[str] = []
            for r in raw_refs:
                rn = re.sub(r"\s+", " ", r).strip()
                if rn not in uniq_refs:
                    uniq_refs.append(rn)
            ref_hint = f" [refs: {', '.join(uniq_refs[:5])}]" if uniq_refs else ""
            lines.append(f"- {b['id']} p{b.get('page', '?')} ({wc}w){flag}{ref_hint}: {en[:90]}")

    lines.append("\n## Detected Captions, Equations & Float Pages")
    for pg in pages_info:
        if pg["captions"] or pg.get("equations") or pg["landscape"] or pg.get("excluded_float_y"):
            tag = " [LANDSCAPE]" if pg["landscape"] else ""
            lines.append(f"- Page {pg['page']}{tag}:")
            for cap in pg["captions"]:
                lines.append(f"  - {cap['label']} {cap['bbox_norm']}: {cap['text'][:100]}")
            for eq in pg.get("equations") or []:
                lines.append(f"  - Eq. {eq['number']} {eq['bbox_norm']}: {eq['text'][:85]}")

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_markdown_batches(batches: list[dict[str, Any]], batches_dir: Path) -> None:
    """Write line-wrapped Markdown batch files to prevent shell truncation & rtk single-line folding."""
    for old in batches_dir.glob("batch_*.md"):
        old.unlink()
    for b in batches:
        md_parts = [
            f"# Translation Batch {b['batch']:02d} ({len(b['items'])} items, {b['char_count']} chars)",
            "Translate EVERY item below into Chinese. Output ONLY a flat JSON object mapping each id to its Chinese translation.",
            "",
        ]
        for it in b["items"]:
            md_parts.append(f"### [{it['id']}] ({it['kind']})")
            wrapped = textwrap.fill(it["en"], width=100, break_long_words=False, break_on_hyphens=False)
            md_parts.append(wrapped)
            md_parts.append("")
        (batches_dir / f"batch_{b['batch']:02d}.md").write_text("\n".join(md_parts), encoding="utf-8")


def cmd_extract(args: argparse.Namespace) -> int:
    pdf_path = Path(args.pdf).resolve()
    out_dir = Path(args.out).resolve()
    fig_dir = out_dir / "figures"
    pages_dir = out_dir / "pages"
    batches_dir = out_dir / "batches"
    out_dir.mkdir(parents=True, exist_ok=True)
    fig_dir.mkdir(parents=True, exist_ok=True)
    batches_dir.mkdir(parents=True, exist_ok=True)
    if args.render_pages:
        pages_dir.mkdir(parents=True, exist_ok=True)

    result: dict[str, Any] = {
        "source_pdf": pdf_path.name,
        "page_count": 0,
        "metadata": {},
        "pages": [],
    }
    all_page_cols: list[tuple[int, bool, list[list[dict[str, Any]]]]] = []
    float_page_nums: list[int] = []
    front_matter_lines: list[str] = []
    md_lines: list[str] = [f"# Extracted Text: {pdf_path.name}\n"]

    page1_doi = ""
    with pdfplumber.open(str(pdf_path)) as pdf:
        result["page_count"] = len(pdf.pages)
        result["metadata"] = {k: str(v) for k, v in (pdf.metadata or {}).items() if v is not None}
        body_font_size = estimate_body_font_size(pdf)

        for i, page in enumerate(pdf.pages, start=1):
            if i == 1:
                page1_doi = sniff_page1_doi(page)
                if hasattr(page, "extract_text_lines"):
                    h1 = float(page.height)
                    for ln in page.extract_text_lines(return_chars=False):
                        if float(ln["top"]) < h1 * 0.58:
                            t = clean_pdf_text(ln.get("text") or "")
                            if t:
                                front_matter_lines.append(t)
            is_landscape = float(page.width) > float(page.height)
            two_col = detect_two_column(page)
            captions = find_captions(page)
            float_y_ranges = [] if is_landscape else detect_float_y_ranges(page, captions, body_font_size=body_font_size)
            equations = [] if is_landscape else find_equations(page, two_col=two_col, exclude_y_ranges=float_y_ranges)
            cols = extract_page_columns(
                page,
                two_col,
                exclude_y_ranges=float_y_ranges,
                page_num=i,
                body_font_size=body_font_size,
            )
            all_page_cols.append((i, is_landscape, cols))

            if captions or equations or is_landscape or float_y_ranges:
                float_page_nums.append(i)

            text = "\n\n".join(
                "\n".join(ln["text"] for ln in col) for col in cols if col
            )
            raw_tables = page.extract_tables() or []
            tables = [ct for t in raw_tables if (ct := clean_table(t)) and len(ct) >= 2]
            images = extract_embedded_images(page, i, fig_dir, args.dpi)

            page_img_rel = None
            if args.render_pages:
                p_img = pages_dir / f"page_{i:02d}.png"
                page.to_image(resolution=args.page_dpi).save(str(p_img), format="PNG")
                page_img_rel = f"pages/page_{i:02d}.png"

            h = float(page.height)
            result["pages"].append({
                "page": i,
                "width": round(float(page.width), 2),
                "height": round(h, 2),
                "landscape": is_landscape,
                "two_column": two_col,
                "captions": captions,
                "equations": equations,
                "excluded_float_y": [[round(a / h, 4), round(b / h, 4)] for a, b in float_y_ranges],
                "tables": tables,
                "embedded_images": images,
                "page_preview": page_img_rel,
            })

            md_lines.append(f"\n## Page {i} ({'landscape' if is_landscape else ('2-col' if two_col else '1-col')})\n")
            if captions:
                md_lines.append("### Captions")
                for c in captions:
                    md_lines.append(f"- **{c['label']}** {c['bbox_norm']}: {c['text']}")
            if equations:
                md_lines.append("### Equations")
                for eq in equations:
                    md_lines.append(f"- **Eq. {eq['number']}** {eq['bbox_norm']}: {eq['text']}")
            md_lines.append(text)

        floats_overview_path = out_dir / "floats_overview.png"
        if float_page_nums and not args.no_floats_overview:
            build_floats_overview(pdf, float_page_nums, floats_overview_path)

    skeleton, batches = build_skeleton_and_batches(
        pdf_path.name, result["metadata"], all_page_cols, args.batch_chars, page1_doi=page1_doi
    )
    crop_draft = build_crop_spec_draft(result["pages"])

    (out_dir / "extracted.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "extracted_text.md").write_text("\n".join(md_lines), encoding="utf-8")
    (out_dir / "skeleton.json").write_text(json.dumps(skeleton, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "crop_spec_draft.json").write_text(json.dumps(crop_draft, ensure_ascii=False, indent=2), encoding="utf-8")
    write_skeleton_index(skeleton, result["pages"], front_matter_lines, out_dir / "skeleton_index.txt")

    # Clear stale batch files and emit both .json and line-wrapped .md batches
    for old in batches_dir.glob("batch_*.json"):
        old.unlink()
    for b in batches:
        b_path = batches_dir / f"batch_{b['batch']:02d}.json"
        b_path.write_text(json.dumps(b, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown_batches(batches, batches_dir)

    para_count = len(skeleton["abstract"]) + sum(
        sum(1 for blk in s["blocks"] if blk.get("type") == "paragraph")
        for s in skeleton["sections"]
    )
    total_caps = sum(len(p["captions"]) for p in result["pages"])
    total_eqs = sum(len(p["equations"]) for p in result["pages"])
    ov_note = f"floats_overview={len(float_page_nums)}p" if float_page_nums else "floats_overview=none"
    print(
        f"OK: {pdf_path.name} -> {out_dir} "
        f"(pages={result['page_count']}, sections={len(skeleton['sections'])}, "
        f"paragraphs={para_count}, references={len(skeleton['references'])}, "
        f"captions={total_caps}, equations={total_eqs}, draft_crops={len(crop_draft)}, "
        f"batches={len(batches)}, {ov_note})"
    )
    return 0


def _crop_one(pdf: Any, page_num: int, bbox: list[float], normalized: bool, dpi: int) -> Image.Image:
    if page_num < 1 or page_num > len(pdf.pages):
        raise ValueError(f"page {page_num} out of range 1..{len(pdf.pages)}")
    page = pdf.pages[page_num - 1]
    w, h = float(page.width), float(page.height)
    x0, y0, x1, y1 = bbox
    if normalized:
        x0, y0, x1, y1 = x0 * w, y0 * h, x1 * w, y1 * h
    box = (max(0.0, x0), max(0.0, y0), min(w, x1), min(h, y1))
    if box[2] <= box[0] or box[3] <= box[1]:
        raise ValueError(f"invalid crop box {box} on page {page_num}")
    return page.crop(box).to_image(resolution=dpi).original


def cmd_crop(args: argparse.Namespace) -> int:
    pdf_path = Path(args.pdf).resolve()
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    coords = [float(x.strip()) for x in args.bbox.split(",")]
    if len(coords) != 4:
        print("ERROR: --bbox must be 4 comma-separated numbers: x0,y0,x1,y1", file=sys.stderr)
        return 2

    with pdfplumber.open(str(pdf_path)) as pdf:
        img = _crop_one(pdf, args.page, coords, args.normalized, args.dpi)
        img.save(str(out_path), format="PNG")

    print(f"OK: cropped page {args.page} -> {out_path}")
    return 0


def build_contact_sheet(labeled_images: list[tuple[str, Image.Image]], out_path: Path) -> None:
    """Arrange all cropped figures/tables onto a single labeled PNG for 1-turn visual QA."""
    if not labeled_images:
        return
    cols = 2 if len(labeled_images) > 1 else 1
    rows = math.ceil(len(labeled_images) / cols)
    cell_w, cell_h, hdr_h, pad = 760, 520, 34, 16
    sheet = Image.new("RGB", (cols * (cell_w + pad) + pad, rows * (cell_h + hdr_h + pad) + pad), (242, 240, 235))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()

    for idx, (label, im) in enumerate(labeled_images):
        r, c = divmod(idx, cols)
        ox = pad + c * (cell_w + pad)
        oy = pad + r * (cell_h + hdr_h + pad)
        # Header bar
        draw.rectangle([ox, oy, ox + cell_w, oy + hdr_h], fill=(30, 86, 112))
        draw.text((ox + 10, oy + 10), f"{label}  ({im.width}x{im.height}px)", fill=(255, 255, 255), font=font)
        # Frame background
        draw.rectangle([ox, oy + hdr_h, ox + cell_w, oy + hdr_h + cell_h], fill=(255, 255, 255), outline=(180, 175, 165))
        # Fit thumbnail inside cell
        thumb = im.copy()
        thumb.thumbnail((cell_w - 16, cell_h - 16), Image.Resampling.LANCZOS)
        tx = ox + (cell_w - thumb.width) // 2
        ty = oy + hdr_h + (cell_h - thumb.height) // 2
        sheet.paste(thumb, (tx, ty))

    sheet.save(str(out_path), format="PNG")


def cmd_crop_batch(args: argparse.Namespace) -> int:
    """Batch-crop figures/tables (supporting multi-page stitches) + render 1 contact sheet.

    Spec JSON format (list of objects):
    [
      {"name": "fig_1.png", "page": 5, "bbox": [0.095, 0.292, 0.905, 0.629], "normalized": true, "dpi": 220},
      {"name": "table_2b.png", "normalized": true, "dpi": 200, "parts": [
        {"page": 8, "bbox": [0.055, 0.545, 0.945, 0.916]},
        {"page": 9, "bbox": [0.055, 0.099, 0.945, 0.172]}
      ]}
    ]
    """
    pdf_path = Path(args.pdf).resolve()
    spec_path = Path(args.spec).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    specs = json.loads(spec_path.read_text(encoding="utf-8"))
    labeled: list[tuple[str, Image.Image]] = []

    with pdfplumber.open(str(pdf_path)) as pdf:
        for item in specs:
            name = item["name"]
            norm = bool(item.get("normalized", True))
            dpi = int(item.get("dpi", args.dpi))

            if "parts" in item:
                imgs = [_crop_one(pdf, p["page"], p["bbox"], norm, dpi) for p in item["parts"]]
                w = max(im.width for im in imgs)
                total_h = sum(im.height for im in imgs)
                stitched = Image.new("RGB", (w, total_h), (255, 255, 255))
                y = 0
                for im in imgs:
                    stitched.paste(im, (0, y))
                    y += im.height
                final_img = stitched
            else:
                final_img = _crop_one(pdf, item["page"], item["bbox"], norm, dpi)

            out_file = out_dir / name
            final_img.save(str(out_file), format="PNG")
            labeled.append((name, final_img))

    preview_path = Path(args.preview).resolve() if args.preview else (out_dir.parent / "figures_preview.png")
    build_contact_sheet(labeled, preview_path)
    print(f"OK: cropped {len(labeled)} asset(s) -> {out_dir} | preview -> {preview_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract structured skeleton, batches & figures from PDF.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ext = sub.add_parser("extract", help="Extract skeleton.json, translation batches, captions & images")
    p_ext.add_argument("pdf", help="Path to source PDF")
    p_ext.add_argument("--out", required=True, help="Output working directory")
    p_ext.add_argument("--dpi", type=int, default=200, help="DPI for embedded bitmap crops (default: 200)")
    p_ext.add_argument("--batch-chars", type=int, default=24000, help="Target chars per translation batch (default: 24000)")
    p_ext.add_argument("--no-floats-overview", action="store_true", help="Skip generating floats_overview.png grid sheet")
    p_ext.add_argument("--render-pages", action="store_true", help="Also render full page PNG previews (rarely needed)")
    p_ext.add_argument("--page-dpi", type=int, default=130, help="DPI for full page previews (default: 130)")
    p_ext.set_defaults(func=cmd_extract)

    p_crop = sub.add_parser("crop", help="Crop a single region from a PDF page")
    p_crop.add_argument("pdf", help="Path to source PDF")
    p_crop.add_argument("--page", type=int, required=True, help="1-based page number")
    p_crop.add_argument("--bbox", required=True, help="x0,y0,x1,y1 (points, or 0..1 with --normalized)")
    p_crop.add_argument("--normalized", action="store_true", help="Interpret bbox as 0..1 page ratios")
    p_crop.add_argument("--dpi", type=int, default=220, help="Output PNG DPI (default: 220)")
    p_crop.add_argument("--out", required=True, help="Output PNG path")
    p_crop.set_defaults(func=cmd_crop)

    p_batch = sub.add_parser("crop-batch", help="Crop multiple regions/stitches and generate 1 contact sheet")
    p_batch.add_argument("pdf", help="Path to source PDF")
    p_batch.add_argument("--spec", required=True, help="Path to crop spec JSON")
    p_batch.add_argument("--out-dir", required=True, help="Directory to save cropped PNGs")
    p_batch.add_argument("--preview", default="", help="Contact sheet PNG path (default: <out-dir>/../figures_preview.png)")
    p_batch.add_argument("--dpi", type=int, default=200, help="Default DPI (default: 200)")
    p_batch.set_defaults(func=cmd_crop_batch)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
