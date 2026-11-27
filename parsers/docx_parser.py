from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Dict, List, Set, Tuple

from docx import Document
from docx.table import Table
from lxml import etree

from parsers.base import (
    BaseDocumentParser,
    format_markdown_table,
    format_superscript_citation,
    is_citation_superscript_text,
    normalize_unicode_superscripts,
)
from schemas import PageOrSlideContent, ParsedDocument

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W_TAG = f"{{{W_NS}}}"


def _load_notes_xml(file_path: Path, inner_xml_path: str, item_tag: str) -> Dict[str, str]:
    """word/footnotes.xml 또는 word/endnotes.xml에서 실제 각주/미주 본문을 추출합니다."""
    notes: Dict[str, str] = {}
    with zipfile.ZipFile(str(file_path), "r") as zf:
        if inner_xml_path not in zf.namelist():
            return notes
        xml_bytes = zf.read(inner_xml_path)

    root = etree.fromstring(xml_bytes)
    for elem in root.findall(f"{W_TAG}{item_tag}"):
        note_id = elem.get(f"{W_TAG}id")
        note_type = elem.get(f"{W_TAG}type")
        if not note_id or note_type in {"separator", "continuationSeparator"}:
            continue
        try:
            if int(note_id) <= 0:
                continue
        except ValueError:
            pass

        texts = [t.text for t in elem.iter(f"{W_TAG}t") if t.text]
        joined = normalize_unicode_superscripts(" ".join("".join(texts).split()))
        if joined:
            notes[note_id] = joined
    return notes


def _extract_paragraph_xml(
    p_elem: etree._Element,
) -> Tuple[str, List[str], List[str], bool]:
    """
    단락 XML을 순회하며 텍스트(위첨자·각주번호 포함), 참조된 각주/미주 ID,
    페이지 나눔 여부를 반환합니다.
    """
    parts: List[str] = []
    fn_ids: List[str] = []
    en_ids: List[str] = []
    saw_page_break = False

    def _walk_run(r_elem: etree._Element) -> None:
        nonlocal saw_page_break
        r_pr = r_elem.find(f"{W_TAG}rPr")
        is_super = False
        if r_pr is not None:
            vert = r_pr.find(f"{W_TAG}vertAlign")
            if vert is not None and vert.get(f"{W_TAG}val") == "superscript":
                is_super = True

        run_text_buf: List[str] = []
        for child in r_elem:
            tag = child.tag
            if tag == f"{W_TAG}t":
                if child.text:
                    run_text_buf.append(child.text)
            elif tag == f"{W_TAG}tab":
                run_text_buf.append(" ")
            elif tag == f"{W_TAG}br":
                if child.get(f"{W_TAG}type") == "page":
                    saw_page_break = True
                else:
                    run_text_buf.append(" ")
            elif tag == f"{W_TAG}lastRenderedPageBreak":
                saw_page_break = True
            elif tag == f"{W_TAG}footnoteReference":
                fn_id = child.get(f"{W_TAG}id")
                if fn_id:
                    if run_text_buf:
                        _flush_run_text(run_text_buf, is_super, parts)
                        run_text_buf.clear()
                    fn_ids.append(fn_id)
                    parts.append(f"^[fn:{fn_id}]")
            elif tag == f"{W_TAG}endnoteReference":
                en_id = child.get(f"{W_TAG}id")
                if en_id:
                    if run_text_buf:
                        _flush_run_text(run_text_buf, is_super, parts)
                        run_text_buf.clear()
                    en_ids.append(en_id)
                    parts.append(f"^[en:{en_id}]")

        if run_text_buf:
            _flush_run_text(run_text_buf, is_super, parts)

    for child in p_elem:
        if child.tag == f"{W_TAG}r":
            _walk_run(child)
        elif child.tag == f"{W_TAG}hyperlink":
            for r_child in child.findall(f"{W_TAG}r"):
                _walk_run(r_child)

    text = " ".join("".join(parts).split())
    return text, fn_ids, en_ids, saw_page_break


def _flush_run_text(buf: List[str], is_super: bool, out_parts: List[str]) -> None:
    raw = "".join(buf)
    if not raw:
        return
    if is_super and is_citation_superscript_text(raw):
        out_parts.append(format_superscript_citation(raw))
    else:
        out_parts.append(normalize_unicode_superscripts(raw))


class DocxParser(BaseDocumentParser):
    """python-docx + word/footnotes.xml 기반 DOCX 파서"""

    def parse(self, file_path: Path) -> ParsedDocument:
        footnotes_map = _load_notes_xml(file_path, "word/footnotes.xml", "footnote")
        endnotes_map = _load_notes_xml(file_path, "word/endnotes.xml", "endnote")
        doc = Document(str(file_path))

        pages_data: List[PageOrSlideContent] = []
        current_page_num = 1
        current_body: List[str] = []
        current_tables: List[str] = []
        current_footnotes: List[str] = []
        seen_fn_on_page: Set[str] = set()
        seen_en_on_page: Set[str] = set()

        def _flush_page() -> None:
            nonlocal current_page_num, current_body, current_tables, current_footnotes
            nonlocal seen_fn_on_page, seen_en_on_page
            if current_body or current_tables or current_footnotes:
                pages_data.append(
                    PageOrSlideContent(
                        page_or_slide=current_page_num,
                        body_blocks=current_body,
                        tables=current_tables,
                        footnotes=current_footnotes,
                    )
                )
                current_page_num += 1
                current_body = []
                current_tables = []
                current_footnotes = []
                seen_fn_on_page = set()
                seen_en_on_page = set()

        for child in doc.element.body:
            if child.tag == f"{W_TAG}p":
                text, fn_ids, en_ids, saw_break = _extract_paragraph_xml(child)
                if saw_break and (current_body or current_tables or current_footnotes):
                    _flush_page()

                if text:
                    current_body.append(text)
                for fn_id in fn_ids:
                    if fn_id not in seen_fn_on_page and fn_id in footnotes_map:
                        seen_fn_on_page.add(fn_id)
                        current_footnotes.append(f"[fn:{fn_id}] {footnotes_map[fn_id]}")
                for en_id in en_ids:
                    if en_id not in seen_en_on_page and en_id in endnotes_map:
                        seen_en_on_page.add(en_id)
                        current_footnotes.append(f"[en:{en_id}] {endnotes_map[en_id]}")

            elif child.tag == f"{W_TAG}tbl":
                tbl = Table(child, doc)
                rows_text: List[List[str]] = []
                for row in tbl.rows:
                    row_cells: List[str] = []
                    for cell in row.cells:
                        cell_parts: List[str] = []
                        for p in cell.paragraphs:
                            p_txt, fn_ids, en_ids, _ = _extract_paragraph_xml(p._element)
                            if p_txt:
                                cell_parts.append(p_txt)
                            for fn_id in fn_ids:
                                if fn_id not in seen_fn_on_page and fn_id in footnotes_map:
                                    seen_fn_on_page.add(fn_id)
                                    current_footnotes.append(f"[fn:{fn_id}] {footnotes_map[fn_id]}")
                            for en_id in en_ids:
                                if en_id not in seen_en_on_page and en_id in endnotes_map:
                                    seen_en_on_page.add(en_id)
                                    current_footnotes.append(f"[en:{en_id}] {endnotes_map[en_id]}")
                        row_cells.append(" ".join(cell_parts))
                    rows_text.append(row_cells)
                md = format_markdown_table(rows_text)
                if md:
                    current_tables.append(md)

        _flush_page()

        # 문서가 완전히 비어있더라도 최소 1페이지 구조 유지
        if not pages_data:
            pages_data.append(PageOrSlideContent(page_or_slide=1))

        return ParsedDocument(
            source_file=str(file_path),
            file_type="docx",
            total_pages_or_slides=len(pages_data),
            pages=pages_data,
        )
