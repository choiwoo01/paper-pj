from __future__ import annotations

import logging
import re
from typing import Dict, List

from rapidfuzz import fuzz

from schemas import (
    ClaimItem,
    ClaimVerificationResult,
    ClinicalDimensionEvaluation,
    ContentStatus,
    EvidenceQuote,
    LLMClaimVerificationResponse,
    RetrievedPaper,
    VerdictLevel,
)
from utils.llm_client import BaseLLMClient
from verifier.prompts import (
    CLINICAL_FACTCHECK_SYSTEM_PROMPT,
    build_verification_user_prompt,
)

SEVERITY_MAP: Dict[VerdictLevel, int] = {
    VerdictLevel.MISMATCH: 1,
    VerdictLevel.PARTIALLY_MATCHED: 2,
    VerdictLevel.ABSTRACT_ONLY: 3,
    VerdictLevel.UNVERIFIABLE: 4,
    VerdictLevel.VERIFIED: 5,
}


def _normalize_quote_text(text: str) -> str:
    normalized = text.replace("–", "-").replace("−", "-").replace("—", "-")
    normalized = " ".join(normalized.lower().split())
    return normalized


def verify_quote_in_source(quote: str, source_text: str) -> bool:
    """
    LLM이 반환한 verbatim_quote가 실제 논문 원문 텍스트에 실존하는지
    정규화 부분 문자열 및 퍼지 정렬(rapidfuzz)로 교차 검증합니다.
    """
    norm_q = _normalize_quote_text(quote)
    norm_s = _normalize_quote_text(source_text)
    if not norm_q or not norm_s:
        return False
    if norm_q in norm_s:
        return True
    if len(norm_q) < 12:
        return False
    return fuzz.partial_ratio(norm_q, norm_s) >= 88.0


def _parse_verdict(raw_verdict: str) -> VerdictLevel:
    cleaned = raw_verdict.strip()
    for level in VerdictLevel:
        if cleaned == level.value:
            return level

    low = cleaned.lower()
    if "불일치" in low or "mismatch" in low or "contradiction" in low:
        return VerdictLevel.MISMATCH
    if "부분일치" in low or "partially" in low or "caveat" in low:
        return VerdictLevel.PARTIALLY_MATCHED
    if "초록" in low or "abstract" in low:
        return VerdictLevel.ABSTRACT_ONLY
    if "확인 불가" in low or "unverifiable" in low:
        return VerdictLevel.UNVERIFIABLE
    if "일치" in low or "verified" in low:
        return VerdictLevel.VERIFIED
    return VerdictLevel.PARTIALLY_MATCHED


def _paper_full_text(paper: RetrievedPaper) -> str:
    parts: List[str] = []
    if paper.abstract_text:
        parts.append(paper.abstract_text)
    for sec in paper.sections:
        parts.append(sec.text)
    return "\n".join(parts)


def build_unverifiable_result(
    claim: ClaimItem,
    logger: logging.Logger,
) -> ClaimVerificationResult:
    """원문·초록 미확보 또는 참고문헌 미연결 주장용 '확인 불가' 결과 생성"""
    if not claim.reference_ids:
        reason = "본문 주장에 매핑된 참고문헌 번호/서지정보를 찾을 수 없어 원문 검증이 불가합니다."
        categories = ["인용 누락"]
    else:
        missing_str = ", ".join(claim.reference_ids)
        reason = (
            f"연결된 참고문헌({missing_str})의 전문 및 초록을 확보하지 못했습니다 "
            f"(MISSING_FULLTEXT). 로컬 참고문헌 폴더에 PDF를 추가한 뒤 --resume으로 재검증하세요."
        )
        categories = ["원문 미확보"]

    logger.info("[%s] -> %s", claim.claim_id, VerdictLevel.UNVERIFIABLE.value)
    return ClaimVerificationResult(
        claim_id=claim.claim_id,
        verdict=VerdictLevel.UNVERIFIABLE,
        severity_rank=SEVERITY_MAP[VerdictLevel.UNVERIFIABLE],
        issue_categories=categories,
        dimensions=ClinicalDimensionEvaluation(
            numerical_accuracy="원문 미확보로 확인 불가",
            statistical_interpretation="원문 미확보로 확인 불가",
            study_design_and_population="원문 미확보로 확인 불가",
            safety_and_caveats="원문 미확보로 확인 불가",
        ),
        rationale=reason,
        evidence_quotes=[],
        suggested_revision=None,
    )


def apply_verification_guardrails(
    claim: ClaimItem,
    llm_resp: LLMClaimVerificationResponse,
    available_papers: List[RetrievedPaper],
    logger: logging.Logger,
) -> ClaimVerificationResult:
    """
    LLM 또는 Antigravity IDE 에이전트가 생성한 1차 판정 결과(LLMClaimVerificationResponse)에
    초록 전용 격하, 원문 인용구 실존 교차검증, 제로트러스트 강등 가드레일을 적용합니다.
    """
    verdict = _parse_verdict(llm_resp.verdict)
    rationale = llm_resp.rationale.strip()
    issue_categories = list(dict.fromkeys(llm_resp.issue_categories))

    # 가드레일 1: ABSTRACT_ONLY 논문에 대해서는 완전 '일치' 판정을 금지하고 초록 확인 등급으로 격하
    all_abstract_only = all(
        p.content_status == ContentStatus.ABSTRACT_ONLY for p in available_papers
    )
    if all_abstract_only and verdict == VerdictLevel.VERIFIED:
        verdict = VerdictLevel.ABSTRACT_ONLY
        rationale = (
            "[초록 전용 안전장치] 확보된 근거가 초록(Abstract)뿐이므로 초록 내 모순이 없더라도 "
            "완전 일치(Verified)로 확정할 수 없습니다. 전문(PDF/XML) 확보 후 하위군·안전성·방법론 세부 수치를 확인하세요.\n"
            + rationale
        )
        if "전문 확인 필요" not in issue_categories:
            issue_categories.append("전문 확인 필요")

    # 가드레일 2: 원문 인용 발췌문(Verbatim Quote) 실존 교차검증
    combined_sources = {p.ref_id: _paper_full_text(p) for p in available_papers}
    all_source_text = "\n".join(combined_sources.values())

    verified_quotes: List[EvidenceQuote] = []
    any_unverified_quote = False
    for eq in llm_resp.evidence_quotes:
        target_text = combined_sources.get(eq.ref_id) or all_source_text
        is_real = verify_quote_in_source(eq.verbatim_quote, target_text)
        if not is_real:
            any_unverified_quote = True
        verified_quotes.append(
            EvidenceQuote(
                ref_id=eq.ref_id,
                verbatim_quote=eq.verbatim_quote,
                location=eq.location,
                quote_verified_in_source=is_real,
            )
        )

    if any_unverified_quote:
        rationale += "\n[주의: 일부 인용 발췌문이 원문 텍스트와 100% 일치하지 않아 원문 직접 확인이 권장됩니다.]"

    # 가드레일 3 (제로트러스트): 근거 인용구가 없거나 원문 대조에 실패한 경우 '일치' 판정 원천 차단
    if verdict == VerdictLevel.VERIFIED and (not verified_quotes or any_unverified_quote):
        verdict = VerdictLevel.PARTIALLY_MATCHED
        tag = "인용구 원문 대조 미확인" if any_unverified_quote else "근거 인용구 누락"
        if tag not in issue_categories:
            issue_categories.append(tag)
        rationale = (
            f"[제로트러스트 가드레일] {tag}으로 인해 '일치(Verified)' 등급을 자동 하향 조정했습니다. "
            "원문 내 정확한 문장을 직접 확인하세요.\n" + rationale
        )

    logger.info("[%s] -> %s", claim.claim_id, verdict.value)
    return ClaimVerificationResult(
        claim_id=claim.claim_id,
        verdict=verdict,
        severity_rank=SEVERITY_MAP[verdict],
        issue_categories=issue_categories,
        dimensions=ClinicalDimensionEvaluation(
            numerical_accuracy=llm_resp.numerical_accuracy,
            statistical_interpretation=llm_resp.statistical_interpretation,
            study_design_and_population=llm_resp.study_design_and_population,
            safety_and_caveats=llm_resp.safety_and_caveats,
        ),
        rationale=rationale,
        evidence_quotes=verified_quotes,
        suggested_revision=llm_resp.suggested_revision,
    )


class VerificationEngine:
    """4단계: 임상시험 특화 LLM 검증 + 초록 안전장치 + 원문 인용구 실존 교차검증"""

    def __init__(self, llm_client: BaseLLMClient, logger: logging.Logger) -> None:
        self.llm_client = llm_client
        self.logger = logger

    def verify_all(
        self,
        claims: List[ClaimItem],
        papers_by_id: Dict[str, RetrievedPaper],
    ) -> List[ClaimVerificationResult]:
        results: List[ClaimVerificationResult] = []
        for claim in claims:
            results.append(self.verify_claim(claim, papers_by_id))
        return results

    def verify_claim(
        self,
        claim: ClaimItem,
        papers_by_id: Dict[str, RetrievedPaper],
    ) -> ClaimVerificationResult:
        mapped_papers = [papers_by_id[rid] for rid in claim.reference_ids if rid in papers_by_id]
        available_papers = [
            p
            for p in mapped_papers
            if p.content_status != ContentStatus.MISSING_FULLTEXT
            and (p.sections or p.abstract_text)
        ]

        if not available_papers:
            return build_unverifiable_result(claim, self.logger)

        user_prompt = build_verification_user_prompt(claim, available_papers)
        llm_resp = self.llm_client.generate_structured(
            system_prompt=CLINICAL_FACTCHECK_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_schema=LLMClaimVerificationResponse,
        )
        return apply_verification_guardrails(claim, llm_resp, available_papers, self.logger)
