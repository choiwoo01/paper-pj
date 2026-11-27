# 04. 보안 · 제로트러스트 · 사내망 운영 가이드

제약·바이오 임상 브로셔와 미공개 강연자료는 사내 대외비인 경우가 많고, 거짓 안전 판정(환각 또는 파싱 누락)은 MLR 규정 위반 위험으로 직결됩니다. 이 문서는 프로젝트에 내장된 보안 경계, 4중 제로트러스트 가드레일, 기업 보안 거버넌스 및 사내 방화벽·프록시 운영 수칙을 정의합니다.

---

## 1. 데이터 격리 경계 (Data Isolation Boundary)

브로셔의 **본문 주장, 표 수치, 스캔 이미지**와 **공개 학술 서지정보**는 엄격히 분리되어 전송됩니다.

```mermaid
flowchart LR
    DOC["사내 브로셔 (.pdf/.pptx/.docx) 및 스캔 이미지"] --> PARSER["로컬 파싱 (PyMuPDF / pdfplumber / python-pptx / python-docx)"]
    PARSER -->|"본문 주장·차트·스캔 이미지"| LLM["선택된 LLM (사내 계약 Vertex AI / Gemini API / Antigravity)"]
    PARSER -->|"NormalizedCitation (제목·저자·저널·연도·권·페이지·DOI·PMID)만 추출"| DB["외부 학술 DB (PubMed / Europe PMC / NCBI PMC / Unpaywall / OpenAlex / 선택 Scholar)"]
    DB -->|"공식 초록 · OA 전문 XML/PDF"| LOCAL["로컬 검증 엔진 (apply_verification_guardrails) -> .md & .csv 리포트"]
    LLM -->|"구조화 판정 JSON"| LOCAL
```

- **외부 학술 DB 전송 제한**: `RetrievalManager` 및 각 클라이언트(`PubMedClient`, `OpenAccessClient`, `ScholarClient`)는 오직 `NormalizedCitation` 모델만 전달받습니다. 브로셔 원문 문장이나 이미지는 PubMed, Europe PMC, Unpaywall, OpenAlex, Google Scholar로 **절대 전송되지 않습니다**.
- **Native 모드 격리 규칙 (`GEMINI.md`)**: Antigravity 앱/IDE 에이전트 역시 논문 검색 시 반드시 `scripts/ide_helper.py fetch-papers`를 통해서만 외부 DB를 조회하도록 워크스페이스 규칙에 명시되어 있습니다.

---

## 2. 현업 활용 포지셔닝 및 엔터프라이즈 보안 거버넌스

- **적정 도입 위치 (`1차 사전 스크리닝 / Pre-MLR Check`)**:
  - 이 도구는 메디컬 에이전시 라이터나 제약사 학술·의학부 담당자가 공식 MLR 심의(예: Veeva Vault PromoMats) 상정 전, **수치 오기·표 분모 불일치·하위군 과장·인쇄 오타를 1차로 사전 스크리닝**하는 보조 엔진으로 적합합니다.
  - 유료 저널(Paywall) 원저가 필요한 경우에는 보유 PDF를 `input/references/`에 추가한 뒤 `--resume`으로 재검증해 전문 대조 정확도를 확보하는 운영을 권장합니다.
- **기밀·미출시 신약 자료에 대한 LLM 백엔드 기준**:
  - 외부 학술 DB로의 원문 유출은 차단되어 있으나, **브로셔 본문 및 스캔 이미지는 판독을 위해 선택된 LLM으로 전송**됩니다.
  - 따라서 기업 내 미공개 신약이나 대외비 프로모션 자산을 정식 검수할 때는 일반 데스크톱/개인 계정 대신 **사내 엔터프라이즈 보안 계약이 적용된 Google Cloud Vertex AI(`LLM_BACKEND=vertex`, VPC Service Controls 및 Zero Data Retention)** 백엔드를 사용해야 합니다.

---

## 3. 4중 제로트러스트 가드레일 (Zero-Trust Guardrails)

### 가드레일 ①: 추출 주장 0건 시 Fail-Fast 중단
- 스캔/통이미지 PDF나 손상된 문서에서 텍스트 추출이 0건인데도 파이프라인이 정상 종료해 `"이상 없음"`처럼 보이는 **거짓 안전 판정(False Assurance)**을 원천 차단합니다.
- `parsers/pdf_parser.py`(`--offline` 시 스캔 페이지 `RuntimeError`), `pipeline.py`(실패 보고서 생성 후 `RuntimeError`), `scripts/ide_helper.py`(0건 시 즉시 예외) 모두에 적용됩니다.

### 가드레일 ②: 다중 인용 일부 미확보·초록 전용 누수 차단 (`partition_claim_papers`)
- 한 주장이 여러 문헌(`ref_01`, `ref_02`)을 동시에 인용할 때 일부 문헌이 `MISSING_FULLTEXT`이거나 `ABSTRACT_ONLY`가 섞여 있으면 `일치(Verified)`를 원천 차단하고 **`부분일치/주의`(`일부 참고문헌 미확보/초록 전용`)**로 강등합니다.
- 연결된 모든 문헌이 `ABSTRACT_ONLY`인 경우에도 `일치(Verified)` 대신 `초록만 확인됨`으로 격하합니다.

### 가드레일 ③: 원문 인용구 문자열 + 수치·부등호 100% 교차검증 및 관련성 검사
- `verify_quote_in_source`(`verifier/engine.py`)는 다음 2단계로 `verbatim_quote`의 실존 여부(`title` + `abstract_text` + `sections`)를 대조합니다:
  1. **정규화 정확 매칭**: 대시(`–`/`−`/`—`→`-`), 부등호(`≤`/`≥`→`<=`/`>=`), 천 단위 콤마(`1,240`→`1240`), 선행 0 생략 소수점(`.005`→`0.005`), 연속 공백·대소문자를 정규화해 정확 부분 문자열 포함 여부를 검사합니다.
  2. **퍼지 매칭 + 수치·부등호 100% 일치 강제**: 정확 매칭이 안 되면 `rapidfuzz.fuzz.partial_ratio_alignment >= 88.0` 구간을 찾은 뒤, 해당 구간(숫자 토큰 경계 보정 포함) 안에 **인용구의 모든 숫자 토큰(`0.72` vs `0.78`, `10` vs `20`, `561` vs `567`)과 부등호·등호 쌍(`< 0.05` vs `> 0.05`)이 100% 동일하게 존재**할 때만 통과시킵니다.
- **양방향 강등**: 근거 인용구가 없거나 대조에 실패하면 `일치(Verified)`는 물론 **허위 인용구 기반 `불일치(MISMATCH)` 판정도 `부분일치/주의`로 자동 강등**해 오탐을 방지합니다.
- **관련성 검증 (`check_quote_claim_relevance`)**: `"초록 미기재 항목"` 등에 무관한 방법론(METHOD) 문장을 기계적으로 끼워 넣은 경우 `quote_relevant_to_claim = False`로 표시합니다.

### 가드레일 ④: 판정 일관성 보정 및 XML XXE 차단
- 오타(`표기 오류`), 분모 혼동, 해석 주의 또는 `suggested_revision`이 포함된 항목은 원문이 `ABSTRACT_ONLY`이더라도 `부분일치/주의`(심각도 2)로 일관되게 상향 분류합니다.
- `retrievers/paper_parser.py`와 `retrievers/pubmed_client.py`는 `etree.XMLParser(resolve_entities=False, no_network=True, recover=True)`로 XML 외부 엔티티(XXE) 공격을 차단합니다.

---

## 4. 사내 방화벽 · 프록시 · SSL 인증서 설정

사내 TLS Inspection(SSL 프록시) 환경에서는 `.env`에 사내 프록시 및 루트 CA 번들 경로를 지정하면 [`utils/http_client.py`](../utils/http_client.py)가 `httpx`와 `google-genai` SDK 모두에 일관 적용합니다.

```dotenv
HTTP_PROXY=http://proxy.company.com:8080
HTTPS_PROXY=http://proxy.company.com:8080
NO_PROXY=localhost,127.0.0.1,.company.com
REQUESTS_CA_BUNDLE=C:\certs\company-root-ca.pem
SSL_CERT_FILE=C:\certs\company-root-ca.pem
SSL_VERIFY=true
```

- 지정한 CA 인증서 파일이 존재하지 않으면 조용히 무시하지 않고 `FileNotFoundError`를 발생시킵니다.
- Google Scholar는 기본 비활성화(`ENABLE_GOOGLE_SCHOLAR=false`)이며, 활성화 시에도 안티봇/CAPTCHA 신호나 타임아웃(`5.0s`) 시 우회 없이 즉시 건너뜁니다.

---

## 5. Git 저장소 보안 정책

- `.gitignore`에 의해 `.env`, `input/`, `output/`, `workspace/`, `cache/`, `logs/`, `.venv/`는 Git 추적에서 자동 제외됩니다.
- `.env.example`에는 플레이스홀더만 유지하며, `NCBI_EMAIL` / `UNPAYWALL_EMAIL`은 빈 값으로 두어 Unpaywall `422` 오류를 예방합니다.
