# 임상시험 인용 자료 자동 팩트체크 시스템 (`clinical-fact-checker`)

임상시험 논문을 인용한 제약·바이오 브로셔 및 심포지엄 강연자료(`.pdf`, `.pptx`, `.docx`)의 주장이 실제 참고 논문과 정확히 일치하는지 자동 검증하고, **마크다운(`.md`) 감사 보고서**를 생성하는 로컬 실행형 파이썬 + Antigravity 에이전트 도구입니다.

> [!NOTE]
> **별도 AI API 키 없이 바로 사용 가능**: 기본 실행 모드(`LLM_BACKEND=antigravity`)는 **일반 Antigravity 앱(Antigravity 2.0 데스크톱 앱, 하얀색 아이콘)**과 **Antigravity IDE** 모두에서 앱에 로그인된 모델과 사용량만으로 동일하게 작동합니다.

---

## 상세 문서 (`docs/`)

전체 아키텍처, Antigravity 앱(2.0) 실행 가이드, 데이터 스키마, 보안·제로트러스트 정책은 [`docs/`](docs/README.md) 디렉토리에서 확인하실 수 있습니다.

| 문서 | 내용 |
| :--- | :--- |
| [docs/README.md](docs/README.md) | 전체 문서 목차 및 독자별 빠른 시작 경로 |
| [docs/01-antigravity-app-guide.md](docs/01-antigravity-app-guide.md) | **일반 Antigravity 앱(2.0) 및 IDE 기준 설치·실행·운영 가이드** |
| [docs/02-architecture-and-pipeline.md](docs/02-architecture-and-pipeline.md) | 5단계 파이프라인 아키텍처, 파서·리트리버·검증 가드레일 설계 |
| [docs/03-data-schemas-and-cli.md](docs/03-data-schemas-and-cli.md) | Pydantic 데이터 스키마, `workspace/` 중간 산출물, CLI/`ide_helper.py`·`.env` 레퍼런스 |
| [docs/04-security-zero-trust-and-corporate.md](docs/04-security-zero-trust-and-corporate.md) | 데이터 격리 경계, 제로트러스트 3중 가드레일, 사내 프록시·SSL·Git 보안 |
| [docs/05-development-and-testing.md](docs/05-development-and-testing.md) | 개발 환경, 샘플 데이터 생성, `pytest` 테스트 스위트 및 확장 가이드 |

---

## 주요 기능 (5단계 파이프라인)

1. **1단계 — 입력 자료 파싱 및 주장-인용 매핑 (`parsers/`)**
   - `.pdf` (`PyMuPDF` + `pdfplumber` + **스캔/통이미지·도표 PDF용 멀티모달 Vision 하이브리드 파싱**), `.pptx` (`python-pptx`), `.docx` (`python-docx` + `word/footnotes.xml`) 지원
   - 디지털 텍스트가 없는 스캔/디자인 PDF에서도 본문·표·**막대/선 그래프 내부 수치**·상단/하단 서지 배너·기호 각주(`ᵃ`, `*`)를 추출
   - 위첨자 인용(`68%¹˒²`) 분리, 단일 참고문헌 브로셔 자동 매핑, 슬라이드별 각주 중복 제거 지원
   - **Fail-Fast 안전장치**: 추출된 주장이 `0건`이면 정상 종료하지 않고 즉시 실패 보고서와 오류를 반환해 거짓 안전 판정 방지
2. **2단계 — 서지정보 정규화 및 로컬 논문 우선 매칭 (`retrievers/`)**
   - `제목`, `제1저자`(한국/아시아 하이픈 이니셜 `J-J Cha` 포함), `저널명`, `출판연도`, `권(Volume)`, `페이지`, `DOI`, `PMID`, `PMCID` 정규화
   - 로컬 폴더(`--ref-dir`, 기본 `PROJECT_ROOT/input/references/`) 우선 매칭
3. **3단계 — 외부 학술 DB 폴백 수집 및 캐싱 (`retrievers/manager.py`)**
   - **1순위 PubMed (NCBI E-utilities)**: PMID, DOI, `저널/저자+연도+권+시작페이지`, 제목·저자 조합 검색 및 후보 서지 교차검증(`NCBI_API_KEY` 지원, Rate Limit 준수)
   - **2순위 오픈액세스 (Europe PMC / NCBI PMC / Unpaywall)**: 합법적 Full-Text XML 및 OA PDF 자동 다운로드
   - **3순위 Google Scholar (선택)**: `--enable-scholar` 활성 시에만 동작하며, 차단/CAPTCHA 감지 시 즉시 안전 중단 (`SERPAPI_API_KEY` 연동 지원)
   - 확보 결과는 `CACHE_DIR/papers/`에 캐싱되며, 초록만 확보된 경우 `ABSTRACT_ONLY` / `MISSING_FULLTEXT`로 명확히 분류
4. **4단계 — 임상시험 특화 팩트체크 검증 엔진 (`verifier/`)**
   - **Antigravity 앱(2.0) / IDE 네이티브 모드** 또는 계약된 **Gemini API** / **Vertex AI** (`google-genai` 공식 SDK) Structured Output 기반 정밀 대조
   - 4대 필수 기준 평가: ① 수치 정확성(`N`, `p-value`, `HR`, `OR`, `95% CI`, 중앙값, 용량·기간, 표/차트 오타), ② 통계적 유의성·하위군/비유의 결과 과장 해석, ③ 연구 설계·분석군(`ITT`/`PP`/하위집단 모수) 혼동, ④ 안전성·단서 조항 누락
   - **환각 방지 제로트러스트 가드레일**: `ABSTRACT_ONLY` 문헌에 대한 성급한 `일치` 차단 및 근거 인용구(`Verbatim Quote`) 원문 대조 미확인·누락 시 `일치` 등급 자동 강등(`부분일치/주의`)
5. **5단계 — 마크다운 검사 보고서 생성 (`reporter/`)**
   - `OUTPUT_DIR/report_<파일명>_<확장자>_<YYYYMMDD_HHMMSS>.md` 생성
   - ① 요약 대시보드 → ② 심각도순 우선 검토 항목 → ③ 페이지/슬라이드별 원문 대조 및 수정 권고안 → ④ 참고문헌 확보 이력(Audit Log) 및 수동 PDF 추가 체크리스트

---

## 실행 방법

### 방법 A (기본 · 권장): 일반 Antigravity 앱(2.0) 또는 Antigravity IDE에서 실행 (API 키 불필요)

IDE 기능이 없는 **일반 Antigravity 앱(하얀색 아이콘, Antigravity 2.0 데스크톱 앱)**과 **Antigravity IDE**는 동일한 에이전트 도구와 워크스페이스 커스터마이징(`GEMINI.md`, `.agents/skills/clinical-factcheck/SKILL.md`)을 공유하므로 **100% 동일하게 작동**합니다.

1. **사전 준비 (대상 PC)**
   - 해당 PC에 **Python 3.10 이상**을 설치합니다. (`scripts/ide_helper.py` 실행용)
2. **프로젝트 등록**
   - GitHub에서 프로젝트를 받거나 폴더를 복사합니다:
     ```bash
     git clone https://github.com/choiwoo01/paper-pj.git
     ```
   - **일반 Antigravity 앱(하얀색 아이콘)**: 좌측 사이드바의 **Projects**에서 `paper-pj` 폴더를 추가하고 선택합니다. (좌측 **Skills & Customizations** 메뉴에서 `clinical-factcheck` 스킬 인식 여부를 확인할 수 있습니다.)
   - **Antigravity IDE**: `paper-pj` 폴더를 워크스페이스로 엽니다.
3. **최초 1회 환경 세팅**
   - 프로젝트 채팅창에 **`"초기 환경 세팅해줘"`**라고 요청하거나, 폴더 안에서 아래 명령을 1회 실행해 `.venv`와 데이터 폴더를 초기화합니다:
     - Windows: `.\run.bat --setup`
     - macOS/Linux: `chmod +x run.sh && ./run.sh --setup`
4. **팩트체크 실행**
   - 검수할 브로셔/강연자료(`.pdf`, `.pptx`, `.docx`)를 `paper-pj/input/` 폴더에 넣은 뒤(또는 채팅창에 `@` 멘션이나 드래그로 첨부한 뒤) 아래와 같이 입력합니다:
     > `"input 폴더의 brochure.pdf 팩트체크해줘"`
   - 내부적으로 `scripts/ide_helper.py`가 스캔 이미지 렌더링(`inspect`), PubMed/Europe PMC/Unpaywall 논문 수집(`fetch-papers`), 원문 인용구 교차검증 및 마크다운 보고서 생성(`finalize-report`)을 처리하고, 시각 판독과 임상 판정은 Antigravity 앱/IDE에 로그인된 모델과 사용량으로 수행됩니다.

#### 사용 시 참고할 점 2가지
- **외부 논문 조회 승인**: Antigravity 앱 설정(**Settings**)에서 터미널 샌드박스(`Terminal Sandbox`)가 켜져 있으면 2~3단계(`PubMed` / `Europe PMC` / `Unpaywall` 논문 조회)에서 네트워크 접근 확인 요청이 뜰 수 있습니다. 이때 허용해 주시면 정상적으로 논문을 가져옵니다.
- **파일 위치**: `Non-Workspace File Access` 설정에 따라 바탕화면 등 외부 경로 파일 접근 시 매번 확인이 뜰 수 있으므로, 검수할 브로셔는 `paper-pj/input/` 폴더(원문 PDF가 있으면 `paper-pj/input/references/`)에 넣어두는 것이 가장 매끄럽습니다.

---

### 방법 B: 터미널 CLI 실행 (SDK 또는 외부 Gemini/Vertex API 키 사용 시)

```powershell
# Antigravity SDK(pip install google-antigravity) 또는 .env 설정 기반 실행
.\run.bat --input "brochure.pdf"

# 기존 API 키를 지정해 실행하고 싶을 때 (--backend gemini / --model gemini-4-hydrogen)
.\run.bat --backend gemini --model gemini-4-hydrogen --input "brochure.pdf"

# 별도 프로젝트 폴더(--project-dir) 지정 실행 (어느 디렉토리에서 실행해도 동일)
.\run.bat --project-dir "D:\FactCheckData" --input "brochure.pptx"
```

---

## 다른 PC 이전 및 초기 세팅 (위치 독립 실행)

이 프로젝트 폴더를 다른 Windows 또는 macOS 노트북으로 복사해 옮기더라도 **코드 수정이나 절대 경로 수정 없이** 바로 실행할 수 있습니다. `run.bat`(Windows) 및 `run.sh`(macOS/Linux)는 다른 PC에서 복사된 `.venv`가 깨져 있으면 **자동으로 삭제 후 현재 PC의 Python으로 가상환경을 재생성**합니다.

**Windows (PowerShell / CMD)**
```powershell
# 1. 기본 폴더(input, output, cache, workspace, logs)와 .env 생성
.\run.bat --setup

# (선택) 데이터를 다른 드라이브나 별도 작업 폴더(예: D:\FactCheckData)에 두고 싶을 때
.\run.bat --setup --project-dir "D:\FactCheckData"

# 2. 현재 적용된 경로·API 키·프록시 상태 진단
.\run.bat --check-config
```

**macOS / Linux**
```bash
chmod +x run.sh
./run.sh --setup
# 또는 별도 데이터 경로 지정: ./run.sh --setup --project-dir ~/FactCheckData
./run.sh --check-config
```

### `.env` 환경변수 및 실행 모드 설정 (선택)

- **기본값 (`LLM_BACKEND=antigravity`)**: API 키 불필요 (Antigravity 앱/IDE 채팅 스킬 실행 또는 `pip install google-antigravity`)
- **외부 Gemini Developer API (`--backend gemini`)**:
  ```dotenv
  LLM_BACKEND=gemini
  GEMINI_API_KEY=발급받은_API_키
  GEMINI_MODEL=gemini-3.5-flash   # 또는 gemini-4-hydrogen 등
  ```
- **Google Cloud Vertex AI (`--backend vertex`)**:
  ```dotenv
  LLM_BACKEND=vertex
  GOOGLE_CLOUD_PROJECT=사내_GCP_프로젝트_ID
  GOOGLE_CLOUD_LOCATION=us-central1
  GEMINI_MODEL=gemini-3.5-flash
  ```
  > Vertex AI 사용 시 터미널에서 `gcloud auth application-default login`으로 사전에 ADC 인증을 완료해야 합니다.

---

## 주요 CLI 옵션

| 옵션 | 설명 | 기본값 |
| :--- | :--- | :--- |
| `--input`, `-i` | 검증 대상 문서 경로 (`.pdf`, `.pptx`, `.docx`; 파일명만 입력 시 `INPUT_DIR` 자동 탐색) | - |
| `--setup` | 새 PC 또는 지정 `--project-dir`에 데이터 폴더 구조와 `.env` 생성 | `false` |
| `--check-config` | 현재 해석된 폴더 경로, `.env`, API 키/프록시 설정 진단 출력 | `false` |
| `--project-dir`, `-p` | 데이터 폴더(`input`, `output`, `cache`, `workspace`, `logs`) 기준 루트 지정 | `APP_ROOT` 또는 `.env` |
| `--env-file` | 사용할 `.env` 파일 경로 직접 지정 | 자동 탐색 |
| `--ref-dir`, `-r` | 로컬 참고 논문 PDF 폴더 | `INPUT_DIR/references` |
| `--output`, `-o` | 마크다운 보고서 출력 폴더 | `PROJECT_ROOT/output` |
| `--resume` | 이전 작업(`workspace`) 중단 지점부터 재개 및 신규 PDF 자동 재검증 | `false` |
| `--enable-scholar` / `--disable-scholar` | Google Scholar 보조 검색 활성화/비활성화 | `.env` 설정(`false`) |
| `--backend` | LLM 백엔드 지정 (`antigravity` \| `gemini` \| `vertex`) | `antigravity` |
| `--model` | Gemini API/Vertex 모델명 지정 (예: `gemini-3.5-flash`, `gemini-4-hydrogen`) | `gemini-3.5-flash` |
| `--offline` | 외부 API/LLM 호출 없이 디지털 문서 + 로컬 참고문헌만으로 드라이런 | `false` |

### 미확보 논문 수동 추가 후 재개 (`--resume`) 워크플로우
1. 1차 실행 후 보고서 하단의 **수동 PDF 업로드 필요 미확보 논문 체크리스트**를 확인합니다.
2. 확보되지 않은 논문 PDF를 `REF_DIR` 폴더(기본 `input/references/`)에 넣습니다.
3. Antigravity 채팅에서 `"input/references에 논문 PDF 추가했으니 이어서 재검증해줘"`라고 요청하거나, CLI에서 `--resume` 옵션을 붙여 재실행하면 새로 확보된 논문과 연결된 주장만 자동 재검증합니다.

---

## 사내 프록시 및 SSL 인증서 트러블슈팅

사내 방화벽(TLS Inspection / SSL 프록시) 환경에서 `CERTIFICATE_VERIFY_FAILED` 또는 연결 타임아웃이 발생하는 경우 `.env`에 아래 항목을 설정하세요.

```dotenv
HTTP_PROXY=http://proxy.company.com:8080
HTTPS_PROXY=http://proxy.company.com:8080
NO_PROXY=localhost,127.0.0.1,.company.com
REQUESTS_CA_BUNDLE=C:\certs\company-root-ca.pem
SSL_CERT_FILE=C:\certs\company-root-ca.pem
```
- `pip install` 단계에서 SSL 오류가 난다면 `pip install --cert C:\certs\company-root-ca.pem -r requirements.txt`로 설치하세요.
- **보안 격리 원칙**: 브로셔/강연자료 본문(및 스캔 이미지)은 사용자가 선택한 LLM(Antigravity 앱/IDE 또는 계약된 Gemini API/Vertex AI)으로만 전달되며, 외부 학술 DB(PubMed, Europe PMC, Unpaywall, Google Scholar)에는 정규화된 서지정보(`제목·저자·저널·연도·권·페이지·DOI·PMID`)만 전송됩니다.

---

## 샘플 데이터 생성 및 테스트 실행

```bash
# 1. 가상 임상시험 강연자료 및 모의 논문 PDF 생성
python scripts/generate_samples.py

# 2. 단위·통합 및 제로트러스트 테스트 실행
pytest -v

# 3. API 키 없이 오프라인 드라이런 검증
python main.py --input samples/sample_lecture.pptx --ref-dir samples/references --output ./output --offline
```
