from __future__ import annotations

import logging
import re
from collections import Counter
from typing import Dict, List, Optional, Set, Tuple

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

_NUMBER_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?")
_COMPARATOR_PAIR_RE = re.compile(r"(<=|>=|<|>|=)\s*(\d+(?:\.\d+)?)")
_SUBSTANTIVE_CAVEAT_CUES = (
    "오타",
    "표기 오류",
    "과장",
    "모수",
    "분모",
    "단서",
    "해석 주의",
    "수치 오기",
    "연구설계 혼동",
    "안전성 누락",
)
_GENERIC_CLINICAL_TERMS = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "were",
    "was",
    "are",
    "between",
    "among",
    "compared",
    "versus",
    "than",
    "after",
    "before",
    "over",
    "into",
    "patients",
    "patient",
    "group",
    "groups",
    "study",
    "trial",
    "rate",
    "levels",
    "level",
    "therapy",
    "treatment",
    "high",
    "low",
    "dose",
    "mean",
    "median",
    "total",
    "effect",
    "effects",
    "risk",
    "months",
    "weeks",
    "years",
    "month",
    "week",
    "year",
    "chart",
    "table",
    "objective",
    "outcomes",
    "design",
    "intensity",
    "statin",
    "monotherapy",
    "combination",
    "placebo",
    "control",
    "standard",
}


def _normalize_quote_text(text: str) -> str:
    normalized = (
        text.replace("–", "-")
        .replace("−", "-")
        .replace("—", "-")
        .replace("≤", "<=")
        .replace("≥", ">=")
    )
    # 1,240 -> 1240 (천 단위 콤마 정규화)
    normalized = re.sub(r"(?<=\d),(?=\d{3}\b)", "", normalized)
    # .005 -> 0.005 (선행 0 생략 소수점 정규화)
    normalized = re.sub(r"(?:(?<=^)|(?<=[\s(=<>]))\.(\d+)", r"0.\1", normalized)
    normalized = " ".join(normalized.lower().split())
    return normalized


def _extract_numeric_tokens(normalized_text: str) -> Counter[str]:
    return Counter(_NUMBER_TOKEN_RE.findall(normalized_text))


def _extract_comparator_pairs(normalized_text: str) -> Counter[Tuple[str, str]]:
    return Counter(_COMPARATOR_PAIR_RE.findall(normalized_text))


def verify_quote_in_source(quote: str, source_text: str) -> bool:
    """
    LLM이 반환한 verbatim_quote가 실제 논문 원문 텍스트에 실존하는지 교차 검증합니다.
    - 1차: 대시·부등호·천 단위 콤마 정규화 후 정확 부분 문자열 매칭
    - 2차: partial_ratio >= 88.0 인 경우, 매칭 구간 내 숫자·부등호 토큰 100% 정확 일치 검증
    """
    norm_q = _normalize_quote_text(quote)
    norm_s = _normalize_quote_text(source_text)
    if not norm_q or not norm_s:
        return False
    if norm_q in norm_s:
        return True
    if len(norm_q) < 12:
        return False

    alignment = fuzz.partial_ratio_alignment(norm_q, norm_s)
    if alignment is None or alignment.score < 88.0:
        return False

    left_pad = alignment.src_start + 4
    right_pad = (len(norm_q) - alignment.src_end) + 4
    win_start = max(0, alignment.dest_start - left_pad)
    win_end = min(len(norm_s), alignment.dest_end + right_pad)
    while win_start > 0 and (norm_s[win_start - 1].isdigit() or norm_s[win_start - 1] == "."):
        win_start -= 1
    while win_end < len(norm_s) and (norm_s[win_end].isdigit() or norm_s[win_end] == "."):
        win_end += 1
    matched_window = norm_s[win_start:win_end]

    # 임상 수치 환각(예: HR 0.72 vs 0.78, p=0.04 vs 0.06, 10 mg vs 20 mg) 원천 차단
    q_nums = _extract_numeric_tokens(norm_q)
    w_nums = _extract_numeric_tokens(matched_window)
    if any(w_nums[tok] < cnt for tok, cnt in q_nums.items()):
        return False

    # 부등호 방향 변조(예: p < 0.05 vs p > 0.05) 차단
    q_ops = _extract_comparator_pairs(norm_q)
    w_ops = _extract_comparator_pairs(matched_window)
    if any(w_ops[pair] < cnt for pair, cnt in q_ops.items()):
        return False

    return True


def check_quote_claim_relevance(
    claim_text: str,
    verbatim_quote: str,
    issue_categories: List[str],
) -> bool:
    """
    인용 발췌문이 원문에 존재하더라도 주장과 무관한 방법론(METHOD) 문장만
    기계적으로 붙인 경우를 식별합니다.
    """
    norm_claim = _normalize_quote_text(claim_text)
    norm_quote = _normalize_quote_text(verbatim_quote)
    if not norm_claim or not norm_quote:
        return False

    claim_nums: Set[str] = set(_NUMBER_TOKEN_RE.findall(norm_claim))
    quote_nums: Set[str] = set(_NUMBER_TOKEN_RE.findall(norm_quote))
    claim_terms: Set[str] = {
        tok
        for tok in re.findall(r"[a-z]{4,}", norm_claim)
        if tok not in _GENERIC_CLINICAL_TERMS
    }
    quote_terms: Set[str] = {
        tok
        for tok in re.findall(r"[a-z]{4,}", norm_quote)
        if tok not in _GENERIC_CLINICAL_TERMS
    }

    has_missing_tag = any(("미기재" in cat or "미포함" in cat) for cat in issue_categories)
    if has_missing_tag:
        if claim_nums and not (claim_nums & quote_nums):
            return False
        if not claim_nums and claim_terms and not (claim_terms & quote_terms):
            return False

    has_outcome_numbers = len(claim_nums) >= 2 or any("." in n for n in claim_nums)
    if has_outcome_numbers and not (claim_nums & quote_nums) and not (claim_terms & quote_terms):
        return False

    return True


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
    if paper.citation.title:
        parts.append(paper.citation.title)
    if paper.abstract_text:
        parts.append(paper.abstract_text)
    for sec in paper.sections:
        parts.append(sec.text)
    return "\n".join(parts)


def partition_claim_papers(
    claim: ClaimItem,
    papers_by_id: Dict[str, RetrievedPaper],
) -> Tuple[List[RetrievedPaper], List[str]]:
    """
    주장에 연결된 참고문헌을 '텍스트 확보 문헌'과 '미확보/누락 문헌 ID'로 분리합니다.
    다중 인용 주장 중 일부 문헌만 누락된 경우를 호출 측에서 인지할 수 있도록 합니다.
    """
    available_papers: List[RetrievedPaper] = []
    missing_ref_ids: List[str] = []
    for rid in claim.reference_ids:
        paper = papers_by_id.get(rid)
        if (
            paper is None
            or paper.content_status == ContentStatus.MISSING_FULLTEXT
            or not (paper.sections or paper.abstract_text)
        ):
            missing_ref_ids.append(rid)
        else:
            available_papers.append(paper)
    return available_papers, missing_ref_ids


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


def build_execution_error_result(
    claim: ClaimItem,
    exc: BaseException,
    logger: logging.Logger,
) -> ClaimVerificationResult:
    """단일 주장 검증 중 예기치 못한 오류 발생 시 전체 파이프라인 중단을 막기 위한 격리 결과"""
    logger.warning("[%s] 검증 실행 오류 (단건 격리): %s", claim.claim_id, exc)
    return ClaimVerificationResult(
        claim_id=claim.claim_id,
        verdict=VerdictLevel.UNVERIFIABLE,
        severity_rank=SEVERITY_MAP[VerdictLevel.UNVERIFIABLE],
        issue_categories=["검증 실행 오류"],
        dimensions=ClinicalDimensionEvaluation(
            numerical_accuracy="검증 중 오류 발생으로 재확인 필요",
            statistical_interpretation="검증 중 오류 발생으로 재확인 필요",
            study_design_and_population="검증 중 오류 발생으로 재확인 필요",
            safety_and_caveats="검증 중 오류 발생으로 재확인 필요",
        ),
        rationale=f"해당 주장 검증 중 일시적 오류가 발생해 자동 격리되었습니다: {exc}",
        evidence_quotes=[],
        suggested_revision=None,
    )


def apply_verification_guardrails(
    claim: ClaimItem,
    llm_resp: LLMClaimVerificationResponse,
    available_papers: List[RetrievedPaper],
    logger: logging.Logger,
    missing_ref_ids: Optional[List[str]] = None,
) -> ClaimVerificationResult:
    """
    LLM 또는 Antigravity 앱/IDE 에이전트가 생성한 1차 판정 결과에
    다중 인용 누수 차단, 초록 전용 격하, 원문 인용구 수치/문자 교차검증,
    허위 불일치 방어 및 판정 일관성 가드레일을 적용합니다.
    """
    verdict = _parse_verdict(llm_resp.verdict)
    rationale = llm_resp.rationale.strip()
    issue_categories = list(dict.fromkeys(llm_resp.issue_categories))
    missing_refs = list(missing_ref_ids or [])

    all_abstract_only = bool(available_papers) and all(
        p.content_status == ContentStatus.ABSTRACT_ONLY for p in available_papers
    )
    any_abstract_only = any(
        p.content_status == ContentStatus.ABSTRACT_ONLY for p in available_papers
    )

    # 가드레일 1: 다중 인용 일부 미확보/초록 전용 누수 차단 + 전량 초록 전용 시 '일치' 금지
    if verdict == VerdictLevel.VERIFIED:
        if missing_refs or (any_abstract_only and not all_abstract_only):
            verdict = VerdictLevel.PARTIALLY_MATCHED
            if "일부 참고문헌 미확보/초록 전용" not in issue_categories:
                issue_categories.append("일부 참고문헌 미확보/초록 전용")
            if any_abstract_only and "전문 확인 필요" not in issue_categories:
                issue_categories.append("전문 확인 필요")
            detail_parts = []
            if missing_refs:
                detail_parts.append(f"미확보 문헌: {', '.join(missing_refs)}")
            if any_abstract_only:
                detail_parts.append("초록 전용 문헌 포함")
            rationale = (
                f"[다중 인용 안전장치] 연결된 일부 참고문헌이 원문 미확보 또는 초록 전용 상태"
                f"({'; '.join(detail_parts)})이므로 완전 일치(Verified)로 확정할 수 없습니다.\n"
                + rationale
            )
        elif all_abstract_only:
            verdict = VerdictLevel.ABSTRACT_ONLY
            rationale = (
                "[초록 전용 안전장치] 확보된 근거가 초록(Abstract)뿐이므로 초록 내 모순이 없더라도 "
                "완전 일치(Verified)로 확정할 수 없습니다. 전문(PDF/XML) 확보 후 하위군·안전성·방법론 세부 수치를 확인하세요.\n"
                + rationale
            )
            if "전문 확인 필요" not in issue_categories:
                issue_categories.append("전문 확인 필요")

    # 가드레일 2: 원문 인용 발췌문(Verbatim Quote) 실존 + 수치 정확 + 주장 관련성 교차검증
    combined_sources = {p.ref_id: _paper_full_text(p) for p in available_papers}
    all_source_text = "\n".join(combined_sources.values())

    verified_quotes: List[EvidenceQuote] = []
    any_unverified_quote = False
    for eq in llm_resp.evidence_quotes:
        target_text = combined_sources.get(eq.ref_id) or all_source_text
        is_real = verify_quote_in_source(eq.verbatim_quote, target_text)
        if not is_real:
            any_unverified_quote = True
        is_relevant = check_quote_claim_relevance(
            claim_text=claim.claim_text,
            verbatim_quote=eq.verbatim_quote,
            issue_categories=issue_categories,
        )
        verified_quotes.append(
            EvidenceQuote(
                ref_id=eq.ref_id,
                verbatim_quote=eq.verbatim_quote,
                location=eq.location,
                quote_verified_in_source=is_real,
                quote_relevant_to_claim=is_relevant,
            )
        )

    if any_unverified_quote:
        rationale += "\n[주의: 일부 인용 발췌문이 원문 텍스트(수치·부등호 포함)와 100% 일치하지 않아 원문 직접 확인이 권장됩니다.]"

    # 가드레일 3 (제로트러스트): 근거 인용구 누락/불일치 시 VERIFIED 및 허위 MISMATCH 강등
    if verdict == VerdictLevel.VERIFIED and (not verified_quotes or any_unverified_quote):
        verdict = VerdictLevel.PARTIALLY_MATCHED
        tag = "인용구 원문 대조 미확인" if any_unverified_quote else "근거 인용구 누락"
        if tag not in issue_categories:
            issue_categories.append(tag)
        rationale = (
            f"[제로트러스트 가드레일] {tag}으로 인해 '일치(Verified)' 등급을 자동 하향 조정했습니다. "
            "원문 내 정확한 문장을 직접 확인하세요.\n" + rationale
        )
    elif verdict == VerdictLevel.MISMATCH and any_unverified_quote:
        verdict = VerdictLevel.PARTIALLY_MATCHED
        if "불일치 근거 인용구 미확인" not in issue_categories:
            issue_categories.append("불일치 근거 인용구 미확인")
        rationale = (
            "[제로트러스트 가드레일] 불일치 판정의 근거 인용구가 원문 대조(수치·부등호 포함)에 "
            "실패하여 '부분일치/주의'로 조정했습니다. 원문을 직접 확인하세요.\n" + rationale
        )

    # 가드레일 4 (판정 일관성): 오타/모수/해석 주의나 수정 권고안이 있으면 ABSTRACT_ONLY 대신 부분일치/주의
    has_substantive_issue = any(
        any(cue in cat for cue in _SUBSTANTIVE_CAVEAT_CUES)
        for cat in issue_categories
    )
    has_revision = bool(llm_resp.suggested_revision and llm_resp.suggested_revision.strip())
    if verdict == VerdictLevel.ABSTRACT_ONLY and (has_substantive_issue or has_revision):
        verdict = VerdictLevel.PARTIALLY_MATCHED
        rationale = (
            "[일관성 보정] 오타·모수·해석 주의 또는 수정 권고 사항이 포함되어 있어 "
            "'부분일치/주의' 등급으로 상향 분류했습니다.\n" + rationale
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
    """4단계: 임상시험 특화 LLM 검증 + 다중 인용·초록 안전장치 + 수치·인용구 교차검증"""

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
            try:
                results.append(self.verify_claim(claim, papers_by_id))
            except Exception as exc:
                results.append(build_execution_error_result(claim, exc, self.logger))
        return results

    def verify_claim(
        self,
        claim: ClaimItem,
        papers_by_id: Dict[str, RetrievedPaper],
    ) -> ClaimVerificationResult:
        available_papers, missing_ref_ids = partition_claim_papers(claim, papers_by_id)

        if not available_papers:
            return build_unverifiable_result(claim, self.logger)

        user_prompt = build_verification_user_prompt(
            claim,
            available_papers,
            missing_ref_ids=missing_ref_ids,
        )
        llm_resp = self.llm_client.generate_structured(
            system_prompt=CLINICAL_FACTCHECK_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_schema=LLMClaimVerificationResponse,
        )
        return apply_verification_guardrails(
            claim,
            llm_resp,
            available_papers,
            self.logger,
            missing_ref_ids=missing_ref_ids,
        )
