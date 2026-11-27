from __future__ import annotations

from pathlib import Path

from retrievers.local_matcher import LocalPaperMatcher
from schemas import ContentStatus, NormalizedCitation, RetrievalSource
from scripts.generate_samples import create_mock_paper_pdf


def test_local_matcher_prioritizes_doi_pmid_and_fuzzy_title(tmp_path: Path) -> None:
    ref_dir = tmp_path / "references"
    cache_dir = tmp_path / "cache"

    create_mock_paper_pdf(
        output_path=ref_dir / "Cardiovaxin_Study.pdf",
        title="Efficacy and Safety of Cardiovaxin in Patients with Chronic Heart Failure: A Phase 3 Randomized Trial",
        authors="Smith J, Park H.",
        journal_line="N Engl J Med. 2024;390(4):312-324.",
        doi="10.1056/NEJMoa2400123",
        pmid="38400101",
        pmcid=None,
        abstract_lines=["N=1,240 patients randomized 1:1."],
        results_lines=["HR 0.74, 95% CI 0.63-0.87, P=0.0002."],
        subgroup_lines=[],
        safety_lines=[],
    )
    create_mock_paper_pdf(
        output_path=ref_dir / "PMID_38001122_Paper.pdf",
        title="Oncozumab Plus Standard Chemotherapy in Advanced Non-Small Cell Lung Cancer",
        authors="Kim SH, Chen L.",
        journal_line="Lancet Oncol. 2023;24(11):1201-1212.",
        doi="10.1016/S1470-2045(23)00511-9",
        pmid="38001122",
        pmcid=None,
        abstract_lines=["N=612 ITT patients."],
        results_lines=["Median PFS 14.8 months vs 9.2 months."],
        subgroup_lines=[],
        safety_lines=[],
    )

    matcher = LocalPaperMatcher(ref_dir=ref_dir, cache_dir=cache_dir)

    # 1) DOI 매칭
    by_doi = matcher.match(
        NormalizedCitation(
            ref_id="ref_01",
            raw_citation_text="Smith J. doi:10.1056/NEJMoa2400123",
            doi="10.1056/NEJMoa2400123",
        )
    )
    assert by_doi is not None
    assert by_doi.content_status == ContentStatus.FULLTEXT_AVAILABLE
    assert by_doi.retrieval_source == RetrievalSource.LOCAL_PDF
    assert by_doi.match_confidence == 1.0

    # 2) PMID 매칭
    by_pmid = matcher.match(
        NormalizedCitation(
            ref_id="ref_02",
            raw_citation_text="Kim SH. PMID: 38001122",
            pmid="38001122",
        )
    )
    assert by_pmid is not None
    assert by_pmid.match_confidence >= 0.95
    assert "38001122" in (by_pmid.local_or_cached_path or "")

    # 3) DOI/PMID 없이 제목 유사도 매칭
    by_title = matcher.match(
        NormalizedCitation(
            ref_id="ref_03",
            raw_citation_text="Smith J. Efficacy and Safety of Cardiovaxin in Patients with Chronic Heart Failure.",
            title="Efficacy and Safety of Cardiovaxin in Patients with Chronic Heart Failure",
            first_author="Smith",
            year=2024,
        )
    )
    assert by_title is not None
    assert by_title.match_confidence >= 0.85
    assert (cache_dir / "local_index.json").exists()
