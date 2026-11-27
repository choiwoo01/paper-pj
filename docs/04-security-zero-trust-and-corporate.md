# 04. 보안 · 제로트러스트 · 사내망 운영 가이드

제약·바이오 임상 브로셔와 미공개 강연자료는 사내 대외비인 경우가 많고, 거짓 안전 판정(환각 또는 파싱 누락)은 MLR 규정 위반 위험으로 직결됩니다. 이 문서는 프로젝트에 내장된 보안 경계, 3중 제로트러스트 가드레일 및 사내 방화벽·프록시 운영 수칙을 정의합니다.

---

## 1. 데이터 격리 경계 (Data Isolation Boundary)

브로셔의 **본문 주장, 표 수치, 스캔 이미지**와 **공개 학술 서지정보**는 엄격히 분리되어 전송됩니다.

```mermaid
flowchart LR
    DOC["사내 브로셔 (.pdf/.pptx/.docx) 및 스캔 이미지"] --> PARSER["로컬 파싱 (PyMuPDF / pdfplumber / python-pptx / python-docx)"]
    PARSER -->|"본문 주장·차트·스캔 이미지"| LLM["선택된 LLM (Antigravity 앱/IDE 또는 계약된 Gemini/Vertex AI)"]
    PARSER -->|"NormalizedCitation (제목·저자·저널·연도·권·페이지·DOI·PMID)만 추출"| DB["외부 학술 DB (PubMed / Europe PMC / NCBI PMC / Unpaywall / 선택 Scholar)"]
    DB -->|"공식 초록 · OA 전문 XML/PDF"| LOCAL["로컬 검증 엔진 (apply_verification_guardrails) -> Markdown 리포트"]
    LLM -->|"구조화 판정 JSON"| LOCAL
```

- **외부 학술 DB 전송 제한**: `RetrievalManager` 및 각 클라이언트(`PubMedClient`, `OpenAccessClient`, `ScholarClient`)는 오직 `NormalizedCitation` 모델만 전달받습니다. 브로셔 원문 문장이나 이미지는 PubMed, Europe PMC, Unpaywall, Google Scholar로 **절대 전송되지 않습니다**.
- **Native 모드 격리 규칙 (`GEMINI.md`)**: Antigravity 앱/IDE 에이전트 역시 논문 검색 시 반드시 `scripts/ide_helper.py fetch-papers`를 통해서만 외부 DB를 조회하도록 워크스페이스 규칙에 명시되어 있습니다.

---

## 2. 3중 제로트러스트 가드레일 (Zero-Trust Guardrails)

### 가드레일 ①: 추출 주장 0건 시 Fail-Fast 중단
- 스캔/통이미지 PDF나 손상된 문서에서 텍스트 추출이 0건인데도 파이프라인이 정상 종료해 `"검증 결과 일치 0 / 불일치 0 -> 이상 없음"`처럼 보이는 **거짓 안전 판정(False Assurance)**을 원천 차단합니다.
- **구현 위치**:
  - `parsers/pdf_parser.py`: `digital_chars < 60`이면서 이미지 또는 벡터 도형이 있는 스캔 페이지를 `--offline` 모드로 실행하면 즉시 `RuntimeError`를 발생시킵니다.
  - `pipeline.py`: `extraction.claims`가 비어 있으면 경고 배너(`🚨 검증 실패 (추출된 주장 0건)`)가 담긴 실패 보고서를 생성한 뒤 `RuntimeError`로 비정상 종료합니다.
  - `scripts/ide_helper.py`: `fetch-papers`와 `finalize-report` 모두 `extraction.claims`가 0건이면 즉시 예외를 발생시킵니다.

### 가드레일 ②: `ABSTRACT_ONLY` 문헌에 대한 `일치 (Verified)` 원천 차단
- 유료 논문(Paywall) 등으로 초록만 확보된 상태에서 LLM 또는 에이전트가 `"일치 (Verified)"`로 판정하더라도, `apply_verification_guardrails`(`verifier/engine.py`)가 `all_abstract_only == True`를 감지하면 자동으로 **`초록만 확인됨 (Abstract-Only - 전문 확인 필요)`** 등급으로 격하하고 `[초록 전용 안전장치]` 경고 문구를 삽입합니다.

### 가드레일 ③: 원문 인용구 실존 교차검증 및 자동 강등 (`verify_quote_in_source`)
- LLM 또는 에이전트가 제출한 `evidence_quotes[].verbatim_quote`는 파이썬 후처리 함수 `verify_quote_in_source`(`verifier/engine.py`)가 실제 확보된 논문 원문(`abstract_text` + `sections`)에 존재하는지 대조합니다.
- **검증 방식**:
  1. 대시 기호(`–`, `−`, `—`)를 `-`로 정규화하고 공백·줄바꿈 및 대소문자를 평탄화합니다.
  2. 정규화된 부분 문자열이 원문에 정확히 포함되면 `quote_verified_in_source = True`.
  3. 공백/OCR 미세 차이가 있는 경우, 길이 `12자 이상`인 인용문에 한해 `rapidfuzz.fuzz.partial_ratio >= 88.0`이면 실존으로 인정합니다.
- **자동 강등 규칙**: 판정이 `일치 (Verified)`인데 **발췌 인용구가 0건이거나 하나라도 원문 대조에 실패(`quote_verified_in_source = False`)하면**, 시스템이 자동으로 판정을 **`부분일치/주의 (Partially Matched / Caveat Needed)`**로 강등하고 `인용구 원문 대조 미확인` 또는 `근거 인용구 누락` 태그를 추가합니다.

### XML 외부 엔티티(XXE) 차단
- `retrievers/paper_parser.py`의 `extract_sections_from_xml`과 `retrievers/pubmed_client.py`는 `etree.XMLParser(resolve_entities=False, no_network=True, recover=True)`를 사용해 외부 XML 응답 파싱 시 XXE 및 네트워크 엔티티 해석을 차단합니다.

---

## 3. 사내 방화벽 · 프록시 · SSL 인증서 설정

사내 TLS Inspection(SSL 프록시) 환경에서는 HTTPS 요청 시 사내 루트 CA 인증서를 신뢰해야 합니다. [`utils/http_client.py`](../utils/http_client.py)는 `.env`의 설정을 프로세스 환경변수와 `httpx.Client` SSL 컨텍스트에 동시에 주입해 `httpx`와 `google-genai` SDK가 동일하게 사내 프록시를 따르도록 합니다.

```dotenv
HTTP_PROXY=http://proxy.company.com:8080
HTTPS_PROXY=http://proxy.company.com:8080
NO_PROXY=localhost,127.0.0.1,.company.com
REQUESTS_CA_BUNDLE=C:\certs\company-root-ca.pem
SSL_CERT_FILE=C:\certs\company-root-ca.pem
SSL_VERIFY=true
```

- **상대 경로 인증서 지원**: `config.py`의 `resolve_paths()`가 `REQUESTS_CA_BUNDLE` 및 `SSL_CERT_FILE`의 상대 경로도 `PROJECT_ROOT` 기준 절대 경로로 정규화하며, 지정된 인증서 파일이 존재하지 않으면 조용히 무시하지 않고 `FileNotFoundError`를 발생시킵니다.
- **`pip install` 시 사설 CA 지정**:
  ```powershell
  .\.venv\Scripts\python.exe -m pip install --cert C:\certs\company-root-ca.pem -r requirements.txt
  ```
- **Google Scholar 안전 정책**: 사내 공용 IP 대역에서 Google Scholar 차단이나 CAPTCHA가 발생하는 것을 방지하기 위해 `ENABLE_GOOGLE_SCHOLAR=false`가 기본값입니다. 활성화한 경우에도 안티봇/CAPTCHA 신호나 타임아웃(`5.0s`)이 감지되면 우회나 재시도 없이 즉시 건너뜁니다.

---

## 4. Antigravity 앱(2.0) / IDE 보안 설정 권장사항

| 설정 항목 | 권장 운용 | 이유 |
| :--- | :--- | :--- |
| **Terminal Sandbox** | 켜둠 (기본) + `fetch-papers` 시 네트워크 허용 | 외부 학술 DB 조회 단계에서만 네트워크 접근을 허용하고 나머지 파싱·리포트는 샌드박스 내에서 안전하게 실행 |
| **Non-Workspace File Access** | `ask` 유지 + 문서는 `paper-pj/input/`에 배치 | PC 내 다른 폴더 파일에 대한 불필요한 접근을 차단하고 승인 팝업 최소화 |
| **Git 저장소 커밋 관리** | `.gitignore` 유지 | `.env`(API 키), `input/`(원본 브로셔·논문), `output/`(검수 보고서), `workspace/`, `cache/`, `logs/`, `.venv/`는 Git 추적에서 자동 제외됨 |

> [!CAUTION]
> **커밋 전 필수 확인**: `.env` 파일은 절대 Git에 추가하지 마세요. 예시 파일인 `.env.example`에는 플레이스홀더(`your_gemini_api_key_here`)만 유지해야 하며, 실무 브로셔 및 생성된 보고서는 반드시 `.gitignore`에 포함된 `input/`, `output/` 내부에만 보관하세요.
