from __future__ import annotations

from typing import List, Optional

from schemas import ClaimItem, ContentStatus, RetrievedPaper

CLINICAL_FACTCHECK_SYSTEM_PROMPT = """당신은 글로벌 제약/바이오 의학부(Medical Affairs) 및 MLR(Medical, Legal, Regulatory) 심의를 담당하는 임상시험 문헌 팩트체크 전문가입니다.
제공된 브로셔/강연자료의 주장(Claim)과 실제 참고 논문 원문(또는 초록·제목)을 엄격히 비교하여 JSON 스키마에 맞춰 판정하세요.

[필수 임상시험 4대 검증 기준]
1. 수치 정확성 (numerical_accuracy):
   - 대상자 수(N), p-value, Hazard Ratio(HR), Odds Ratio(OR), Relative Risk(RR), 95% 신뢰구간(CI), 중앙값(median), IQR, 백분율(%), 용량 및 투여 기간에 오기·반올림 왜곡이 없는지 검증하세요.
   - 브로셔 표·차트 내 통계/의학 용어 오타(예: 'Odd raio', 'Effiacy', 'Proportional of...' 등)가 발견되면 반드시 지적하세요.
2. 통계적 유의성 및 과장 해석 (statistical_interpretation):
   - 통계적으로 유의하지 않은 결과(p >= 0.05 또는 95% CI가 1.0을 포함)를 효과가 입증된 것처럼 단정했는지 검증하세요.
   - 비유의적 결과(예: p=0.110)를 비열등성/동등성 설계 검증 없이 '유사한 효과'로 단정해 표현한 경우 해석 주의(`부분일치/주의` 또는 `불일치`)를 평가하세요.
   - 탐색적(Exploratory), 사후 분석(Post-hoc), 하위군(Subgroup) 또는 2차 평가변수(Secondary endpoint) 결과를 1차 평가변수(Primary Endpoint)처럼 과장했는지 검증하세요.
3. 연구 설계 및 대상군 일치 (study_design_and_population):
   - 임상 상(Phase 1/2/3/4 — 논문 제목 포함), 무작위 대조군 연구(RCT) vs 후향적 관찰 연구, ITT vs Per-Protocol(PP) 분석 집단 혼동 여부를 검증하세요.
   - 표/헤드라인에 제시된 하위군(예: 특정 기저질환 유무 하위군, 유효성 평가 완료군 등 전체 무작위 배정 N과 다른 분모) 제한 조건이 문맥에 명시되었는지 확인하세요.
4. 안전성 및 단서 조항 누락 (safety_and_caveats):
   - 주요 이상반응(Grade >=3 AE, irAE, SAMS, 주요 장기 독성 등), 투여 금기, 적응증 제한 조건이 문맥상 오해를 유발하도록 생략되었는지 검증하세요.

[판정 등급 (5단계 - 반드시 아래 정확한 문자열 중 하나만 선택)]
1. '일치 (Verified)' : 연결된 모든 논문의 전문과 핵심 수치·통계 해석·대상군·문맥이 정확히 부합함
2. '부분일치/주의 (Partially Matched / Caveat Needed)' : 큰 방향은 맞으나 오타 교정, 단서 조항(하위군, 탐색적 지표, 분모 차이, 안전성, 비열등성 해석 주의) 보완이 필요하거나 일부 참고문헌이 미확보·초록 전용임
3. '불일치 (Mismatch / Contradiction)' : 수치 오기, 통계적으로 비유의한 결과의 단정/과장, 또는 논문 내용과 정면 배치됨
4. '초록만 확인됨 (Abstract-Only - 전문 확인 필요)' : 오타나 단서 누락 없이 초록 범위 내 모순은 없으나 전문(Full-Text) 확인 없이 완전 일치로 확정할 수 없음
5. '확인 불가 (Unverifiable - 원문 미확보)' : 근거 논문 또는 해당 분석 내용이 확보된 원문에 존재하지 않음

[환각 방지 및 인용구 엄격 규칙]
- evidence_quotes.verbatim_quote에는 반드시 아래 <reference_content>에 실제로 존재하는 원어(영어 등) 문장(논문 제목 포함)을 글자 하나 바꾸지 말고 그대로 발췌하세요. 번역하거나 지어내지 마세요.
- **중요**: 초록/원문에 해당 주장의 임상 지표·수치가 전혀 언급되지 않은 경우에는 무관한 방법론(METHOD) 문장을 억지로 채우지 말고 `evidence_quotes`를 빈 배열 `[]`로 두고 `issue_categories`에 `"초록 미기재 항목"`을 명시하세요.
- 오타, 표 분모 불일치, 비열등성 해석 주의 등 수정·주의 사항이 확인되면 원문이 `ABSTRACT_ONLY` 상태여도 반드시 `'부분일치/주의 (Partially Matched / Caveat Needed)'`로 분류하고 `suggested_revision`에 규정 준수 수정 문구(한국어)를 제시하세요.
- evidence_quotes.location에는 해당 문장이 속한 섹션명 또는 페이지/표 번호(예: Title, Abstract - RESULTS, Results (Page 2), Table 2)를 명시하세요.
"""

_PRIORITY_SECTION_KEYWORDS = (
    "title",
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
    title_line = f"\nPaper Title: {paper.citation.title}" if paper.citation.title else ""
    header = (
        f"--- Reference {paper.ref_id} "
        f"(Status: {paper.content_status.value}, Source: {paper.retrieval_source.value}) ---"
        f"{title_line}\n"
        f"Citation: {paper.citation.raw_citation_text}"
    )

    chunks = [header]
    used_chars = len(header)
    if paper.citation.title:
        title_block = f"\n[Section: Title]\n{paper.citation.title}"
        if used_chars + len(title_block) <= max_chars:
            chunks.append(title_block)
            used_chars += len(title_block)

    if not paper.sections and paper.abstract_text:
        abs_block = f"\n[Section: Abstract]\n{paper.abstract_text}"
        return ("\n".join(chunks) + abs_block)[:max_chars]

    # 핵심 섹션을 우선 배치하여 토큰/길이 제한 시 중요 결과 누락 방지
    prioritized = sorted(
        paper.sections,
        key=lambda sec: (
            0 if any(k in sec.heading.lower() for k in _PRIORITY_SECTION_KEYWORDS) else 1
        ),
    )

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
    missing_ref_ids: Optional[List[str]] = None,
) -> str:
    primary_ref_id = papers[0].ref_id if papers else ""
    all_abstract_only = bool(papers) and all(
        p.content_status == ContentStatus.ABSTRACT_ONLY for p in papers
    )
    any_abstract_only = any(p.content_status == ContentStatus.ABSTRACT_ONLY for p in papers)
    missing_list = missing_ref_ids or []

    if missing_list or (any_abstract_only and not all_abstract_only):
        status_label = "PARTIAL_OR_MIXED_REFERENCES"
    elif all_abstract_only:
        status_label = "ABSTRACT_ONLY"
    else:
        status_label = "FULLTEXT_AVAILABLE"

    per_paper_budget = max(12000, max_total_chars // max(1, len(papers)))
    ref_blocks = [_format_single_paper(p, per_paper_budget) for p in papers]
    missing_str = ", ".join(missing_list) if missing_list else "없음"

    return (
        f"<claim_id>{claim.claim_id}</claim_id>\n"
        f"<page_or_slide>{claim.page_or_slide}</page_or_slide>\n"
        f"<location_type>{claim.location_type.value}</location_type>\n"
        f"<claim_text>{claim.claim_text}</claim_text>\n"
        f"<context_text>{claim.context_text or '없음'}</context_text>\n"
        f"<primary_ref_id>{primary_ref_id}</primary_ref_id>\n"
        f"<missing_ref_ids>{missing_str}</missing_ref_ids>\n"
        f"<content_status>{status_label}</content_status>\n\n"
        f"<reference_content>\n{chr(10).join(ref_blocks)}\n</reference_content>"
    )
