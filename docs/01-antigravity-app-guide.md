# 01. Antigravity 앱(2.0) 및 IDE 사용 가이드

이 문서는 별도의 `GEMINI_API_KEY` 없이 **일반 Antigravity 앱(Antigravity 2.0 데스크톱 앱, 하얀색 아이콘, IDE 기능 없음)**과 **Antigravity IDE**에서 임상시험 브로셔 팩트체크를 실행하는 방법을 다룹니다.

---

## 1. 일반 Antigravity 앱(2.0)에서 100% 동일하게 작동하는 이유

일반 Antigravity 앱(하얀색 아이콘)은 코드 에디터(VS Code) UI만 없을 뿐, **내부 에이전트 실행 엔진과 커스터마이징 시스템을 Antigravity IDE와 그대로 공유**합니다.

- **공통 에이전트 도구**: 파일 읽기(`read_file`), 파일 쓰기(`write_file`), 이미지 시각 판독(스캔 PDF JPEG 페이지 판독), 터미널 명령 실행(`run_command`)을 동일하게 사용합니다.
- **공통 워크스페이스 규칙·스킬 로딩**: 프로젝트를 열면 루트의 `GEMINI.md` 규칙과 `.agents/skills/clinical-factcheck/SKILL.md` 스킬을 자동으로 인식합니다.
- **IDE 전용 기능 미사용**: 자동완성(Tab), 인라인 코드 렌즈 등 코드 편집 UI에 전혀 의존하지 않습니다.

> [!TIP]
> 코드 수정 없이 브로셔나 강연자료만 검수하는 의학부·MLR 담당자에게는 오히려 화면이 단순한 일반 Antigravity 앱(2.0)이 더 편리합니다.

---

## 2. 최초 설치 및 실행 절차 (Windows / macOS 공통)

### 1단계: 사전 준비 (Python 3.10+)
대상 PC에 **Python 3.10 이상**이 설치되어 있어야 합니다(`scripts/ide_helper.py` 실행용).

```powershell
# Windows (PowerShell)
python --version
# 또는 py -3 --version

# macOS / Linux
python3 --version
```

### 2단계: 프로젝트 내려받기 및 앱에 등록
1. GitHub에서 저장소를 클론하거나 프로젝트 폴더를 복사합니다.
   ```bash
   git clone https://github.com/choiwoo01/paper-pj.git
   ```
2. **일반 Antigravity 앱(하얀색 아이콘)** 기준:
   - 좌측 사이드바의 **Projects** 메뉴에서 `paper-pj` 폴더를 추가하고 선택합니다.
   - 좌측 사이드바의 **Skills & Customizations** 메뉴에서 `clinical-factcheck` 스킬이 활성화되어 있는지 확인할 수 있습니다.
   - *(Antigravity IDE를 쓰는 경우에도 동일하게 `paper-pj` 폴더를 워크스페이스로 열면 됩니다.)*

### 3단계: 최초 1회 환경 세팅
가상환경(`.venv`)과 기본 폴더(`input`, `output`, `cache`, `workspace`, `logs`), `.env` 파일을 구성합니다.

- **방법 1 (채팅 요청)**: 프로젝트가 선택된 채팅창에 **"초기 환경 세팅해줘"**라고 입력합니다.
- **방법 2 (스크립트 직접 실행)**:
  ```powershell
  # Windows
  .\run.bat --setup
  ```
  ```bash
  # macOS / Linux
  chmod +x run.sh
  ./run.sh --setup
  ```

### 4단계: 브로셔 배치 및 팩트체크 요청
1. 검증할 브로셔나 심포지엄 슬라이드(`.pdf`, `.pptx`, `.docx`)를 `paper-pj/input/` 폴더에 복사합니다.
2. 이미 보유한 참고 논문 PDF 또는 XML 파일이 있다면 `paper-pj/input/references/` 폴더에 넣어둡니다.
3. Antigravity 채팅창에서 원하는 모델을 선택한 뒤 아래와 같이 입력합니다(또는 채팅창에 `@` 멘션·드래그로 파일을 첨부할 수도 있습니다):
   > `"input 폴더의 brochure.pdf 팩트체크해줘"`

에이전트는 다음 순서로 자동 진행합니다.
1. `scripts/ide_helper.py inspect` 실행 → 텍스트·표·각주·결정적 후보 주장 스켈레톤(`deterministic_claims`) 추출 및 스캔/차트 PDF 페이지 JPEG 이미지 렌더링
2. Antigravity 모델이 스켈레톤과 렌더링된 페이지 이미지를 판독해 주장·인용 서지정보를 `step1_claims.json`으로 구조화
3. `scripts/ide_helper.py fetch-papers` 실행 → 로컬 폴더 우선 매칭 후 PubMed / Europe PMC / NCBI PMC / Unpaywall / OpenAlex에서 원문·초록 확보
4. Antigravity 모델이 임상시험 4대 기준으로 각 주장을 판정하고 논문 원문 발췌문(`verbatim_quote`) 기록
5. `scripts/ide_helper.py finalize-report` 실행 → 제로트러스트 가드레일(수치·부등호 100% 대조, 다중 인용·초록 전용 격하) 적용 후 `output/` 폴더에 마크다운(`.md`) 보고서와 검토용 `.csv` 요약 파일 동시 생성

> [!TIP]
> **Windows 탐색기 드래그앤드롭 실행**: CLI 설정(`.env`)을 사용하는 환경에서는 탐색기에서 브로셔 파일(`.pdf`, `.pptx`, `.docx`)을 `run.bat` 아이콘 위에 끌어다 놓기만 해도 자동으로 `--input` 검증이 시작됩니다.

---

## 3. 사용 시 참고할 점 2가지

일반 Antigravity 앱 환경에서 처음 사용할 때 아래 두 가지 권한·경로 동작을 미리 알아두시면 막힘없이 진행할 수 있습니다.

### 참고 1. 외부 논문 조회 승인 (`Terminal Sandbox`)
- Antigravity 앱 **Settings**에서 **Terminal Sandbox**(또는 프로젝트별 **Sandbox Mode** / **Internet Access Policy**)가 켜져 있으면, 2~3단계(`scripts/ide_helper.py fetch-papers`)가 PubMed(`eutils.ncbi.nlm.nih.gov`), Europe PMC(`www.ebi.ac.uk`), Unpaywall(`api.unpaywall.org`), OpenAlex(`api.openalex.org`)에 접속할 때 샌드박스 차단으로 네트워크 접근 확인 요청이 뜰 수 있습니다.
- **조치 방법**: 확인 창이 뜨면 허용해 주시면 정상적으로 논문을 조회·다운로드합니다. 한 번 확보된 논문은 `cache/papers/`에 저장되므로 동일 논문 재검증 시에는 네트워크 요청 없이 캐시를 재사용합니다.

### 참고 2. 파일 위치 (`Non-Workspace File Access`)
- Antigravity 앱 설정의 **Non-Workspace File Access** 정책(`ask` 또는 `deny`)이 적용되어 있으면, 바탕화면(`Desktop`)이나 `Downloads` 등 `paper-pj` 폴더 바깥 경로의 파일을 읽을 때마다 접근 허용 확인이 뜨거나 거절될 수 있습니다.
- **권장 배치**:
  - 검수할 브로셔·강연자료 → **`paper-pj/input/`**
  - 사전에 확보한 참고 논문 PDF/XML → **`paper-pj/input/references/`**

---

## 4. 다른 PC로 이전 및 별도 데이터 폴더 분리 (`--project-dir`)

이 프로젝트는 코드 경로와 데이터 경로가 분리되어 있어, 폴더를 다른 Windows/macOS PC로 그대로 복사해도 동작합니다.

- **깨진 `.venv` 자동 복구**: Windows `run.bat`과 macOS/Linux `run.sh`는 실행 시마다 `.venv` 안에서 `sys, google.genai, pymupdf, rapidfuzz, typer` 임포트 가능 여부를 확인합니다. 다른 PC에서 복사된 `.venv`가 깨져 있으면 자동으로 `.venv`를 삭제하고 현재 PC의 Python으로 재생성한 뒤 `requirements.txt`를 설치합니다.
- **데이터 폴더 분리 운영**: 코드 폴더(`paper-pj`)와 실제 브로셔/결과 폴더를 분리하고 싶다면 `--project-dir`을 지정할 수 있습니다.
  ```powershell
  .\run.bat --setup --project-dir "D:\FactCheckData"
  .\run.bat --check-config --project-dir "D:\FactCheckData"
  ```
  `--setup --project-dir`을 실행하면 해당 데이터 루트 안에도 `.env`와 `PROJECT_ROOT=...` 설정이 자동 기록됩니다.

---

## 5. 미확보·초록 전용 논문 수동 보완 후 재검증

외부 DB에서 유료 논문(Paywall)이라 초록만 확보되었거나(`ABSTRACT_ONLY`) 원문을 찾지 못한 경우(`MISSING_FULLTEXT`), 생성된 마크다운 보고서 맨 아래 **수동 PDF 업로드 필요 미확보 논문 체크리스트**에 DOI/PMID/제목 힌트가 출력됩니다.

1. 해당 논문 PDF를 확보해 `paper-pj/input/references/` 폴더에 넣습니다. (파일명에 DOI나 PMID가 있거나, PDF 첫 2페이지 텍스트에 제목/DOI가 포함되어 있으면 자동 매칭됩니다.)
2. **Antigravity 채팅에서 재검증**:
   > `"input/references에 미확보 논문 PDF 추가했으니 이어서 재검증해줘"`
3. **CLI에서 재개 (`--resume`)**:
   ```powershell
   .\run.bat --input "brochure.pdf" --resume
   ```
   `--resume`은 `workspace/<파일명>_<해시>/` 체크포인트를 읽어 기존 `FULLTEXT_AVAILABLE` 논문·주장은 재사용하고, 새로 전문이 확보된 논문과 연결된 주장만 다시 검증합니다.

---

## 6. 자주 겪는 문제 해결

| 증상 | 원인 | 해결 방법 |
| :--- | :--- | :--- |
| `Python 3.10 이상이 설치되어 있는지 확인하세요` | 대상 PC에 Python 미설치 또는 PATH 누락 | Python 3.10+ 설치 시 `Add python.exe to PATH` 체크 후 터미널/앱 재시작 |
| `fetch-papers` 시 SSL 인증서 오류 (`CERTIFICATE_VERIFY_FAILED`) | 사내 TLS Inspection / SSL 프록시 환경 | 사내 루트 CA `.pem` 경로를 `.env`의 `REQUESTS_CA_BUNDLE`, `SSL_CERT_FILE` 및 `HTTP_PROXY`/`HTTPS_PROXY`에 설정 |
| `pip install` 단계 SSL 오류 | 사내 프록시 환경에서 PyPI TLS 검증 실패 | `.\.venv\Scripts\python.exe -m pip install --cert C:\certs\company-root-ca.pem -r requirements.txt` 실행 |
| `--offline` 실행 시 `스캔/이미지 페이지가 감지되었습니다` | 스캔/통이미지 PDF(텍스트 60자 미만 + 이미지/벡터 도형)를 오프라인 CLI로 파싱 시도 | Antigravity 앱/IDE 채팅 모드로 실행하거나 `--offline` 제거 후 Gemini API/Vertex AI 백엔드 사용 |
| 추출 주장이 `0건`이라며 실패 보고서 생성 | 제로트러스트 Fail-Fast 동작 (빈 문서 또는 스캔 판독 누락) | `workspace/<job_dir>/pages/` 이미지 확인 후 Antigravity 채팅에서 재판독 |
