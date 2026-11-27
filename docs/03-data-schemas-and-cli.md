# 03. 데이터 스키마 · 설정 · CLI 레퍼런스

이 문서는 [`schemas.py`](../schemas.py)의 Pydantic 데이터 계약, `workspace/` 중간 산출물 포맷, [`main.py`](../main.py) 및 [`scripts/ide_helper.py`](../scripts/ide_helper.py) CLI 옵션, 그리고 [`config.py`](../config.py) 환경설정을 정리한 레퍼런스입니다.

---

## 1. 핵심 데이터 스키마 (`schemas.py`)

### 열거형 (Enums)

| Enum | 허용 값 | 설명 |
| :--- | :--- | :--- |
| `SourceLocationType` | `"body"`, `"table"`, `"footnote"`, `"slide_note"` | 브로셔/강연자료 내 주장 위치 유형 |
| `ContentStatus` | `"FULLTEXT_AVAILABLE"`, `"ABSTRACT_ONLY"`, `"MISSING_FULLTEXT"` | 확보된 참고 논문의 본문 수준 |
| `RetrievalSource` | `"Local PDF"`, `"PMC Full-Text"`, `"Europe PMC Full-Text"`, `"Unpaywall OA PDF"`, `"OpenAlex OA PDF"`, `"PubMed Abstract"`, `"Google Scholar"`, `"Failed"` | 논문 확보 경로 (`Audit Log`에 기록) |
| `VerdictLevel` | `"일치 (Verified)"`, `"부분일치/주의 (Partially Matched / Caveat Needed)"`, `"불일치 (Mismatch / Contradiction)"`, `"초록만 확인됨 (Abstract-Only - 전문 확인 필요)"`, `"확인 불가 (Unverifiable - 원문 미확보)"` | 5단계 팩트체크 최종 판정 등급 |

### 파이프라인 주요 모델

| 모델 | 주요 필드 | 역할 |
| :--- | :--- | :--- |
| `PageOrSlideContent` | `page_or_slide`, `body_blocks`, `tables`, `footnotes`, `slide_notes`, `detected_citations` | 1단계 파서 출력 단위 |
| `ParsedDocument` | `source_file`, `file_type`, `total_pages_or_slides`, `pages` | 전체 문서 파싱 결과 |
| `NormalizedCitation` | `ref_id`, `raw_citation_text`, `title`, `first_author`, `journal`, `year`, `volume`, `pages`, `doi`, `pmid`, `pmcid` | 정규화된 서지정보 (**외부 DB 단독 전달 단위**) |
| `ClaimItem` | `claim_id`, `page_or_slide`, `location_type`, `claim_text`, `context_text`, `citation_markers`, `reference_ids`, `duplicate_pages` | 검증 대상 개별 임상 주장 (반복 등장 페이지 병합 정보 포함) |
| `ExtractionResult` | `source_file`, `file_hash`, `total_pages_or_slides`, `claims`, `references` | 1단계 완료 산출물 (`step1_claims.json`) |
| `PaperSection` | `heading`, `page_number`, `text` | 논문 섹션/페이지/통계 표 단위 원문 텍스트 |
| `RetrievedPaper` | `ref_id`, `citation`, `content_status`, `retrieval_source`, `local_or_cached_path`, `abstract_text`, `sections`, `match_confidence`, `retrieval_notes` | 2~3단계 확보 논문 (`step2_3_papers.json`) |
| `EvidenceQuote` | `ref_id`, `verbatim_quote`, `location`, `quote_verified_in_source`, `quote_relevant_to_claim` | 원문 인용 발췌문, 수치·문자 교차검증 플래그 및 주장 직접 관련성 플래그 |
| `ClinicalDimensionEvaluation` | `numerical_accuracy`, `statistical_interpretation`, `study_design_and_population`, `safety_and_caveats` | 임상시험 4대 기준별 평가 소견 |
| `ClaimVerificationResult` | `claim_id`, `verdict`, `severity_rank`, `issue_categories`, `dimensions`, `rationale`, `evidence_quotes`, `suggested_revision` | 가드레일 적용 후 최종 판정 결과 |

### LLM Structured Output 평탄화 스키마
GCP Vertex AI JSON Schema는 임의 `dict`나 복잡한 `Union` 타입을 제한하므로, LLM 및 Antigravity Native 에이전트 입출력용으로는 평탄화된 전용 스키마를 사용합니다.
- `LLMPageClaimsResponse` / `LLMExtractedClaim`
- `LLMCitationParseResponse`
- `LLMVisionPageParseResponse` (`body_blocks`, `tables`, `footnotes`, `detected_citations`)
- `LLMClaimVerificationResponse` / `LLMEvidenceQuote`

---

## 2. `workspace/<job_dir>/` 중간 산출물

작업 디렉토리는 `<WORK_DIR>/<safe_stem>_<sha256[:8]>/` 규칙으로 생성됩니다.

| 파일 / 폴더 | 생성 주체 | 내용 및 용도 |
| :--- | :--- | :--- |
| `step0_inspect.json` | `ide_helper.py inspect` | 페이지별 디지털 추출 결과, `rendered_page_images`, 결정적 골격 `deterministic_claims` / `deterministic_references` |
| `pages/page_XX.jpg` | `ide_helper.py inspect` | 텍스트가 부족한 스캔/도표 PDF 페이지의 JPEG 이미지 (`digital_chars < 250` & 이미지/벡터 존재 시) |
| `step1_claims.json` | Antigravity 에이전트 또는 `FactCheckPipeline` | `ExtractionResult` JSON (`claims`, `references`) |
| `step2_3_papers.json` | `ide_helper.py fetch-papers` 또는 `FactCheckPipeline` | `Dict[str, RetrievedPaper]` (논문 메타데이터, 초록, 섹션·표 본문) |
| `step3_verification_inputs.json` | `ide_helper.py fetch-papers` | 각 `claim_id`별 `READY_FOR_IDE_VERIFICATION` / `AUTO_UNVERIFIABLE` 상태, `missing_ref_ids`, `verification_prompt` |
| `step4_raw_verifications.json` | Antigravity 에이전트 | 가드레일 적용 전 1차 판정 `Dict[str, LLMClaimVerificationResponse]` |
| `step4_verifications.json` | `ide_helper.py finalize-report` 또는 `FactCheckPipeline` | 가드레일(`verify_quote_in_source`, 초록 격하) 적용 후 최종 `Dict[str, ClaimVerificationResult]` |

---

## 3. CLI 레퍼런스

### A. 메인 CLI (`main.py` / `run.bat` / `run.sh` / `clinical-fact-check`)

| 옵션 | 단축 | 설명 | 기본값 |
| :--- | :---: | :--- | :--- |
| `--input` | `-i` | 검증할 브로셔·강연자료 경로 (`.pdf`, `.pptx`, `.docx`) | - |
| `--project-dir` | `-p` | 데이터 루트(`input`, `output`, `cache`, `workspace`, `logs`) 지정 | `APP_ROOT` 또는 `.env` |
| `--env-file` | - | 사용할 `.env` 파일 경로 직접 지정 | 자동 탐색 |
| `--ref-dir` | `-r` | 로컬 참고 논문 PDF/XML 폴더 | `INPUT_DIR/references` |
| `--output` | `-o` | 마크다운 보고서 출력 폴더 | `PROJECT_ROOT/output` |
| `--cache-dir` | - | 논문 및 로컬 인덱스 캐시 폴더 | `PROJECT_ROOT/cache` |
| `--work-dir` | - | 중간 산출물(`--resume`) 작업 폴더 | `PROJECT_ROOT/workspace` |
| `--log-dir` | - | 실행 로그 폴더 | `PROJECT_ROOT/logs` |
| `--setup` | - | 새 PC 또는 `--project-dir`에 폴더 구조와 `.env` 생성 | `false` |
| `--check-config` | - | Python 실행기, 해석된 경로, `.env`, LLM/프록시 설정 진단 출력 | `false` |
| `--resume` | - | 이전 `workspace` 체크포인트에서 재개 및 신규 PDF 자동 재검증 | `false` |
| `--enable-scholar` / `--disable-scholar` | - | Google Scholar 보조 검색 활성화/비활성화 | `ENABLE_GOOGLE_SCHOLAR` (`false`) |
| `--backend` | - | LLM 백엔드 덮어쓰기 (`antigravity` \| `gemini` \| `vertex`) | `antigravity` |
| `--model` | - | Gemini API/Vertex AI 모델명 덮어쓰기 | `gemini-2.5-flash` |
| `--offline` | - | 외부 API/LLM 네트워크 호출 없이 로컬 참고문헌만으로 드라이런 | `false` |

### B. Antigravity Native 보조 CLI (`scripts/ide_helper.py`)

`ide_helper.py`는 **외부 AI API 키를 전혀 호출하지 않는** 결정적 보조 명령입니다.

1. **`inspect`**
   ```powershell
   .\.venv\Scripts\python.exe scripts/ide_helper.py inspect --input "<파일명_또는_경로>" [--project-dir ...] [--env-file ...]
   ```
   - 문서를 파싱하고, PDF 페이지 중 `digital_chars < 250`이면서 이미지 또는 벡터 도형(`> 20`)이 있는 페이지를 JPEG로 렌더링해 `step0_inspect.json`과 `JOB_DIR`을 출력합니다. (`deterministic_claims` / `deterministic_references` 골격 포함)
2. **`fetch-papers`**
   ```powershell
   .\.venv\Scripts\python.exe scripts/ide_helper.py fetch-papers --job-dir "<JOB_DIR>" [--ref-dir ...] [--enable-scholar/--disable-scholar]
   ```
   - `step1_claims.json`의 주장이 0건이면 제로트러스트 규칙에 따라 즉시 중단합니다.
   - `CitationNormalizer`로 누락된 `volume`, `pages`, `first_author`, `doi`, `pmid`를 보강 저장한 뒤 `RetrievalManager`를 실행해 `step2_3_papers.json`과 `step3_verification_inputs.json`을 생성합니다.
3. **`finalize-report`**
   ```powershell
   .\.venv\Scripts\python.exe scripts/ide_helper.py finalize-report --job-dir "<JOB_DIR>" [--model-label "Antigravity Native (...)"] [--output ...]
   ```
   - `AUTO_UNVERIFIABLE` 주장은 자동 처리하고, `step4_raw_verifications.json`의 각 판정에 `apply_verification_guardrails`를 적용한 뒤 `step4_verifications.json`과 최종 `output/report_*.md` 및 동명의 UTF-8 BOM `.csv` 요약 파일을 함께 생성합니다.

---

## 4. 환경설정 및 경로 탐색 규칙 (`config.py`, `.env`)

### `.env` 자동 탐색 우선순위 (`discover_env_file`)
1. `--env-file`로 명시한 경로 (파일이 없으면 즉시 `FileNotFoundError`)
2. `--project-dir/.env` (지정된 경우)
3. 현재 작업 디렉토리(`CWD`)의 `.env`
4. 코드 루트(`APP_ROOT`, `config.py`가 있는 폴더)의 `.env`

### 입력 파일 자동 탐색 우선순위 (`_resolve_input_path`)
상대 경로나 파일명만 넘긴 경우: `지정 경로` → `INPUT_DIR/<경로>` → `PROJECT_ROOT/<경로>` 순으로 탐색합니다.

### 전체 `.env` 환경변수 목록

| 분류 | 변수명 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| **LLM** | `LLM_BACKEND` | `antigravity` | `antigravity` \| `gemini` \| `vertex` |
| | `GEMINI_API_KEY` | 없음 | `--backend gemini` 시 사용 |
| | `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini API / Vertex AI 기본 모델명 |
| | `GEMINI_FALLBACK_MODELS` | 없음 | 콤마(`,`) 구분 폴백 모델 목록 덮어쓰기 |
| | `GOOGLE_CLOUD_PROJECT` | 없음 | `--backend vertex` 시 GCP 프로젝트 ID |
| | `GOOGLE_CLOUD_LOCATION` | `us-central1` | Vertex AI 리전 |
| **경로** | `PROJECT_ROOT` | `APP_ROOT` | 데이터 폴더(`input`, `output`, `cache`, `workspace`, `logs`) 기준 루트 |
| | `INPUT_DIR` | `PROJECT_ROOT/input` | 입력 브로셔 기본 폴더 |
| | `REF_DIR` | `INPUT_DIR/references` | 로컬 참고 논문 PDF/XML 폴더 |
| | `OUTPUT_DIR` | `PROJECT_ROOT/output` | 마크다운 및 CSV 보고서 출력 폴더 |
| | `CACHE_DIR` | `PROJECT_ROOT/cache` | `local_index.json` 및 `papers/` 캐시 폴더 |
| | `WORK_DIR` | `PROJECT_ROOT/workspace` | 작업별 중간 산출물 폴더 |
| | `LOG_DIR` | `PROJECT_ROOT/logs` | 실행 로그 저장 폴더 |
| **학술 DB** | `NCBI_API_KEY` | 없음 | 설정 시 PubMed 요청 제한 3 req/s → 10 req/s 완화 |
| | `NCBI_EMAIL` | 없음 | NCBI E-utilities 식별 이메일 (`@example.com` 플레이스홀더 자동 무시) |
| | `UNPAYWALL_EMAIL` | 없음 | Unpaywall API v2 조회 이메일 (미설정/플레이스홀더 시 Unpaywall 생략 후 OpenAlex Works 폴백 수행) |
| | `ENABLE_GOOGLE_SCHOLAR` | `false` | `true`일 때만 Google Scholar 보조 검색 수행 |
| | `SERPAPI_API_KEY` | 없음 | 설정 시 Scholar 직접 요청 대신 SerpAPI 경유 |
| **네트워크/SSL** | `HTTP_PROXY` / `HTTPS_PROXY` | 없음 | 사내 프록시 URL |
| | `NO_PROXY` | 없음 (`.env.example` 기본 예시 `localhost,127.0.0.1`) | 프록시 우회 호스트 목록 |
| | `REQUESTS_CA_BUNDLE` / `SSL_CERT_FILE` | 없음 | 사내 루트 CA 인증서(`.pem` / `.crt`) 경로 (상대 경로는 `PROJECT_ROOT` 기준 해석) |
| | `SSL_VERIFY` | `true` | TLS 인증서 검증 여부 |
| | `HTTP_TIMEOUT` / `SCHOLAR_TIMEOUT` | `20.0` / `5.0` | 일반 HTTP / Google Scholar 타임아웃(초) |
