from __future__ import annotations

import re
import statistics
from pathlib import Path
from typing import Iterator, List, Optional

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.shapes.base import BaseShape

from parsers.base import (
    BaseDocumentParser,
    format_markdown_table,
    format_superscript_citation,
    is_citation_superscript_text,
    normalize_unicode_superscripts,
)
from schemas import PageOrSlideContent, ParsedDocument

_A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_FOOTNOTE_LINE_RE = re.compile(
    r"^\s*(?:\[\d+\]|\^\[\d+\]|\d+[.)]\s+[A-Za-z가-힣]|\*|†|‡|참고|출처|Ref(?:erence)?s?:?)",
    re.IGNORECASE,
)


def _iter_shapes(shapes) -> Iterator[BaseShape]:
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _iter_shapes(shape.shapes)
        else:
            yield shape


def _is_run_superscript(run) -> bool:
    try:
        r_pr = run._r.find(f"{_A_NS}rPr")
        if r_pr is not None:
            baseline = r_pr.get("baseline")
            if baseline is not None and int(baseline) > 10000:
                return True
    except Exception:
        pass
    return False


def _extract_paragraph_text(paragraph) -> str:
    parts: List[str] = []
    for run in paragraph.runs:
        text = run.text or ""
        if not text:
            continue
        if _is_run_superscript(run) and is_citation_superscript_text(text):
            parts.append(format_superscript_citation(text))
        else:
            parts.append(normalize_unicode_superscripts(text))

    if not parts and paragraph.text:
        return normalize_unicode_superscripts(" ".join(paragraph.text.split()))
    return " ".join("".join(parts).split())


def _average_font_pt(text_frame) -> Optional[float]:
    sizes: List[float] = []
    for para in text_frame.paragraphs:
        for run in para.runs:
            if run.text.strip() and run.font.size is not None:
                sizes.append(float(run.font.size.pt))
    return statistics.mean(sizes) if sizes else None


class PptxParser(BaseDocumentParser):
    """python-pptx 기반 슬라이드 본문·표·그룹도형·하단각주·발표자노트 파서"""

    def parse(self, file_path: Path) -> ParsedDocument:
        prs = Presentation(str(file_path))
        slide_height = float(prs.slide_height or 1)
        pages: List[PageOrSlideContent] = []

        for idx, slide in enumerate(prs.slides, start=1):
            body_blocks: List[str] = []
            tables_md: List[str] = []
            footnotes: List[str] = []

            for shape in _iter_shapes(slide.shapes):
                if shape.has_table:
                    rows: List[List[str]] = []
                    for row in shape.table.rows:
                        row_cells: List[str] = []
                        for cell in row.cells:
                            cell_lines = [
                                _extract_paragraph_text(p)
                                for p in cell.text_frame.paragraphs
                            ]
                            row_cells.append(" ".join(line for line in cell_lines if line))
                        rows.append(row_cells)
                    md = format_markdown_table(rows)
                    if md:
                        tables_md.append(md)
                    continue

                if shape.has_text_frame:
                    para_lines = [
                        _extract_paragraph_text(p)
                        for p in shape.text_frame.paragraphs
                    ]
                    para_lines = [line for line in para_lines if line]
                    if not para_lines:
                        continue

                    top_ratio = float(getattr(shape, "top", 0) or 0) / slide_height
                    avg_pt = _average_font_pt(shape.text_frame)
                    is_footer_pos = top_ratio >= 0.72
                    looks_like_footnote = any(_FOOTNOTE_LINE_RE.match(line) for line in para_lines)

                    if is_footer_pos and ((avg_pt is not None and avg_pt <= 13.0) or looks_like_footnote):
                        footnotes.extend(para_lines)
                    else:
                        body_blocks.append("\n".join(para_lines))

            slide_notes: Optional[str] = None
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                note_lines = [
                    _extract_paragraph_text(p)
                    for p in slide.notes_slide.notes_text_frame.paragraphs
                ]
                joined_notes = "\n".join(line for line in note_lines if line)
                if joined_notes:
                    slide_notes = joined_notes

            pages.append(
                PageOrSlideContent(
                    page_or_slide=idx,
                    body_blocks=body_blocks,
                    tables=tables_md,
                    footnotes=footnotes,
                    slide_notes=slide_notes,
                )
            )

        return ParsedDocument(
            source_file=str(file_path),
            file_type="pptx",
            total_pages_or_slides=len(pages),
            pages=pages,
        )
