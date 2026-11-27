from __future__ import annotations

import logging
from pathlib import Path

from config import AppSettings
from pipeline import FactCheckPipeline
from schemas import ContentStatus, VerdictLevel
from scripts.generate_samples import create_mock_paper_pdf


def test_end_to_end_pipeline_report_and_resume_upgrade(
    sample_pptx_and_refs: tuple[Path, Path],
    temp_settings: AppSettings,
    test_logger: logging.Logger,
) -> None:
    pptx_path, ref_dir = sample_pptx_and_refs
    temp_settings.ref_dir = ref_dir
    temp_settings.offline_mode = True

    pipeline = FactCheckPipeline(settings=temp_settings, logger=test_logger)
    summary = pipeline.run(input_path=pptx_path, resume=False)

    assert summary.report_path.exists()
    report_text = summary.report_path.read_text(encoding="utf-8")

    # 5단계 리포트 필수 섹션 확인
    assert "## 1. 요약 대시보드" in report_text
    assert "## 2. 우선 검토 항목 (불일치 및 주의 목록)" in report_text
    assert "## 3. 페이지/슬라이드별 상세 검증 결과" in report_text
    assert "## 4. 참고문헌 확보 이력 (Audit Log)" in report_text
    assert "### 수동 PDF 업로드 필요 미확보 논문 체크리스트" in report_text

    # 판정 결과 분포 확인: 일치, 불일치(수치오기/통계과장), 확인 불가(미확보 논문) 포함
    verdicts = {v.verdict for v in summary.verifications}
    assert VerdictLevel.VERIFIED in verdicts
    assert VerdictLevel.MISMATCH in verdicts
    assert VerdictLevel.UNVERIFIABLE in verdicts

    # 체크포인트 파일 존재 확인
    assert (summary.workspace_dir / "step1_claims.json").exists()
    assert (summary.workspace_dir / "step2_3_papers.json").exists()
    assert (summary.workspace_dir / "step4_verifications.json").exists()

    # 미확보 상태인 3번째 논문(Eur Heart J 2025) 체크리스트 포함 확인
    assert "10.1093/eurheartj/ehaf9999" in report_text

    # 사용자가 누락된 3번째 논문 PDF를 ref_dir에 추가 후 --resume 실행 시 자동 재매칭 및 재검증 확인
    create_mock_paper_pdf(
        output_path=ref_dir / "Paper3_LongTermSafety.pdf",
        title="Long-term Real-World Safety of Cardiovaxin: A 5-Year Post-Marketing Surveillance Study",
        authors="Lee MJ, Choi Y.",
        journal_line="Eur Heart J. 2025;46(2):110-119.",
        doi="10.1093/eurheartj/ehaf9999",
        pmid="39100999",
        pmcid=None,
        abstract_lines=["5-year surveillance showed no increase in major cardiovascular toxicity."],
        results_lines=["Long-term safety follow-up confirmed no increase in major cardiovascular toxicity."],
        subgroup_lines=[],
        safety_lines=["No increase in major cardiovascular toxicity was observed over 5 years."],
    )

    resumed_summary = pipeline.run(input_path=pptx_path, resume=True)
    # 이미 검증 완료된 기존 주장은 재사용(skip), 새로 확보된 문헌의 주장만 재검증
    assert resumed_summary.resumed_claims_skipped >= 3
    assert all(
        p.content_status == ContentStatus.FULLTEXT_AVAILABLE
        for p in resumed_summary.papers_by_id.values()
    )
    assert VerdictLevel.UNVERIFIABLE not in {v.verdict for v in resumed_summary.verifications}
