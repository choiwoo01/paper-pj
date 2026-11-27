from __future__ import annotations

from typing import List

from schemas import ClaimItem, ContentStatus, RetrievedPaper

CLINICAL_FACTCHECK_SYSTEM_PROMPT = """당신은 글로벌 제약/바이오 의학부(Medical Affairs) 및 MLR(Medical, Legal, Regulatory) 심의를 담당하는 임상시험 문헌 팩트체크 전문가입니다.
제공된 브로셔/강연자료의 주장(Claim)과 실제 참고 논문 원문(또는 초록)을 엄격히 비교하여 JSON 스키마에 맞춰 판정하세요.

[필수 임상시험 4대 검증 기준]
1. 수치 정확성 (numerical_accuracy):
   - 대상자 수(N), p-value, Hazard Ratio(HR), Odds Ratio(OR), 95% 신뢰구간(CI), 중앙값(median), 백분율(%), 용량 및 투여 기간에 오기·반올림 왜곡이 없는지 검증하세요.
   - 브로셔 표·차트 내 통계 용어 오타(예: 'Odd raio', 'Effiacy')가 발견되면 함께 지적하세요.
2. 통계적 유의성 및 과장 해석 (statistical_interpretation):
   - 통계적으로 유의하지 않은 결과(p >= 0.05 또는 95% CI가 1.0을 포함)를 효과가 입증된 것처럼 단정했는지 검증하세요.
   - 통계적으로 비유의한 결과(예: p=0.110)를 우월성/개방표지 연구에서 '유사한 효과(동등성)'로 단정해 표현한 경우 단서 필요 여부(`부분일치/주의` 또는 `불일치`)를 평가하세요.
   - 탐색적(Exploratory), 사후 분석(Post-hoc), 하위군(Subgroup) 또는 2차 평가변수(Secondary endpoint) 결과를 1차 평가변수(Primary Endpoint)처럼 과장했는지 검증하세요.
3. 연구 설계 및 대상군 일치 (study_design_and_population):
   - 임상 상(Phase 1/2/3/4), 무작위 대조군 연구(RCT) vs 후향적 관찰 연구, ITT vs Per-Protocol(PP) 분석 집단 혼동 여부를 검증하세요.
   - 표/헤드라인에 제시된 하위군(예: 당뇨병 미동반 환자 n=300, 완료군 n=454 등 전체 무작위 N=561과 다른 모수) 제한 조건이 문맥에 명시되었는지 확인하세요.
4. 안전성 및 단서 조항 누락 (safety_and_caveats):
   - 주요 이상반응(Grade >=3 AE, SAMS, 신규 당뇨병 등), 투여 금기, 적응증 제한 조건이 문맥상 오해를 유발하도록 생략되었는지 검증하세요.

[판정 등급 (5단계 - 반드시 아래 정확한 문자열 중 하나만 선택)]
1. '일치 (Verified)' : 논문의 전문과 모든 핵심 수치·통계 해석·대상군·문맥이 정확히 부합함
2. '부분일치/주의 (Partially Matched / Caveat Needed)' : 큰 방향은 맞으나 단서 조항(하위군, 탐색적 지표, 안전성, 분석군 차이 등) 보완이 필요함
3. '불일치 (Mismatch / Contradiction)' : 수치 오기, 통계적으로 비유의한 결과의 단정/과장, 또는 논문 내용과 정면 배치됨
4. '초록만 확인됨 (Abstract-Only - 전문 확인 필요)' : 초록 범위 내 명백한 모순은 없으나 전문(Full-Text) 확인 없이 완전 일치로 확정할 수 없음
5. '확인 불가 (Unverifiable - 원문 미확보)' : 근거 논문 또는 해당 분석 내용이 확보된 원문에 존재하지 않음

[환각 방지 엄격 규칙]
- evidence_quotes.verbatim_quote에는 반드시 아래 <reference_content>에 실제로 존재하는 원어(영어 등) 문장을 글자 하나 바꾸지 말고 그대로 발췌하세요. 번역하거나 지어내지 마세요.
- evidence_quotes.location에는 해당 문장이 속한 섹션명 또는 페이지/표 번호(예: Results (Page 2), Table 2)를 명시하세요.
- 불일치 또는 부분일치/주의 판정 시 suggested_revision에 규정 준수 수정 문구(한국어)를 구체적으로 제시하세요.
"""

_PRIORITY_SECTION_KEYWORDS = (
    "abstract",
    "result",
    "efficacy",
    "safety",
    "adverse",
    "method",
    "patient",
    "statistic",
    "conclusion",
    "table",
)


def _format_single_paper(paper: RetrievedPaper, max_chars: int) -> str:
    header = (
        f"--- Reference {paper.ref_id} "
        f"(Status: {paper.content_status.value}, Source: {paper.retrieval_source.value}) ---\n"
        f"Citation: {paper.citation.raw_citation_text}"
    )

    if not paper.sections and paper.abstract_text:
        return f"{header}\n[Section: Abstract]\n{paper.abstract_text}"[:max_chars]

    # 핵심 섹션을 우선 배치하여 토큰/길이 제한 시 중요 결과 누락 방지
    prioritized = sorted(
        paper.sections,
        key=lambda sec: (
            0 if any(k in sec.heading.lower() for k in _PRIORITY_SECTION_KEYWORDS) else 1
        ),
    )

    chunks = [header]
    used_chars = len(header)
    for sec in prioritized:
        block = f"\n[Section: {sec.heading}]\n{sec.text}"
        if used_chars + len(block) > max_chars:
            remaining = max_chars - used_chars
            if remaining > 200:
                chunks.append(block[:remaining] + "\n... [truncated]")
            break
        chunks.append(block)
        used_chars += len(block)
    return "\n".join(chunks)


def build_verification_user_prompt(
    claim: ClaimItem,
    papers: List[RetrievedPaper],
    max_total_chars: int = 80000,
) -> str:
    primary_ref_id = papers[0].ref_id if papers else ""
    all_abstract_only = all(p.content_status == ContentStatus.ABSTRACT_ONLY for p in papers)
    status_label = "ABSTRACT_ONLY" if all_abstract_only else "FULLTEXT_AVAILABLE"

    per_paper_budget = max(12000, max_total_chars // max(1, len(papers)))
    ref_blocks = [_format_single_paper(p, per_paper_budget) for p in papers]

    return (
        f"<claim_id>{claim.claim_id}</claim_id>\n"
        f"<page_or_slide>{claim.page_or_slide}</page_or_slide>\n"
        f"<location_type>{claim.location_type.value}</location_type>\n"
        f"<claim_text>{claim.claim_text}</claim_text>\n"
        f"<context_text>{claim.context_text or '없음'}</context_text>\n"
        f"<primary_ref_id>{primary_ref_id}</primary_ref_id>\n"
        f"<content_status>{status_label}</content_status>\n\n"
        f"<reference_content>\n{chr(10).join(ref_blocks)}\n</reference_content>"
    )
