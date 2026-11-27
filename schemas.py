from __future__ import annotations

from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field


# ============================================================================
# 1단계: 문서 파싱 및 주장-인용 매핑 스키마
# ============================================================================


class SourceLocationType(str, Enum):
    BODY = "body"
    TABLE = "table"
    FOOTNOTE = "footnote"
    SLIDE_NOTE = "slide_note"


class PageOrSlideContent(BaseModel):
    """단일 페이지(PDF/DOCX) 또는 슬라이드(PPTX)에서 추출된 원시 구조화 텍스트"""

    page_or_slide: int = Field(description="1-based 페이지 또는 슬라이드 번호")
    body_blocks: List[str] = Field(default_factory=list, description="본문 텍스트 블록")
    tables: List[str] = Field(default_factory=list, description="마크다운 표 문자열 목록")
    footnotes: List[str] = Field(default_factory=list, description="하단 각주 텍스트 목록")
    slide_notes: Optional[str] = Field(default=None, description="발표자 노트(PPTX 전용)")
    detected_citations: List[str] = Field(
        default_factory=list,
        description="상단 배너·각주·참고문헌 영역에서 직접 감지된 원문 서지정보 목록",
    )


class ParsedDocument(BaseModel):
    """파서 모듈의 표준 출력 모델"""

    source_file: str
    file_type: str
    total_pages_or_slides: int
    pages: List[PageOrSlideContent] = Field(default_factory=list)


class NormalizedCitation(BaseModel):
    """외부 학술 DB 검색 시 단독 전달되는 정규화 서지정보 (브로셔 본문 유출 방지)"""

    ref_id: str = Field(description="문서 내 고유 참고문헌 식별자 (예: ref_01)")
    raw_citation_text: str = Field(description="문서 내 원본 참고문헌 표기 문자열")
    title: Optional[str] = Field(default=None, description="논문 제목")
    first_author: Optional[str] = Field(default=None, description="제1저자 성(Surname) 또는 전체 이름")
    journal: Optional[str] = Field(default=None, description="저널명")
    year: Optional[int] = Field(default=None, description="출판연도")
    volume: Optional[str] = Field(default=None, description="권(Volume)")
    pages: Optional[str] = Field(default=None, description="페이지 범위 (예: 400-408)")
    doi: Optional[str] = Field(default=None, description="DOI 식별자")
    pmid: Optional[str] = Field(default=None, description="PubMed ID")
    pmcid: Optional[str] = Field(default=None, description="PubMed Central ID (예: PMC1234567)")


class ClaimItem(BaseModel):
    """검증 대상 개별 임상 주장"""

    claim_id: str = Field(description="주장 고유 ID (예: claim_p03_01)")
    page_or_slide: int = Field(description="원본 페이지 또는 슬라이드 번호 (1-based)")
    location_type: SourceLocationType = Field(default=SourceLocationType.BODY)
    claim_text: str = Field(description="브로셔/강연자료 내 검증 대상 원문 문구")
    context_text: Optional[str] = Field(default=None, description="문맥 파악용 전후 문장 또는 표 헤더")
    citation_markers: List[str] = Field(
        default_factory=list,
        description="원문 인용 표기 (예: ['[1]', '^[1,2]', '(Smith et al., 2023)'])",
    )
    reference_ids: List[str] = Field(
        default_factory=list,
        description="매핑된 NormalizedCitation.ref_id 목록",
    )
    duplicate_pages: List[int] = Field(
        default_factory=list,
        description="동일 주장 문구가 반복 등장한 페이지/슬라이드 번호 목록",
    )


class ExtractionResult(BaseModel):
    """1단계 산출물 JSON 스키마"""

    source_file: str
    file_hash: str
    total_pages_or_slides: int
    claims: List[ClaimItem] = Field(default_factory=list)
    references: List[NormalizedCitation] = Field(default_factory=list)


# ============================================================================
# 2~3단계: 서지정보 정규화, 논문 원문 확보 및 캐싱 스키마
# ============================================================================


class ContentStatus(str, Enum):
    FULLTEXT_AVAILABLE = "FULLTEXT_AVAILABLE"
    ABSTRACT_ONLY = "ABSTRACT_ONLY"
    MISSING_FULLTEXT = "MISSING_FULLTEXT"


class RetrievalSource(str, Enum):
    LOCAL_PDF = "Local PDF"
    PMC_FULLTEXT = "PMC Full-Text"
    EUROPE_PMC_FULLTEXT = "Europe PMC Full-Text"
    UNPAYWALL_PDF = "Unpaywall OA PDF"
    OPENALEX_PDF = "OpenAlex OA PDF"
    PUBMED_ABSTRACT = "PubMed Abstract"
    GOOGLE_SCHOLAR = "Google Scholar"
    FAILED = "Failed"


class PaperSection(BaseModel):
    """논문 내 섹션 또는 페이지 단위 텍스트"""

    heading: str = Field(description="섹션명 또는 페이지 식별자 (예: 'Results (Page 4)')")
    page_number: Optional[int] = None
    text: str


class RetrievedPaper(BaseModel):
    """2~3단계 논문 확보 및 캐싱 스키마"""

    ref_id: str
    citation: NormalizedCitation
    content_status: ContentStatus
    retrieval_source: RetrievalSource
    local_or_cached_path: Optional[str] = None
    abstract_text: Optional[str] = None
    sections: List[PaperSection] = Field(default_factory=list)
    match_confidence: float = Field(default=0.0, description="서지 매칭 신뢰도 (0.0~1.0)")
    retrieval_notes: List[str] = Field(default_factory=list, description="폴백 시도 및 실패 사유 이력")


# ============================================================================
# 4단계: 임상시험 특화 팩트체크 검증 스키마
# ============================================================================


class VerdictLevel(str, Enum):
    VERIFIED = "일치 (Verified)"
    PARTIALLY_MATCHED = "부분일치/주의 (Partially Matched / Caveat Needed)"
    MISMATCH = "불일치 (Mismatch / Contradiction)"
    ABSTRACT_ONLY = "초록만 확인됨 (Abstract-Only - 전문 확인 필요)"
    UNVERIFIABLE = "확인 불가 (Unverifiable - 원문 미확보)"


class EvidenceQuote(BaseModel):
    ref_id: str
    verbatim_quote: str = Field(description="논문 원문에서 글자 그대로 발췌한 인용문")
    location: str = Field(description="논문 내 섹션/페이지/표 위치 (예: Results, Page 4, Table 2)")
    quote_verified_in_source: bool = Field(
        default=False,
        description="파이썬 후처리 로직이 실제 논문 텍스트 내 존재 여부를 교차 확인한 플래그",
    )
    quote_relevant_to_claim: bool = Field(
        default=True,
        description="발췌 인용구가 주장의 핵심 수치/임상 지표와 직접 관련 있는지 여부",
    )


class ClinicalDimensionEvaluation(BaseModel):
    numerical_accuracy: str = Field(
        description="N수, p-value, HR/OR, 95% CI, 중앙값, 백분율, 용량·투여기간 일치 여부 평가"
    )
    statistical_interpretation: str = Field(
        description="비유의적 결과 단정, 탐색적/하위군 결과의 1차 평가변수 과장 여부 평가"
    )
    study_design_and_population: str = Field(
        description="임상 상(Phase), RCT vs 관찰연구, ITT vs PP 집단 혼동 여부 평가"
    )
    safety_and_caveats: str = Field(
        description="주요 이상반응 및 적용 제한 단서 조항의 왜곡·누락 여부 평가"
    )


class ClaimVerificationResult(BaseModel):
    """4단계 임상 팩트체크 판정 스키마"""

    claim_id: str
    verdict: VerdictLevel
    severity_rank: int = Field(
        description="우선 검토 정렬용 심각도 (1: 불일치, 2: 부분일치/주의, 3: 초록만 확인, 4: 확인불가, 5: 일치)"
    )
    issue_categories: List[str] = Field(default_factory=list)
    dimensions: ClinicalDimensionEvaluation
    rationale: str = Field(description="판정 상세 근거 설명 (한국어)")
    evidence_quotes: List[EvidenceQuote] = Field(default_factory=list)
    suggested_revision: Optional[str] = Field(
        default=None,
        description="불일치 또는 주의 판정 시 규정 준수 수정 제안 문구",
    )


# ============================================================================
# LLM Structured Output 전용 평탄화(Vertex AI 호환) 스키마
# (dict, complex Union 등 Vertex AI JSON Schema 제한 회피)
# ============================================================================


class LLMExtractedClaim(BaseModel):
    claim_text: str = Field(description="검증 대상 개별 임상 주장 원문 문장")
    location_type: str = Field(description="body | table | slide_note 중 하나")
    context_text: Optional[str] = Field(default=None, description="앞뒤 문맥 또는 표 헤더")
    citation_markers: List[str] = Field(default_factory=list, description="해당 주장에 연결된 인용 표기 목록")


class LLMPageClaimsResponse(BaseModel):
    claims: List[LLMExtractedClaim] = Field(default_factory=list)


class LLMCitationParseResponse(BaseModel):
    title: Optional[str] = None
    first_author: Optional[str] = None
    journal: Optional[str] = None
    year: Optional[int] = None
    volume: Optional[str] = None
    pages: Optional[str] = None
    doi: Optional[str] = None
    pmid: Optional[str] = None
    pmcid: Optional[str] = None


class LLMVisionPageParseResponse(BaseModel):
    """스캔/통이미지 PDF 페이지의 멀티모달 시각 추출 응답 스키마"""

    body_blocks: List[str] = Field(
        default_factory=list,
        description="헤드라인, 연구설계/목적/결과, 그리고 차트/그래프 내 수치([Chart: 제목] 형식)를 원문 그대로 추출한 블록 목록",
    )
    tables: List[str] = Field(
        default_factory=list,
        description="페이지 내 모든 데이터 표를 GitHub Flavored Markdown 표(| col | ... |) 형식으로 추출한 목록",
    )
    footnotes: List[str] = Field(
        default_factory=list,
        description="표 하단이나 페이지 하단의 단서 조항·약어 설명·각주 목록 (예: '[a] Evaluated in patients without diabetes...')",
    )
    detected_citations: List[str] = Field(
        default_factory=list,
        description="페이지 상단 배너, 연구 부제, 하단 참고문헌 등에 표기된 서지정보 전체 문자열 목록",
    )


class LLMEvidenceQuote(BaseModel):
    ref_id: str = Field(description="인용한 참고문헌 ID (예: ref_01)")
    verbatim_quote: str = Field(description="논문 원문에서 글자 수정 없이 그대로 발췌한 영어/원어 문장")
    location: str = Field(description="논문 내 위치 (예: Results, Page 2)")


class LLMClaimVerificationResponse(BaseModel):
    verdict: str = Field(
        description=(
            "다음 5개 값 중 하나를 정확히 선택: "
            "'일치 (Verified)', "
            "'부분일치/주의 (Partially Matched / Caveat Needed)', "
            "'불일치 (Mismatch / Contradiction)', "
            "'초록만 확인됨 (Abstract-Only - 전문 확인 필요)', "
            "'확인 불가 (Unverifiable - 원문 미확보)'"
        )
    )
    issue_categories: List[str] = Field(
        default_factory=list,
        description="감지된 문제 유형 (예: ['수치 오기', '통계 과장', '연구설계 혼동', '안전성 누락'])",
    )
    numerical_accuracy: str = Field(description="수치 정확성 평가 (한국어)")
    statistical_interpretation: str = Field(description="통계적 유의성 및 과장 해석 평가 (한국어)")
    study_design_and_population: str = Field(description="연구 설계 및 분석군 일치 여부 평가 (한국어)")
    safety_and_caveats: str = Field(description="안전성 정보 및 단서 조항 누락 여부 평가 (한국어)")
    rationale: str = Field(description="종합 판정 근거 (한국어)")
    evidence_quotes: List[LLMEvidenceQuote] = Field(default_factory=list)
    suggested_revision: Optional[str] = Field(default=None, description="문제가 있는 경우 수정 제안 문구 (한국어)")
