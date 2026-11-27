# 임상시험 인용 자료 자동 팩트체크 문서 허브 (`docs/`)

이 디렉토리는 `clinical-fact-checker` 프로젝트의 사용법, 내부 아키텍처, 데이터 스키마, 보안·제로트러스트 정책 및 개발·테스트 방법을 정리한 공식 문서입니다.

- 프로젝트 루트 요약: [`../README.md`](../README.md)

---

## 실행 모드 한눈에 보기

이 프로젝트는 동일한 파싱·논문 수집·검증 가드레일·리포트 엔진 위에서 **3가지 실행 모드**(+ 오프라인 드라이런)를 지원합니다.

| 실행 모드 | API 키 필요 여부 | 동작 환경 | 핵심 구동 경로 |
| :--- | :---: | :--- | :--- |
| **Antigravity Native 모드 (기본 · 권장)** | **불필요** | 일반 **Antigravity 앱(2.0, 하얀색 아이콘)** 또는 **Antigravity IDE** | [`GEMINI.md`](../GEMINI.md) + [`.agents/skills/clinical-factcheck/SKILL.md`](../.agents/skills/clinical-factcheck/SKILL.md) + [`scripts/ide_helper.py`](../scripts/ide_helper.py) |
| **Antigravity SDK CLI 모드** | **불필요** (`google-antigravity` 필요) | 로컬 터미널 (`--backend antigravity`) | `main.py` → `FactCheckPipeline` → `AntigravitySDKClient` |
| **Gemini API / Vertex AI CLI 모드** | 필요 (`GEMINI_API_KEY` 또는 GCP ADC) | 로컬 터미널 (`--backend gemini` / `vertex`) | `main.py` → `FactCheckPipeline` → `GoogleGenAIClient` |
| **오프라인 드라이런 (`--offline`)** | 불필요 | 폐쇄망 / CI 테스트 | `main.py --offline` → `OfflineHeuristicLLMClient` |

지원 입력 문서 형식은 `.pdf`, `.pptx`, `.docx`이며, 출력 결과물은 `OUTPUT_DIR/report_<파일명>_<확장자>_<YYYYMMDD_HHMMSS>.md` 마크다운 보고서와 동명의 Excel·Veeva 호환 UTF-8 BOM `.csv` 요약 파일입니다.

---

## 문서 목차

| 번호 | 문서 | 핵심 내용 |
| :---: | :--- | :--- |
| **01** | [**Antigravity 앱(2.0) 및 IDE 사용 가이드**](01-antigravity-app-guide.md) | 일반 Antigravity 앱(하얀색 아이콘)과 IDE에서의 설치·실행 절차, 참고사항 2가지(`Terminal Sandbox`, `Non-Workspace File Access`), PC 이전, 드래그앤드롭 및 `--resume` 재검증 |
| **02** | [**아키텍처 및 5단계 파이프라인 설계**](02-architecture-and-pipeline.md) | 모듈 구성, Native/CLI 이중 아키텍처 흐름도, 2단 논문 PDF 표 파싱, 다중 인용·수치 가드레일, 체크포인트 재개 원리 |
| **03** | [**데이터 스키마 · 설정 · CLI 레퍼런스**](03-data-schemas-and-cli.md) | Pydantic 스키마 및 Enum, `workspace/` 중간 산출물, `main.py` · `ide_helper.py` CLI 옵션, `config.py` / `.env` 변수 |
| **04** | [**보안 · 제로트러스트 · 사내망 운영**](04-security-zero-trust-and-corporate.md) | 브로셔-학술 DB 데이터 격리 경계, 4중 제로트러스트 가드레일, 현업 보안 거버넌스(Vertex AI 권장), 사내 프록시·SSL |
| **05** | [**개발 · 테스트 및 유지보수 가이드**](05-development-and-testing.md) | 개발 환경 설정, 샘플 데이터 생성, 다질환 정량 벤치마크, `pytest` 테스트 스위트(32개 테스트) 구성 및 확장 방법 |

---

## 독자별 추천 열람 순서

1. **의학부 · MLR 브로셔 검수 담당자 (비개발자)**
   - [`01-antigravity-app-guide.md`](01-antigravity-app-guide.md) → [`04-security-zero-trust-and-corporate.md`](04-security-zero-trust-and-corporate.md)
   - 별도 API 키 없이 일반 Antigravity 앱(하얀색 아이콘)에서 `paper-pj/input/` 폴더에 브로셔를 넣고 채팅으로 바로 검증하는 방법을 안내합니다.
2. **사내 IT · 정보보안 담당자**
   - [`04-security-zero-trust-and-corporate.md`](04-security-zero-trust-and-corporate.md) → [`03-data-schemas-and-cli.md`](03-data-schemas-and-cli.md)
   - 외부 학술 DB로 원문 주장이 유출되지 않는 격리 구조, 사내 TLS 프록시/루트 CA 설정, GCP Vertex AI 연동을 다룹니다.
3. **파이썬 개발자 · 프로젝트 유지보수자**
   - [`02-architecture-and-pipeline.md`](02-architecture-and-pipeline.md) → [`03-data-schemas-and-cli.md`](03-data-schemas-and-cli.md) → [`05-development-and-testing.md`](05-development-and-testing.md)
   - 전체 5단계 코드 흐름, Pydantic 스키마 계약, 테스트 실행 및 새 파서/리트리버 확장 방법을 설명합니다.
