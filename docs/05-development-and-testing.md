# 05. 개발 · 테스트 및 유지보수 가이드

이 문서는 로컬 개발 환경 구성, 샘플 데이터 기반 오프라인 검증, `pytest` 테스트 스위트 구조 및 LLM 클라이언트·파서·리트리버 확장 방법을 설명합니다.

---

## 1. 개발 환경 구성

- **지원 Python 버전**: Python `>=3.10` ([`pyproject.toml`](../pyproject.toml))
- **주요 의존성 ([`requirements.txt`](../requirements.txt))**:
  - **문서 파싱**: `PyMuPDF>=1.24.0`, `pdfplumber>=0.11.0`, `python-pptx>=1.0.0`, `python-docx>=1.1.2`, `lxml>=5.2.0`
  - **LLM / CLI / 설정**: `google-genai>=1.5.0`, `pydantic>=2.7.0`, `pydantic-settings>=2.3.0`, `python-dotenv>=1.0.1`, `typer>=0.12.0`, `rich>=13.7.0`
  - **검색 / 매칭 / 네트워크**: `httpx>=0.27.0`, `tenacity>=8.3.0`, `rapidfuzz>=3.9.0`
  - **테스트 및 픽스처**: `pytest>=8.2.0`, `reportlab>=4.2.0`
- **콘솔 스크립트 진입점**: `pip install -e .` 설치 시 `clinical-fact-check` 명령(`main:app`)을 사용할 수 있습니다.

```powershell
# Windows 가상환경 생성/검증 및 테스트 실행
.\run.bat --check-config
.\.venv\Scripts\pytest.exe -v
```

---

## 2. 샘플 데이터 생성 및 오프라인 드라이런

[`scripts/generate_samples.py`](../scripts/generate_samples.py)를 실행하면 실제 약물명이 아닌 가상의 임상시험 브로셔·강연자료(`samples/sample_lecture.pptx`, `samples/sample_brochure.docx`, `samples/sample_brochure.pdf`)와 모의 참고논문 PDF(`samples/references/`)를 생성할 수 있습니다.

```powershell
# 1. 샘플 자료 및 모의 논문 PDF 생성
.\.venv\Scripts\python.exe scripts/generate_samples.py

# 2. API 키 없이 오프라인 전체 파이프라인 검증
.\.venv\Scripts\python.exe main.py --input samples/sample_lecture.pptx --ref-dir samples/references --output ./output --offline
```

---

## 3. 테스트 스위트 구조 (`tests/`)

현재 테스트 스위트는 총 **8개 테스트 모듈 / 26개 테스트 함수**로 구성되어 있으며 외부 네트워크나 유료 API 키 없이도 모의 객체(`MockTransport`, 가짜 SDK/LLM 클라이언트)로 전 단계를 검증합니다.

| 테스트 파일 | 테스트 수 | 주요 검증 대상 |
| :--- | :---: | :--- |
| `tests/conftest.py` | - | 공통 로거(`test_logger`) 및 세션/모듈 픽스처 |
| `tests/test_parsers.py` | 5 | 유니코드 위첨자/단위 보존, PPTX 슬라이드 지역 각주 매핑, DOCX `word/footnotes.xml` 및 본문 `References` 제외, PDF 위첨자/하단 각주 분리 |
| `tests/test_citation_normalizer.py` | 3 | Vancouver(DOI/PMID), `Author (Year)`, 짧은 각주 형식 정규화 |
| `tests/test_local_matcher.py` | 1 | 로컬 폴더 DOI → PMID → 제목 유사도 우선 매칭 |
| `tests/test_retriever_fallback.py` | 3 | PubMed → Europe PMC XML 및 캐시, Paywall + Scholar CAPTCHA 즉시 안전 스킵, Unpaywall OA PDF 다운로드 |
| `tests/test_verifier.py` | 4 | 오프라인 규칙 검증기(일치/수치오기/과장), `ABSTRACT_ONLY` 격하 + 인용구 환각 교차검증, `MISSING_FULLTEXT` 즉시 `확인 불가` 처리, `verify_quote_in_source` 대시/공백 정규화 |
| `tests/test_reporter.py` | 1 | 종단간(End-to-End) 파이프라인 실행, 마크다운 4대 섹션 생성, 신규 PDF 추가 후 `--resume` 재검증 업그레이드 |
| `tests/test_zero_trust_and_portability.py` | 5 | 통이미지 스캔 PDF의 오프라인 Fail-Fast 및 Vision 파싱, 주장 0건 Fail-Fast 실패 보고서, 하이픈 저자(`J-J Cha`)+Title-First 및 PubMed 권/페이지 검색, 허위 인용구 강등, 알파벳 각주(`ᵃ`) 및 `--setup --project-dir` PC 이식성 |
| `tests/test_ide_skill_and_antigravity_backend.py` | 4 | 기본 백엔드 `antigravity` 확인, `AntigravitySDKClient` 미설치 안내 및 모의 SDK 파싱, `ide_helper.py` API 키 없는 End-to-End 3단계(`inspect`→`fetch-papers`→`finalize-report`), `GEMINI.md` 및 `SKILL.md` 유효성 |

---

## 4. LLM 백엔드 구현 (`utils/llm_client.py`)

`build_llm_client(settings, logger)`는 다음 3종 클라이언트 중 하나를 생성합니다.

1. **`AntigravitySDKClient`** (`--backend antigravity`, `--offline` 미사용 시):
   - `google.antigravity` (`Agent`, `LocalAgentConfig`)를 동적 임포트합니다. 미설치 시 Antigravity 앱/IDE 채팅 모드 사용법과 SDK 설치 안내를 포함한 `RuntimeError`를 발생시킵니다.
   - 이미지 파싱(`generate_structured_from_image`) 시 `work_dir/_tmp_vision/`에 임시 이미지를 기록한 뒤 에이전트에 파일 읽기를 지시하고 `finally`에서 즉시 삭제합니다.
2. **`GoogleGenAIClient`** (`--backend gemini` 또는 `--backend vertex`):
   - `google-genai` 공식 SDK에 `create_http_client(settings, timeout=120.0)`(사내 프록시·SSL 컨텍스트 포함)을 연결합니다.
   - `--backend gemini` 실행 시 일시적 모델 오류(`404`, `429`, `500`, `502`, `503`, `504`, `unavailable`, `deadline_exceeded`, `high demand`, `rate limit`, `resource exhausted`)가 발생하면 설정 모델에서 다음 폴백 후보 순으로 자동 전환합니다:
     `gemini-3.5-flash` → `gemini-3.1-flash-lite` → `gemini-3.8-flash` → `gemini-4-hydrogen` → `gemini-3-flash-preview`.
3. **`OfflineHeuristicLLMClient`** (`--offline`):
   - 정규표현식으로 `N`, `HR`, `95% CI`, `개월(months)`, `p-value`, 하위군/탐색적 과장 단서를 대조하고 `_find_best_matching_sentence`로 원문 발췌문을 선택해 네트워크/API 키 없이도 파이프라인을 검증합니다.

---

## 5. 모듈 확장 가이드

- **새 문서 포맷 파서 추가**:
  1. `parsers/base.py`의 `BaseDocumentParser`를 상속하는 파서를 작성해 `ParsedDocument`를 반환하도록 구현합니다.
  2. `parsers/base.py`의 `get_parser()` 확장자 분기에 등록하고, 필요 시 `scripts/ide_helper.py inspect`의 비-PDF 분기 연동 여부를 확인합니다.
- **새 학술 DB / 사내 문헌 저장소 추가**:
  1. `utils/http_client.py`의 `create_http_client(settings)`를 공유받아 사내 프록시·CA 설정을 자동 준수하도록 구현합니다.
  2. 서지정보 파라미터는 반드시 `NormalizedCitation`만 받도록 제한해 데이터 격리 경계를 지킵니다.
  3. `retrievers/manager.py`의 `RetrievalManager.retrieve_paper()` 폴백 체인에 연결합니다.
- **임상 검증 기준 또는 스키마 수정**:
  1. `schemas.py`의 `LLMClaimVerificationResponse`를 수정할 때는 GCP Vertex AI JSON Schema 제약(`dict`·복잡 `Union` 지양, 평탄화 구조)을 유지해야 합니다.
  2. 동시에 `.agents/skills/clinical-factcheck/references/schemas_guide.md`와 `verifier/prompts.py`를 함께 갱신해 CLI 모드와 Antigravity Native 모드의 출력 계약을 일치시키세요.
