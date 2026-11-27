# 02. 아키텍처 및 5단계 파이프라인 설계

이 문서는 `clinical-fact-checker`의 전체 모듈 구조, **Antigravity Native 모드**와 **CLI API/SDK 모드**가 공존하는 이중 실행 아키텍처, 그리고 1~5단계 파이프라인의 내부 동작을 설명합니다.

---

## 1. 디렉토리 및 모듈 구조

```text
paper-pj/
├── main.py                      # Typer 기반 CLI 진입점 (--setup, --check-config, --input, --resume 등)
├── config.py                    # Pydantic BaseSettings 기반 설정(.env 우선순위 탐색, 위치 독립 경로 해석)
├── schemas.py                   # 단계별 데이터 계약 및 LLM Structured Output 평탄화 스키마
├── pipeline.py                  # 1~5단계 CLI 파이프라인 오케스트레이터 & 체크포인트 재개(--resume)
├── run.bat / run.sh             # Windows/macOS/Linux 자동 복구(.venv 자가 재생성) 런처
├── GEMINI.md                    # Antigravity 워크스페이스 전역 규칙 (기본 모드, 데이터 격리, 제로트러스트)
├── .agents/skills/clinical-factcheck/
│   ├── SKILL.md                 # Antigravity 앱(2.0)/IDE 5단계 실행 절차 스킬
│   └── references/schemas_guide.md
├── parsers/                     # [1단계] 문서 포맷별 파싱 및 주장-인용 매핑
│   ├── base.py                  #   공통 추상 파서, 위첨자 정규화(단위 보호), 마크다운 표 변환
│   ├── pdf_parser.py            #   PyMuPDF + pdfplumber + 스캔/차트 Vision 하이브리드 파서
│   ├── pptx_parser.py           #   python-pptx 슬라이드·표·그룹도형·발표자노트 파서
│   ├── docx_parser.py           #   python-docx + word/footnotes.xml · word/endnotes.xml 파서
│   └── claim_extractor.py       #   참고문헌 통합 등록, 위첨자/저자-연도 매핑, 단일문헌 자동연결, 표/각주 결합
├── retrievers/                  # [2~3단계] 서지 정규화, 로컬 매칭 및 외부 학술 DB 수집
│   ├── citation_normalizer.py   #   DOI/PMID/PMCID/연도/권/페이지/제1저자(하이픈 이니셜 포함) 정규화
│   ├── local_matcher.py         #   --ref-dir PDF/XML 인덱싱(cache/local_index.json) 및 다단계 유사도 매칭
│   ├── pubmed_client.py         #   NCBI E-utilities 검색·초록 조회 및 후보 서지 교차검증
│   ├── open_access_client.py    #   Europe PMC / NCBI PMC XML / Unpaywall OA PDF 폴백 다운로드
│   ├── scholar_client.py        #   선택적 Google Scholar / SerpAPI 보조 검색 (차단/CAPTCHA 즉시 안전 중단)
│   ├── paper_parser.py          #   논문 PDF(PyMuPDF) 및 JATS XML(lxml 보안 파서) 섹션/표 텍스트 추출
│   └── manager.py               #   로컬 우선 -> 캐시 -> PubMed -> OA -> Scholar 폴백 오케스트레이터
├── verifier/                    # [4단계] 임상시험 특화 팩트체크 검증 및 가드레일
│   ├── prompts.py               #   MLR 4대 기준 시스템 프롬프트 & 섹션 우선순위 기반 사용자 프롬프트 빌더
│   └── engine.py                #   VerificationEngine & apply_verification_guardrails (3중 제로트러스트 가드레일)
├── reporter/
│   └── markdown_reporter.py     # [5단계] 대시보드·우선검토·원문대조·Audit Log 마크다운 생성기
├── utils/
│   ├── http_client.py           # 사내 프록시(HTTP_PROXY/HTTPS_PROXY) 및 사설 CA 인증서(SSLContext) 구성
│   ├── llm_client.py            # AntigravitySDKClient / GoogleGenAIClient / OfflineHeuristicLLMClient
│   └── logger.py                # 콘솔 + 실행별 파일(logs/<run_id>.log) UTF-8 로거
└── scripts/
    ├── ide_helper.py            # Antigravity 앱/IDE Native 모드용 비-AI 결정적 CLI (inspect/fetch-papers/finalize-report)
    └── generate_samples.py      # 테스트/데모용 합성 브로셔(.pdf/.pptx/.docx) 및 모의 논문 PDF 생성기
```

---

## 2. 이중 실행 아키텍처 (Native vs CLI)

외부 LLM API 키 없이 Antigravity 자체 사용량으로 동작하는 **Native 모드**와 터미널 기반 **CLI 모드**가 모두 **동일한 Python 파서·리트리버·가드레일·리포터 코어**를 공유합니다.

```mermaid
flowchart TD
    IN["입력 자료 (.pdf / .pptx / .docx) + 선택 로컬 논문 (.pdf / .xml)"] --> MODE{"실행 경로 선택"}

    MODE -->|"기본: Antigravity 앱(2.0) / IDE"| IDE1["scripts/ide_helper.py inspect (텍스트·표 파싱 + 스캔 JPEG 렌더링)"]
    IDE1 --> IDE2["Antigravity 에이전트 시각 판독 및 주장 구조화 -> step1_claims.json"]
    IDE2 --> IDE3["scripts/ide_helper.py fetch-papers (로컬 매칭 + PubMed/OA 조회 -> step3_verification_inputs.json)"]
    IDE3 --> IDE4["Antigravity 에이전트 임상 4대 기준 판정 -> step4_raw_verifications.json"]
    IDE4 --> IDE5["scripts/ide_helper.py finalize-report"]

    MODE -->|"CLI: main.py (--backend antigravity/gemini/vertex/offline)"| CLI1["FactCheckPipeline 1단계 (get_parser + ClaimExtractor)"]
    CLI1 --> CLI2{"claims > 0?"}
    CLI2 -->|"0건"| FAIL["실패 보고서 생성 후 즉시 RuntimeError 중단"]
    CLI2 -->|"1건 이상"| CLI3["RetrievalManager 2~3단계 (Local -> Cache -> PubMed -> OA -> Scholar)"]
    CLI3 --> CLI4["VerificationEngine 4단계 (LLM Structured Output)"]

    IDE5 --> GUARD["apply_verification_guardrails (초록 전용 격하 + Verbatim Quote 실존 교차검증)"]
    CLI4 --> GUARD
    GUARD --> REP["MarkdownReporter 5단계 -> output/report_*.md"]
```

---

## 3. 파이프라인 단계별 상세 설계

### 1단계: 입력 자료 파싱 및 주장-인용 매핑 (`parsers/`)

1. **문서 포맷별 파싱 (`parsers/base.py:get_parser`)**
   - **`.pdf` (`PdfParser`)**:
     - `pdfplumber`의 `find_tables()`(행 2개 이상·열 2개 이상) 및 폴백 `extract_tables()`로 표를 추출해 GitHub Flavored Markdown 표로 변환하고, 표 바운딩 박스 내부 텍스트가 본문에 중복 추출되지 않도록 제외합니다.
     - `PyMuPDF` `page.get_text("dict")`로 본문 폰트 크기 중앙값(`median_size`)과 베이스라인 좌표를 계산합니다. 폰트 플래그(`flags & 1`) 또는 raised small span(`size < max(dominant_size, median_size) * 0.78` 및 베이스라인 상승 `1.5pt` 초과), 그리고 별도 줄로 떨어져 나온 위첨자 전용 라인(`dominant_size < ref_size * 0.80`)까지 `^[1]`, `^[1,2]`, `^[a]` 형태로 병합·보존합니다.
     - 페이지 하단 영역(`bbox[1] > page_height * 0.78`)의 작은 글씨나 각주 패턴 라인은 `footnotes`로 분리합니다.
     - **스캔/이미지·도표 하이브리드 판독**: 추출된 디지털 글자 수(`digital_chars`)가 `60자 미만`이면서 이미지 또는 벡터 도형(`drawing_count > 20`)이 있으면 스캔/통이미지 페이지로 간주합니다. `digital_chars < 250`이면서 이미지가 있는 차트 포함 페이지도 대상으로 삼아 `scale = min(2.2, max(0.75, 1800.0 / max_pt))`, `jpg_quality=88` JPEG로 렌더링합니다. CLI 모드에서는 `generate_structured_from_image`(`LLMVisionPageParseResponse`)로 본문·표·`[Chart: 제목]` 그래프 수치·각주·서지 배너를 보강하며, `--offline` 모드에서는 스캔 페이지 묵인 방지를 위해 `RuntimeError`로 즉시 차단합니다. (Native 모드에서는 `scripts/ide_helper.py inspect`가 JPEG 파일을 `workspace/<job>/pages/`에 저장해 에이전트가 `read_file`로 직접 판독합니다.)
   - **`.pptx` (`PptxParser`)**:
     - `_iter_shapes`가 그룹 도형(`MSO_SHAPE_TYPE.GROUP`) 내부까지 재귀 탐색하여 텍스트 프레임과 표를 추출합니다.
     - XML `rPr/@baseline > 10000` 속성으로 위첨자 인용을 감지하며, 슬라이드 하단(`top_ratio >= 0.72`)의 작은 폰트(`<= 13pt`) 또는 각주 패턴은 `footnotes`로, 발표자 노트는 `slide_notes`로 분리합니다.
   - **`.docx` (`DocxParser`)**:
     - DOCX ZIP 내부의 `word/footnotes.xml` 및 `word/endnotes.xml`을 직접 파싱하고, 본문·표 셀의 `<w:footnoteReference>` / `<w:endnoteReference>`를 `^[fn:<id>]` / `^[en:<id>]` 표기로 치환해 슬라이드/페이지별 각주와 정확히 연결합니다.
     - `<w:br w:type="page"/>` 및 `<w:lastRenderedPageBreak/>` 기준으로 페이지 번호를 보존합니다.
   - **유니코드 위첨자 보호 (`normalize_unicode_superscripts`)**: `68%¹˒²`, `mellitusᵃ`는 `68%^[1,2]`, `mellitus^[a]`로 정규화하되, `m²`, `mm³`, `10⁹/L` 같은 과학 단위는 오변환하지 않고 그대로 유지합니다.

2. **주장-인용 매핑 (`ClaimExtractor`)**
   - `detected_citations`, `footnotes`, 본문 내 전용 `References` 섹션, 순수 저널 배너 줄(`_is_pure_citation_line`)에서 서지정보를 수집하고 `DOI` → `PMID` → `PMCID` → `저널+연도+권+페이지` → 정규화 문자열 순으로 중복 제거해 `ref_01`, `ref_02`, ... ID를 부여합니다.
   - 슬라이드/페이지별 번호 각주(`page_local_map`)와 문서 전역 참고문헌(`global_map`, 각주/미주 키)을 구분해 매핑합니다.
   - 문서 전체에 참고문헌이 1편뿐이거나 해당 페이지 대표 참고문헌이 1편뿐인 단일 문헌 브로셔에서는 본문 주장에 인용 번호가 없더라도 자동으로 `reference_ids`를 연결합니다.
   - 표의 각 데이터 행(`SourceLocationType.TABLE`)이나 `^[a]`, `^[b]`, `^[*]` 기호 각주가 붙은 주장에는 동일 페이지의 설명 각주(모수 제한 등)를 `[표/페이지 각주 단서]`로 `context_text`에 자동 결합합니다.
   - CLI 온라인 모드에서는 `_extract_with_llm`으로 주장 문장을 정제하되 실패하거나 표 행이 누락되면 결정적 규칙 기반 추출기(`_split_clinical_sentences`, `_extract_table_claims`)가 보완합니다.
   - **Fail-Fast**: 추출된 주장이 `0건`이면 `FactCheckPipeline`과 `ide_helper.py` 모두 정상 검증 보고서를 내지 않고 즉시 오류로 중단합니다(`pipeline.py`는 실패 보고서 생성 후 `RuntimeError` 발생).

### 2~3단계: 서지 정규화, 로컬 매칭 및 외부 DB 수집 (`retrievers/`)

1. **서지정보 정규화 (`CitationNormalizer`)**
   - DOI, PMID, PMCID, 출판연도, 권/페이지(`volume`, `pages`), 따옴표 제목, `Author (Year)`, Vancouver 형식뿐 아니라 브로셔 배너에 흔한 **제목 우선 형식(`Title. J-J Cha, et al. J Intern Med. 2025 Apr;297(4):400-408`)**과 한국/아시아 하이픈 이니셜(`J-J Cha`, `Cha J-J`, `Kim SH`)에서 제1저자 성씨를 추출합니다.
   - CLI 온라인 모드에서 `title`, `journal`, `first_author` 중 누락이나 의심스러운 값이 있으면 `LLMCitationParseResponse`로 보완합니다(서지 문자열만 전달).

2. **로컬 논문 우선 매칭 (`LocalPaperMatcher`)**
   - `--ref-dir`(기본 `input/references/`)를 재귀 탐색해 `.pdf` 및 `.xml` 파일의 수정시각·크기·첫 2페이지 텍스트(최대 6,000자)·메타데이터 DOI를 `cache/local_index.json`에 인덱싱합니다.
   - 매칭 우선순위 및 임계값(`best_score >= 0.80`일 때 채택):
     1. DOI 정확 일치 (`1.00`)
     2. PMID 정확 일치 (`0.98`)
     3. 제목 유사도 (`fuzz.partial_ratio` / `fuzz.token_set_ratio >= 85`, 연도/제1저자 보너스 포함 `0.85~0.98`)
     4. 제1저자 + 출판연도 + 저널 유사도 조합 (`0.84`)

3. **외부 학술 DB 폴백 수집 (`RetrievalManager`)**
   - 우선순위: **로컬 폴더 → `cache/papers/<sha256[:16]>/metadata.json` 캐시 → PubMed → Open Access(Europe PMC / NCBI PMC / Unpaywall) → Google Scholar(선택)**.
   - **PubMed (`PubMedClient`)**:
     - Rate Limit 준수: `NCBI_API_KEY` 미설정 시 요청 간격 `0.35s`(초당 ~2.8회), 설정 시 `0.11s`(초당 ~9회).
     - 쿼리 순서: `PMID` 직접 efetch → `DOI[DOI]` → `Journal + Year + Volume + Pagination` / `Author + Year + Volume + Pagination` → `Title + Author + Year` → `Title` → `Author + Year + Journal`.
     - 후보 서지 교차검증(`_verify_candidate`): 출판연도 오차 `1년` 이내 확인 및 저자/제목(`token_set_ratio >= 65`)/저널(`partial_ratio >= 80`) 대조를 통과한 레코드만 채택합니다.
   - **오픈액세스 (`OpenAccessClient`)**:
     - `pmcid`가 없으면 Europe PMC REST API에서 DOI/PMID/Title로 PMCID를 추가 조회합니다.
     - Europe PMC Full-Text XML → NCBI PMC `efetch` XML → Unpaywall API(`/v2/{doi}`, `UNPAYWALL_EMAIL` 또는 `NCBI_EMAIL` 사용) 합법 OA PDF 다운로드 순으로 시도하며, `lxml` XML 보안 파서(`resolve_entities=False, no_network=True`) 또는 `PyMuPDF`로 섹션별 텍스트를 추출합니다.
   - **Google Scholar (`ScholarClient`)**:
     - 기본 비활성(`ENABLE_GOOGLE_SCHOLAR=false`). `--enable-scholar`로 활성화한 경우에만 실행되며 `SERPAPI_API_KEY`가 있으면 SerpAPI를 우선 사용합니다.
     - HTTP `403/429/503` 또는 응답 본문의 안티봇 신호(`captcha`, `recaptcha`, `unusual traffic`, `not a robot`, `/sorry/index`, `automated queries`) 감지 시 우회 시도 없이 `ScholarBlockedError`로 즉시 중단하고 안전하게 다음 단계로 넘어갑니다.

### 4단계: 임상시험 특화 팩트체크 검증 및 가드레일 (`verifier/`)

- **임상시험 4대 필수 평가 차원 (`ClinicalDimensionEvaluation`)**:
  1. **수치 정확성 (`numerical_accuracy`)**: `N`, `p-value`, `HR`, `OR`, `95% CI`, 중앙값, 백분율, 용량·투여기간 및 표/차트 오타(`Odd raio` 등).
  2. **통계적 유의성 및 과장 해석 (`statistical_interpretation`)**: 비유의적 결과(`p >= 0.05`, `95% CI`가 1.0 포함)의 단정·동등성/유사 효과 표현, 탐색적/사후/하위군/2차 평가변수의 1차 평가변수 과장.
  3. **연구 설계 및 대상군 (`study_design_and_population`)**: Phase, RCT vs 관찰연구, ITT vs PP, 전체 모수와 하위군/완료군 모수(`N=561` vs `n=300`, `n=454`) 혼용 여부.
  4. **안전성 및 단서 조항 (`safety_and_caveats`)**: 주요 이상반응(Grade >=3 AE, SAMS, 신규 당뇨병 등) 및 적용 제한 조건의 누락·왜곡 여부.
- **5단계 판정 등급 및 심각도 순위 (`VerdictLevel` / `SEVERITY_MAP`)**:
  1. `불일치 (Mismatch / Contradiction)` — 심각도 `1`
  2. `부분일치/주의 (Partially Matched / Caveat Needed)` — 심각도 `2`
  3. `초록만 확인됨 (Abstract-Only - 전문 확인 필요)` — 심각도 `3`
  4. `확인 불가 (Unverifiable - 원문 미확보)` — 심각도 `4`
  5. `일치 (Verified)` — 심각도 `5`
- **공통 3중 가드레일 (`apply_verification_guardrails`)**: CLI 모드와 Antigravity Native 모드(`finalize-report`) 모두 동일한 함수를 거쳐 `ABSTRACT_ONLY` 문헌에 대한 `일치` 차단 및 `verify_quote_in_source` 인용구 실존 교차검증을 수행합니다.

### 5단계: 마크다운 검사 보고서 생성 (`reporter/markdown_reporter.py`)

`OUTPUT_DIR/report_<safe_stem>_<ext>_<YYYYMMDD_HHMMSS>.md` 파일로 아래 4개 섹션을 생성합니다:
1. **요약 대시보드**: 검사 일시, 대상 파일, SHA-256 앞 16자리, 검증 백엔드, 주장/참고문헌 총수, 5단계 판정 건수·비율 표.
2. **우선 검토 항목**: `일치`를 제외한 모든 항목을 심각도(`severity_rank`) → 페이지/슬라이드 오름차순으로 정렬한 테이블.
3. **페이지/슬라이드별 상세 검증 결과**: 브로셔 원문, 논문 원문 발췌(`원문 대조 확인됨` / `원문 대조 미확인` 표기), 임상 4대 기준 검토, 상세 판정 사유, 수정 권고안.
4. **참고문헌 확보 이력 (Audit Log) & 수동 PDF 체크리스트**: 확보 경로, `content_status`, 매칭 신뢰도, 비고 및 미확보/초록 전용 논문 수동 업로드 체크리스트.

---

## 4. 체크포인트 및 재개 (`--resume`) 메커니즘

`FactCheckPipeline.run(..., resume=True)`는 입력 파일의 SHA-256 해시 앞 8자리를 기준으로 `workspace/<safe_stem>_<sha256[:8]>/` 폴더에 체크포인트를 관리합니다.

- **`step1_claims.json`**: 1단계 추출 결과가 비어 있지 않으면(`loaded_ext.claims` 존재) 재사용합니다. 이전 체크포인트가 0건이었으면 자동으로 1단계를 다시 실행합니다.
- **`step2_3_papers.json`**: 이전 실행에서 `FULLTEXT_AVAILABLE`이 아니었던 참고문헌만 `bypass_cache=True`로 로컬 폴더(`--ref-dir`)와 외부 DB를 재조회하고, 상태나 확보 경로가 갱신된 참고문헌 ID를 `upgraded_ref_ids`에 기록합니다.
- **`step4_verifications.json`**: 매 주장 검증 직후 파일에 즉시 저장해 중단 시 재실행 손실을 최소화합니다. `--resume` 실행 시에는 기존 결과가 없거나, `upgraded_ref_ids`에 연결된 주장이거나, 이전 판정이 `확인 불가`/`초록만 확인됨`이었으나 이제 `FULLTEXT_AVAILABLE`이 된 주장만 선별 재검증하고 나머지는 재사용합니다.
