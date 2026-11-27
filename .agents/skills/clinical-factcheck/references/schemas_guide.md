# JSON Schema Reference for Antigravity IDE Mode

## 1. `<JOB_DIR>/step1_claims.json` (`ExtractionResult`)

```json
{
  "source_file": "C:\\...\\input\\brochure.pdf",
  "file_hash": "<step0_inspect.json의 file_hash>",
  "total_pages_or_slides": 2,
  "claims": [
    {
      "claim_id": "claim_p01_01",
      "page_or_slide": 1,
      "location_type": "body",
      "claim_text": "브로셔 원문 주장 또는 [Chart: 제목] 차트 수치 또는 표 행 텍스트",
      "context_text": "앞뒤 문맥, 표 헤더 또는 [표/페이지 각주 단서] ...",
      "citation_markers": ["^[1]"],
      "reference_ids": ["ref_01"]
    }
  ],
  "references": [
    {
      "ref_id": "ref_01",
      "raw_citation_text": "원본 서지 문자열 전체",
      "title": "논문 제목 (선택)",
      "first_author": "제1저자 성씨 (예: Cha)",
      "journal": "저널명 (예: J Intern Med)",
      "year": 2025,
      "volume": "297",
      "pages": "400-408",
      "doi": null,
      "pmid": null,
      "pmcid": null
    }
  ]
}
```
- `location_type` 허용 값: `"body"`, `"table"`, `"footnote"`, `"slide_note"`

## 2. `<JOB_DIR>/step4_raw_verifications.json` (`Dict[str, LLMClaimVerificationResponse]`)

`AUTO_UNVERIFIABLE` 상태인 주장은 `finalize-report`가 자동 처리하며, `READY_FOR_IDE_VERIFICATION`인 모든 `claim_id`에 대해 아래 형식으로 작성합니다.

```json
{
  "claim_p01_01": {
    "verdict": "초록만 확인됨 (Abstract-Only - 전문 확인 필요)",
    "issue_categories": ["전문 확인 필요"],
    "numerical_accuracy": "수치 정확성 평가 (한국어)",
    "statistical_interpretation": "통계적 유의성 및 과장 해석 평가 (한국어)",
    "study_design_and_population": "연구 설계 및 분석군 일치 여부 평가 (한국어)",
    "safety_and_caveats": "안전성 정보 및 단서 조항 누락 여부 평가 (한국어)",
    "rationale": "종합 판정 근거 (한국어)",
    "evidence_quotes": [
      {
        "ref_id": "ref_01",
        "verbatim_quote": "Exact substring copied verbatim from step2_3_papers.json without changing a single character.",
        "location": "PubMed Abstract - RESULTS"
      }
    ],
    "suggested_revision": "문제가 있거나 주의가 필요한 경우 규정 준수 수정 권고 문구 (없으면 null)"
  }
}
```
