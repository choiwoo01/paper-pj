from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import pdfplumber
import pymupdf as fitz
import typer
from pydantic import TypeAdapter
from rich.console import Console
from rich.table import Table

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import AppSettings, load_app_settings
from parsers.base import format_markdown_table, get_parser
from parsers.claim_extractor import ClaimExtractor
from parsers.pdf_parser import PdfParser
from pipeline import compute_file_hash
from reporter.csv_reporter import CsvReporter
from reporter.markdown_reporter import MarkdownReporter
from retrievers.citation_normalizer import CitationNormalizer
from retrievers.manager import RetrievalManager
from schemas import (
    ClaimVerificationResult,
    ContentStatus,
    ExtractionResult,
    LLMClaimVerificationResponse,
    PageOrSlideContent,
    ParsedDocument,
    RetrievedPaper,
    VerdictLevel,
)
from utils.logger import setup_logger
from verifier.engine import (
    apply_verification_guardrails,
    build_unverifiable_result,
    partition_claim_papers,
)
from verifier.prompts import build_verification_user_prompt

app = typer.Typer(
    add_completion=False,
    help="Antigravity IDE 자체 모델·사용량 기반 실행을 위한 비-AI 결정적 보조 CLI (API 키 불필요)",
)
console = Console()

_PAPERS_ADAPTER = TypeAdapter(Dict[str, RetrievedPaper])
_VERIFICATIONS_ADAPTER = TypeAdapter(Dict[str, ClaimVerificationResult])


def _resolve_input_path(raw_input: Path, settings: AppSettings) -> Path:
    expanded = raw_input.expanduser()
    candidates = [expanded]
    if not expanded.is_absolute():
        if settings.input_dir is not None:
            candidates.append(settings.input_dir / expanded)
        candidates.append(settings.project_root / expanded)
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand.resolve()
    searched = ", ".join(str(c) for c in candidates)
    raise FileNotFoundError(f"입력 파일을 찾을 수 없습니다: {raw_input} (탐색 경로: {searched})")


@app.command("inspect")
def inspect_cmd(
    input_file: Path = typer.Option(..., "--input", "-i", help="검증할 브로셔/강연자료 파일 (.pdf, .pptx, .docx)"),
    project_dir: Optional[Path] = typer.Option(None, "--project-dir", "-p", help="데이터 프로젝트 루트"),
    env_file: Optional[Path] = typer.Option(None, "--env-file", help=".env 파일 경로"),
) -> None:
    """
    1단계 사전 준비: 문서를 파싱하고, 텍스트가 부족한 PDF 스캔/차트 페이지를 JPEG 이미지로 렌더링합니다.
    (외부 AI API 키를 전혀 호출하지 않습니다.)
    """
    settings = load_app_settings(env_file=env_file, project_dir=project_dir)
    settings.ensure_directories()
    resolved_input = _resolve_input_path(input_file, settings)
    file_hash = compute_file_hash(resolved_input)

    safe_stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in resolved_input.stem)
    job_dir = settings.work_dir / f"{safe_stem}_{file_hash[:8]}"
    job_dir.mkdir(parents=True, exist_ok=True)

    rendered_images: Dict[str, str] = {}
    parsed_pages: List[PageOrSlideContent] = []
    file_type = resolved_input.suffix.lower().lstrip(".")

    if file_type == "pdf":
        pdf_helper = PdfParser(llm_client=None, logger=None)
        pages_img_dir = job_dir / "pages"
        with fitz.open(str(resolved_input)) as fitz_doc, pdfplumber.open(str(resolved_input)) as plumber_doc:
            for idx in range(len(fitz_doc)):
                page_num = idx + 1
                fitz_page = fitz_doc[idx]
                plumber_page = plumber_doc.pages[idx] if idx < len(plumber_doc.pages) else None

                tables_md: List[str] = []
                table_bboxes = []
                if plumber_page is not None:
                    for tbl in plumber_page.find_tables() or []:
                        raw_rows = tbl.extract() or []
                        non_empty = [r for r in raw_rows if any((c or "").strip() for c in r)]
                        if len(non_empty) >= 2 and max(len(r) for r in non_empty) >= 2:
                            md = format_markdown_table(non_empty)
                            if md:
                                tables_md.append(md)
                                table_bboxes.append(tbl.bbox)
                    if not tables_md:
                        for raw_rows in plumber_page.extract_tables() or []:
                            md = format_markdown_table(raw_rows)
                            if md:
                                tables_md.append(md)

                body_blocks, footnotes = pdf_helper._extract_blocks_and_footnotes(fitz_page, table_bboxes)
                digital_chars = (
                    sum(len(b.strip()) for b in body_blocks)
                    + sum(len(t.strip()) for t in tables_md)
                    + sum(len(f.strip()) for f in footnotes)
                )
                image_count = len(fitz_page.get_images())
                drawing_count = len(fitz_page.get_drawings())

                if digital_chars < 250 and (image_count > 0 or drawing_count > 20):
                    pages_img_dir.mkdir(parents=True, exist_ok=True)
                    max_pt = max(float(fitz_page.rect.width or 1.0), float(fitz_page.rect.height or 1.0), 1.0)
                    scale = min(2.2, max(0.75, 1800.0 / max_pt))
                    pix = fitz_page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                    img_path = pages_img_dir / f"page_{page_num:02d}.jpg"
                    img_path.write_bytes(pix.tobytes("jpeg", jpg_quality=88))
                    rendered_images[str(page_num)] = str(img_path.resolve())

                parsed_pages.append(
                    PageOrSlideContent(
                        page_or_slide=page_num,
                        body_blocks=body_blocks,
                        tables=tables_md,
                        footnotes=footnotes,
                    )
                )
    else:
        parsed_doc = get_parser(resolved_input).parse(resolved_input)
        parsed_pages = parsed_doc.pages
        file_type = parsed_doc.file_type

    deterministic_ext = ClaimExtractor(
        citation_normalizer=CitationNormalizer(llm_client=None),
        llm_client=None,
    ).extract(
        ParsedDocument(
            source_file=str(resolved_input),
            file_type=file_type,
            total_pages_or_slides=len(parsed_pages),
            pages=parsed_pages,
        ),
        file_hash=file_hash,
    )

    inspect_payload = {
        "source_file": str(resolved_input),
        "file_type": file_type,
        "file_hash": file_hash,
        "job_dir": str(job_dir.resolve()),
        "total_pages_or_slides": len(parsed_pages),
        "rendered_page_images": rendered_images,
        "pages": [p.model_dump() for p in parsed_pages],
        "deterministic_claims": [c.model_dump() for c in deterministic_ext.claims],
        "deterministic_references": [r.model_dump() for r in deterministic_ext.references],
    }
    inspect_path = job_dir / "step0_inspect.json"
    inspect_path.write_text(json.dumps(inspect_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    console.print(f"[bold green]JOB_DIR:[/bold green] {job_dir.resolve()}")
    console.print(f"[bold green]INSPECT_JSON:[/bold green] {inspect_path.resolve()}")
    console.print(f"총 페이지/슬라이드: {len(parsed_pages)} | 이미지 렌더링 페이지: {len(rendered_images)}")
    for pg, img_p in rendered_images.items():
        console.print(f"  - Page {pg} Image: {img_p}")


@app.command("fetch-papers")
def fetch_papers_cmd(
    job_dir: Path = typer.Option(..., "--job-dir", help="inspect 단계에서 생성된 workspace 작업 폴더"),
    project_dir: Optional[Path] = typer.Option(None, "--project-dir", "-p", help="데이터 프로젝트 루트"),
    env_file: Optional[Path] = typer.Option(None, "--env-file", help=".env 파일 경로"),
    ref_dir: Optional[Path] = typer.Option(None, "--ref-dir", "-r", help="로컬 참고 논문 PDF 폴더"),
    enable_scholar: Optional[bool] = typer.Option(
        None,
        "--enable-scholar/--disable-scholar",
        help="Google Scholar 보조 검색 활성화/비활성화",
    ),
) -> None:
    """
    2~3단계 논문 확보: step1_claims.json의 서지정보를 정규화하고 로컬 폴더/PubMed/OA DB에서 원문·초록을 확보합니다.
    (외부 AI API 키를 전혀 호출하지 않습니다.)
    """
    settings = load_app_settings(env_file=env_file, project_dir=project_dir)
    if ref_dir is not None:
        settings.ref_dir = ref_dir.expanduser().resolve()
    if enable_scholar is not None:
        settings.enable_google_scholar = enable_scholar
    settings.ensure_directories()

    step1_path = job_dir / "step1_claims.json"
    if not step1_path.exists():
        raise FileNotFoundError(f"step1_claims.json을 찾을 수 없습니다: {step1_path}")

    extraction = ExtractionResult.model_validate_json(step1_path.read_text(encoding="utf-8"))
    if not extraction.claims:
        raise RuntimeError(
            "step1_claims.json에 추출된 주장(claims)이 0건입니다. 제로트러스트 원칙상 검증을 진행할 수 없습니다."
        )

    # 서지정보 정규화 보강 (비어 있는 volume/pages/first_author/doi/pmid 자동 추출)
    normalizer = CitationNormalizer(llm_client=None)
    enriched_refs = []
    for ref in extraction.references:
        auto = normalizer.normalize(ref.ref_id, ref.raw_citation_text)
        enriched_refs.append(
            ref.model_copy(
                update={
                    "title": ref.title or auto.title,
                    "first_author": ref.first_author or auto.first_author,
                    "journal": ref.journal or auto.journal,
                    "year": ref.year or auto.year,
                    "volume": ref.volume or auto.volume,
                    "pages": ref.pages or auto.pages,
                    "doi": ref.doi or auto.doi,
                    "pmid": ref.pmid or auto.pmid,
                    "pmcid": ref.pmcid or auto.pmcid,
                }
            )
        )
    extraction = extraction.model_copy(update={"references": enriched_refs})
    step1_path.write_text(extraction.model_dump_json(indent=2), encoding="utf-8")

    run_id = f"ide_fetch_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    logger = setup_logger(settings.log_dir, run_id=run_id)
    manager = RetrievalManager(settings, logger)
    try:
        papers_by_id = manager.retrieve_all(extraction.references)
    finally:
        manager.close()

    step2_3_path = job_dir / "step2_3_papers.json"
    step2_3_path.write_text(
        _PAPERS_ADAPTER.dump_json(papers_by_id, indent=2).decode("utf-8"),
        encoding="utf-8",
    )

    # IDE 에이전트가 각 주장을 검증할 때 바로 참조할 수 있는 매핑 입력 파일 생성
    ver_inputs: Dict[str, dict] = {}
    for claim in extraction.claims:
        avail, missing_ref_ids = partition_claim_papers(claim, papers_by_id)
        if not avail:
            ver_inputs[claim.claim_id] = {
                "status": "AUTO_UNVERIFIABLE",
                "claim": claim.model_dump(),
            }
        else:
            ver_inputs[claim.claim_id] = {
                "status": "READY_FOR_IDE_VERIFICATION",
                "claim": claim.model_dump(),
                "missing_ref_ids": missing_ref_ids,
                "verification_prompt": build_verification_user_prompt(
                    claim,
                    avail,
                    missing_ref_ids=missing_ref_ids,
                ),
            }

    step3_inputs_path = job_dir / "step3_verification_inputs.json"
    step3_inputs_path.write_text(
        json.dumps(ver_inputs, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    table = Table(title="참고문헌 확보 결과 (API 키 미사용)")
    table.add_column("Ref ID", style="cyan")
    table.add_column("경로")
    table.add_column("상태")
    table.add_column("DOI / PMID")
    for rid, paper in papers_by_id.items():
        table.add_row(
            rid,
            paper.retrieval_source.value,
            paper.content_status.value,
            f"{paper.citation.doi or '-'} / {paper.citation.pmid or '-'}",
        )
    console.print(table)
    console.print(f"[bold green]PAPERS_JSON:[/bold green] {step2_3_path.resolve()}")
    console.print(f"[bold green]VERIFY_INPUTS_JSON:[/bold green] {step3_inputs_path.resolve()}")


@app.command("finalize-report")
def finalize_report_cmd(
    job_dir: Path = typer.Option(..., "--job-dir", help="workspace 작업 폴더"),
    model_label: str = typer.Option(
        "Antigravity IDE Native Mode",
        "--model-label",
        help="보고서 대시보드에 표시할 모델/모드명",
    ),
    project_dir: Optional[Path] = typer.Option(None, "--project-dir", "-p", help="데이터 프로젝트 루트"),
    env_file: Optional[Path] = typer.Option(None, "--env-file", help=".env 파일 경로"),
    output_dir: Optional[Path] = typer.Option(None, "--output", "-o", help="마크다운 보고서 출력 폴더"),
) -> None:
    """
    4~5단계 마무리: step4_raw_verifications.json에 제로트러스트 가드레일(원문 인용구 대조 및 초록 전용 강등)을
    적용한 뒤 최종 마크다운(.md) 보고서를 생성합니다.
    """
    settings = load_app_settings(env_file=env_file, project_dir=project_dir)
    if output_dir is not None:
        settings.output_dir = output_dir.expanduser().resolve()
    settings.ensure_directories()

    step1_path = job_dir / "step1_claims.json"
    step2_3_path = job_dir / "step2_3_papers.json"
    raw_ver_path = job_dir / "step4_raw_verifications.json"

    for req_p in (step1_path, step2_3_path, raw_ver_path):
        if not req_p.exists():
            raise FileNotFoundError(f"필수 중간 산출물을 찾을 수 없습니다: {req_p}")

    extraction = ExtractionResult.model_validate_json(step1_path.read_text(encoding="utf-8"))
    if not extraction.claims:
        raise RuntimeError("step1_claims.json에 추출된 주장이 0건입니다.")

    papers_by_id = _PAPERS_ADAPTER.validate_json(step2_3_path.read_text(encoding="utf-8"))
    raw_loaded = json.loads(raw_ver_path.read_text(encoding="utf-8"))
    raw_by_id: Dict[str, dict] = {}
    if isinstance(raw_loaded, dict):
        raw_by_id = raw_loaded
    elif isinstance(raw_loaded, list):
        for item in raw_loaded:
            if isinstance(item, dict) and item.get("claim_id"):
                raw_by_id[str(item["claim_id"])] = item
    else:
        raise ValueError("step4_raw_verifications.json은 claim_id를 키로 갖는 JSON 객체여야 합니다.")

    run_id = f"ide_finalize_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    logger = setup_logger(settings.log_dir, run_id=run_id)

    verifications_map: Dict[str, ClaimVerificationResult] = {}
    for claim in extraction.claims:
        avail, missing_ref_ids = partition_claim_papers(claim, papers_by_id)
        if not avail:
            verifications_map[claim.claim_id] = build_unverifiable_result(claim, logger)
            continue

        if claim.claim_id not in raw_by_id:
            raise KeyError(
                f"step4_raw_verifications.json에 '{claim.claim_id}'의 검증 결과가 누락되었습니다."
            )
        llm_resp = LLMClaimVerificationResponse.model_validate(raw_by_id[claim.claim_id])
        verifications_map[claim.claim_id] = apply_verification_guardrails(
            claim=claim,
            llm_resp=llm_resp,
            available_papers=avail,
            logger=logger,
            missing_ref_ids=missing_ref_ids,
        )

    step4_path = job_dir / "step4_verifications.json"
    step4_path.write_text(
        _VERIFICATIONS_ADAPTER.dump_json(verifications_map, indent=2).decode("utf-8"),
        encoding="utf-8",
    )

    ordered = [verifications_map[c.claim_id] for c in extraction.claims]
    report_path = MarkdownReporter().generate(
        output_dir=settings.output_dir,
        extraction=extraction,
        papers_by_id=papers_by_id,
        verifications=ordered,
        backend_label=model_label,
    )
    csv_report_path = CsvReporter().generate(
        report_path=report_path,
        extraction=extraction,
        verifications=ordered,
    )

    counts = Counter(v.verdict for v in ordered)
    table = Table(title="임상시험 팩트체크 결과 요약 (Antigravity 앱/IDE 모드)")
    table.add_column("판정 등급", style="cyan")
    table.add_column("건수", justify="right", style="bold")
    for level in VerdictLevel:
        table.add_row(level.value, str(counts.get(level, 0)))
    console.print(table)
    console.print(f"[bold green]보고서 생성 완료:[/bold green] {report_path.resolve()}")
    console.print(f"[bold green]CSV 요약 생성 완료:[/bold green] {csv_report_path.resolve()}")


if __name__ == "__main__":
    app()
