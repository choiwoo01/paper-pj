# 02. 아키텍처 및 5단계 파이프라인 설계

이 문서는 `clinical-fact-checker`의 전체 모듈 구조, **Antigravity Native 모드**와 **CLI API/SDK 모드**가 공존하는 이중 실행 아키텍처, 그리고 1~5단계 파이프라인의 내부 동작을 설명합니다.

---

## 1. 디렉토리 및 모듈 구조

```text
paper-pj/
├── main.py                      # Typer 기반 CLI 진입점 (--setup, --check-config, --input, --resume 등)
├── config.py                    # Pydantic BaseSettings (.env 우선순위 탐색, 플레이스홀더 필터, 이식성 경로 해석)
├── schemas.py                   # 단계별 데이터 계약 및 LLM Structured Output 평탄화 스키마
├── pipeline.py                  # 1~5단계 CLI 파이프라인 오케스트레이터, 단건 예외 격리 & 체크포인트 재개(--resume)
├── run.bat / run.sh             # Windows/macOS/Linux 자동 복구(.venv 자가 재생성) 및 드래그앤드롭 런처
├── GEMINI.md                    # Antigravity 워크스페이스 전역 규칙 (기본 모드, 데이터 격리, 제로트러스트)
├── .agents/skills/clinical-factcheck/
│   ├── SKILL.md                 # Antigravity 앱(2.0)/IDE 5단계 실행 절차 스킬
│   └── references/schemas_guide.md
├── parsers/                     # [1단계] 문서 포맷별 파싱 및 주장-인용 매핑
│   ├── base.py                  #   공통 추상 파서, 위첨자 정규화(단위 보호), 마크다운 표 변환
│   ├── pdf_parser.py            #   PyMuPDF + pdfplumber + 스캔/차트 Vision 하이브리드 파서
│   ├── pptx_parser.py           #   python-pptx 슬라이드·표·그룹도형·발표자노트 파서
│   ├── docx_parser.py           #   python-docx + word/footnotes.xml · word/endnotes.xml 파서
│   └── claim_extractor.py       #   참고문헌 통합 등록, 다질환 임상 신호 추출, 인용 매핑 및 중복 주장 병합
├── retrievers/                  # [2~3단계] 서지 정규화, 로컬 매칭 및 외부 학술 DB 수집
│   ├── citation_normalizer.py   #   DOI/PMID/PMCID/연도/권/페이지/제1저자(하이픈 이니셜 포함) 정규화
│   ├── local_matcher.py         #   --ref-dir PDF/XML 인덱싱(cache/local_index.json) 및 다단계 유사도 매칭
│   ├── pubmed_client.py         #   NCBI E-utilities 검색·초록 조회 및 후보 서지 교차검증
│   ├── open_access_client.py    #   Europe PMC / NCBI PMC XML / Unpaywall / OpenAlex Works OA PDF 폴백
│   ├── scholar_client.py        #   선택적 Google Scholar / SerpAPI 보조 검색 (차단/CAPTCHA 즉시 안전 중단)
│   ├── paper_parser.py          #   참고 논문 PDF(2단 컬럼 정렬 + pdfplumber 통계 표) 및 JATS XML 보안 파서
│   └── manager.py               #   로컬 우선 -> 캐시 -> PubMed -> OA -> Scholar 폴백 오케스트레이터
├── verifier/                    # [4단계] 임상시험 특화 팩트체크 검증 및 가드레일
│   ├── prompts.py               #   MLR 4대 기준 시스템 프롬프트 & 제목·미확보 ID 포함 사용자 프롬프트 빌더
│   └── engine.py                #   VerificationEngine & apply_verification_guardrails (수치·다중인용·관련성 가드레일)
├── reporter/
│   ├── markdown_reporter.py     # [5단계] 대시보드·우선검토·접이식 상세대조·Audit Log 마크다운 생성기
│   └── csv_reporter.py          # [5단계] Excel·Veeva 검토용 UTF-8 BOM CSV 요약 생성기
├── utils/
│   ├── http_client.py           # 사내 프록시(HTTP_PROXY/HTTPS_PROXY) 및 사설 CA 인증서(SSLContext) 구성
│   ├── llm_client.py            # AntigravitySDKClient / GoogleGenAIClient / OfflineHeuristicLLMClient
│   └── logger.py                # 콘솔 + 실행별 파일(logs/<run_id>.log) UTF-8 로거
├── evals/
│   └── benchmark_suite.py       # 다질환·다포맷 24건 + 적대적 수치 환각 12건 정량 벤치마크 스위트
└── scripts/
    ├── ide_helper.py            # Antigravity 앱/IDE Native 모드용 비-AI 결정적 CLI (inspect/fetch-papers/finalize-report)
    ├── run_benchmark.py         # 정량 벤치마크 실행 CLI
    └── generate_samples.py      # 테스트/데모용 합성 브로셔(.pdf/.pptx/.docx) 및 모의 논문 PDF 생성기
```

---

## 2. 이중 실행 아키텍처 (Native vs CLI)

외부 LLM API 키 없이 Antigravity 자체 사용량으로 동작하는 **Native 모드**와 터미널 기반 **CLI 모드**가 모두 **동일한 Python 파서·리트리버·가드레일·리포터 코어**를 공유합니다.

```mermaid
flowchart TD
    IN["입력 자료 (.pdf / .pptx / .docx) + 선택 로컬 논문 (.pdf / .xml)"] --> MODE{"실행 경로 선택"}

    MODE -->|"기본: Antigravity 앱(2.0) / IDE"| IDE1["scripts/ide_helper.py inspect (텍스트·표·deterministic_claims + JPEG 렌더링)"]
    IDE1 --> IDE2["Antigravity 에이전트 시각 판독 및 보강 -> step1_claims.json"]
    IDE2 --> IDE3["scripts/ide_helper.py fetch-papers (로컬 매칭 + PubMed/OA 조회 -> step3_verification_inputs.json)"]
    IDE3 --> IDE4["Antigravity 에이전트 임상 4대 기준 판정 -> step4_raw_verifications.json"]
    IDE4 --> IDE5["scripts/ide_helper.py finalize-report"]

    MODE -->|"CLI: main.py (--backend antigravity/gemini/vertex/offline)"| CLI1["FactCheckPipeline 1단계 (get_parser + ClaimExtractor)"]
    CLI1 --> CLI2{"claims > 0?"}
    CLI2 -->|"0건"| FAIL["실패 보고서 생성 후 즉시 RuntimeError 중단"]
    CLI2 -->|"1건 이상"| CLI3["RetrievalManager 2~3단계 (Local -> Cache -> PubMed -> OA/OpenAlex -> Scholar)"]
    CLI3 --> CLI4["VerificationEngine 4단계 (단건 격리 + LLM Structured Output)"]

    IDE5 --> GUARD["apply_verification_guardrails (수치 100% 대조 + 다중인용/초록 격하 + 관련성 검증)"]
    CLI4 --> GUARD
    GUARD --> REP["MarkdownReporter (.md) + CsvReporter (.csv) -> output/"]
```

---

## 3. 파이프라인 단계별 상세 설계

### 1단계: 입력 자료 파싱 및 주장-인용 매핑 (`parsers/`)

1. **문서 포맷별 파싱 (`parsers/base.py:get_parser`)**
   - **`.pdf` (`PdfParser`)**: `pdfplumber.find_tables()`로 표를 마크다운으로 변환하고 표 내부 텍스트 중복을 제외한 뒤, `PyMuPDF` `page.get_text("dict")` 폰트 크기·베이스라인 좌표 분석으로 위첨자 인용(`^[1,2]`, `^[a]`)과 하단 각주(`bbox[1] > page_height * 0.78`)를 분리합니다. 디지털 글자 수(`digital_chars`)가 `60자 미만`이거나 이미지가 포함된 `250자 미만` 차트 페이지는 JPEG(`scale = min(2.2, max(0.75, 1800.0 / max_pt))`, `jpg_quality=88`)로 렌더링해 멀티모달 시각 판독을 수행합니다.
   - **`.pptx` (`PptxParser`)**: 그룹 도형(`MSO_SHAPE_TYPE.GROUP`) 재귀 탐색, `rPr/@baseline > 10000` 위첨자 감지, 슬라이드 하단(`top_ratio >= 0.72`) 각주 분리, 발표자 노트(`slide_notes`) 추출.
   - **`.docx` (`DocxParser`)**: `word/footnotes.xml` / `word/endnotes.xml` XML 파싱, `^[fn:<id>]` / `^[en:<id>]` 매핑, 페이지 나눔 기준 페이지 번호 보존.
   - **단위 보호 (`normalize_unicode_superscripts`)**: `68%¹˒²`는 `68%^[1,2]`로 변환하고 `m²`, `mm³`, `10⁹/L` 단위는 그대로 보호합니다.

2. **다질환 주장 추출, 인용 매핑 및 중복 주장 병합 (`ClaimExtractor`)**
   - 종양학(`mPFS`, `mOS`, `DFS`, `EFS`, `ORR`, `DCR`, `DoR`, `RECIST`, `irAE`, `Grade >=3`), 심혈관/대사(`MACE`, `NNT`, `NNH`, `LDL-C`, `HbA1c`, `eGFR`, `UACR`), 면역(`ACR20/50/70`, `PASI`, `EASI`, `DAS28`) 및 일반 통계 지표(`HR`, `OR`, `RR`, `IQR`, `비열등`, `우월성`)를 폭넓게 인식합니다.
   - 표지·결론 배너처럼 **위치 유형·정규화 문구·매핑 참고문헌이 동일한 반복 주장**은 첫 번째 항목으로 병합하고 `duplicate_pages`에 등장 페이지 목록을 기록해 중복 검증과 보고서 비대화를 방지합니다.
   - Native 모드에서는 `scripts/ide_helper.py inspect`가 `deterministic_claims`와 `deterministic_references`를 먼저 생성해 에이전트 실행 간 재현성을 높입니다.
   - **Fail-Fast**: 추출 주장이 `0건`이면 즉시 실패 보고서 또는 예외로 중단합니다.

### 2~3단계: 서지 정규화, 로컬 매칭, 2단 논문 파싱 및 OA 수집 (`retrievers/`)

1. **서지 정규화 & 로컬 매칭 (`CitationNormalizer`, `LocalPaperMatcher`)**:
   - DOI/PMID/PMCID/Volume/Pages 및 아시아 하이픈 이니셜(`J-J Cha`)·제목 우선 배너를 정규화하며, `--ref-dir`의 PDF/XML 파일을 `DOI(1.0)` → `PMID(0.98)` → `제목 유사도(0.85~0.98)` → `저자·연도·저널(0.84)` 순(`>= 0.80`)으로 우선 매칭합니다.
2. **참고 논문 PDF 2단 컬럼·통계 표 파싱 (`retrievers/paper_parser.py`)**:
   - `pdfplumber.find_tables()`로 학술 논문 내 통계 표(Table 1, 2, 3 등)를 마크다운 표 `PaperSection`으로 별도 추출하고 표 영역의 깨진 평문 블록은 제외합니다.
   - 좌·우 2단 컬럼이 공존하는 학술지 PDF에서는 `_sort_academic_blocks()`가 전폭 블록(제목·전폭 초록)을 경계로 밴드를 나눈 뒤 각 밴드 안에서 좌측 컬럼 → 우측 컬럼 순으로 정렬합니다.
3. **외부 학술 DB 폴백 수집 (`RetrievalManager`, `PubMedClient`, `OpenAccessClient`, `ScholarClient`)**:
   - **PubMed** (`0.35s` 또는 `NCBI_API_KEY` 시 `0.11s` 스로틀 + `_verify_candidate` 서지 교차검증) → **Europe PMC Full-Text XML** → **NCBI PMC XML** → **Unpaywall OA PDF**(`@example.com` 플레이스홀더 차단, DOI 표준 경로 인코딩) → **OpenAlex Works API OA PDF**(이메일 미설정 환경에서도 동작) → **Google Scholar**(선택 플래그 활성 시, 안티봇/CAPTCHA 즉시 안전 중단) 순으로 수집합니다.

### 4단계: 임상시험 특화 검증 및 4중 가드레일 (`verifier/`)

`VerificationEngine`과 `scripts/ide_helper.py finalize-report`는 모두 `apply_verification_guardrails`를 공유합니다:
1. **논문 제목 포함 (`_paper_full_text`, `_format_single_paper`)**: 논문 제목(`Phase 4`, `Randomized`, `Open-label` 등)을 항상 검증 컨텍스트 및 인용 원문 대조 범위에 포함합니다.
2. **다중 인용 및 초록 전용 가드레일**: 연결된 참고문헌 중 **일부라도** `MISSING_FULLTEXT`이거나 `ABSTRACT_ONLY`가 섞여 있으면 `일치(Verified)`를 차단하고 `부분일치/주의`로 강등합니다(`partition_claim_papers`). 전량 초록 전용인 경우에는 `초록만 확인됨`으로 격하합니다.
3. **수치·부등호 100% 정확 일치 & 관련성 검증 (`verify_quote_in_source`, `check_quote_claim_relevance`)**:
   - 퍼지 유사도(`rapidfuzz.fuzz.partial_ratio_alignment >= 88.0`) 통과 구간에 대해 숫자 토큰(`0.72` vs `0.78`)과 부등호·등호 쌍(`< 0.05` vs `> 0.05`)의 100% 일치를 강제합니다.
   - 인용구가 없거나 대조 실패 시 `일치` 및 허위 `불일치(MISMATCH)` 모두 `부분일치/주의`로 강등합니다.
   - `초록 미기재 항목` 등에 무관한 방법론 문장을 끼워 넣은 경우 `quote_relevant_to_claim = False`로 구분 표기합니다.
4. **판정 일관성 보정 & 단건 격리**: 오타·분모·해석 주의나 수정 권고안이 존재하면 `ABSTRACT_ONLY` 대신 `부분일치/주의`(심각도 2)로 분류하며, 개별 주장 예외는 `build_execution_error_result`로 격리합니다.

### 5단계: 마크다운 & CSV 검사 보고서 생성 (`reporter/`)

- `MarkdownReporter`: `OUTPUT_DIR/report_<safe_stem>_<ext>_<YYYYMMDD_HHMMSS>.md` 생성 (`ABSTRACT_ONLY` 4대 기준 `<details>` 접기, 반복 등장 페이지 병합 표기, 인용구 관련성 상태 표기).
- `CsvReporter`: 마크다운 보고서와 같은 경로/스탬으로 UTF-8 BOM `.csv` 요약 파일을 동시 생성합니다.
