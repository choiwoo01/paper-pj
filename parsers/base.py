from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Iterable, List, Optional

from schemas import ParsedDocument
from utils.llm_client import BaseLLMClient

_SUPERSCRIPT_MAP = str.maketrans(
    {
        "⁰": "0",
        "¹": "1",
        "²": "2",
        "³": "3",
        "⁴": "4",
        "⁵": "5",
        "⁶": "6",
        "⁷": "7",
        "⁸": "8",
        "⁹": "9",
        "ᵃ": "a",
        "ᵇ": "b",
        "ᶜ": "c",
        "ᵈ": "d",
        "ᵉ": "e",
        "˒": ",",
        "⁻": "-",
        "–": "-",
        "−": "-",
        "⁽": "(",
        "⁾": ")",
    }
)

_UNICODE_SUPERSCRIPT_RE = re.compile(
    r"([⁰¹²³⁴⁵⁶⁷⁸⁹]+(?:\s*[˒⁻–−,\-]\s*[⁰¹²³⁴⁵⁶⁷⁸⁹]+)*)"
)
_LETTER_SUPERSCRIPT_RE = re.compile(
    r"(?<=[A-Za-z0-9가-힣%)])([ᵃᵇᶜᵈᵉ]+)(?=\s|$|[.,;:)])"
)
_UNIT_PREFIX_RE = re.compile(r"(?:^|[^A-Za-z])(?:c|m|d|k)?m$", re.IGNORECASE)
_SCIENTIFIC_EXP_RE = re.compile(r"(?:^|[^\d])10$")
_CITATION_SPAN_RE = re.compile(r"^\s*[\[\(]?(\d+(?:\s*[,–\-−]\s*\d+)*)[\]\)]?\s*$")


def normalize_unicode_superscripts(text: str) -> str:
    """
    유니코드 위첨자 숫자('68%¹˒²')와 각주 알파벳('mellitusᵃ')을 '^[...]' 형태로 정규화합니다.
    단, m², mm³, 10⁹/L 같은 단위/지수 표기는 보존합니다.
    """
    if not text:
        return text

    def _replace(match: re.Match[str]) -> str:
        raw = match.group(1)
        start, end = match.span(1)
        prefix = text[:start]
        suffix = text[end:]

        if raw in {"²", "³"} and _UNIT_PREFIX_RE.search(prefix):
            return raw
        if _SCIENTIFIC_EXP_RE.search(prefix) and suffix.lstrip().startswith("/"):
            return raw

        ascii_val = raw.translate(_SUPERSCRIPT_MAP)
        ascii_val = re.sub(r"\s+", "", ascii_val)
        return f"^[{ascii_val}]"

    converted = _UNICODE_SUPERSCRIPT_RE.sub(_replace, text)
    return _LETTER_SUPERSCRIPT_RE.sub(
        lambda m: f"^[{m.group(1).translate(_SUPERSCRIPT_MAP)}]",
        converted,
    )


def format_superscript_citation(raw_text: str) -> str:
    """서식 상 위첨자로 감지된 스팬 문자열을 인용 마커 '^[...]'로 변환합니다."""
    cleaned = raw_text.strip().translate(_SUPERSCRIPT_MAP)
    match = _CITATION_SPAN_RE.match(cleaned)
    if match:
        inner = re.sub(r"\s+", "", match.group(1)).replace("–", "-").replace("−", "-")
        return f"^[{inner}]"
    if cleaned in {"*", "†", "‡", "§", "a", "b", "c", "d", "e"}:
        return f"^[{cleaned}]"
    return raw_text


def is_citation_superscript_text(raw_text: str) -> bool:
    """위첨자 텍스트가 임상 수치 단위가 아닌 인용/각주 마커인지 판별합니다."""
    cleaned = raw_text.strip().translate(_SUPERSCRIPT_MAP)
    if not cleaned or len(cleaned) > 18:
        return False
    return bool(_CITATION_SPAN_RE.match(cleaned) or cleaned in {"*", "†", "‡", "§", "a", "b", "c", "d", "e"})


def format_markdown_table(rows: Iterable[Iterable[str | None]]) -> str:
    """행렬 데이터를 GitHub Flavored Markdown 표 문자열로 변환합니다."""
    normalized_rows: List[List[str]] = []
    for row in rows:
        cleaned_cells = [
            normalize_unicode_superscripts(" ".join((cell or "").split())).replace("|", "\\|")
            for cell in row
        ]
        if any(cleaned_cells):
            normalized_rows.append(cleaned_cells)

    if not normalized_rows:
        return ""

    col_count = max(len(r) for r in normalized_rows)
    padded = [r + [""] * (col_count - len(r)) for r in normalized_rows]
    header = padded[0]
    separator = ["---"] * col_count
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(separator) + " |",
    ]
    for data_row in padded[1:]:
        lines.append("| " + " | ".join(data_row) + " |")
    return "\n".join(lines)


class BaseDocumentParser(ABC):
    """문서 파서 공통 추상 클래스"""

    @abstractmethod
    def parse(self, file_path: Path) -> ParsedDocument:
        """입력 문서를 파싱해 페이지/슬라이드 구조화 결과를 반환합니다."""


def get_parser(
    file_path: Path,
    llm_client: Optional[BaseLLMClient] = None,
    logger: Optional[logging.Logger] = None,
) -> BaseDocumentParser:
    """파일 확장자에 따라 적절한 파서 인스턴스를 반환합니다."""
    if not file_path.exists():
        raise FileNotFoundError(f"입력 파일을 찾을 수 없습니다: {file_path}")

    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        from parsers.pdf_parser import PdfParser

        return PdfParser(llm_client=llm_client, logger=logger)
    if suffix == ".pptx":
        from parsers.pptx_parser import PptxParser

        return PptxParser()
    if suffix == ".docx":
        from parsers.docx_parser import DocxParser

        return DocxParser()

    raise ValueError(
        f"지원하지 않는 파일 형식입니다: '{suffix}'. 지원 형식: .pdf, .pptx, .docx"
    )
