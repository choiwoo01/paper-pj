from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional, Tuple

import pdfplumber
import pymupdf as fitz  # PyMuPDF
from lxml import etree

from parsers.base import format_markdown_table
from schemas import PaperSection

_SECTION_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?"
    r"(Abstract|Background|Introduction|Methods?|Patients\s+and\s+Methods|Study\s+Design|"
    r"Baseline\s+Characteristics|Endpoints?|Outcomes?|Statistical\s+Analysis|"
    r"Results?|Subgroup\s+Analysis|Efficacy|Safety|Adverse\s+Events|"
    r"Discussion|Limitations?|Conclusions?|References?)"
    r"\s*:?\s*$",
    re.IGNORECASE,
)


def _point_in_any_bbox(
    x: float,
    y: float,
    bboxes: List[Tuple[float, float, float, float]],
) -> bool:
    for x0, y0, x1, y1 in bboxes:
        if x0 <= x <= x1 and y0 <= y <= y1:
            return True
    return False


def _sort_academic_blocks(
    text_blocks: List[Tuple[float, float, float, float, str]],
    page_width: float,
) -> List[str]:
    """
    2단 학술지 논문 PDF의 본문 블록을 읽기 순서대로 정렬합니다.
    - 단일 컬럼 문서는 단순히 위->아래(y0, x0) 순서를 유지합니다.
    - 좌/우 2단 컬럼이 공존하는 경우, 중앙을 가로지르는 전폭 블록(제목·전폭 초록·섹션 헤더)을
      기준으로 구간을 나누어 각 구간 내에서 좌측 컬럼을 먼저 읽은 뒤 우측 컬럼을 읽습니다.
    """
    if not text_blocks:
        return []

    w = max(float(page_width or 1.0), 1.0)
    has_left_col = any(b[2] <= w * 0.55 for b in text_blocks)
    has_right_col = any(b[0] >= w * 0.45 for b in text_blocks)

    if not (has_left_col and has_right_col):
        ordered = sorted(text_blocks, key=lambda b: (b[1], b[0]))
        return [b[4] for b in ordered]

    full_width: List[Tuple[float, float, float, float, str]] = []
    narrow: List[Tuple[float, float, float, float, str]] = []
    for blk in text_blocks:
        x0, _, x1, _, _ = blk
        if x0 < w * 0.42 and x1 > w * 0.58:
            full_width.append(blk)
        else:
            narrow.append(blk)

    full_width.sort(key=lambda b: (b[1], b[0]))
    narrow_sorted = sorted(narrow, key=lambda b: (b[1], b[0]))

    ordered_texts: List[str] = []
    used_indices: set[int] = set()

    def _emit_band(band_blocks: List[Tuple[float, float, float, float, str]]) -> None:
        left = [b for b in band_blocks if ((b[0] + b[2]) / 2.0) < w * 0.5]
        right = [b for b in band_blocks if ((b[0] + b[2]) / 2.0) >= w * 0.5]
        for col in (sorted(left, key=lambda b: (b[1], b[0])), sorted(right, key=lambda b: (b[1], b[0]))):
            for blk in col:
                ordered_texts.append(blk[4])

    for fw in full_width:
        band: List[Tuple[float, float, float, float, str]] = []
        for idx, blk in enumerate(narrow_sorted):
            if idx in used_indices:
                continue
            blk_cy = (blk[1] + blk[3]) / 2.0
            if blk_cy < fw[1]:
                band.append(blk)
                used_indices.add(idx)
        _emit_band(band)
        ordered_texts.append(fw[4])

    remaining = [blk for idx, blk in enumerate(narrow_sorted) if idx not in used_indices]
    _emit_band(remaining)
    return ordered_texts


def extract_sections_from_pdf(pdf_path: Path) -> Tuple[Optional[str], List[PaperSection]]:
    """
    PDF 논문 파일에서 페이지/섹션별 원문 텍스트(2단 레이아웃 정렬), 통계 표(pdfplumber)
    및 초록을 추출합니다.
    """
    sections: List[PaperSection] = []
    abstract_parts: List[str] = []
    current_heading = "Title / Abstract"
    table_counter = 0

    with fitz.open(str(pdf_path)) as doc, pdfplumber.open(str(pdf_path)) as plumber_doc:
        for idx, page in enumerate(doc, start=1):
            plumber_page = plumber_doc.pages[idx - 1] if idx - 1 < len(plumber_doc.pages) else None
            page_tables: List[str] = []
            table_bboxes: List[Tuple[float, float, float, float]] = []

            if plumber_page is not None:
                try:
                    for tbl in plumber_page.find_tables() or []:
                        raw_rows = tbl.extract() or []
                        non_empty = [r for r in raw_rows if any((c or "").strip() for c in r)]
                        if len(non_empty) >= 2 and max(len(r) for r in non_empty) >= 2:
                            md = format_markdown_table(non_empty)
                            if md:
                                page_tables.append(md)
                                table_bboxes.append(tbl.bbox)
                except Exception:
                    pass

            text_blocks: List[Tuple[float, float, float, float, str]] = []
            for blk in page.get_text("blocks") or []:
                if len(blk) < 7 or int(blk[6]) != 0:
                    continue
                x0, y0, x1, y1, raw_txt = float(blk[0]), float(blk[1]), float(blk[2]), float(blk[3]), str(blk[4] or "")
                if not raw_txt.strip():
                    continue
                cx = (x0 + x1) / 2.0
                cy = (y0 + y1) / 2.0
                if table_bboxes and _point_in_any_bbox(cx, cy, table_bboxes):
                    continue
                text_blocks.append((x0, y0, x1, y1, raw_txt))

            ordered_blocks = _sort_academic_blocks(text_blocks, float(page.rect.width or 1.0))
            if ordered_blocks:
                lines = [ln.strip() for blk_txt in ordered_blocks for ln in blk_txt.splitlines() if ln.strip()]
            else:
                raw_text = page.get_text("text") or ""
                lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]

            if lines:
                page_buf: List[str] = []
                page_heading = f"{current_heading} (Page {idx})"

                def _flush_section() -> None:
                    nonlocal page_buf
                    if page_buf:
                        text_block = "\n".join(page_buf)
                        sections.append(
                            PaperSection(
                                heading=page_heading,
                                page_number=idx,
                                text=text_block,
                            )
                        )
                        if "abstract" in page_heading.lower() and idx <= 2:
                            abstract_parts.append(text_block)
                        page_buf = []

                for line in lines:
                    heading_match = _SECTION_HEADING_RE.match(line)
                    if heading_match:
                        _flush_section()
                        current_heading = heading_match.group(1).title()
                        page_heading = f"{current_heading} (Page {idx})"
                    else:
                        page_buf.append(line)

                _flush_section()

            for md_table in page_tables:
                table_counter += 1
                sections.append(
                    PaperSection(
                        heading=f"Table {table_counter} (Page {idx})",
                        page_number=idx,
                        text=md_table,
                    )
                )

    abstract_text = "\n".join(abstract_parts).strip() if abstract_parts else None
    if not abstract_text and sections:
        first_page_text = "\n".join(
            s.text for s in sections if s.page_number == 1 and not s.heading.startswith("Table ")
        )
        abs_match = re.search(
            r"Abstract\s*[:\n]\s*(.*?)(?=\n(?:Introduction|Background|Methods?|Patients)\b|\Z)",
            first_page_text,
            re.IGNORECASE | re.DOTALL,
        )
        if abs_match:
            abstract_text = abs_match.group(1).strip()

    return abstract_text, sections


def _elem_text(elem: etree._Element) -> str:
    return " ".join("".join(elem.itertext()).split())


def extract_sections_from_xml(xml_text: str) -> Tuple[Optional[str], List[PaperSection]]:
    """PMC / Europe PMC JATS Full-Text XML에서 초록과 본문 섹션, 표 캡션을 추출합니다."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True)
    root = etree.fromstring(xml_text.encode("utf-8"), parser=parser)
    sections: List[PaperSection] = []

    abstract_chunks: List[str] = []
    for abs_elem in root.xpath(".//abstract"):
        txt = _elem_text(abs_elem)
        if txt:
            abstract_chunks.append(txt)
    abstract_text = "\n".join(abstract_chunks).strip() if abstract_chunks else None
    if abstract_text:
        sections.append(PaperSection(heading="Abstract", text=abstract_text))

    # 본문 섹션 추출
    body_elems = root.xpath(".//body")
    for body in body_elems:
        top_secs = body.xpath("./sec")
        if not top_secs:
            txt = _elem_text(body)
            if txt:
                sections.append(PaperSection(heading="Full Text", text=txt))
            continue

        for sec in top_secs:
            title_el = sec.find("./title")
            heading = _elem_text(title_el) if title_el is not None else "Section"
            sub_secs = sec.xpath("./sec")
            if sub_secs:
                direct_ps = [
                    _elem_text(p) for p in sec.xpath("./p") if _elem_text(p)
                ]
                if direct_ps:
                    sections.append(PaperSection(heading=heading, text="\n".join(direct_ps)))
                for sub in sub_secs:
                    sub_title_el = sub.find("./title")
                    sub_heading = (
                        f"{heading} > {_elem_text(sub_title_el)}"
                        if sub_title_el is not None
                        else heading
                    )
                    sub_txt = _elem_text(sub)
                    if sub_txt:
                        sections.append(PaperSection(heading=sub_heading, text=sub_txt))
            else:
                sec_txt = _elem_text(sec)
                if sec_txt:
                    sections.append(PaperSection(heading=heading, text=sec_txt))

    # 표(table-wrap) 추출
    for tbl_wrap in root.xpath(".//table-wrap"):
        label_el = tbl_wrap.find("./label")
        caption_el = tbl_wrap.find("./caption")
        lbl = _elem_text(label_el) if label_el is not None else "Table"
        cap = _elem_text(caption_el) if caption_el is not None else ""
        tbl_txt = _elem_text(tbl_wrap)
        if tbl_txt:
            heading = f"{lbl}: {cap[:60]}" if cap else lbl
            sections.append(PaperSection(heading=heading, text=tbl_txt))

    return abstract_text, sections
