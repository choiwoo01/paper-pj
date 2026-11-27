from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Set

from pydantic import TypeAdapter

from config import AppSettings
from parsers.base import get_parser
from parsers.claim_extractor import ClaimExtractor
from reporter.csv_reporter import CsvReporter
from reporter.markdown_reporter import MarkdownReporter
from retrievers.citation_normalizer import CitationNormalizer
from retrievers.manager import RetrievalManager
from schemas import (
    ClaimVerificationResult,
    ContentStatus,
    ExtractionResult,
    RetrievedPaper,
    VerdictLevel,
)
from utils.llm_client import build_llm_client
from verifier.engine import VerificationEngine, build_execution_error_result

_PAPERS_ADAPTER = TypeAdapter(Dict[str, RetrievedPaper])
_VERIFICATIONS_ADAPTER = TypeAdapter(Dict[str, ClaimVerificationResult])


def compute_file_hash(file_path: Path) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class PipelineRunSummary:
    report_path: Path
    extraction: ExtractionResult
    papers_by_id: Dict[str, RetrievedPaper]
    verifications: List[ClaimVerificationResult]
    workspace_dir: Path
    resumed_claims_skipped: int
    csv_report_path: Path | None = None


class FactCheckPipeline:
    """1~5단계 전체 파이프라인 실행 및 중단 지점 재개(--resume) 오케스트레이터"""

    def __init__(self, settings: AppSettings, logger: logging.Logger) -> None:
        self.settings = settings
        self.logger = logger

    def run(self, input_path: Path, resume: bool = False) -> PipelineRunSummary:
        self.settings.ensure_directories()
        file_hash = compute_file_hash(input_path)

        safe_stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in input_path.stem)
        job_dir = self.settings.work_dir / f"{safe_stem}_{file_hash[:8]}"
        job_dir.mkdir(parents=True, exist_ok=True)

        step1_path = job_dir / "step1_claims.json"
        step2_3_path = job_dir / "step2_3_papers.json"
        step4_path = job_dir / "step4_verifications.json"

        llm_client = build_llm_client(self.settings, logger=self.logger)
        retrieval_manager = RetrievalManager(self.settings, self.logger)

        try:
            # ================================================================
            # 1단계: 입력 자료 파싱 및 주장-인용 매핑
            # ================================================================
            extraction: ExtractionResult | None = None
            if resume and step1_path.exists():
                self.logger.info("[1단계] 체크포인트에서 추출 결과 로드: %s", step1_path)
                loaded_ext = ExtractionResult.model_validate_json(
                    step1_path.read_text(encoding="utf-8")
                )
                if loaded_ext.claims:
                    extraction = loaded_ext
                else:
                    self.logger.warning(
                        "[1단계] 이전 체크포인트(%s)의 추출 주장이 0건이므로 1단계 파싱을 다시 수행합니다.",
                        step1_path,
                    )

            if extraction is None:
                self.logger.info("[1단계] 입력 문서 파싱 시작: %s", input_path)
                parser = get_parser(input_path, llm_client=llm_client, logger=self.logger)
                parsed_doc = parser.parse(input_path)
                normalizer = CitationNormalizer(
                    llm_client=None if llm_client.is_offline else llm_client,
                    logger=self.logger,
                )
                extractor = ClaimExtractor(
                    citation_normalizer=normalizer,
                    llm_client=llm_client,
                    logger=self.logger,
                )
                extraction = extractor.extract(parsed_doc, file_hash=file_hash)
                step1_path.write_text(extraction.model_dump_json(indent=2), encoding="utf-8")
                self.logger.info(
                    "[1단계] 완료 — 총 %d 페이지/슬라이드, 주장 %d건, 참고문헌 %d건 (%s 저장)",
                    extraction.total_pages_or_slides,
                    len(extraction.claims),
                    len(extraction.references),
                    step1_path,
                )

            if not extraction.claims:
                backend_label = (
                    "Offline Heuristic Mode (--offline)"
                    if llm_client.is_offline
                    else f"{self.settings.llm_backend} / {self.settings.gemini_model}"
                )
                fail_report = MarkdownReporter().generate(
                    output_dir=self.settings.output_dir,
                    extraction=extraction,
                    papers_by_id={},
                    verifications=[],
                    backend_label=backend_label,
                )
                self.logger.error(
                    "[제로트러스트 중단] 입력 문서에서 검증 가능한 주장이 0건 추출되어 검증을 중단합니다. "
                    "실패 보고서: %s",
                    fail_report,
                )
                raise RuntimeError(
                    "입력 문서에서 검증 가능한 임상 주장이 0건 추출되어 검증에 실패했습니다. "
                    f"(스캔 이미지 PDF 여부 또는 파싱 로그를 확인하세요. 실패 보고서: {fail_report})"
                )

            # ================================================================
            # 2~3단계: 서지정보 정규화, 로컬 매칭 및 외부 원문 확보
            # ================================================================
            papers_by_id: Dict[str, RetrievedPaper] = {}
            upgraded_ref_ids: Set[str] = set()

            if resume and step2_3_path.exists():
                self.logger.info("[2~3단계] 체크포인트에서 논문 확보 이력 로드: %s", step2_3_path)
                papers_by_id = _PAPERS_ADAPTER.validate_json(
                    step2_3_path.read_text(encoding="utf-8")
                )
                # 미확보/초록 전용 문헌은 재개 시 로컬 폴더(--ref-dir) 추가 여부 재확인
                for ref in extraction.references:
                    prev_paper = papers_by_id.get(ref.ref_id)
                    if prev_paper is None or prev_paper.content_status != ContentStatus.FULLTEXT_AVAILABLE:
                        refreshed = retrieval_manager.retrieve_paper(ref, bypass_cache=True)
                        papers_by_id[ref.ref_id] = refreshed
                        if (
                            prev_paper is None
                            or refreshed.content_status != prev_paper.content_status
                            or refreshed.retrieval_source != prev_paper.retrieval_source
                        ):
                            upgraded_ref_ids.add(ref.ref_id)
            else:
                self.logger.info("[2~3단계] 로컬 및 외부 학술 DB 논문 확보 시작 (%d편)", len(extraction.references))
                papers_by_id = retrieval_manager.retrieve_all(extraction.references)

            step2_3_path.write_text(
                _PAPERS_ADAPTER.dump_json(papers_by_id, indent=2).decode("utf-8"),
                encoding="utf-8",
            )

            # ================================================================
            # 4단계: 임상시험 특화 팩트체크 검증
            # ================================================================
            prev_verifications: Dict[str, ClaimVerificationResult] = {}
            if resume and step4_path.exists():
                try:
                    prev_verifications = _VERIFICATIONS_ADAPTER.validate_json(
                        step4_path.read_text(encoding="utf-8")
                    )
                except Exception:
                    prev_verifications = {}

            engine = VerificationEngine(llm_client=llm_client, logger=self.logger)
            verifications_map: Dict[str, ClaimVerificationResult] = dict(prev_verifications)
            resumed_skipped = 0

            self.logger.info("[4단계] 임상시험 팩트체크 검증 시작 (총 %d건)", len(extraction.claims))
            for claim in extraction.claims:
                existing = verifications_map.get(claim.claim_id)
                needs_recheck = (
                    existing is None
                    or any(rid in upgraded_ref_ids for rid in claim.reference_ids)
                    or (
                        existing.verdict in {VerdictLevel.UNVERIFIABLE, VerdictLevel.ABSTRACT_ONLY}
                        and any(
                            papers_by_id.get(rid) is not None
                            and papers_by_id[rid].content_status == ContentStatus.FULLTEXT_AVAILABLE
                            for rid in claim.reference_ids
                        )
                    )
                )
                if resume and not needs_recheck and existing is not None:
                    resumed_skipped += 1
                    self.logger.info("[%s] 이전 검증 결과 재사용 (%s)", claim.claim_id, existing.verdict.value)
                    continue

                try:
                    res = engine.verify_claim(claim, papers_by_id)
                except Exception as exc:
                    res = build_execution_error_result(claim, exc, self.logger)
                verifications_map[claim.claim_id] = res
                # 중단 지점 재개 보장을 위해 매 주장 검증 후 즉시 저장
                step4_path.write_text(
                    _VERIFICATIONS_ADAPTER.dump_json(verifications_map, indent=2).decode("utf-8"),
                    encoding="utf-8",
                )

            ordered_verifications = [
                verifications_map[c.claim_id]
                for c in extraction.claims
                if c.claim_id in verifications_map
            ]

            # ================================================================
            # 5단계: 마크다운 검사 보고서 생성
            # ================================================================
            backend_label = (
                "Offline Heuristic Mode (--offline)"
                if llm_client.is_offline
                else f"{self.settings.llm_backend} / {self.settings.gemini_model}"
            )
            reporter = MarkdownReporter()
            report_path = reporter.generate(
                output_dir=self.settings.output_dir,
                extraction=extraction,
                papers_by_id=papers_by_id,
                verifications=ordered_verifications,
                backend_label=backend_label,
            )
            csv_report_path = CsvReporter().generate(
                report_path=report_path,
                extraction=extraction,
                verifications=ordered_verifications,
            )
            self.logger.info(
                "[5단계] 보고서 생성 완료: %s (CSV: %s)",
                report_path,
                csv_report_path,
            )

            return PipelineRunSummary(
                report_path=report_path,
                extraction=extraction,
                papers_by_id=papers_by_id,
                verifications=ordered_verifications,
                workspace_dir=job_dir,
                resumed_claims_skipped=resumed_skipped,
                csv_report_path=csv_report_path,
            )
        finally:
            retrieval_manager.close()
            llm_client.close()
