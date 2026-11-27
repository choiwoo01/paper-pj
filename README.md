# 임상시험 인용 자료 자동 팩트체크 시스템 (`clinical-fact-checker`)

임상시험 논문을 인용한 제약·바이오 브로셔 및 심포지엄 강연자료(`.pdf`, `.pptx`, `.docx`)의 주장이 실제 참고 논문과 정확히 일치하는지 자동 검증하고, **마크다운(`.md`) 감사 보고서**와 **MLR 검토용 CSV 요약(`.csv`)**을 함께 생성하는 로컬 실행형 파이썬 + Antigravity 에이전트 도구입니다.

> [!NOTE]
> **별도 AI API 키 없이 바로 사용 가능**: 기본 실행 모드(`LLM_BACKEND=antigravity`)는 **일반 Antigravity 앱(Antigravity 2.0 데스크톱 앱, 하얀색 아이콘)**과 **Antigravity IDE** 모두에서 앱에 로그인된 모델과 사용량만으로 동일하게 작동합니다.

---

## 상세 문서 (`docs/`)

전체 아키텍처, Antigravity 앱(2.0) 실행 가이드, 데이터 스키마, 보안·제로트러스트 정책 및 정량 벤치마크는 [`docs/`](docs/README.md) 디렉토리에서 확인하실 수 있습니다.

| 문서 | 내용 |
| :--- | :--- |
| [docs/README.md](docs/README.md) | 전체 문서 목차 및 독자별 빠른 시작 경로 |
| [docs/01-antigravity-app-guide.md](docs/01-antigravity-app-guide.md) | **일반 Antigravity 앱(2.0) 및 IDE 기준 설치·실행·운영 가이드** |
| [docs/02-architecture-and-pipeline.md](docs/02-architecture-and-pipeline.md) | 5단계 파이프라인 아키텍처, 2단 논문 PDF·표 파서, 다중 인용 가드레일 설계 |
| [docs/03-data-schemas-and-cli.md](docs/03-data-schemas-and-cli.md) | Pydantic 데이터 스키마, `workspace/` 중간 산출물, CLI/`ide_helper.py`·`.env` 레퍼런스 |
| [docs/04-security-zero-trust-and-corporate.md](docs/04-security-zero-trust-and-corporate.md) | 데이터 격리 경계, 제로트러스트 가드레일, 기업 보안 거버넌스 및 사내 프록시·SSL |
| [docs/05-development-and-testing.md](docs/05-development-and-testing.md) | 개발 환경, 다질환 정량 벤치마크, `pytest` 테스트 스위트(32건) 및 확장 가이드 |

---

## 주요 기능 (5단계 파이프라인)

1. **1단계 — 입력 자료 파싱 및 주장-인용 매핑 (`parsers/`)**
   - `.pdf` (`PyMuPDF` + `pdfplumber` + **스캔/통이미지·도표 PDF용 멀티모달 Vision 하이브리드 파싱**), `.pptx` (`python-pptx`), `.docx` (`python-docx` + `word/footnotes.xml`) 지원
   - 종양학(`mPFS`, `mOS`, `ORR`, `irAE`), 심혈관/대사(`MACE`, `LDL-C`, `HbA1c`, `eGFR`), 면역(`ACR20/50/70`, `PASI`, `DAS28`) 등 다질환 임상 신호 추출 및 **동일 문구·동일 문헌 반복 주장 자동 병합**
   - 위첨자 인용(`68%¹˒²`) 분리(`m²`/`10⁹/L` 단위 보호), 단일 참고문헌 자동 매핑, **추출 0건 시 Fail-Fast 안전 중단**
2. **2단계 — 서지정보 정규화 및 로컬 논문 우선 매칭 (`retrievers/`)**
   - `제목`, `제1저자`(하이픈 이니셜 포함), `저널명`, `출판연도`, `권(Volume)`, `페이지`, `DOI`, `PMID`, `PMCID` 정규화
   - 로컬 폴더(`--ref-dir`, 기본 `PROJECT_ROOT/input/references/`) 우선 매칭 및 **2단 학술지 논문 PDF 컬럼 정렬 + `pdfplumber` 통계 표 추출(`retrievers/paper_parser.py`)**
3. **3단계 — 외부 학술 DB 폴백 수집 및 캐싱 (`retrievers/manager.py`)**
   - **1순위 PubMed (NCBI E-utilities)**: PMID, DOI, `저널/저자+연도+권+시작페이지`, 제목·저자 조합 검색 및 후보 서지 교차검증(`NCBI_API_KEY` 지원, Rate Limit 준수)
   - **2순위 오픈액세스 (Europe PMC / NCBI PMC / Unpaywall / OpenAlex Works)**: 합법적 Full-Text XML 및 OA PDF 자동 다운로드 (플레이스홀더 이메일 자동 차단 및 이메일 없이 동작하는 OpenAlex 폴백 지원)
   - **3순위 Google Scholar (선택)**: `--enable-scholar` 활성 시에만 동작하며, 차단/CAPTCHA 감지 시 즉시 안전 중단 (`SERPAPI_API_KEY` 연동 지원)
   - 확보 결과는 `CACHE_DIR/papers/`에 캐싱되며, 초록만 확보된 경우 `ABSTRACT_ONLY` / `MISSING_FULLTEXT`로 명확히 분류
4. **4단계 — 임상시험 특화 팩트체크 검증 엔진 (`verifier/`)**
   - **Antigravity 앱(2.0) / IDE 네이티브 모드** 또는 계약된 **Gemini API** / **Vertex AI** (`google-genai` 공식 SDK) Structured Output 기반 정밀 대조
   - 4대 필수 기준 평가: ① 수치 정확성(`N`, `p-value`, `HR`, `OR`, `RR`, `95% CI`, `IQR`, 중앙값, 용량·기간, 표/차트 오타), ② 통계적 유의성·비열등성·하위군 과장 해석, ③ 연구 설계(논문 제목 포함)·분석군 분모 혼동, ④ 안전성·단서 조항 누락
   - **제로트러스트 4중 가드레일**:
     - `verify_quote_in_source`: 문자열 유사도(`>=88%`) 통과 후에도 **인용구 내 모든 숫자 토큰 및 부등호 방향(`<`, `<=`, `>`, `>=`, `=`) 100% 정확 일치** 강제
     - **다중 인용 누수 차단**: 주장이 인용한 여러 논문 중 일부라도 `MISSING_FULLTEXT` 또는 `ABSTRACT_ONLY`이면 `일치(Verified)` 차단
     - **허위 불일치·무관 인용구 방어**: 검증 실패 인용구 기반 `불일치` 판정 강등 및 `quote_relevant_to_claim` 주장 관련성 식별
     - **판정 일관성 보정**: 오타·분모 불일치·해석 주의가 있으면 `ABSTRACT_ONLY`라도 `부분일치/주의`로 상향 분류
5. **5단계 — 마크다운 & CSV 검사 보고서 생성 (`reporter/`)**
   - `OUTPUT_DIR/report_<파일명>_<확장자>_<YYYYMMDD_HHMMSS>.md` (+ 동명의 Excel/Veeva 검토용 **UTF-8 BOM `.csv`** 동시 생성)
   - `ABSTRACT_ONLY` 반복 상세 블록 `<details>` 접기 및 반복 등장 페이지 병합 표시로 검수 가독성 개선

---

## 실행 방법

### 방법 A (기본 · 권장): 일반 Antigravity 앱(2.0) 또는 Antigravity IDE에서 실행 (API 키 불필요)

IDE 기능이 없는 **일반 Antigravity 앱(하얀색 아이콘, Antigravity 2.0 데스크톱 앱)**과 **Antigravity IDE**는 동일한 에이전트 도구와 워크스페이스 커스터마이징(`GEMINI.md`, `.agents/skills/clinical-factcheck/SKILL.md`)을 공유하므로 **100% 동일하게 작동**합니다.

1. **사전 준비 (대상 PC)**: **Python 3.10 이상**을 설치합니다 (`scripts/ide_helper.py` 실행용).
2. **프로젝트 등록**:
   ```bash
   git clone https://github.com/choiwoo01/paper-pj.git
   ```
   - **일반 Antigravity 앱(하얀색 아이콘)**: 좌측 **Projects**에서 `paper-pj` 폴더 추가·선택 (**Skills & Customizations**에서 `clinical-factcheck` 스킬 인식 확인 가능).
   - **Antigravity IDE**: `paper-pj` 폴더를 워크스페이스로 열기.
3. **최초 1회 환경 세팅**: 채팅창에 **`"초기 환경 세팅해줘"`** 요청 또는 `.\run.bat --setup` (macOS/Linux: `./run.sh --setup`) 1회 실행.
4. **팩트체크 실행**: 브로셔(`.pdf`, `.pptx`, `.docx`)를 `paper-pj/input/` 폴더에 넣은 뒤(또는 `@` 멘션/드래그 첨부 후) **`"input 폴더의 brochure.pdf 팩트체크해줘"`** 요청.
   - `scripts/ide_helper.py inspect`가 결정적 후보 주장 스켈레톤(`deterministic_claims`)과 스캔 이미지를 추출해 실행 간 편차를 줄여 줍니다.

#### 사용 시 참고할 점 2가지
- **외부 논문 조회 승인**: Antigravity 앱 설정(**Settings**)에서 터미널 샌드박스(`Terminal Sandbox`)가 켜져 있으면 2~3단계(`PubMed` / `Europe PMC` / `Unpaywall` / `OpenAlex` 논문 조회)에서 네트워크 접근 확인 요청이 뜰 수 있습니다. 이때 허용해 주시면 정상적으로 논문을 가져옵니다.
- **파일 위치**: `Non-Workspace File Access` 설정에 따라 바탕화면 등 외부 경로 파일 접근 시 매번 확인이 뜰 수 있으므로, 검수할 브로셔는 `paper-pj/input/` 폴더(원문 PDF가 있으면 `paper-pj/input/references/`)에 넣어두는 것이 가장 매끄럽습니다.

---

### 방법 B: 터미널 CLI 및 Windows 드래그앤드롭 실행

- **Windows 드래그앤드롭**: 탐색기에서 브로셔 파일(`.pdf`, `.pptx`, `.docx`)을 `run.bat` 아이콘 위에 끌어다 놓으면 자동으로 `--input` 실행을 수행합니다.

```powershell
# Antigravity SDK(pip install google-antigravity) 또는 .env 설정 기반 실행
.\run.bat --input "brochure.pdf"

# 기존 API 키로 실행하고 싶을 때 (--backend gemini / --model gemini-2.5-flash)
.\run.bat --backend gemini --model gemini-2.5-flash --input "brochure.pdf"

# 별도 프로젝트 폴더(--project-dir) 지정 실행
.\run.bat --project-dir "D:\FactCheckData" --input "brochure.pptx"
```

---

## 현업 활용 포지셔닝 및 엔터프라이즈 보안 거버넌스

- **권장 활용 범위 (1차 사전 스크리닝 / Pre-MLR Check)**:
  - 본 도구는 메디컬 라이터·의학부 학술팀이 시니어 리뷰나 공식 MLR(Veeva Vault PromoMats 등) 상정 전에 **수치 오기, 표 분모 혼동, 하위군 과장, 오타, 참고문헌 누락을 1차로 걸러내는 사전 검수 보조 엔진**으로 최적화되어 있습니다.
  - 유료 저널(Paywall) 비중이 높으므로 보유한 원저 PDF를 `input/references/`에 함께 넣어두고 `--resume` 워크플로우와 병행할 때 가장 높은 정확도를 발휘합니다.
- **대외비·미출시 신약 자료 보안 기준**:
  - 외부 학술 DB(PubMed 등)로는 정규화된 서지정보(`NormalizedCitation`)만 전달되어 브로셔 본문이 검색 API로 유출되지 않습니다.
  - 다만 **브로셔 본문·차트 이미지는 선택한 LLM으로 전달**되므로, 미공개 신약이나 대외비 프로모션 자료를 기업 환경에서 정식 검수할 때는 일반 데스크톱/개인 계정 대신 **사내 계약된 GCP Vertex AI(`LLM_BACKEND=vertex`, VPC-SC 및 Zero Data Retention 정책 적용)** 백엔드를 사용하세요.

---

## 다른 PC 이전 및 CLI 옵션 요약

- `run.bat`(Windows) 및 `run.sh`(macOS/Linux)는 다른 PC에서 복사된 `.venv`가 깨져 있으면 자동 재생성합니다.
- 최초 세팅 및 진단: `.\run.bat --setup`, `.\run.bat --setup --project-dir "D:\FactCheckData"`, `.\run.bat --check-config`

| 옵션 | 설명 | 기본값 |
| :--- | :--- | :--- |
| `--input`, `-i` | 검증 대상 문서 경로 (`.pdf`, `.pptx`, `.docx`) | - |
| `--setup` | 새 PC 또는 지정 `--project-dir`에 폴더 구조와 `.env` 생성 | `false` |
| `--check-config` | 해석된 경로, `.env`, LLM/프록시 설정 진단 출력 | `false` |
| `--project-dir`, `-p` | 데이터 폴더(`input`, `output`, `cache`, `workspace`, `logs`) 기준 루트 | `APP_ROOT` 또는 `.env` |
| `--ref-dir`, `-r` | 로컬 참고 논문 PDF/XML 폴더 | `INPUT_DIR/references` |
| `--output`, `-o` | 마크다운(`.md`) 및 CSV(`.csv`) 출력 폴더 | `PROJECT_ROOT/output` |
| `--resume` | 중단 지점 재개 및 신규 추가 PDF 관련 주장 자동 재검증 | `false` |
| `--enable-scholar` / `--disable-scholar` | Google Scholar 보조 검색 활성화/비활성화 | `.env` 설정(`false`) |
| `--backend` | LLM 백엔드 (`antigravity` \| `gemini` \| `vertex`) | `antigravity` |
| `--model` | Gemini API/Vertex 모델명 (예: `gemini-2.5-flash`, `gemini-2.5-pro`) | `gemini-2.5-flash` |
| `--offline` | 외부 API/LLM 없이 디지털 문서 + 로컬 참고문헌만으로 드라이런 | `false` |

---

## 정량 벤치마크 및 테스트 실행

다질환(종양학·심혈관·내분비·면역) × 3종 포맷(`.pptx`, 2단 논문 `.pdf`, `.docx`) × 적대적 수치 환각 12건을 대상으로 한 내장 벤치마크(`scripts/run_benchmark.py`) 실측 결과입니다:

| 평가 지표 | 실측 결과 |
| :--- | :---: |
| 평가 대상 임상 주장 (4개 시나리오) | 24건 |
| 결함 검출률 (Recall) | **100.0% (16/16)** |
| 결함 정밀도 (Precision) | **100.0%** |
| 정상 주장 오탐률 (False Positive Rate) | **0.0% (0/8)** |
| 5단계 판정 등급 정확 일치율 | **100.0% (24/24)** |
| 적대적 수치·부등호 환각 차단율 (`HR 0.72` vs `0.78` 등) | **100.0% (8/8)** |
| 정상 표기 변형(en-dash·천 단위 콤마·줄바꿈·`≤`) 허용률 | **100.0% (4/4)** |
| 2단 논문 PDF 통계 표 추출 / 반복 주장 병합 / CSV 요약 생성 | **모두 PASS** |

```powershell
# 1. 가상 임상시험 강연자료 및 모의 논문 PDF 생성
.\.venv\Scripts\python.exe scripts/generate_samples.py

# 2. 단위·통합 및 제로트러스트 테스트 실행 (32개 테스트)
.\.venv\Scripts\pytest.exe -v

# 3. 다질환·다포맷 정량 벤치마크 실행
.\.venv\Scripts\python.exe scripts/run_benchmark.py
```
