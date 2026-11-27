---
name: clinical-factcheck
description: >-
  Use this skill whenever the user asks to fact-check, verify, audit, or review
  clinical trial brochures, lecture slides, or medical documents (.pdf, .pptx, .docx)
  against primary scientific literature using Antigravity App (2.0) or Antigravity IDE's
  own model and quota without requiring external Gemini API keys.
---

# Clinical Trial Brochure Fact-Checking (Antigravity 앱 / IDE Native Mode)

이 스킬을 사용하면 별도의 `GEMINI_API_KEY`나 외부 LLM 과금 없이 **현재 Antigravity 앱(2.0) 또는 Antigravity IDE에 로그인된 모델과 사용량**만으로 임상 브로셔 팩트체크(스캔 PDF 시각 판독, 논문 검색, 임상 4대 기준 검증, 마크다운 리포트 생성)를 완수할 수 있습니다.

## 사전 스키마 참고
`step1_claims.json` 및 `step4_raw_verifications.json`의 정확한 JSON 형식은 [references/schemas_guide.md](./references/schemas_guide.md)를 확인하세요.

## 실행 절차 (5단계)

### 0단계: 가상환경 및 경로 확인
- 프로젝트 루트에 `.venv`가 없거나 다른 PC에서 복사되어 깨져 있다면 먼저 `.\run.bat --setup`(Windows) 또는 `./run.sh --setup`(macOS/Linux)을 실행해 현재 PC 환경으로 가상환경과 폴더를 초기화합니다.
- Python 실행 경로: Windows는 `.\.venv\Scripts\python.exe`, macOS/Linux는 `.venv/bin/python`을 사용합니다.

### 1단계: 문서 사전 파싱 및 스캔 페이지 이미지 렌더링 (API 키 미사용)
```powershell
.\.venv\Scripts\python.exe scripts/ide_helper.py inspect --input "<입력_파일_경로_또는_파일명>"
```
1. 출력된 `JOB_DIR`과 `INSPECT_JSON`(`step0_inspect.json`)을 `read_file`로 읽습니다.
2. `rendered_page_images`에 이미지 경로(`.jpg`)가 들어 있다면 각 이미지 파일을 **`read_file`로 직접 열람**하여 스캔본·차트·표를 시각적으로 판독합니다.
3. `step0_inspect.json`의 `deterministic_claims` / `deterministic_references`를 기본 골격으로 유지하고, 디지털 텍스트(`pages`) 및 이미지 판독 내용을 병합·보강하여 검증 대상 주장과 서지정보를 구조화해 `<JOB_DIR>/step1_claims.json`에 저장합니다:
   - 본문 헤드라인, 연구 설계/목적/결과, 막대/선 그래프 내부 수치(`[Chart: 제목] ...`, 오타 포함 원문 유지), Markdown 표의 각 데이터 행(`location_type="table"`), 표 하단 각주 단서(`context_text`에 포함)를 빠짐없이 `claims`에 담습니다.
   - 표지와 결론 배너 등에 문구와 연결 문헌이 100% 동일한 중복 주장이 등장할 경우 `duplicate_pages`에 페이지를 병합해 1건으로 기록합니다.
   - 상단/하단 서지 배너, 각주, References 목록에서 논문을 추출해 `references`에 담습니다. 브로셔 전체가 단일 논문만 인용하는 경우 인용 번호가 없는 주장에도 `reference_ids: ["ref_01"]`을 연결합니다.
   - **제로트러스트 규칙**: 추출 가능한 주장이 0건이라면 빈 파일로 넘어가지 말고 즉시 사용자에게 스캔 품질/문서 오류를 보고하고 중단합니다.

### 2~3단계: 로컬 논문 매칭 및 외부 학술 DB(PubMed / OA) 원문 확보 (API 키 미사용)
```powershell
.\.venv\Scripts\python.exe scripts/ide_helper.py fetch-papers --job-dir "<JOB_DIR>"
```
- 로컬 `--ref-dir`(`input/references/`)를 먼저 탐색하고, 없으면 PubMed → Europe PMC / PMC → Unpaywall 순으로 원문/초록을 조회합니다.
- 샌드박스가 네트워크를 차단해 `fetch-papers`가 실패하면 해당 명령만 `BypassSandbox: true`로 재실행합니다.
- 완료 후 `<JOB_DIR>/step2_3_papers.json`과 `<JOB_DIR>/step3_verification_inputs.json`을 읽습니다.

### 4단계: Antigravity 앱/IDE 모델 기반 임상시험 팩트체크 판정 (자체 사용량 사용)
`<JOB_DIR>/step3_verification_inputs.json`에서 `status == "READY_FOR_IDE_VERIFICATION"`인 모든 주장을 검토하여 `<JOB_DIR>/step4_raw_verifications.json`을 작성합니다.
- 반드시 임상시험 4대 검증 기준을 모두 평가하세요:
  1. **수치 정확성**: `N`, `p-value`, `HR`, `OR`, `RR`, `95% CI`, `IQR`, 중앙값, 백분율, 용량·투여기간, 차트/표 오타(`Odd raio`, `Effiacy` 등)
  2. **통계적 유의성 및 과장 해석**: 비유의 결과(`p >= 0.05`)의 단정/비열등성 미입증 상태의 동등 효과 표현, 탐색적/하위군/2차 평가변수 과장
  3. **연구 설계 및 대상군**: Phase(논문 제목 포함), RCT/관찰연구, ITT vs PP, 전체 무작위 배정 모수(`N`)와 하위군/완료군 분모 혼용
  4. **안전성 및 단서 조항**: 주요 이상반응(Grade ≥3 AE, irAE, 주요 독성 등) 및 제한 조건 누락 여부
- **판정 등급 (`verdict`)**: 아래 5개 정확한 문자열 중 하나만 사용합니다.
  - `'일치 (Verified)'`
  - `'부분일치/주의 (Partially Matched / Caveat Needed)'`
  - `'불일치 (Mismatch / Contradiction)'`
  - `'초록만 확인됨 (Abstract-Only - 전문 확인 필요)'`
  - `'확인 불가 (Unverifiable - 원문 미확보)'`
- **일관성 및 환각 방지 규칙**:
  - `evidence_quotes.verbatim_quote`에는 반드시 `step2_3_papers.json`의 논문 원문(`title` / `abstract_text` / `sections`)에 실제로 존재하는 원어 문장을 글자 하나 바꾸지 말고 그대로 발췌하세요.
  - 초록/원문에 해당 지표가 아예 기재되지 않은 주장에 대해서는 무관한 방법론 문장을 억지로 채우지 말고 `evidence_quotes: []`로 두고 `issue_categories`에 `"초록 미기재 항목"`을 명시하세요.
  - 오타, 표 분모 혼동, 해석 주의 등 수정·주의 사항이 확인되면 원문이 `ABSTRACT_ONLY`여도 `'부분일치/주의 (Partially Matched / Caveat Needed)'`로 분류하세요.

### 5단계: 제로트러스트 가드레일 적용 및 최종 마크다운 보고서 생성
```powershell
.\.venv\Scripts\python.exe scripts/ide_helper.py finalize-report --job-dir "<JOB_DIR>" --model-label "Antigravity Native (<사용_모델명>)"
```
- 파이썬 엔진이 자동으로 `verify_quote_in_source`(인용구 실존 교차검증)와 `ABSTRACT_ONLY` 격하 가드레일을 적용한 뒤 `output/report_<파일명>_<확장자>_<YYYYMMDD_HHMMSS>.md` 보고서를 생성합니다.
- 생성된 보고서 경로와 핵심 발견 사항(불일치·주의 건, 수동 PDF 확보 필요 논문)을 사용자에게 보고합니다.
