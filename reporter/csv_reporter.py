from __future__ import annotations

import csv
from pathlib import Path
from typing import Dict, List, Optional

from schemas import (
    ClaimItem,
    ClaimVerificationResult,
    ExtractionResult,
    VerdictLevel,
)


def _format_quote_status(ver: ClaimVerificationResult) -> str:
    if not ver.evidence_quotes:
        return "확보된 발췌문 없음"
    statuses: List[str] = []
    for eq in ver.evidence_quotes:
        if not eq.quote_verified_in_source:
            statuses.append(f"{eq.ref_id}: 원문 대조 미확인")
        elif not eq.quote_relevant_to_claim:
            statuses.append(f"{eq.ref_id}: 원문 존재하나 직접 근거 아님")
        else:
            statuses.append(f"{eq.ref_id}: 원문 대조 확인됨")
    return " / ".join(statuses)


class CsvReporter:
    """5단계 보조: Excel·Veeva 검토 시트 호환 UTF-8 BOM CSV 요약 생성기"""

    HEADERS = [
        "우선순위",
        "페이지_슬라이드",
        "반복_페이지",
        "주장_ID",
        "판정_등급",
        "문제_유형",
        "브로셔_원문",
        "논문_발췌문",
        "원문_대조_상태",
        "수정_권고안",
        "상세_사유",
    ]

    def generate(
        self,
        *,
        extraction: ExtractionResult,
        verifications: List[ClaimVerificationResult],
        report_path: Optional[Path] = None,
        output_dir: Optional[Path] = None,
    ) -> Path:
        if report_path is not None:
            csv_path = report_path.with_suffix(".csv")
        elif output_dir is not None:
            output_dir.mkdir(parents=True, exist_ok=True)
            source_path = Path(extraction.source_file)
            safe_stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in source_path.stem)
            ext = source_path.suffix.lstrip(".").lower() or "doc"
            csv_path = output_dir / f"report_{safe_stem}_{ext}.csv"
        else:
            raise ValueError("report_path 또는 output_dir 중 하나를 지정해야 합니다.")

        csv_path.parent.mkdir(parents=True, exist_ok=True)
        claims_by_id: Dict[str, ClaimItem] = {c.claim_id: c for c in extraction.claims}
        sorted_vers = sorted(
            verifications,
            key=lambda v: (
                v.severity_rank,
                claims_by_id[v.claim_id].page_or_slide if v.claim_id in claims_by_id else 9999,
            ),
        )

        priority_idx = 0
        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(self.HEADERS)
            for ver in sorted_vers:
                claim = claims_by_id.get(ver.claim_id)
                if ver.verdict != VerdictLevel.VERIFIED:
                    priority_idx += 1
                    priority_label = str(priority_idx)
                else:
                    priority_label = "-"

                page_no = str(claim.page_or_slide) if claim else "-"
                if claim and len(claim.duplicate_pages) > 1:
                    dup_pages = ", ".join(str(p) for p in claim.duplicate_pages)
                else:
                    dup_pages = page_no

                quotes_joined = (
                    " | ".join(f"[{eq.ref_id}] {eq.verbatim_quote}" for eq in ver.evidence_quotes)
                    if ver.evidence_quotes
                    else ""
                )
                writer.writerow(
                    [
                        priority_label,
                        page_no,
                        dup_pages,
                        ver.claim_id,
                        ver.verdict.value,
                        ", ".join(ver.issue_categories) if ver.issue_categories else "-",
                        claim.claim_text if claim else "",
                        quotes_joined,
                        _format_quote_status(ver),
                        ver.suggested_revision or "",
                        " ".join(ver.rationale.split()),
                    ]
                )
        return csv_path
