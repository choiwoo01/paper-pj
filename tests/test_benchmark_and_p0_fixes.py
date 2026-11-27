from __future__ import annotations

import logging
from pathlib import Path
from typing import Type, TypeVar

import httpx
from pydantic import BaseModel

from config import AppSettings
from evals.benchmark_suite import _create_two_column_paper_with_table_pdf, run_benchmark
from parsers.base import get_parser
from parsers.claim_extractor import ClaimExtractor
from retrievers.open_access_client import OpenAccessClient
from retrievers.paper_parser import extract_sections_from_pdf
from schemas import (
    ClaimItem,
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


class _StaticLLMClient(BaseLLMClient):
    def __init__(self, response: LLMClaimVerificationResponse) -> None:
        self.response = response

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: Type[T],
    ) -> T:
        return self.response  # type: ignore[return-value]


def test_verify_quote_in_source_blocks_numeric_and_comparator_hallucinations() -> None:
    source = (
        "Among N=1,240 patients, primary endpoint HR 0.72 (95% CI 0.58-0.89), "
        "p = 0.04, 10 mg daily, secondary subgroup p > 0.05."
    )
    # 1자리 수치 변조 (유사도 95% 이상이어도 차단)
    assert verify_quote_in_source("HR 0.78 (95% CI 0.58-0.89), p = 0.04", source) is False
    assert verify_quote_in_source("HR 0.72 (95% CI 0.58-0.89), p = 0.06", source) is False
    assert verify_quote_in_source("HR 0.72, p = 0.04, 20 mg daily", source) is False
    # 부등호 방향 변조 차단
    assert verify_quote_in_source("secondary subgroup p < 0.05", source) is False
    # 대시, 콤마, 줄바꿈 변형은 정상 허용
    assert verify_quote_in_source("Among N=1240 patients, primary endpoint HR 0.72 (95% CI 0.58–0.89)", source) is True


def test_multi_citation_partial_missing_and_title_matching(test_logger: logging.Logger) -> None:
    resp_verified = LLMClaimVerificationResponse(
        verdict="일치 (Verified)",
        issue_categories=[],
        numerical_accuracy="일치",
        statistical_interpretation="일치",
        study_design_and_population="일치",
        safety_and_caveats="일치",
        rationale="모두 일치",
        evidence_quotes=[
            LLMEvidenceQuote(
                ref_id="ref_01",
                verbatim_quote="A Randomized Prospective Open-labeled Phase 4 Study",
                location="Title",
            )
        ],
    )
    engine = VerificationEngine(llm_client=_StaticLLMClient(resp_verified), logger=test_logger)

    p1 = RetrievedPaper(
        ref_id="ref_01",
        citation=NormalizedCitation(
            ref_id="ref_01",
            raw_citation_text="Cha J-J, et al. 2025",
            title="A Randomized Prospective Open-labeled Phase 4 Study",
        ),
        content_status=ContentStatus.FULLTEXT_AVAILABLE,
        retrieval_source=RetrievalSource.LOCAL_PDF,
        sections=[PaperSection(heading="Results", text="SAMS 0.7% vs 5.7%, p=0.005.")],
    )
    p2_missing = RetrievedPaper(
        ref_id="ref_02",
        citation=NormalizedCitation(ref_id="ref_02", raw_citation_text="Missing Ref 2025"),
        content_status=ContentStatus.MISSING_FULLTEXT,
        retrieval_source=RetrievalSource.FAILED,
    )
    claim = ClaimItem(
        claim_id="c_multi",
        page_or_slide=1,
        claim_text="임상 4상 시험에서 SAMS 0.7% vs 5.7%",
        reference_ids=["ref_01", "ref_02"],
    )

    res = engine.verify_claim(claim, {"ref_01": p1, "ref_02": p2_missing})
    # 다중 인용 중 ref_02가 MISSING_FULLTEXT이므로 '일치'로 통과하면 안 됨
    assert res.verdict == VerdictLevel.PARTIALLY_MATCHED
    assert "일부 참고문헌 미확보/초록 전용" in res.issue_categories
    # 논문 제목 인용구 교차검증 통과 확인
    assert res.evidence_quotes[0].quote_verified_in_source is True


def test_hallucinated_mismatch_downgraded_and_irrelevant_quote_flagged(
    test_logger: logging.Logger,
) -> None:
    # 1) 존재하지 않는 근거 인용구로 MISMATCH 오탐 시 PARTIALLY_MATCHED 강등
    bad_mismatch = LLMClaimVerificationResponse(
        verdict="불일치 (Mismatch / Contradiction)",
        issue_categories=["수치 오기"],
        numerical_accuracy="오기",
        statistical_interpretation="해당 없음",
        study_design_and_population="일치",
        safety_and_caveats="일치",
        rationale="불일치",
        evidence_quotes=[
            LLMEvidenceQuote(
                ref_id="ref_01",
                verbatim_quote="Fabricated non-existent numbers HR 0.11 (p=0.99) in study.",
                location="Results",
            )
        ],
    )
    paper = RetrievedPaper(
        ref_id="ref_01",
        citation=NormalizedCitation(ref_id="ref_01", raw_citation_text="Cha J-J, 2025"),
        content_status=ContentStatus.ABSTRACT_ONLY,
        retrieval_source=RetrievalSource.PUBMED_ABSTRACT,
        abstract_text="In a prospective trial conducted in South Korea, 561 patients aged 70 years or above were randomized.",
        sections=[
            PaperSection(
                heading="PubMed Abstract",
                text="In a prospective trial conducted in South Korea, 561 patients aged 70 years or above were randomized.",
            )
        ],
    )
    claim = ClaimItem(
        claim_id="c_mm",
        page_or_slide=2,
        claim_text="New-onset diabetes 23 (15.9%) vs 11 (7.1%)",
        reference_ids=["ref_01"],
    )
    res_mm = VerificationEngine(_StaticLLMClient(bad_mismatch), test_logger).verify_claim(claim, {"ref_01": paper})
    assert res_mm.verdict == VerdictLevel.PARTIALLY_MATCHED
    assert "불일치 근거 인용구 미확인" in res_mm.issue_categories

    # 2) 초록 미기재 항목에 무관한 METHOD 문장 붙인 경우 quote_relevant_to_claim=False + 오타/수정 권고 시 일관성 상향
    irrel_resp = LLMClaimVerificationResponse(
        verdict="초록만 확인됨 (Abstract-Only - 전문 확인 필요)",
        issue_categories=["전문 확인 필요", "초록 미기재 항목", "표기 오류(오타)"],
        numerical_accuracy="초록 미기재",
        statistical_interpretation="일치",
        study_design_and_population="일치",
        safety_and_caveats="오타 수정 필요",
        rationale="초록에 없으나 소제목 오타 존재",
        evidence_quotes=[
            LLMEvidenceQuote(
                ref_id="ref_01",
                verbatim_quote="In a prospective trial conducted in South Korea, 561 patients aged 70 years or above were randomized.",
                location="METHOD",
            )
        ],
        suggested_revision="소제목 오타를 수정하고 전문에서 수치를 확인하세요.",
    )
    res_irrel = VerificationEngine(_StaticLLMClient(irrel_resp), test_logger).verify_claim(claim, {"ref_01": paper})
    assert res_irrel.verdict == VerdictLevel.PARTIALLY_MATCHED
    assert res_irrel.evidence_quotes[0].quote_verified_in_source is True
    assert res_irrel.evidence_quotes[0].quote_relevant_to_claim is False


def test_unpaywall_placeholder_filtered_and_openalex_fallback_used(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        unpaywall_email="your_email@example.com",
        ncbi_email="your_name@company.com",
        cache_dir=tmp_path / "cache",
    )
    assert settings.unpaywall_email is None
    assert settings.ncbi_email is None

    oa_pdf_path = tmp_path / "sample_oa.pdf"
    create_mock_paper_pdf(
        output_path=oa_pdf_path,
        title="OpenAlex OA Study",
        authors="Cha J-J.",
        journal_line="J Intern Med. 2025;297:400.",
        doi="10.1000/oa.alex",
        pmid="40000123",
        pmcid=None,
        abstract_lines=["OpenAlex full text loaded cleanly."],
        results_lines=["Primary outcome OR 0.12, p=0.005."],
        subgroup_lines=[],
        safety_lines=[],
    )
    oa_bytes = oa_pdf_path.read_bytes()
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_urls.append(url)
        if "api.openalex.org/works/" in url:
            return httpx.Response(
                200,
                json={
                    "open_access": {"is_oa": True, "oa_url": "https://repo.example.org/oa.pdf"},
                    "best_oa_location": {"pdf_url": "https://repo.example.org/oa.pdf"},
                },
            )
        if "repo.example.org/oa.pdf" in url:
            return httpx.Response(200, content=oa_bytes)
        return httpx.Response(404)

    oa_client = OpenAccessClient(settings, httpx.Client(transport=httpx.MockTransport(handler)))
    src, cached_p, _, sections, _ = oa_client.fetch_fulltext(
        NormalizedCitation(ref_id="r1", raw_citation_text="Cha 2025", doi="10.1000/oa.alex"),
        tmp_path / "paper_cache",
    )
    assert src == RetrievalSource.OPENALEX_PDF
    assert cached_p is not None and Path(cached_p).is_file()
    assert any("OR 0.12" in s.text for s in sections)
    assert not any("api.unpaywall.org" in u for u in seen_urls)


def test_two_column_academic_pdf_table_extraction_and_duplicate_claim_merge(tmp_path: Path) -> None:
    # 1) 2단 컬럼 + 격자형 표 논문 PDF 파싱 검증
    paper_pdf = tmp_path / "two_col_paper.pdf"
    _create_two_column_paper_with_table_pdf(paper_pdf)
    abs_txt, sections = extract_sections_from_pdf(paper_pdf)
    assert abs_txt and "N=561" in abs_txt
    table_secs = [s for s in sections if s.heading.startswith("Table ")]
    assert table_secs and "New-onset DM" in table_secs[0].text
    assert "OR 0.41, P=0.027" in table_secs[0].text

    # 2) 반복 주장 병합 검증 (동일 DOCX 2페이지 반복 문장)
    from docx import Document

    docx_p = tmp_path / "dup.docx"
    doc = Document()
    doc.add_paragraph("In ASCVD patients (N=561), SAMS rate was 0.7% vs 5.7% (p=0.005).^[1]")
    doc.add_page_break()
    doc.add_paragraph("In ASCVD patients (N=561), SAMS rate was 0.7% vs 5.7% (p=0.005).^[1]")
    doc.add_paragraph("References")
    doc.add_paragraph("1. Cha J-J, et al. J Intern Med. 2025;297(4):400-408.")
    doc.save(str(docx_p))

    parsed = get_parser(docx_p).parse(docx_p)
    ext = ClaimExtractor().extract(parsed, file_hash="dup12345")
    assert len(ext.claims) == 1
    assert ext.claims[0].duplicate_pages == [1, 2]


def test_quantitative_benchmark_meets_accuracy_thresholds(tmp_path: Path) -> None:
    metrics = run_benchmark(work_dir=tmp_path / "bench")
    assert metrics.total_claims >= 20
    assert metrics.numeric_hallucination_block_rate == 1.0, metrics.misclassified_details
    assert metrics.formatting_tolerance_rate == 1.0, metrics.misclassified_details
    assert metrics.false_positive_rate == 0.0, metrics.misclassified_details
    assert metrics.recall >= 0.90, metrics.misclassified_details
    assert metrics.two_col_table_extracted_ok is True
    assert metrics.duplicate_claims_merged_ok is True
    assert metrics.csv_export_ok is True

    csv_files = list((tmp_path / "bench" / "output").glob("*.csv"))
    assert csv_files
    header_line = csv_files[0].read_text(encoding="utf-8-sig").splitlines()[0]
    assert "우선순위,페이지_슬라이드,반복_페이지,주장_ID,판정_등급" in header_line
