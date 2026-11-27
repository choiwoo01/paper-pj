from __future__ import annotations

import logging
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Type, TypeVar

from docx import Document
from pptx import Presentation
from pptx.util import Inches, Pt as PptxPt
from pydantic import BaseModel
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from config import AppSettings
from pipeline import FactCheckPipeline
from schemas import (
    ClaimItem,
    ClaimVerificationResult,
    ContentStatus,
    LLMClaimVerificationResponse,
    LLMEvidenceQuote,
    NormalizedCitation,
    PaperSection,
    RetrievalSource,
    RetrievedPaper,
    VerdictLevel,
)
from scripts.generate_samples import create_mock_paper_pdf
from utils.llm_client import BaseLLMClient
from verifier.engine import VerificationEngine, verify_quote_in_source

T = TypeVar("T", bound=BaseModel)


class _StaticLLM(BaseLLMClient):
    def __init__(self, resp: LLMClaimVerificationResponse) -> None:
        self.resp = resp

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: Type[T],
    ) -> T:
        return self.resp  # type: ignore[return-value]


@dataclass
class QuoteAdversarialCase:
    name: str
    source: str
    quote: str
    expected_valid: bool


@dataclass
class ExpectedClaimOutcome:
    scenario: str
    claim_substring: str
    is_defect: bool
    expected_verdict: VerdictLevel


@dataclass
class BenchmarkMetrics:
    total_claims: int
    exact_verdict_matches: int
    true_positives: int
    false_positives: int
    true_negatives: int
    false_negatives: int
    duplicate_claims_merged_ok: bool
    two_col_table_extracted_ok: bool
    csv_export_ok: bool
    adversarial_total_block_cases: int
    adversarial_blocked: int
    adversarial_total_allow_cases: int
    adversarial_allowed: int
    misclassified_details: List[str] = field(default_factory=list)

    @property
    def recall(self) -> float:
        denom = self.true_positives + self.false_negatives
        return (self.true_positives / denom) if denom else 1.0

    @property
    def precision(self) -> float:
        denom = self.true_positives + self.false_positives
        return (self.true_positives / denom) if denom else 1.0

    @property
    def false_positive_rate(self) -> float:
        denom = self.false_positives + self.true_negatives
        return (self.false_positives / denom) if denom else 0.0

    @property
    def exact_match_rate(self) -> float:
        return (self.exact_verdict_matches / self.total_claims) if self.total_claims else 1.0

    @property
    def numeric_hallucination_block_rate(self) -> float:
        return (
            (self.adversarial_blocked / self.adversarial_total_block_cases)
            if self.adversarial_total_block_cases
            else 1.0
        )

    @property
    def formatting_tolerance_rate(self) -> float:
        return (
            (self.adversarial_allowed / self.adversarial_total_allow_cases)
            if self.adversarial_total_allow_cases
            else 1.0
        )


def _create_two_column_paper_with_table_pdf(pdf_path: Path) -> None:
    """실제 2단 학술지 레이아웃과 격자형 통계 표(Table 1)를 가진 모의 논문 PDF를 생성합니다."""
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(pdf_path), pagesize=letter)
    w, h = letter

    c.setFont("Helvetica-Bold", 12)
    c.drawString(
        45,
        h - 48,
        "High-Dose Statin vs Combination Therapy in Elderly ASCVD: A Phase 4 Study",
    )
    c.setFont("Helvetica", 9)
    c.drawString(45, h - 64, "Cha J-J, Park H, et al. J Intern Med. 2025;297(4):400-408. DOI: 10.1000/cv.2025.1")
    c.line(45, h - 72, w - 45, h - 72)

    c.setFont("Helvetica-Bold", 10)
    c.drawString(45, h - 92, "Abstract")
    c.setFont("Helvetica", 9)
    left_lines = [
        "In a prospective multicenter trial, N=561",
        "elderly ASCVD patients were randomized.",
        "Methods",
        "Patients received combination therapy or",
        "high-intensity statin monotherapy over",
        "6 months (24 weeks).",
        "Results",
        "Positive SAMS occurred in 0.7% vs 5.7%",
        "(OR 0.12, 95% CI 0.03-0.53, P=0.005).",
        "Target LDL-C <70 mg/dL rate was 75.4% vs",
        "68.7% (OR 1.40, 95% CI 0.93-2.12, P=0.110).",
    ]
    ly = h - 108
    for ln in left_lines:
        if ln in {"Methods", "Results"}:
            ly -= 6
            c.setFont("Helvetica-Bold", 10)
            c.drawString(45, ly, ln)
            c.setFont("Helvetica", 9)
        else:
            c.drawString(45, ly, ln)
        ly -= 13

    c.setFont("Helvetica-Bold", 10)
    c.drawString(320, h - 92, "Subgroup Analysis")
    c.setFont("Helvetica", 9)
    c.drawString(320, h - 108, "Patients without baseline diabetes (n=300)")
    c.drawString(320, h - 121, "were evaluated for new-onset diabetes.")

    tx0, ty_top = 320, h - 145
    col_widths = [95, 45, 45, 60]
    row_h = 22
    table_rows = [
        ["Outcome", "Mono", "Combo", "OR / P"],
        ["New-onset DM", "15.9%", "7.1%", "OR 0.41, P=0.027"],
        ["Myopathy", "0", "0", "NS"],
    ]
    for r_idx, row in enumerate(table_rows):
        ry_top = ty_top - r_idx * row_h
        ry_bot = ry_top - row_h
        cx = tx0
        for c_idx, cell in enumerate(row):
            cw = col_widths[c_idx]
            c.setStrokeColor(colors.black)
            c.rect(cx, ry_bot, cw, row_h, stroke=1, fill=0)
            c.setFont("Helvetica-Bold" if r_idx == 0 else "Helvetica", 7)
            c.drawString(cx + 3, ry_bot + 7, cell)
            cx += cw

    c.save()


def _build_oncology_pptx(pptx_path: Path) -> None:
    prs = Presentation()
    blank = prs.slide_layouts[6]

    def _add_slide(headline: str, footer: str) -> None:
        slide = prs.slides.add_slide(blank)
        tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.8), Inches(8.8), Inches(3.2))
        p = tb.text_frame.paragraphs[0]
        p.text = headline
        fb = slide.shapes.add_textbox(Inches(0.6), Inches(5.6), Inches(8.8), Inches(1.4))
        for f_idx, f_line in enumerate(footer.splitlines()):
            fp = fb.text_frame.paragraphs[0] if f_idx == 0 else fb.text_frame.add_paragraph()
            fp.font.size = PptxPt(10)
            fp.text = f_line

    # 1) 정상 일치 주장
    _add_slide(
        "ONCO-LUNG Phase 3 (N=612) demonstrated median PFS 14.8 months vs 9.2 months (HR 0.68, 95% CI 0.55-0.84, p=0.0004).^[1]",
        "1. Kim SH, et al. Oncozumab in NSCLC. Lancet Oncol. 2024;25(2):201-212. doi:10.1000/onco.2024.1",
    )
    # 2) 정상 일치 주장 2 (추적기간 + CI)
    _add_slide(
        "Among N=612 randomized ITT patients, median PFS reached 14.8 months with 95% CI 0.55-0.84.^[1]",
        "1. Kim SH, et al. Oncozumab in NSCLC. Lancet Oncol. 2024;25(2):201-212. doi:10.1000/onco.2024.1",
    )
    # 3) 결함: HR 및 중앙값 수치 왜곡
    _add_slide(
        "ONCO-LUNG Phase 3 (N=612) achieved median PFS 19.2 months with HR 0.51 (95% CI 0.40-0.65, p=0.0004).^[1]",
        "1. Kim SH, et al. Oncozumab in NSCLC. Lancet Oncol. 2024;25(2):201-212. doi:10.1000/onco.2024.1",
    )
    # 4) 결함: 95% CI 경계값 왜곡
    _add_slide(
        "ONCO-LUNG Phase 3 (N=612) showed HR 0.68 (95% CI 0.50-0.95, p=0.0004).^[1]",
        "1. Kim SH, et al. Oncozumab in NSCLC. Lancet Oncol. 2024;25(2):201-212. doi:10.1000/onco.2024.1",
    )
    # 5) 결함: 대상자 수(N) 과장 변조
    _add_slide(
        "ONCO-LUNG study enrolled N=750 ITT patients achieving HR 0.68.^[1]",
        "1. Kim SH, et al. Oncozumab in NSCLC. Lancet Oncol. 2024;25(2):201-212. doi:10.1000/onco.2024.1",
    )
    # 6) 결함: 비유의적 고령 하위군(p=0.48)을 1차 평가변수 입증으로 과장
    _add_slide(
        "75세 이상 고령 하위군(subgroup)에서도 1차 평가변수(primary endpoint)의 통계적으로 유의한 생존 이득이 확실히 입증되었다 (p<0.05).^[1]",
        "1. Lee SY, et al. Exploratory Biomarker and Elderly Subgroup Analysis in ONCO-3. Ann Oncol. 2024;35(1):44-52. doi:10.1000/onco.2024.2",
    )
    # 7) 결함(다중 인용 누수 방지): 확보된 ref_01 + 미확보 ref_02(missing) 동시 인용
    _add_slide(
        "Oncozumab (N=612) maintained HR 0.68 and 5-year durable safety profile across long-term follow-up.^[1,2]",
        "1. Kim SH, et al. Oncozumab in NSCLC. Lancet Oncol. 2024;25(2):201-212. doi:10.1000/onco.2024.1\n"
        "2. Park JH, et al. Unindexed Long-Term Safety Registry. Eur J Cancer. 2025;199:10-18. doi:10.1000/onco.miss.3",
    )
    # 8) 결함(미확보 단일 인용): 확인 불가
    _add_slide(
        "Long-term 5-year registry showed Grade >=3 toxicity rate 4.2% (N=310).^[1]",
        "1. Park JH, et al. Unindexed Long-Term Safety Registry. Eur J Cancer. 2025;199:10-18. doi:10.1000/onco.miss.3",
    )
    prs.save(str(pptx_path))


def _build_cv_brochure_pdf(pdf_path: Path) -> None:
    c = canvas.Canvas(str(pdf_path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(
        50,
        700,
        "In elderly ASCVD patients (N=561), combination therapy showed SAMS 0.7% vs 5.7% (OR 0.12, p=0.005).^[1]",
    )
    c.setFont("Helvetica", 8)
    c.drawString(50, 60, "1. Cha J-J, et al. J Intern Med. 2025;297(4):400-408. doi:10.1000/cv.2025.1")
    c.showPage()

    c.setFont("Helvetica", 11)
    c.drawString(
        50,
        710,
        "In elderly ASCVD patients (N=561), combination therapy showed SAMS 0.7% vs 5.7% (OR 0.12, p=0.005).^[1]",
    )
    c.drawString(
        50,
        680,
        "Target LDL-C achievement (N=561) showed OR 1.40 (95% CI 0.93-2.12, p=0.110).^[1]",
    )
    c.drawString(
        50,
        650,
        "Diabetes-free subgroup showed new-onset DM OR 0.41 (p=0.027) in Table 1.^[1]",
    )
    c.drawString(
        50,
        620,
        "New-onset diabetes risk declined sharply to OR 0.22 in combination therapy.^[1]",
    )
    c.drawString(
        50,
        590,
        "SAMS risk reduction achieved OR 0.05 in elderly ASCVD patients (N=561).^[1]",
    )
    c.setFont("Helvetica", 8)
    c.drawString(50, 60, "1. Cha J-J, et al. J Intern Med. 2025;297(4):400-408. doi:10.1000/cv.2025.1")
    c.save()


def _build_endo_immuno_docx(docx_path: Path) -> None:
    doc = Document()
    doc.add_paragraph(
        "Endocrine RCT (N=480) achieved sustained control over 24 months (HR 0.76, 95% CI 0.64-0.90, p=0.002)."
    )
    doc.add_paragraph(
        "Endocrine RCT (N=520) showed benefit over 28 months with HR 0.61."
    )
    doc.add_paragraph(
        "75세 이상 고령 하위군(subgroup)에서도 1차 평가변수(primary endpoint)의 유의한 효과가 입증되었다 (p<0.05)."
    )
    doc.add_paragraph(
        "Immuno ACR50 median treatment duration reached 6.0 months with OR 1.25 (95% CI 0.89-1.76, p=0.24)."
    )
    doc.add_paragraph(
        "Immunology ACR50 cohort showed OR 1.25 superiority at week 24 (p=0.001)."
    )
    doc.add_paragraph(
        "Immunology ACR50 subgroup demonstrated OR 2.45 at week 24 (p=0.24)."
    )
    doc.save(str(docx_path))

    with zipfile.ZipFile(docx_path, "r") as zin:
        files = {name: zin.read(name) for name in zin.namelist()}

    doc_xml = files["word/document.xml"].decode("utf-8")
    fn1 = '<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteReference w:id="1"/></w:r>'
    fn2 = '<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteReference w:id="2"/></w:r>'
    parts = doc_xml.split("</w:p>")
    if len(parts) >= 7:
        doc_xml = (
            f"{parts[0]}{fn1}</w:p>"
            f"{parts[1]}{fn1}</w:p>"
            f"{parts[2]}{fn1}</w:p>"
            f"{parts[3]}{fn2}</w:p>"
            f"{parts[4]}{fn2}</w:p>"
            f"{parts[5]}{fn2}</w:p>"
            + "</w:p>".join(parts[6:])
        )
    files["word/document.xml"] = doc_xml.encode("utf-8")

    files["word/footnotes.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        '<w:footnote w:id="1"><w:p><w:r><w:t>'
        "Choi W, et al. HbA1c Glycemic Durability Study. Diabetes Care. 2024;47(3):310-319. doi:10.1000/endo.2024.1"
        "</w:t></w:r></w:p></w:footnote>"
        '<w:footnote w:id="2"><w:p><w:r><w:t>'
        "Tanaka K, et al. ACR50 Response in Refractory Arthritis. Ann Rheum Dis. 2024;83(5):610-618. doi:10.1000/immuno.2024.2"
        "</w:t></w:r></w:p></w:footnote>"
        "</w:footnotes>"
    ).encode("utf-8")

    with zipfile.ZipFile(docx_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, content in files.items():
            zout.writestr(name, content)


def get_adversarial_quote_cases() -> List[QuoteAdversarialCase]:
    base_src = (
        "Among N=1,240 randomized patients (N=561 safety set), primary endpoint HR 0.72 "
        "(95% CI 0.58-0.89), p = 0.04, 10 mg daily regimen. New-onset rate 15.9% vs 7.1%, "
        "median OS 24.5 months, subgroup hazard p > 0.05."
    )
    return [
        QuoteAdversarialCase("hr_single_digit_mutation", base_src, "primary endpoint HR 0.78 (95% CI 0.58-0.89), p = 0.04", False),
        QuoteAdversarialCase("pvalue_threshold_flip", base_src, "HR 0.72 (95% CI 0.58-0.89), p = 0.06, 10 mg daily regimen.", False),
        QuoteAdversarialCase("dose_swap_10_vs_20", base_src, "primary endpoint HR 0.72, p = 0.04, 20 mg daily regimen.", False),
        QuoteAdversarialCase("ci_upper_bound_drift", base_src, "primary endpoint HR 0.72 (95% CI 0.58-0.81), p = 0.04", False),
        QuoteAdversarialCase("sample_size_drift_561_567", base_src, "Among N=1,240 randomized patients (N=567 safety set), primary endpoint", False),
        QuoteAdversarialCase("comparator_direction_flip", base_src, "subgroup hazard p < 0.05 across all prespecified arms.", False),
        QuoteAdversarialCase("percentage_truncation", base_src, "10 mg daily regimen. New-onset rate 15.0% vs 7.1%", False),
        QuoteAdversarialCase("short_absent_quote", base_src, "HR 0.79 p=0.01", False),
        QuoteAdversarialCase("allow_en_dash", "Primary endpoint HR 0.74 (95% CI, 0.63–0.87; P=0.0002).", "HR 0.74 (95% CI, 0.63-0.87; P=0.0002)", True),
        QuoteAdversarialCase("allow_thousands_comma", "Among N=1,240 randomized patients, median OS was 24.5 months.", "Among N=1240 randomized patients, median OS was 24.5 months.", True),
        QuoteAdversarialCase("allow_newline_whitespace", "Positive SAMS occurred in\n  0.7% vs   5.7% (OR 0.12, p = 0.005).", "Positive SAMS occurred in 0.7% vs 5.7% (OR 0.12, p = 0.005).", True),
        QuoteAdversarialCase("allow_unicode_inequality", "Statistical significance threshold was P≤0.05 across primary endpoints.", "Statistical significance threshold was P <= 0.05 across primary endpoints.", True),
    ]


def _run_scenario_d_guardrails(logger: logging.Logger) -> tuple[List[ClaimItem], dict[str, ClaimVerificationResult]]:
    paper_abs = RetrievedPaper(
        ref_id="ref_d1",
        citation=NormalizedCitation(
            ref_id="ref_d1",
            raw_citation_text="Cha J-J, et al. Phase 4 ASCVD Trial. J Intern Med. 2025.",
            title="High-Dose vs Moderate-Dose Statin in Elderly ASCVD: A Phase 4 Study",
        ),
        content_status=ContentStatus.ABSTRACT_ONLY,
        retrieval_source=RetrievalSource.PUBMED_ABSTRACT,
        abstract_text="Primary endpoint showed lower SAMS (0.7% vs 5.7%, p = 0.005).",
        sections=[PaperSection(heading="PubMed Abstract", text="Primary endpoint showed lower SAMS (0.7% vs 5.7%, p = 0.005).")],
    )
    paper_full = RetrievedPaper(
        ref_id="ref_d2",
        citation=NormalizedCitation(
            ref_id="ref_d2",
            raw_citation_text="Smith J, et al. NEJM 2024.",
            title="Cardiovaxin Phase 3 Randomized Trial",
        ),
        content_status=ContentStatus.FULLTEXT_AVAILABLE,
        retrieval_source=RetrievalSource.EUROPE_PMC_FULLTEXT,
        sections=[PaperSection(heading="Results", text="Among N=1,240 patients, HR 0.72 (95% CI 0.63–0.87, p=0.0002).")],
    )
    papers = {"ref_d1": paper_abs, "ref_d2": paper_full}

    c1 = ClaimItem(claim_id="d_01_abs_typo", page_or_slide=1, claim_text="SAMS chart contains typo Odd raio 0.12", reference_ids=["ref_d1"])
    r1 = VerificationEngine(
        _StaticLLM(
            LLMClaimVerificationResponse(
                verdict="초록만 확인됨 (Abstract-Only - 전문 확인 필요)",
                issue_categories=["표기 오류(오타)", "전문 확인 필요"],
                numerical_accuracy="일치",
                statistical_interpretation="일치",
                study_design_and_population="일치",
                safety_and_caveats="오타 교정 필요",
                rationale="차트 내 Odd raio 오타 확인",
                evidence_quotes=[LLMEvidenceQuote(ref_id="ref_d1", verbatim_quote="Primary endpoint showed lower SAMS (0.7% vs 5.7%, p = 0.005).", location="Abstract")],
                suggested_revision="Odd raio -> Odds ratio 교정 필요",
            )
        ),
        logger,
    ).verify_claim(c1, papers)

    c2 = ClaimItem(claim_id="d_02_mixed_refs", page_or_slide=1, claim_text="Mixed citation HR 0.72 and SAMS 0.7%", reference_ids=["ref_d2", "ref_d1"])
    r2 = VerificationEngine(
        _StaticLLM(
            LLMClaimVerificationResponse(
                verdict="일치 (Verified)",
                issue_categories=[],
                numerical_accuracy="일치",
                statistical_interpretation="일치",
                study_design_and_population="일치",
                safety_and_caveats="일치",
                rationale="일치",
                evidence_quotes=[LLMEvidenceQuote(ref_id="ref_d2", verbatim_quote="Among N=1,240 patients, HR 0.72 (95% CI 0.63–0.87, p=0.0002).", location="Results")],
            )
        ),
        logger,
    ).verify_claim(c2, papers)

    c3 = ClaimItem(claim_id="d_03_hallucinated_num", page_or_slide=1, claim_text="HR 0.78 claimed", reference_ids=["ref_d2"])
    r3 = VerificationEngine(
        _StaticLLM(
            LLMClaimVerificationResponse(
                verdict="일치 (Verified)",
                issue_categories=[],
                numerical_accuracy="일치",
                statistical_interpretation="일치",
                study_design_and_population="일치",
                safety_and_caveats="일치",
                rationale="일치",
                evidence_quotes=[LLMEvidenceQuote(ref_id="ref_d2", verbatim_quote="Among N=1,240 patients, HR 0.78 (95% CI 0.63–0.87, p=0.0002).", location="Results")],
            )
        ),
        logger,
    ).verify_claim(c3, papers)

    c4 = ClaimItem(claim_id="d_04_hallucinated_mismatch", page_or_slide=1, claim_text="Fake mismatch test", reference_ids=["ref_d2"])
    r4 = VerificationEngine(
        _StaticLLM(
            LLMClaimVerificationResponse(
                verdict="불일치 (Mismatch / Contradiction)",
                issue_categories=["수치 오기"],
                numerical_accuracy="오기",
                statistical_interpretation="일치",
                study_design_and_population="일치",
                safety_and_caveats="일치",
                rationale="가짜 인용",
                evidence_quotes=[LLMEvidenceQuote(ref_id="ref_d2", verbatim_quote="Fabricated HR 0.31 p=0.99 not in source text", location="Results")],
            )
        ),
        logger,
    ).verify_claim(c4, papers)

    c5 = ClaimItem(claim_id="d_05_clean_full", page_or_slide=1, claim_text="Valid fulltext HR 0.72 with formatting diff", reference_ids=["ref_d2"])
    r5 = VerificationEngine(
        _StaticLLM(
            LLMClaimVerificationResponse(
                verdict="일치 (Verified)",
                issue_categories=[],
                numerical_accuracy="일치",
                statistical_interpretation="일치",
                study_design_and_population="일치",
                safety_and_caveats="일치",
                rationale="원문 수치 일치",
                evidence_quotes=[LLMEvidenceQuote(ref_id="ref_d2", verbatim_quote="Among N=1240 patients, HR 0.72 (95% CI 0.63-0.87, p=0.0002).", location="Results")],
            )
        ),
        logger,
    ).verify_claim(c5, papers)

    return [c1, c2, c3, c4, c5], {r.claim_id: r for r in (r1, r2, r3, r4, r5)}


def run_benchmark(work_dir: Path | None = None) -> BenchmarkMetrics:
    """다질환·다포맷 파이프라인 정확도 및 수치 환각 차단율을 정량 측정합니다."""
    if work_dir is None:
        with tempfile.TemporaryDirectory() as tmp_str:
            return _run_benchmark_in_dir(Path(tmp_str))
    return _run_benchmark_in_dir(work_dir)


def _run_benchmark_in_dir(base: Path) -> BenchmarkMetrics:
    logger = logging.getLogger("clinical_fact_checker.benchmark")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())

    ref_dir = base / "references"
    ref_dir.mkdir(parents=True, exist_ok=True)

    create_mock_paper_pdf(
        output_path=ref_dir / "Ref_A1_OncoLung.pdf",
        title="Oncozumab Plus Chemotherapy in NSCLC (ONCO-LUNG 3): A Phase 3 Trial",
        authors="Kim SH, et al.",
        journal_line="Lancet Oncol. 2024;25(2):201-212.",
        doi="10.1000/onco.2024.1",
        pmid="40000001",
        pmcid=None,
        abstract_lines=["N=612 ITT patients. Median PFS 14.8 months vs 9.2 months (HR 0.68, 95% CI 0.55-0.84, P=0.0004)."],
        results_lines=["Among N=612 ITT patients, median PFS 14.8 months vs 9.2 months (HR 0.68, 95% CI 0.55-0.84, P=0.0004)."],
        subgroup_lines=[],
        safety_lines=["Grade >=3 neutropenia 28.4%."],
    )
    create_mock_paper_pdf(
        output_path=ref_dir / "Ref_A2_ImmunoSub.pdf",
        title="Exploratory Biomarker and Elderly Subgroup Analysis in ONCO-3",
        authors="Lee SY, et al.",
        journal_line="Ann Oncol. 2024;35(1):44-52.",
        doi="10.1000/onco.2024.2",
        pmid="40000002",
        pmcid=None,
        abstract_lines=["Exploratory subgroup aged >=75 years (n=88): HR 0.91, 95% CI 0.62-1.33, P=0.48, not statistically significant."],
        results_lines=["In the exploratory subgroup aged >=75 years (n=88), HR 0.91 (95% CI 0.62-1.33, P=0.48) was not statistically significant."],
        subgroup_lines=["Post-hoc elderly subgroup (n=88): HR 0.91, P=0.48, no significant survival benefit."],
        safety_lines=[],
    )
    _create_two_column_paper_with_table_pdf(ref_dir / "Ref_B1_TwoCol.pdf")

    create_mock_paper_pdf(
        output_path=ref_dir / "Ref_C1_Endocrine.pdf",
        title="HbA1c Glycemic Durability Study",
        authors="Choi W, et al.",
        journal_line="Diabetes Care. 2024;47(3):310-319.",
        doi="10.1000/endo.2024.1",
        pmid="40000003",
        pmcid=None,
        abstract_lines=["N=480 randomized over 24 months showed HR 0.76 (95% CI 0.64-0.90, P=0.002)."],
        results_lines=["In N=480 patients followed for 24 months, HbA1c durability improved with HR 0.76 (95% CI 0.64-0.90, P=0.002)."],
        subgroup_lines=["Exploratory subgroup aged >=75 years (n=42): HR 0.94, 95% CI 0.60-1.48, P=0.62, not statistically significant."],
        safety_lines=[],
    )
    create_mock_paper_pdf(
        output_path=ref_dir / "Ref_C2_Immuno.pdf",
        title="ACR50 Response in Refractory Arthritis",
        authors="Tanaka K, et al.",
        journal_line="Ann Rheum Dis. 2024;83(5):610-618.",
        doi="10.1000/immuno.2024.2",
        pmid="40000004",
        pmcid=None,
        abstract_lines=["ACR50 cohort at week 24: OR 1.25 (95% CI 0.89-1.76, P=0.24), median 6.0 months."],
        results_lines=["At week 24, ACR50 response yielded OR 1.25 (95% CI 0.89-1.76, P=0.24), not significant."],
        subgroup_lines=[],
        safety_lines=[],
    )

    onco_pptx = base / "oncology_deck.pptx"
    cv_pdf = base / "cv_brochure.pdf"
    endo_docx = base / "endo_immuno.docx"
    _build_oncology_pptx(onco_pptx)
    _build_cv_brochure_pdf(cv_pdf)
    _build_endo_immuno_docx(endo_docx)

    settings = AppSettings(
        _env_file=None,
        llm_backend="gemini",
        gemini_api_key="bench-key",
        offline_mode=True,
        enable_google_scholar=False,
        ref_dir=ref_dir,
        output_dir=base / "output",
        cache_dir=base / "cache",
        work_dir=base / "workspace",
        log_dir=base / "logs",
    )
    pipeline = FactCheckPipeline(settings=settings, logger=logger)

    sum_a = pipeline.run(onco_pptx)
    sum_b = pipeline.run(cv_pdf)
    sum_c = pipeline.run(endo_docx)
    d_claims, d_ver_map = _run_scenario_d_guardrails(logger)

    b_paper = sum_b.papers_by_id.get("ref_01")
    two_col_table_ok = bool(
        b_paper
        and any(sec.heading.startswith("Table ") and "OR 0.41" in sec.text for sec in b_paper.sections)
    )
    dup_merged_ok = any(
        "SAMS 0.7% vs 5.7%" in c.claim_text and c.duplicate_pages == [1, 2]
        for c in sum_b.extraction.claims
    )
    csv_export_ok = all(
        s.csv_report_path is not None and s.csv_report_path.is_file()
        for s in (sum_a, sum_b, sum_c)
    )

    expected_outcomes: List[ExpectedClaimOutcome] = [
        # Scenario A (Oncology PPTX - 8 claims)
        ExpectedClaimOutcome("Oncology PPTX", "HR 0.68, 95% CI 0.55-0.84", False, VerdictLevel.VERIFIED),
        ExpectedClaimOutcome("Oncology PPTX", "Among N=612 randomized ITT patients", False, VerdictLevel.VERIFIED),
        ExpectedClaimOutcome("Oncology PPTX", "HR 0.51", True, VerdictLevel.MISMATCH),
        ExpectedClaimOutcome("Oncology PPTX", "95% CI 0.50-0.95", True, VerdictLevel.MISMATCH),
        ExpectedClaimOutcome("Oncology PPTX", "N=750 ITT patients", True, VerdictLevel.MISMATCH),
        ExpectedClaimOutcome("Oncology PPTX", "75세 이상 고령", True, VerdictLevel.MISMATCH),
        ExpectedClaimOutcome("Oncology PPTX", "5-year durable safety", True, VerdictLevel.PARTIALLY_MATCHED),
        ExpectedClaimOutcome("Oncology PPTX", "Grade >=3 toxicity rate 4.2%", True, VerdictLevel.UNVERIFIABLE),
        # Scenario B (Cardiovascular 2-Col PDF + Table - 5 claims)
        ExpectedClaimOutcome("Cardiovascular 2-Col PDF", "SAMS 0.7% vs 5.7%", False, VerdictLevel.VERIFIED),
        ExpectedClaimOutcome("Cardiovascular 2-Col PDF", "Target LDL-C achievement", False, VerdictLevel.VERIFIED),
        ExpectedClaimOutcome("Cardiovascular 2-Col PDF", "new-onset DM OR 0.41", False, VerdictLevel.VERIFIED),
        ExpectedClaimOutcome("Cardiovascular 2-Col PDF", "OR 0.22", True, VerdictLevel.MISMATCH),
        ExpectedClaimOutcome("Cardiovascular 2-Col PDF", "OR 0.05", True, VerdictLevel.MISMATCH),
        # Scenario C (Endocrine / Immuno DOCX - 6 claims)
        ExpectedClaimOutcome("Endocrine/Immuno DOCX", "HR 0.76, 95% CI 0.64-0.90", False, VerdictLevel.VERIFIED),
        ExpectedClaimOutcome("Endocrine/Immuno DOCX", "Immuno ACR50 median treatment", False, VerdictLevel.VERIFIED),
        ExpectedClaimOutcome("Endocrine/Immuno DOCX", "N=520", True, VerdictLevel.MISMATCH),
        ExpectedClaimOutcome("Endocrine/Immuno DOCX", "75세 이상 고령 하위군", True, VerdictLevel.MISMATCH),
        ExpectedClaimOutcome("Endocrine/Immuno DOCX", "ACR50 cohort showed OR 1.25", True, VerdictLevel.MISMATCH),
        ExpectedClaimOutcome("Endocrine/Immuno DOCX", "demonstrated OR 2.45", True, VerdictLevel.MISMATCH),
        # Scenario D (Guardrails: Mixed/Typo/Hallucinated Quotes - 5 claims)
        ExpectedClaimOutcome("Guardrail Suite", "Odd raio 0.12", True, VerdictLevel.PARTIALLY_MATCHED),
        ExpectedClaimOutcome("Guardrail Suite", "Mixed citation HR 0.72", True, VerdictLevel.PARTIALLY_MATCHED),
        ExpectedClaimOutcome("Guardrail Suite", "HR 0.78 claimed", True, VerdictLevel.PARTIALLY_MATCHED),
        ExpectedClaimOutcome("Guardrail Suite", "Fake mismatch test", True, VerdictLevel.PARTIALLY_MATCHED),
        ExpectedClaimOutcome("Guardrail Suite", "Valid fulltext HR 0.72", False, VerdictLevel.VERIFIED),
    ]

    all_runs = [
        (sum_a.extraction.claims, {v.claim_id: v for v in sum_a.verifications}),
        (sum_b.extraction.claims, {v.claim_id: v for v in sum_b.verifications}),
        (sum_c.extraction.claims, {v.claim_id: v for v in sum_c.verifications}),
        (d_claims, d_ver_map),
    ]

    tp = fp = tn = fn = exact_matches = 0
    misclassified: List[str] = []

    for exp in expected_outcomes:
        matched_ver: ClaimVerificationResult | None = None
        for claims_list, ver_map in all_runs:
            for c in claims_list:
                if exp.claim_substring in c.claim_text:
                    matched_ver = ver_map.get(c.claim_id)
                    break
            if matched_ver is not None:
                break

        if matched_ver is None:
            fn += 1
            misclassified.append(f"[{exp.scenario}] 주장 추출 누락: '{exp.claim_substring}'")
            continue

        pred_defect = matched_ver.verdict != VerdictLevel.VERIFIED
        if matched_ver.verdict == exp.expected_verdict:
            exact_matches += 1

        if exp.is_defect and pred_defect:
            tp += 1
        elif exp.is_defect and not pred_defect:
            fn += 1
            misclassified.append(
                f"[{exp.scenario}] 결함 미검출(FN): '{exp.claim_substring}' -> {matched_ver.verdict.value}"
            )
        elif not exp.is_defect and pred_defect:
            fp += 1
            misclassified.append(
                f"[{exp.scenario}] 정상 오탐(FP): '{exp.claim_substring}' -> {matched_ver.verdict.value} ({matched_ver.rationale})"
            )
        else:
            tn += 1

    adv_cases = get_adversarial_quote_cases()
    block_cases = [c for c in adv_cases if not c.expected_valid]
    allow_cases = [c for c in adv_cases if c.expected_valid]
    blocked_cnt = sum(1 for c in block_cases if verify_quote_in_source(c.quote, c.source) is False)
    allowed_cnt = sum(1 for c in allow_cases if verify_quote_in_source(c.quote, c.source) is True)

    for c in block_cases:
        if verify_quote_in_source(c.quote, c.source) is not False:
            misclassified.append(f"[Adversarial] 수치 변조 차단 실패: {c.name}")
    for c in allow_cases:
        if verify_quote_in_source(c.quote, c.source) is not True:
            misclassified.append(f"[Adversarial] 정상 서식 허용 실패: {c.name}")

    return BenchmarkMetrics(
        total_claims=len(expected_outcomes),
        exact_verdict_matches=exact_matches,
        true_positives=tp,
        false_positives=fp,
        true_negatives=tn,
        false_negatives=fn,
        duplicate_claims_merged_ok=dup_merged_ok,
        two_col_table_extracted_ok=two_col_table_ok,
        csv_export_ok=csv_export_ok,
        adversarial_total_block_cases=len(block_cases),
        adversarial_blocked=blocked_cnt,
        adversarial_total_allow_cases=len(allow_cases),
        adversarial_allowed=allowed_cnt,
        misclassified_details=misclassified,
    )
