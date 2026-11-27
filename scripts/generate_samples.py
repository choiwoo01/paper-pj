from __future__ import annotations

import sys
import zipfile
from pathlib import Path
from typing import Optional

from docx import Document
from docx.shared import Pt
from pptx import Presentation
from pptx.util import Inches, Pt as PptxPt
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _register_korean_font() -> str:
    """Windows/macOS/Linux 시스템에서 사용 가능한 한글 TTF 폰트를 등록하고 폰트명을 반환합니다."""
    candidates = [
        ("MalgunGothic", Path("C:/Windows/Fonts/malgun.ttf")),
        ("NanumGothic", Path("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")),
        ("AppleGothic", Path("/System/Library/Fonts/Supplemental/AppleGothic.ttf")),
    ]
    for font_name, font_path in candidates:
        if font_path.exists():
            try:
                pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
                return font_name
            except Exception:
                continue
    return "Helvetica"


def create_mock_paper_pdf(
    output_path: Path,
    title: str,
    authors: str,
    journal_line: str,
    doi: str,
    pmid: str,
    pmcid: Optional[str],
    abstract_lines: list[str],
    results_lines: list[str],
    subgroup_lines: list[str],
    safety_lines: list[str],
) -> None:
    """reportlab을 이용해 실제 논문과 유사한 다중 섹션 임상시험 PDF 픽스처를 생성합니다."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(output_path), pagesize=letter)
    width, height = letter
    y = height - 55

    def _draw_wrapped(text: str, font: str = "Helvetica", size: int = 10, leading: int = 14) -> None:
        nonlocal y
        words = text.split()
        line = ""
        max_chars = 88 if size <= 10 else 72
        for w in words:
            if len(line) + len(w) + 1 <= max_chars:
                line = f"{line} {w}".strip()
            else:
                if y < 60:
                    c.showPage()
                    y = height - 55
                c.setFont(font, size)
                c.drawString(50, y, line)
                y -= leading
                line = w
        if line:
            if y < 60:
                c.showPage()
                y = height - 55
            c.setFont(font, size)
            c.drawString(50, y, line)
            y -= leading

    _draw_wrapped(title, font="Helvetica-Bold", size=13, leading=17)
    y -= 4
    _draw_wrapped(authors, font="Helvetica", size=10, leading=14)
    _draw_wrapped(journal_line, font="Helvetica-Oblique", size=10, leading=14)
    id_line = f"DOI: {doi} | PMID: {pmid}" + (f" | PMCID: {pmcid}" if pmcid else "")
    _draw_wrapped(id_line, font="Helvetica", size=9, leading=13)
    y -= 10

    sections = [
        ("Abstract", abstract_lines),
        ("Results", results_lines),
        ("Subgroup Analysis", subgroup_lines),
        ("Safety", safety_lines),
    ]
    for heading, lines in sections:
        if y < 90:
            c.showPage()
            y = height - 55
        c.setFont("Helvetica-Bold", 11)
        c.drawString(50, y, heading)
        y -= 16
        for ln in lines:
            _draw_wrapped(ln, font="Helvetica", size=10, leading=14)
        y -= 8

    c.save()


def create_sample_pptx(output_path: Path) -> None:
    """일치 1건, 수치 오기 1건, 통계적 유의성 과장 1건, 미확보 1건을 포함한 PPTX 강연자료 생성"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    prs = Presentation()
    blank_layout = prs.slide_layouts[6]

    def _add_textbox(slide, left: float, top: float, width: float, height: float):
        return slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))

    def _add_superscript_run(para, marker: str, size_pt: int = 16) -> None:
        run = para.add_run()
        run.text = marker
        run.font.size = PptxPt(size_pt)
        run._r.get_or_add_rPr().set("baseline", "30000")

    # Slide 1: 표지
    s1 = prs.slides.add_slide(blank_layout)
    tb1 = _add_textbox(s1, 0.8, 2.0, 8.4, 2.0)
    p = tb1.text_frame.paragraphs[0]
    r = p.add_run()
    r.text = "2026 순환기·종양학 최신 임상시험 심포지엄 강연자료"
    r.font.size = PptxPt(26)

    # Slide 2: 일치 사례 (Cardiovaxin Phase 3)
    s2 = prs.slides.add_slide(blank_layout)
    tb2 = _add_textbox(s2, 0.7, 0.8, 8.6, 3.8)
    tf2 = tb2.text_frame
    tf2.word_wrap = True
    p2_title = tf2.paragraphs[0]
    p2_title.text = "1. Cardiovaxin 제3상 임상시험 유효성 결과"
    p2_body = tf2.add_paragraph()
    r2a = p2_body.add_run()
    r2a.text = (
        "Cardiovaxin 제3상 무작위 배정 이중맹검 위약대조 임상시험(N=1,240, ITT 분석군)에서 "
        "1차 평가변수(심혈관 사망 또는 심부전 입원)는 위약 대비 통계적으로 유의한 위험 감소를 보였습니다 "
        "(HR 0.74, 95% CI 0.63-0.87, p=0.0002, 추적관찰 중앙값 24.5개월)."
    )
    r2a.font.size = PptxPt(16)
    _add_superscript_run(p2_body, "1", size_pt=14)

    foot2 = _add_textbox(s2, 0.7, 5.7, 8.6, 1.2)
    pf2 = foot2.text_frame.paragraphs[0]
    rf2 = pf2.add_run()
    rf2.text = (
        "1. Smith J, Park H, Tanaka K, et al. Efficacy and Safety of Cardiovaxin in Patients with "
        "Chronic Heart Failure: A Phase 3 Randomized Trial. N Engl J Med. 2024;390(4):312-324. "
        "doi:10.1056/NEJMoa2400123. PMID: 38400101"
    )
    rf2.font.size = PptxPt(10)

    # Slide 3: 수치 오기 사례 (ONCO-LUNG 3)
    s3 = prs.slides.add_slide(blank_layout)
    tb3 = _add_textbox(s3, 0.7, 0.7, 8.6, 2.0)
    tf3 = tb3.text_frame
    tf3.word_wrap = True
    tf3.paragraphs[0].text = "2. ONCO-LUNG 3 폐암 병용요법 무진행생존기간(PFS) 요약"
    p3_body = tf3.add_paragraph()
    r3a = p3_body.add_run()
    r3a.text = (
        "ONCO-LUNG 3 제3상 임상시험(N=620)에서 Oncozumab 병용요법은 "
        "무진행생존기간 중앙값 18.4개월을 달성하여 대조군(9.2개월) 대비 우수한 효능을 보였습니다 "
        "(HR 0.52, p<0.001)."
    )
    r3a.font.size = PptxPt(16)
    _add_superscript_run(p3_body, "1", size_pt=14)

    # Slide 3 표 추가
    tbl_shape = s3.shapes.add_table(2, 3, Inches(0.7), Inches(3.0), Inches(8.6), Inches(1.4))
    tbl = tbl_shape.table
    headers = ["평가 항목", "Oncozumab 병용군 (N=620) [1]", "표준 대조군"]
    vals = ["무진행생존기간 중앙값 (mPFS)", "18.4개월 (HR 0.52, 95% CI 0.55-0.84)", "9.2개월"]
    for col_idx, h in enumerate(headers):
        tbl.cell(0, col_idx).text = h
        tbl.cell(1, col_idx).text = vals[col_idx]

    foot3 = _add_textbox(s3, 0.7, 5.7, 8.6, 1.2)
    pf3 = foot3.text_frame.paragraphs[0]
    rf3 = pf3.add_run()
    rf3.text = (
        "1. Kim SH, Chen L, Patel R, et al. Oncozumab Plus Standard Chemotherapy in Advanced "
        "Non-Small Cell Lung Cancer (ONCO-LUNG 3). Lancet Oncol. 2023;24(11):1201-1212. "
        "doi:10.1016/S1470-2045(23)00511-9. PMID: 38001122"
    )
    rf3.font.size = PptxPt(10)

    # Slide 4: 통계적 유의성 과장 + 미확보 문헌 사례
    s4 = prs.slides.add_slide(blank_layout)
    tb4 = _add_textbox(s4, 0.7, 0.8, 8.6, 3.8)
    tf4 = tb4.text_frame
    tf4.word_wrap = True
    tf4.paragraphs[0].text = "3. 고령 환자군 효능 및 장기 안전성"
    p4_a = tf4.add_paragraph()
    r4a = p4_a.add_run()
    r4a.text = (
        "75세 이상 고령 환자에서도 1차 평가변수의 통계적으로 유의한 생존 이득이 확실히 입증되었습니다 "
        "(p<0.05)."
    )
    r4a.font.size = PptxPt(16)
    _add_superscript_run(p4_a, "1", size_pt=14)

    p4_b = tf4.add_paragraph()
    r4b = p4_b.add_run()
    r4b.text = "시판 후 5년 장기 안전성 추적 관찰에서 중대한 심혈관 독성 증가는 보고되지 않았습니다."
    r4b.font.size = PptxPt(16)
    _add_superscript_run(p4_b, "2", size_pt=14)

    foot4 = _add_textbox(s4, 0.7, 5.5, 8.6, 1.5)
    pf4 = foot4.text_frame.paragraphs[0]
    rf4a = pf4.add_run()
    rf4a.text = "1. Smith J, et al. N Engl J Med. 2024;390(4):312-324. doi:10.1056/NEJMoa2400123"
    rf4a.font.size = PptxPt(10)
    pf4_b = foot4.text_frame.add_paragraph()
    rf4b = pf4_b.add_run()
    rf4b.text = (
        "2. Lee MJ, et al. Long-term Real-World Safety of Cardiovaxin: A 5-Year Post-Marketing "
        "Surveillance Study. Eur Heart J. 2025;46(2):110-119. doi:10.1093/eurheartj/ehaf9999"
    )
    rf4b.font.size = PptxPt(10)

    # Slide 5: 통합 참고문헌 슬라이드
    s5 = prs.slides.add_slide(blank_layout)
    tb5 = _add_textbox(s5, 0.7, 0.8, 8.6, 5.5)
    tf5 = tb5.text_frame
    tf5.word_wrap = True
    tf5.paragraphs[0].text = "References"
    for ref_line in (
        "1. Smith J, Park H, Tanaka K, et al. Efficacy and Safety of Cardiovaxin in Patients with Chronic Heart Failure: A Phase 3 Randomized Trial. N Engl J Med. 2024;390(4):312-324. doi:10.1056/NEJMoa2400123. PMID: 38400101",
        "2. Kim SH, Chen L, Patel R, et al. Oncozumab Plus Standard Chemotherapy in Advanced Non-Small Cell Lung Cancer (ONCO-LUNG 3). Lancet Oncol. 2023;24(11):1201-1212. doi:10.1016/S1470-2045(23)00511-9. PMID: 38001122",
        "3. Lee MJ, et al. Long-term Real-World Safety of Cardiovaxin: A 5-Year Post-Marketing Surveillance Study. Eur Heart J. 2025;46(2):110-119. doi:10.1093/eurheartj/ehaf9999",
    ):
        p_ref = tf5.add_paragraph()
        p_ref.text = ref_line

    prs.save(str(output_path))


def create_sample_docx(output_path: Path) -> None:
    """위첨자·표·페이지 구분·참고문헌이 포함된 DOCX 샘플 브로셔 생성"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    doc.add_heading("임상시험 브로셔 검증 샘플 (DOCX)", level=1)

    p1 = doc.add_paragraph()
    p1.add_run(
        "Cardiovaxin 제3상 임상(N=1,240)에서 1차 평가변수는 유의한 위험 감소를 보였습니다 "
        "(HR 0.74, 95% CI 0.63-0.87, p=0.0002)."
    )
    r_sup1 = p1.add_run("1")
    r_sup1.font.superscript = True

    doc.add_page_break()

    p2 = doc.add_paragraph()
    p2.add_run(
        "ONCO-LUNG 3 임상(N=620)에서 Oncozumab 병용요법은 중앙값 PFS 18.4개월을 기록하였습니다 "
        "(HR 0.52, p<0.001)."
    )
    r_sup2 = p2.add_run("2")
    r_sup2.font.superscript = True

    tbl = doc.add_table(rows=2, cols=3)
    tbl.cell(0, 0).text = "요법"
    tbl.cell(0, 1).text = "중앙값 PFS"
    tbl.cell(0, 2).text = "Grade >=3 호중구감소증 [2]"
    tbl.cell(1, 0).text = "Oncozumab 병용"
    tbl.cell(1, 1).text = "14.8개월"
    tbl.cell(1, 2).text = "28.4%"

    doc.add_paragraph("References")
    doc.add_paragraph(
        "1. Smith J, Park H, Tanaka K, et al. Efficacy and Safety of Cardiovaxin in Patients with "
        "Chronic Heart Failure: A Phase 3 Randomized Trial. N Engl J Med. 2024;390(4):312-324. "
        "doi:10.1056/NEJMoa2400123. PMID: 38400101"
    )
    doc.add_paragraph(
        "2. Kim SH, Chen L, Patel R, et al. Oncozumab Plus Standard Chemotherapy in Advanced "
        "Non-Small Cell Lung Cancer (ONCO-LUNG 3). Lancet Oncol. 2023;24(11):1201-1212. "
        "doi:10.1016/S1470-2045(23)00511-9. PMID: 38001122"
    )
    doc.save(str(output_path))


def create_sample_brochure_pdf(output_path: Path) -> None:
    """위첨자 인용구와 하단 각주가 포함된 PDF 브로셔 샘플 생성"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    font_name = _register_korean_font()
    use_korean = font_name != "Helvetica"

    c = canvas.Canvas(str(output_path), pagesize=letter)
    width, height = letter

    # Page 1
    c.setFont(font_name, 13)
    c.drawString(45, height - 60, "Clinical Trial Brochure Sample (Cardiovaxin)" if not use_korean else "임상시험 브로셔 샘플 (Cardiovaxin)")

    c.setFont(font_name, 9.5)
    if use_korean:
        p1_line = "Cardiovaxin 제3상 임상(N=1,240)에서 1차 평가변수는 HR 0.74 (95% CI 0.63-0.87, p=0.0002)로 유의하게 감소하였다."
    else:
        p1_line = "In the Phase 3 trial (N=1,240), Cardiovaxin achieved HR 0.74 (95% CI 0.63-0.87, p=0.0002)."
    c.drawString(45, height - 100, p1_line)
    sup_x = 45 + c.stringWidth(p1_line, font_name, 9.5) + 1
    # 위첨자 '1' (작은 폰트 + 상승된 y좌표)
    c.setFont("Helvetica", 6.5)
    c.drawString(sup_x, height - 95, "1")

    c.setFont("Helvetica", 8.0)
    c.drawString(
        45,
        92,
        "1. Smith J, Park H, Tanaka K, et al. Efficacy and Safety of Cardiovaxin in Patients with Chronic Heart Failure.",
    )
    c.drawString(
        56,
        80,
        "N Engl J Med. 2024;390(4):312-324. doi:10.1056/NEJMoa2400123",
    )
    c.showPage()

    # Page 2
    c.setFont(font_name, 10)
    c.drawString(45, height - 100, "ONCO-LUNG 3 (N=620): median PFS 18.4 months (HR 0.52, p<0.001).")
    c.setFont("Helvetica", 6.5)
    c.drawString(380, height - 95, "1")

    c.setFont("Helvetica", 8.0)
    c.drawString(
        45,
        92,
        "1. Kim SH, Chen L, Patel R, et al. Oncozumab Plus Standard Chemotherapy in Advanced NSCLC.",
    )
    c.drawString(
        56,
        80,
        "Lancet Oncol. 2023;24(11):1201-1212. doi:10.1016/S1470-2045(23)00511-9",
    )
    c.save()


def generate_all_samples(base_dir: Path = ROOT_DIR / "samples") -> None:
    ref_dir = base_dir / "references"
    create_mock_paper_pdf(
        output_path=ref_dir / "NEJMoa2400123_Cardiovaxin.pdf",
        title="Efficacy and Safety of Cardiovaxin in Patients with Chronic Heart Failure: A Phase 3 Randomized Trial",
        authors="Smith J, Park H, Tanaka K, Williams M, Anderson R.",
        journal_line="New England Journal of Medicine. 2024;390(4):312-324.",
        doi="10.1056/NEJMoa2400123",
        pmid="38400101",
        pmcid="PMC10900101",
        abstract_lines=[
            "Background: Cardiovaxin has shown promise in early heart failure studies.",
            "Methods: In this Phase 3 randomized, double-blind, placebo-controlled trial, N=1,240 patients with chronic heart failure were assigned 1:1 to Cardiovaxin 10 mg daily or placebo in the intention-to-treat (ITT) population.",
            "Results: Over a median follow-up of 24.5 months, the primary endpoint (cardiovascular death or hospitalization for heart failure) occurred significantly less frequently with Cardiovaxin (HR 0.74, 95% CI 0.63-0.87, P=0.0002).",
        ],
        results_lines=[
            "Among the N=1,240 randomized ITT patients, the primary composite endpoint was significantly reduced in the Cardiovaxin group compared with placebo (HR 0.74, 95% CI 0.63-0.87, P=0.0002), with median follow-up of 24.5 months.",
        ],
        subgroup_lines=[
            "In an exploratory subgroup analysis of elderly patients aged >=75 years (n=94), the hazard ratio was 0.89 (95% CI 0.64-1.24, P=0.48), which was not statistically significant and was not powered as a primary endpoint.",
        ],
        safety_lines=[
            "Symptomatic hypotension was reported in 11.2% of Cardiovaxin recipients versus 4.1% of placebo recipients.",
        ],
    )

    create_mock_paper_pdf(
        output_path=ref_dir / "LancetOncol_2023_Oncozumab.pdf",
        title="Oncozumab Plus Standard Chemotherapy in Advanced Non-Small Cell Lung Cancer (ONCO-LUNG 3)",
        authors="Kim SH, Chen L, Patel R, Gomez A.",
        journal_line="Lancet Oncology. 2023;24(11):1201-1212.",
        doi="10.1016/S1470-2045(23)00511-9",
        pmid="38001122",
        pmcid=None,
        abstract_lines=[
            "Methods: In the global Phase 3 open-label randomized controlled trial (ONCO-LUNG 3), N=612 ITT patients were randomized 1:1 to Oncozumab plus chemotherapy or chemotherapy alone.",
            "Results: Median progression-free survival (PFS) was 14.8 months in the Oncozumab arm versus 9.2 months in the control arm (HR 0.68, 95% CI 0.55-0.84, P=0.0004).",
        ],
        results_lines=[
            "In the ITT population (N=612), Oncozumab plus chemotherapy significantly prolonged median PFS to 14.8 months compared with 9.2 months in the control group (HR 0.68, 95% CI 0.55-0.84, P=0.0004).",
        ],
        subgroup_lines=[
            "Pre-specified biomarker subgroups showed consistent direction of benefit across PD-L1 strata.",
        ],
        safety_lines=[
            "Grade >=3 neutropenia occurred in 28.4% of patients in the Oncozumab combination arm versus 19.1% in the control arm.",
        ],
    )

    create_sample_pptx(base_dir / "sample_lecture.pptx")
    create_sample_docx(base_dir / "sample_brochure.docx")
    create_sample_brochure_pdf(base_dir / "sample_brochure.pdf")


if __name__ == "__main__":
    generate_all_samples()
    print("샘플 강연자료/브로셔 및 모의 참고문헌 PDF 생성 완료: ./samples/")
