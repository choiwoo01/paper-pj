from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional, Tuple

import pymupdf as fitz  # PyMuPDF
from lxml import etree

from schemas import PaperSection

_SECTION_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?"
    r"(Abstract|Background|Introduction|Methods?|Patients\s+and\s+Methods|Study\s+Design|"
    r"Statistical\s+Analysis|Results?|Efficacy|Safety|Adverse\s+Events|Discussion|Conclusions?|References?)"
    r"\s*:?\s*$",
    re.IGNORECASE,
)


def extract_sections_from_pdf(pdf_path: Path) -> Tuple[Optional[str], List[PaperSection]]:
    """PDF 논문 파일에서 페이지/섹션별 원문 텍스트와 초록을 추출합니다."""
    sections: List[PaperSection] = []
    abstract_parts: List[str] = []
    current_heading = "Title / Abstract"

    with fitz.open(str(pdf_path)) as doc:
        for idx, page in enumerate(doc, start=1):
            raw_text = page.get_text("text") or ""
            lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
            if not lines:
                continue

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

    abstract_text = "\n".join(abstract_parts).strip() if abstract_parts else None
    if not abstract_text and sections:
        # Abstract 섹션 명시 헤딩이 없는 경우 첫 페이지 텍스트 중 Abstract 단락 휴리스틱 추출
        first_page_text = "\n".join(s.text for s in sections if s.page_number == 1)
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
        # 최상위 및 하위 sec 중 중복 없이 텍스트 추출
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
                # 상위 문단 텍스트 먼저 수집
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
