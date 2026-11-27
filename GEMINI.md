# 임상시험 브로셔 팩트체크 워크스페이스 규칙

- 이 프로젝트의 **기본 실행 모드는 별도 AI API 키가 필요 없는 Antigravity 앱(2.0) 및 Antigravity IDE 자체 모델·사용량 모드**다.
- 사용자가 브로셔, 강연자료(PDF, PPTX, DOCX)의 임상시험 팩트체크, 문헌 검증, 검수 보고서 생성을 요청하면, 외부 `GEMINI_API_KEY` 실행을 요구하지 말고 즉시 `.agents/skills/clinical-factcheck/SKILL.md` 스킬의 절차를 따라 처리하라.
- 외부 API(`--backend gemini` 또는 `--backend vertex`)는 사용자가 명시적으로 CLI API 모드를 요청할 때만 사용한다.
- **보안 및 데이터 격리 원칙**: 브로셔 원문 주장이나 스캔 이미지는 외부 학술 DB(PubMed, Europe PMC, Unpaywall, Google Scholar)로 절대 전송하지 않는다. 논문 조회는 반드시 `scripts/ide_helper.py fetch-papers`를 통해 정규화된 서지정보만 전달한다.
- **제로트러스트 원칙**: 추출된 주장이 0건인 상태에서 성공 보고서를 생성하지 말고, 논문 원문 발췌문(`verbatim_quote`)은 반드시 실제 확보된 논문 텍스트에서 글자 수정 없이 그대로 인용하라.
