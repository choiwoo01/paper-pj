from __future__ import annotations

from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from parsers.base import get_parser, normalize_unicode_superscripts
from parsers.claim_extractor import ClaimExtractor
from tests.conftest import build_docx_with_xml_footnote


def test_unicode_superscript_preserves_units_and_converts_citations() -> None:
    text = "Dose 50 mg/m² reduced risk by 68%¹˒² and ANC 1.5×10⁹/L remained stable³."
    normalized = normalize_unicode_superscripts(text)
    assert "mg/m²" in normalized
    assert "10⁹/L" in normalized
    assert "68%^[1,2]" in normalized
    assert "stable^[3]." in normalized


def test_pptx_parser_and_slide_local_claim_mapping(sample_pptx_and_refs: tuple[Path, Path]) -> None:
    pptx_path, _ = sample_pptx_and_refs
    parsed = get_parser(pptx_path).parse(pptx_path)

    assert parsed.file_type == "pptx"
    assert parsed.total_pages_or_slides == 5

    # Slide 2 위첨자 및 하단 각주 추출 확인
    slide2 = parsed.pages[1]
    assert any("^[1]" in blk for blk in slide2.body_blocks)
    assert len(slide2.footnotes) == 1
    assert "NEJMoa2400123" in slide2.footnotes[0]

    # Slide 3 표 추출 확인
    slide3 = parsed.pages[2]
    assert len(slide3.tables) == 1
    assert "18.4개월" in slide3.tables[0]

    # Slide 2의 [1]은 Cardiovaxin, Slide 3의 [1]은 Oncozumab으로 슬라이드별 정확 매핑 확인
    extraction = ClaimExtractor().extract(parsed, file_hash="abcd1234")
    s2_claims = [c for c in extraction.claims if c.page_or_slide == 2]
    s3_claims = [c for c in extraction.claims if c.page_or_slide == 3]
    assert s2_claims and s3_claims

    refs_by_id = {r.ref_id: r for r in extraction.references}
    s2_ref = refs_by_id[s2_claims[0].reference_ids[0]]
    s3_ref = refs_by_id[s3_claims[0].reference_ids[0]]
    assert s2_ref.doi == "10.1056/NEJMoa2400123"
    assert s3_ref.doi == "10.1016/S1470-2045(23)00511-9"
    # 동일 문헌 중복 제거 검증 (총 3편: Cardiovaxin, Oncozumab, Eur Heart J)
    assert len(extraction.references) == 3


def test_docx_parser_extracts_xml_footnotes(tmp_path: Path) -> None:
    docx_path = tmp_path / "footnote_test.docx"
    build_docx_with_xml_footnote(docx_path)

    parsed = get_parser(docx_path).parse(docx_path)
    assert parsed.file_type == "docx"
    page1 = parsed.pages[0]
    assert any("^[fn:1]" in b for b in page1.body_blocks)
    assert any("[fn:1]" in fn and "10.1056/NEJMoa2400123" in fn for fn in page1.footnotes)

    extraction = ClaimExtractor().extract(parsed, file_hash="docx1234")
    assert len(extraction.claims) == 1
    assert extraction.claims[0].reference_ids == ["ref_01"]
    assert extraction.references[0].doi == "10.1056/NEJMoa2400123"


def test_pdf_parser_separates_superscript_from_numbers_and_extracts_footnotes(tmp_path: Path) -> None:
    pdf_path = tmp_path / "brochure_sup.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(50, 700, "Response rate reached 68%")
    c.setFont("Helvetica", 7)
    c.drawString(182, 705, "1,2")
    c.setFont("Helvetica", 8)
    c.drawString(50, 60, "1. Smith J, et al. N Engl J Med. 2024;390:312. doi:10.1056/NEJMoa2400123")
    c.drawString(50, 48, "2. Kim SH, et al. Lancet Oncol. 2023;24:1201. PMID: 38001122")
    c.save()

    parsed = get_parser(pdf_path).parse(pdf_path)
    page1 = parsed.pages[0]
    body_joined = " ".join(page1.body_blocks)
    assert "68%^[1,2]" in body_joined
    assert len(page1.footnotes) == 2

    extraction = ClaimExtractor().extract(parsed, file_hash="pdf1234")
    assert len(extraction.claims) == 1
    assert len(extraction.claims[0].reference_ids) == 2


def test_claim_extractor_skips_inline_references_section_on_mixed_docx_page(tmp_path: Path) -> None:
    from docx import Document

    docx_path = tmp_path / "mixed_refs.docx"
    doc = Document()
    p = doc.add_paragraph("Cardiovaxin Phase 3 (N=1,240) showed HR 0.74 (95% CI 0.63-0.87, p=0.0002).")
    sup = p.add_run("1")
    sup.font.superscript = True
    doc.add_paragraph("References")
    doc.add_paragraph(
        "1. Smith J, et al. Efficacy of Cardiovaxin in Chronic Heart Failure: A Phase 3 Trial. "
        "N Engl J Med. 2024;390(4):312-324. doi:10.1056/NEJMoa2400123"
    )
    doc.save(str(docx_path))

    parsed = get_parser(docx_path).parse(docx_path)
    extraction = ClaimExtractor().extract(parsed, file_hash="mix1234")
    assert len(extraction.claims) == 1
    assert extraction.claims[0].reference_ids == ["ref_01"]
    assert len(extraction.references) == 1
