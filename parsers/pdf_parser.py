from __future__ import annotations

import logging
import re
import statistics
from pathlib import Path
from typing import List, Optional, Tuple

import pdfplumber
import pymupdf as fitz  # PyMuPDF

from parsers.base import (
    BaseDocumentParser,
    format_markdown_table,
    format_superscript_citation,
    is_citation_superscript_text,
    normalize_unicode_superscripts,
)
from schemas import LLMVisionPageParseResponse, PageOrSlideContent, ParsedDocument
from utils.llm_client import BaseLLMClient

_FOOTNOTE_LINE_RE = re.compile(
    r"^\s*(?:\[\d+\]|\^\[\d+\]|\d+[.)]\s+[A-Za-z가-힣]|\*|†|‡|참고|출처|Ref(?:erence)?s?:?)",
    re.IGNORECASE,
)

_VISION_PDF_SYSTEM_PROMPT = """당신은 의학/제약 임상시험 브로셔 및 스캔 PDF 페이지 정밀 OCR·구조화 추출 전문가입니다.
제공된 브로셔 페이지 이미지를 꼼꼼히 판독하여 모든 텍스트, 표, 차트(막대/선 그래프) 수치, 각주, 참고문헌 서지정보를 빠짐없이 구조화 추출하세요.

[필수 추출 규칙]
1. body_blocks:
   - 페이지의 제목, 연구 개요(Objective / Study design / Outcomes), 핵심 주장 헤드라인, 결론 배너를 원문 그대로(한국어/영어 혼용 및 브로셔 내 오타 예: 'Odd raio', 'Effiacy' 등도 수정하지 말고 원문 그대로!) 추출하세요.
   - 막대그래프·선그래프·도표 이미지 안에 표기된 수치, 그룹명, OR/HR, 95% CI, p-value는 반드시 `[Chart: <그래프 제목>] <그룹별 수치, 비교 통계치 원문>` 형태의 독립 항목으로 추출하세요.
   - 단순 QR코드 안내, 제약사 주소/전화번호 같은 비임상 장식 문구는 생략해도 됩니다.
2. tables:
   - 페이지 내 모든 데이터 표를 GitHub Flavored Markdown 표(| col1 | col2 |) 형식으로 정확히 변환하세요.
   - 표 항목이나 헤더에 붙은 위첨자 각주 기호(예: a, 1, *)는 `^[a]`, `^[1]` 형태로 보존하세요. (예: `New-onset diabetes mellitus^[a]`)
3. footnotes:
   - 표 하단 또는 페이지 하단에 있는 단서 조항, 분석 대상군 제한 설명(예: `[a] Evaluated in patients without diabetes mellitus (n = 300)...`), 약어 설명을 추출하세요.
4. detected_citations:
   - 페이지 상단 배너, 연구 부제, 본문, 하단 등 위치나 번호 유무와 관계없이 인용된 논문 서지정보(논문 제목, 저자 `et al.`, 저널명, 연도, 권/호/페이지, DOI, PMID 등)가 보이면 빠짐없이 추출하세요.
   - 만약 한 줄/영역에 `논문 제목`과 `저자명. 저널. 연도;권(호):페이지`가 함께 적혀 있다면 마침표로 구분해 한 문자열로 담아주세요. (예: "The effects of ... older patients with ASCVD. J-J Cha, et al. J Intern Med. 2025 Apr;297(4):400-408.")
"""


def _point_in_any_bbox(x: float, y: float, bboxes: List[Tuple[float, float, float, float]]) -> bool:
    for x0, y0, x1, y1 in bboxes:
        if x0 <= x <= x1 and y0 <= y <= y1:
            return True
    return False


class PdfParser(BaseDocumentParser):
    """PyMuPDF + pdfplumber + 스캔/이미지 PDF용 Gemini Multimodal Vision 하이브리드 파서"""

    def __init__(
        self,
        llm_client: Optional[BaseLLMClient] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.llm_client = llm_client
        self.logger = logger

    def parse(self, file_path: Path) -> ParsedDocument:
        pages: List[PageOrSlideContent] = []

        with fitz.open(str(file_path)) as fitz_doc, pdfplumber.open(str(file_path)) as plumber_doc:
            total_pages = len(fitz_doc)
            for idx in range(total_pages):
                page_num = idx + 1
                fitz_page = fitz_doc[idx]
                plumber_page = plumber_doc.pages[idx] if idx < len(plumber_doc.pages) else None

                tables_md: List[str] = []
                table_bboxes: List[Tuple[float, float, float, float]] = []

                if plumber_page is not None:
                    found_tables = plumber_page.find_tables() or []
                    for tbl in found_tables:
                        raw_rows = tbl.extract() or []
                        non_empty_rows = [r for r in raw_rows if any((c or "").strip() for c in r)]
                        if len(non_empty_rows) >= 2 and max(len(r) for r in non_empty_rows) >= 2:
                            md = format_markdown_table(non_empty_rows)
                            if md:
                                tables_md.append(md)
                                table_bboxes.append(tbl.bbox)
                    if not tables_md:
                        for raw_rows in plumber_page.extract_tables() or []:
                            md = format_markdown_table(raw_rows)
                            if md:
                                tables_md.append(md)

                body_blocks, footnotes = self._extract_blocks_and_footnotes(fitz_page, table_bboxes)
                detected_citations: List[str] = []

                digital_chars = (
                    sum(len(b.strip()) for b in body_blocks)
                    + sum(len(t.strip()) for t in tables_md)
                    + sum(len(f.strip()) for f in footnotes)
                )
                image_count = len(fitz_page.get_images())
                drawing_count = len(fitz_page.get_drawings())

                is_scan_or_image_page = digital_chars < 60 and (image_count > 0 or drawing_count > 20)
                needs_chart_vision = (
                    self.llm_client is not None
                    and not self.llm_client.is_offline
                    and digital_chars < 250
                    and image_count > 0
                )

                if is_scan_or_image_page or needs_chart_vision:
                    if self.llm_client is None or self.llm_client.is_offline:
                        msg = (
                            f"PDF {page_num}페이지에 추출 가능한 텍스트 레이어가 부족한 스캔/이미지 페이지가 "
                            f"감지되었습니다(텍스트 {digital_chars}자, 이미지 {image_count}개). "
                            "--offline 옵션을 해제하고 Gemini API 또는 Vertex AI를 연결해 파싱하세요."
                        )
                        if self.logger:
                            self.logger.error(msg)
                        raise RuntimeError(msg)

                    vision_res = self._parse_page_with_vision(fitz_page, page_num)
                    if digital_chars < 60:
                        body_blocks = [normalize_unicode_superscripts(b) for b in vision_res.body_blocks if b.strip()]
                        tables_md = [normalize_unicode_superscripts(t) for t in vision_res.tables if t.strip()]
                        footnotes = [normalize_unicode_superscripts(f) for f in vision_res.footnotes if f.strip()]
                    else:
                        for b in vision_res.body_blocks:
                            nb = normalize_unicode_superscripts(b)
                            if nb.strip() and nb not in body_blocks:
                                body_blocks.append(nb)
                        for t in vision_res.tables:
                            nt = normalize_unicode_superscripts(t)
                            if nt.strip() and nt not in tables_md:
                                tables_md.append(nt)
                        for f in vision_res.footnotes:
                            nf = normalize_unicode_superscripts(f)
                            if nf.strip() and nf not in footnotes:
                                footnotes.append(nf)

                    detected_citations = [c.strip() for c in vision_res.detected_citations if c.strip()]

                pages.append(
                    PageOrSlideContent(
                        page_or_slide=page_num,
                        body_blocks=body_blocks,
                        tables=tables_md,
                        footnotes=footnotes,
                        detected_citations=detected_citations,
                    )
                )

        return ParsedDocument(
            source_file=str(file_path),
            file_type="pdf",
            total_pages_or_slides=len(pages),
            pages=pages,
        )

    def _parse_page_with_vision(
        self,
        page: fitz.Page,
        page_num: int,
    ) -> LLMVisionPageParseResponse:
        assert self.llm_client is not None
        max_pt = max(float(page.rect.width or 1.0), float(page.rect.height or 1.0), 1.0)
        scale = min(2.2, max(0.75, 1800.0 / max_pt))
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        img_bytes = pix.tobytes("jpeg", jpg_quality=88)

        if self.logger:
            self.logger.info(
                "[1단계-Vision] PDF %d페이지 이미지 렌더링 완료 (%dx%d px, %d KB JPEG) -> 멀티모달 추출 요청",
                page_num,
                pix.width,
                pix.height,
                len(img_bytes) // 1024,
            )

        try:
            res = self.llm_client.generate_structured_from_image(
                system_prompt=_VISION_PDF_SYSTEM_PROMPT,
                user_prompt=(
                    f"이 이미지는 임상 브로셔의 {page_num}페이지입니다. "
                    "모든 임상 주장, 표, 그래프 수치, 각주, 그리고 페이지 어디에든 적힌 논문 서지정보를 빠짐없이 추출하세요."
                ),
                image_bytes=img_bytes,
                mime_type="image/jpeg",
                response_schema=LLMVisionPageParseResponse,
            )
            if self.logger:
                self.logger.info(
                    "[1단계-Vision] %d페이지 추출 완료 (본문 %d블록, 표 %d개, 각주 %d건, 서지 %d건)",
                    page_num,
                    len(res.body_blocks),
                    len(res.tables),
                    len(res.footnotes),
                    len(res.detected_citations),
                )
            return res
        except Exception as exc:
            if self.logger:
                self.logger.error("[1단계-Vision] %d페이지 멀티모달 파싱 실패: %s", page_num, exc)
            raise

    def _extract_blocks_and_footnotes(
        self,
        page: fitz.Page,
        table_bboxes: List[Tuple[float, float, float, float]],
    ) -> Tuple[List[str], List[str]]:
        page_dict = page.get_text("dict")
        page_height = float(page.rect.height or 1.0)

        span_sizes: List[float] = []
        for block in page_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    if (span.get("text") or "").strip():
                        span_sizes.append(float(span.get("size", 10.0)))

        median_size = statistics.median(span_sizes) if span_sizes else 10.0

        body_blocks: List[str] = []
        footnotes: List[str] = []

        for block in page_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            bbox = block.get("bbox", (0.0, 0.0, 0.0, 0.0))
            cx = (bbox[0] + bbox[2]) / 2.0
            cy = (bbox[1] + bbox[3]) / 2.0
            if table_bboxes and _point_in_any_bbox(cx, cy, table_bboxes):
                continue

            reconstructed_lines: List[str] = []
            block_sizes: List[float] = []
            prev_baseline_y: float | None = None
            prev_line_x1: float = 0.0
            prev_line_dom_size: float = median_size

            for line in block.get("lines", []):
                spans = line.get("spans", [])
                if not spans:
                    continue
                line_sizes = [
                    float(s.get("size", median_size))
                    for s in spans
                    if (s.get("text") or "").strip()
                ]
                dominant_size = max(line_sizes) if line_sizes else median_size
                line_origins_y = [
                    float(s.get("origin", (0.0, 0.0))[1])
                    for s in spans
                    if (s.get("text") or "").strip() and float(s.get("size", median_size)) >= dominant_size * 0.9
                ]
                dominant_baseline_y = statistics.median(line_origins_y) if line_origins_y else None
                line_bbox = line.get("bbox", (0.0, 0.0, 0.0, 0.0))

                # 별도 라인으로 분리된 위첨자 전용 라인(이전 라인 폰트보다 작고 오른쪽 위 배치) 병합
                raw_line_joined = "".join(s.get("text", "") for s in spans).strip()
                ref_size = max(prev_line_dom_size, median_size)
                if (
                    reconstructed_lines
                    and prev_baseline_y is not None
                    and dominant_size < ref_size * 0.80
                    and is_citation_superscript_text(raw_line_joined)
                    and (prev_baseline_y - ref_size * 1.1) <= (dominant_baseline_y or prev_baseline_y) < prev_baseline_y
                    and line_bbox[0] >= prev_line_x1 - ref_size
                ):
                    reconstructed_lines[-1] += format_superscript_citation(raw_line_joined)
                    block_sizes.extend(line_sizes)
                    prev_line_x1 = max(prev_line_x1, float(line_bbox[2]))
                    continue

                parts: List[str] = []
                for span in spans:
                    raw_txt = span.get("text", "")
                    if not raw_txt:
                        continue
                    size = float(span.get("size", median_size))
                    flags = int(span.get("flags", 0))
                    origin_y = float(span.get("origin", (0.0, 0.0))[1])
                    block_sizes.append(size)

                    is_super_flag = bool(flags & 1)
                    is_raised_small = (
                        size < max(dominant_size, median_size) * 0.78
                        and dominant_baseline_y is not None
                        and origin_y < dominant_baseline_y - 1.5
                    )

                    if (is_super_flag or is_raised_small) and is_citation_superscript_text(raw_txt):
                        parts.append(format_superscript_citation(raw_txt))
                    else:
                        parts.append(normalize_unicode_superscripts(raw_txt))

                line_str = " ".join("".join(parts).split())
                if line_str:
                    reconstructed_lines.append(line_str)
                    if dominant_baseline_y is not None:
                        prev_baseline_y = dominant_baseline_y
                    prev_line_x1 = float(line_bbox[2])
                    prev_line_dom_size = dominant_size

            if not reconstructed_lines:
                continue

            block_text = "\n".join(reconstructed_lines)
            avg_block_size = statistics.mean(block_sizes) if block_sizes else median_size
            is_bottom_area = bbox[1] > page_height * 0.78

            if is_bottom_area and (
                avg_block_size < median_size * 0.88
                or any(_FOOTNOTE_LINE_RE.match(line) for line in reconstructed_lines)
            ):
                footnotes.extend(reconstructed_lines)
            else:
                body_blocks.append(block_text)

        return body_blocks, footnotes
