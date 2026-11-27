from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from schemas import (
    ClaimItem,
    ClaimVerificationResult,
    ContentStatus,
    ExtractionResult,
    RetrievedPaper,
    VerdictLevel,
)

_VERDICT_BADGE: Dict[VerdictLevel, str] = {
    VerdictLevel.VERIFIED: "✅ 일치 (Verified)",
    VerdictLevel.PARTIALLY_MATCHED: "⚠️ 부분일치/주의 (Partially Matched)",
    VerdictLevel.MISMATCH: "❌ 불일치 (Mismatch)",
    VerdictLevel.ABSTRACT_ONLY: "📄 초록만 확인됨 (Abstract-Only)",
    VerdictLevel.UNVERIFIABLE: "❓ 확인 불가 (Unverifiable)",
}


def _md_escape(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


class MarkdownReporter:
    """5단계: 가독성 높은 임상시험 문헌 팩트체크 마크다운(.md) 리포트 생성기"""

    def generate(
        self,
        output_dir: Path,
        extraction: ExtractionResult,
        papers_by_id: Dict[str, RetrievedPaper],
        verifications: List[ClaimVerificationResult],
        backend_label: str,
        timestamp: Optional[datetime] = None,
    ) -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)
        now = timestamp or datetime.now()
        source_path = Path(extraction.source_file)
        safe_stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in source_path.stem)
        ext = source_path.suffix.lstrip(".").lower() or "doc"
        report_filename = f"report_{safe_stem}_{ext}_{now.strftime('%Y%m%d_%H%M%S')}.md"
        report_path = output_dir / report_filename

        claims_by_id: Dict[str, ClaimItem] = {c.claim_id: c for c in extraction.claims}
        verdicts_by_id: Dict[str, ClaimVerificationResult] = {
            v.claim_id: v for v in verifications
        }

        lines: List[str] = []
        lines.append(f"# 임상시험 인용 자료 팩트체크 보고서 — `{source_path.name}`")
        lines.append("")

        # ====================================================================
        # 1. 요약 대시보드
        # ====================================================================
        lines.append("## 1. 요약 대시보드")
        lines.append("")
        lines.append(f"- **검사 일시**: {now.strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append(f"- **대상 파일**: `{extraction.source_file}` (총 {extraction.total_pages_or_slides} 페이지/슬라이드)")
        lines.append(f"- **파일 해시 (SHA-256)**: `{extraction.file_hash[:16]}`")
        lines.append(f"- **검증 백엔드**: `{backend_label}`")
        lines.append(f"- **총 추출 주장 수**: **{len(extraction.claims)}건** / **참고문헌 수**: **{len(extraction.references)}편**")
        lines.append("")

        counts = Counter(v.verdict for v in verifications)
        total = len(verifications) or 1
        lines.append("| 판정 등급 | 건수 | 비율 (%) |")
        lines.append("| :--- | :---: | :---: |")
        for level in VerdictLevel:
            cnt = counts.get(level, 0)
            pct = (cnt / total) * 100.0 if verifications else 0.0
            lines.append(f"| {_VERDICT_BADGE[level]} | {cnt} | {pct:.1f}% |")
        lines.append("")

        # ====================================================================
        # 2. 우선 검토 항목 (불일치 및 주의 목록)
        # ====================================================================
        lines.append("## 2. 우선 검토 항목 (불일치 및 주의 목록)")
        lines.append("")
        priority_items = sorted(
            [v for v in verifications if v.verdict != VerdictLevel.VERIFIED],
            key=lambda x: (
                x.severity_rank,
                claims_by_id[x.claim_id].page_or_slide if x.claim_id in claims_by_id else 9999,
            ),
        )
        if not verifications:
            lines.append(
                "> 🚨 **검증 실패 (추출된 주장 0건)**: 문서에서 검증 대상 문장을 추출하지 못했습니다. "
                "정상 검증된 문서가 아니므로 원본 파일(스캔 이미지 PDF 여부, 파싱 로그 등)을 점검하세요."
            )
            lines.append("")
        elif not priority_items:
            lines.append("> 모든 검증 대상 주장이 참고 논문과 일치합니다.")
            lines.append("")
        else:
            lines.append("| 우선순위 | 페이지/슬라이드 | 주장 ID | 판정 | 문제 유형 | 브로셔 원문 요약 | 핵심 권고 |")
            lines.append("| :---: | :---: | :--- | :--- | :--- | :--- | :--- |")
            for idx, v in enumerate(priority_items, start=1):
                claim = claims_by_id.get(v.claim_id)
                page_no = claim.page_or_slide if claim else "-"
                claim_preview = _md_escape((claim.claim_text if claim else "")[:90])
                if claim and len(claim.claim_text) > 90:
                    claim_preview += "..."
                cats = ", ".join(v.issue_categories) if v.issue_categories else "-"
                rec = _md_escape((v.suggested_revision or v.rationale)[:100])
                if len(v.suggested_revision or v.rationale) > 100:
                    rec += "..."
                lines.append(
                    f"| {idx} | {page_no} | `{v.claim_id}` | {_VERDICT_BADGE[v.verdict]} | "
                    f"{_md_escape(cats)} | {claim_preview} | {rec} |"
                )
            lines.append("")

        # ====================================================================
        # 3. 페이지/슬라이드별 상세 검증 결과
        # ====================================================================
        lines.append("## 3. 페이지/슬라이드별 상세 검증 결과")
        lines.append("")
        claims_by_page: Dict[int, List[ClaimItem]] = defaultdict(list)
        for c in extraction.claims:
            claims_by_page[c.page_or_slide].append(c)

        if not claims_by_page:
            lines.append("> 추출된 검증 대상 주장이 없습니다.")
            lines.append("")
        else:
            for page_no in sorted(claims_by_page.keys()):
                lines.append(f"### 페이지/슬라이드 {page_no}")
                lines.append("")
                for claim in claims_by_page[page_no]:
                    ver = verdicts_by_id.get(claim.claim_id)
                    badge = _VERDICT_BADGE[ver.verdict] if ver else "미검증"
                    dup_info = (
                        f" *(반복 등장 페이지 병합: {', '.join(str(p) for p in claim.duplicate_pages)})*"
                        if len(claim.duplicate_pages) > 1
                        else ""
                    )
                    lines.append(f"#### [{claim.claim_id}] {badge}")
                    lines.append("")
                    lines.append(
                        f"- **위치**: 페이지/슬라이드 {claim.page_or_slide} (`{claim.location_type.value}`){dup_info}"
                    )
                    lines.append(
                        f"- **인용 표기 / 매핑 문헌**: {', '.join(claim.citation_markers) or '없음'} → {', '.join(claim.reference_ids) or '매핑 없음'}"
                    )
                    lines.append("")
                    lines.append("| 구분 | 내용 |")
                    lines.append("| :--- | :--- |")
                    lines.append(f"| **브로셔/강연자료 원문** | {_md_escape(claim.claim_text)} |")

                    if ver and ver.evidence_quotes:
                        quote_blocks: List[str] = []
                        for eq in ver.evidence_quotes:
                            if not eq.quote_verified_in_source:
                                check_mark = "원문 대조 미확인(직접 점검 필요)"
                            elif not eq.quote_relevant_to_claim:
                                check_mark = "원문 존재하나 직접 근거 아님(전문 확인 필요)"
                            else:
                                check_mark = "원문 대조 확인됨"
                            quote_blocks.append(
                                f"[{eq.ref_id} · {eq.location} · {check_mark}] \"{_md_escape(eq.verbatim_quote)}\""
                            )
                        lines.append(f"| **논문 원문 발췌 (Verbatim Quote)** | {'<br>'.join(quote_blocks)} |")
                    else:
                        lines.append("| **논문 원문 발췌 (Verbatim Quote)** | 확보된 발췌문 없음 |")

                    lines.append("")
                    if ver:
                        if ver.verdict == VerdictLevel.ABSTRACT_ONLY:
                            lines.append("<details>")
                            lines.append("<summary>임상시험 4대 기준 검토 펼치기 (초록 범위 내 특이 모순 없음)</summary>")
                            lines.append("")
                            lines.append(f"- **수치 정확성**: {ver.dimensions.numerical_accuracy}")
                            lines.append(f"- **통계적 유의성/과장**: {ver.dimensions.statistical_interpretation}")
                            lines.append(f"- **연구 설계/대상군**: {ver.dimensions.study_design_and_population}")
                            lines.append(f"- **안전성/단서 조항**: {ver.dimensions.safety_and_caveats}")
                            lines.append("")
                            lines.append("</details>")
                            lines.append("")
                        else:
                            lines.append("**임상시험 4대 기준 검토**:")
                            lines.append(f"- **수치 정확성**: {ver.dimensions.numerical_accuracy}")
                            lines.append(f"- **통계적 유의성/과장**: {ver.dimensions.statistical_interpretation}")
                            lines.append(f"- **연구 설계/대상군**: {ver.dimensions.study_design_and_population}")
                            lines.append(f"- **안전성/단서 조항**: {ver.dimensions.safety_and_caveats}")
                            lines.append("")
                        lines.append(f"- **상세 판정 사유**: {ver.rationale}")
                        if ver.suggested_revision:
                            lines.append(f"- **수정 권고안**: `{ver.suggested_revision}`")
                        lines.append("")

        # ====================================================================
        # 4. 참고문헌 확보 이력 (Audit Log)
        # ====================================================================
        lines.append("## 4. 참고문헌 확보 이력 (Audit Log)")
        lines.append("")
        if not extraction.references:
            lines.append("> 문서에서 추출된 참고문헌이 없습니다.")
            lines.append("")
        else:
            lines.append("| Ref ID | 저자/연도/저널 | 식별자 (DOI / PMID) | 확보 경로 | 확보 상태 | 매칭 신뢰도 | 비고 |")
            lines.append("| :--- | :--- | :--- | :--- | :--- | :---: | :--- |")
            manual_needed: List[RetrievedPaper] = []

            for ref in extraction.references:
                paper = papers_by_id.get(ref.ref_id)
                eff_cit = paper.citation if paper is not None else ref
                meta_summary = " / ".join(
                    p for p in (eff_cit.first_author, str(eff_cit.year) if eff_cit.year else None, eff_cit.journal) if p
                ) or _md_escape(eff_cit.raw_citation_text[:50])
                ids_str = " / ".join(
                    p
                    for p in (
                        f"DOI:{eff_cit.doi}" if eff_cit.doi else None,
                        f"PMID:{eff_cit.pmid}" if eff_cit.pmid else None,
                    )
                    if p
                ) or "-"
                if paper:
                    src = paper.retrieval_source.value
                    status = paper.content_status.value
                    conf = f"{paper.match_confidence:.2f}"
                    note = _md_escape("; ".join(paper.retrieval_notes[-2:])) if paper.retrieval_notes else "-"
                    if paper.content_status in {ContentStatus.ABSTRACT_ONLY, ContentStatus.MISSING_FULLTEXT}:
                        manual_needed.append(paper)
                else:
                    src = "Failed"
                    status = ContentStatus.MISSING_FULLTEXT.value
                    conf = "0.00"
                    note = "수집 미수행"

                lines.append(
                    f"| `{ref.ref_id}` | {_md_escape(meta_summary)} | {_md_escape(ids_str)} | "
                    f"{src} | `{status}` | {conf} | {note} |"
                )
            lines.append("")

            lines.append("### 수동 PDF 업로드 필요 미확보 논문 체크리스트")
            lines.append("")
            if not manual_needed:
                lines.append("> 모든 참고문헌의 전문(Full-Text)이 확보되었습니다.")
            else:
                lines.append(
                    "> 아래 논문의 PDF 파일을 참고문헌 폴더(`--ref-dir`)에 저장한 뒤 "
                    "`--resume` 옵션으로 재실행하면 해당 항목만 자동으로 추가 검증합니다."
                )
                lines.append("")
                for p in manual_needed:
                    cit = p.citation
                    hint_id = cit.doi or cit.pmid or cit.title or cit.raw_citation_text[:80]
                    lines.append(
                        f"- [ ] **`{p.ref_id}`** (`{p.content_status.value}`): "
                        f"{cit.raw_citation_text} *(식별 힌트: `{hint_id}`)*"
                    )
            lines.append("")

        report_path.write_text("\n".join(lines), encoding="utf-8")
        return report_path
