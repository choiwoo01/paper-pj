from __future__ import annotations

from retrievers.citation_normalizer import CitationNormalizer


def test_normalize_vancouver_with_doi_and_pmid() -> None:
    raw = (
        "1. Kim SH, Chen L, Patel R, et al. Oncozumab Plus Standard Chemotherapy in Advanced "
        "Non-Small Cell Lung Cancer. Lancet Oncol. 2023;24(11):1201-1212. "
        "doi:10.1016/S1470-2045(23)00511-9. PMID: 38001122."
    )
    cit = CitationNormalizer().normalize("ref_01", raw)
    assert cit.doi == "10.1016/S1470-2045(23)00511-9"
    assert cit.pmid == "38001122"
    assert cit.year == 2023
    assert cit.first_author == "Kim"
    assert cit.title is not None and "Oncozumab Plus Standard Chemotherapy" in cit.title
    assert cit.journal is not None and "Lancet Oncol" in cit.journal


def test_normalize_author_year_format() -> None:
    raw = (
        "Smith J, Park H, et al. (2024). Efficacy and Safety of Cardiovaxin in Chronic Heart Failure. "
        "New England Journal of Medicine, 390(4), 312-324. https://doi.org/10.1056/NEJMoa2400123"
    )
    cit = CitationNormalizer().normalize("ref_02", raw)
    assert cit.doi == "10.1056/NEJMoa2400123"
    assert cit.year == 2024
    assert cit.first_author == "Smith"
    assert cit.title == "Efficacy and Safety of Cardiovaxin in Chronic Heart Failure"
    assert cit.journal == "New England Journal of Medicine"


def test_normalize_short_footnote() -> None:
    raw = "2. Tanaka K, et al. Eur Heart J. 2025;46(2):110-119. PMCID: PMC10900101"
    cit = CitationNormalizer().normalize("ref_03", raw)
    assert cit.first_author == "Tanaka"
    assert cit.year == 2025
    assert cit.pmcid == "PMC10900101"
    assert cit.journal is not None and "Eur Heart J" in cit.journal
