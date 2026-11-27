from __future__ import annotations

import logging
from typing import Type, TypeVar

from pydantic import BaseModel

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
from utils.llm_client import BaseLLMClient, OfflineHeuristicLLMClient
from verifier.engine import VerificationEngine, verify_quote_in_source

T = TypeVar("T", bound=BaseModel)


class FakeLLMClient(BaseLLMClient):
    """고정 응답 반환용 테스트 모의 LLM 클라이언트"""

    def __init__(self, response: LLMClaimVerificationResponse) -> None:
        self.response = response
        self.call_count = 0

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: Type[T],
    ) -> T:
        self.call_count += 1
        return self.response  # type: ignore[return-value]


def _make_paper(ref_id: str, text: str, status: ContentStatus = ContentStatus.FULLTEXT_AVAILABLE) -> RetrievedPaper:
    return RetrievedPaper(
        ref_id=ref_id,
        citation=NormalizedCitation(ref_id=ref_id, raw_citation_text="Mock Ref 2024"),
        content_status=status,
        retrieval_source=(
            RetrievalSource.LOCAL_PDF
            if status == ContentStatus.FULLTEXT_AVAILABLE
            else (
                RetrievalSource.PUBMED_ABSTRACT
                if status == ContentStatus.ABSTRACT_ONLY
                else RetrievalSource.FAILED
            )
        ),
        abstract_text=text if status == ContentStatus.ABSTRACT_ONLY else None,
        sections=[PaperSection(heading="Results (Page 1)", page_number=1, text=text)]
        if status != ContentStatus.MISSING_FULLTEXT
        else [],
    )


def test_offline_verifier_detects_verified_numerical_error_and_exaggeration(
    test_logger: logging.Logger,
) -> None:
    engine = VerificationEngine(llm_client=OfflineHeuristicLLMClient(), logger=test_logger)

    paper1 = _make_paper(
        "ref_01",
        "Among N=1,240 randomized ITT patients, HR 0.74, 95% CI 0.63-0.87, P=0.0002, median follow-up 24.5 months.\n"
        "In an exploratory subgroup analysis aged >=75 years (n=94), HR 0.89, 95% CI 0.64-1.24, P=0.48, which was not statistically significant.",
    )
    paper2 = _make_paper(
        "ref_02",
        "In N=612 ITT patients, median PFS was 14.8 months vs 9.2 months (HR 0.68, 95% CI 0.55-0.84, P=0.0004).",
    )
    papers = {"ref_01": paper1, "ref_02": paper2}

    # 1) 일치 건
    claim_ok = ClaimItem(
        claim_id="c1",
        page_or_slide=2,
        claim_text="제3상 임상(N=1,240)에서 HR 0.74, 95% CI 0.63-0.87, p=0.0002, 중앙 추적기간 24.5개월로 유의하게 감소하였다.",
        reference_ids=["ref_01"],
    )
    res_ok = engine.verify_claim(claim_ok, papers)
    assert res_ok.verdict == VerdictLevel.VERIFIED
    assert res_ok.evidence_quotes and res_ok.evidence_quotes[0].quote_verified_in_source is True

    # 2) 수치 오기 건
    claim_num_err = ClaimItem(
        claim_id="c2",
        page_or_slide=3,
        claim_text="임상시험(N=620)에서 무진행생존기간 중앙값 18.4개월을 달성하였다 (HR 0.52, p<0.001).",
        reference_ids=["ref_02"],
    )
    res_num_err = engine.verify_claim(claim_num_err, papers)
    assert res_num_err.verdict == VerdictLevel.MISMATCH
    assert "수치 오기" in res_num_err.issue_categories
    assert res_num_err.suggested_revision is not None

    # 3) 통계적 유의성/하위군 과장 건
    claim_exag = ClaimItem(
        claim_id="c3",
        page_or_slide=4,
        claim_text="75세 이상 고령 환자에서도 1차 평가변수의 통계적으로 유의한 생존 이득이 확실히 입증되었다 (p<0.05).",
        reference_ids=["ref_01"],
    )
    res_exag = engine.verify_claim(claim_exag, papers)
    assert res_exag.verdict == VerdictLevel.MISMATCH
    assert "통계 과장" in res_exag.issue_categories


def test_abstract_only_guardrail_and_quote_hallucination_check(
    test_logger: logging.Logger,
) -> None:
    fake_resp = LLMClaimVerificationResponse(
        verdict="일치 (Verified)",
        issue_categories=[],
        numerical_accuracy="일치",
        statistical_interpretation="일치",
        study_design_and_population="일치",
        safety_and_caveats="일치",
        rationale="초록 수치와 일치합니다.",
        evidence_quotes=[
            LLMEvidenceQuote(
                ref_id="ref_abs",
                verbatim_quote="This fabricated sentence does not exist anywhere in the abstract.",
                location="Abstract",
            )
        ],
    )
    fake_llm = FakeLLMClient(fake_resp)
    engine = VerificationEngine(llm_client=fake_llm, logger=test_logger)

    abs_paper = _make_paper(
        "ref_abs",
        "Primary endpoint HR 0.74 (95% CI 0.63-0.87, P=0.0002).",
        status=ContentStatus.ABSTRACT_ONLY,
    )
    claim = ClaimItem(
        claim_id="c_abs",
        page_or_slide=2,
        claim_text="HR 0.74, p=0.0002로 유의한 감소",
        reference_ids=["ref_abs"],
    )
    res = engine.verify_claim(claim, {"ref_abs": abs_paper})
    # 초록만 확보 시 '일치' 대신 ABSTRACT_ONLY로 격하되어야 함
    assert res.verdict == VerdictLevel.ABSTRACT_ONLY
    assert res.severity_rank == 3
    # 존재하지 않는 발췌문은 quote_verified_in_source=False로 잡혀야 함
    assert res.evidence_quotes[0].quote_verified_in_source is False
    assert "원문 직접 확인이 권장" in res.rationale


def test_missing_fulltext_short_circuits_without_calling_llm(
    test_logger: logging.Logger,
) -> None:
    fake_llm = FakeLLMClient(
        LLMClaimVerificationResponse(
            verdict="일치 (Verified)",
            numerical_accuracy="",
            statistical_interpretation="",
            study_design_and_population="",
            safety_and_caveats="",
            rationale="",
        )
    )
    engine = VerificationEngine(llm_client=fake_llm, logger=test_logger)
    missing_paper = _make_paper("ref_miss", "", status=ContentStatus.MISSING_FULLTEXT)
    claim = ClaimItem(
        claim_id="c_miss",
        page_or_slide=4,
        claim_text="5년 장기 안전성 추적에서 독성 증가 없음.",
        reference_ids=["ref_miss"],
    )

    res = engine.verify_claim(claim, {"ref_miss": missing_paper})
    assert res.verdict == VerdictLevel.UNVERIFIABLE
    assert fake_llm.call_count == 0


def test_verify_quote_in_source_handles_dashes_and_whitespace() -> None:
    source = "The primary endpoint showed HR 0.74 (95% CI, 0.63–0.87;   P = 0.0002) across 1,240 patients."
    assert verify_quote_in_source("HR 0.74 (95% CI, 0.63-0.87; P = 0.0002)", source) is True
    assert verify_quote_in_source("HR 0.41 (95% CI 0.12-0.55, P=0.99)", source) is False
