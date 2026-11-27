"""1단계: 입력 문서 파싱 및 주장-인용 매핑 패키지"""

from parsers.base import BaseDocumentParser, get_parser
from parsers.claim_extractor import ClaimExtractor
from parsers.docx_parser import DocxParser
from parsers.pdf_parser import PdfParser
from parsers.pptx_parser import PptxParser

__all__ = [
    "BaseDocumentParser",
    "ClaimExtractor",
    "DocxParser",
    "PdfParser",
    "PptxParser",
    "get_parser",
]
