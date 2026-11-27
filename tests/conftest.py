from __future__ import annotations

import logging
import zipfile
from pathlib import Path

import pytest
from docx import Document

from config import AppSettings
from scripts.generate_samples import create_mock_paper_pdf, create_sample_pptx


@pytest.fixture
def test_logger() -> logging.Logger:
    logger = logging.getLogger("clinical_fact_checker.test")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    return logger


@pytest.fixture
def temp_settings(tmp_path: Path) -> AppSettings:
    ref_dir = tmp_path / "references"
    ref_dir.mkdir(parents=True, exist_ok=True)
    return AppSettings(
        _env_file=None,
        llm_backend="gemini",
        gemini_api_key="test-key",
        offline_mode=True,
        enable_google_scholar=False,
        ref_dir=ref_dir,
        output_dir=tmp_path / "output",
        cache_dir=tmp_path / "cache",
        work_dir=tmp_path / "workspace",
        log_dir=tmp_path / "logs",
    )


def build_docx_with_xml_footnote(docx_path: Path) -> None:
    """word/footnotes.xml 및 footnoteReference를 포함한 실제 Word 각주 DOCX 픽스처 생성"""
    doc = Document()
    p = doc.add_paragraph("Phase 3 trial demonstrated HR 0.74 (95% CI 0.63-0.87, p=0.0002).")
    doc.save(str(docx_path))

    # word/document.xml에 footnoteReference 삽입 및 word/footnotes.xml 주입
    with zipfile.ZipFile(docx_path, "r") as zin:
        files = {name: zin.read(name) for name in zin.namelist()}

    doc_xml = files["word/document.xml"].decode("utf-8")
    fn_ref_xml = (
        '<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr>'
        '<w:footnoteReference w:id="1"/></w:r>'
    )
    doc_xml = doc_xml.replace("</w:p>", f"{fn_ref_xml}</w:p>", 1)
    files["word/document.xml"] = doc_xml.encode("utf-8")

    footnotes_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        '<w:footnote w:id="1"><w:p><w:r><w:t>'
        'Smith J, et al. Efficacy of Cardiovaxin. N Engl J Med. 2024;390(4):312-324. doi:10.1056/NEJMoa2400123'
        '</w:t></w:r></w:p></w:footnote>'
        "</w:footnotes>"
    )
    files["word/footnotes.xml"] = footnotes_xml.encode("utf-8")

    with zipfile.ZipFile(docx_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, content in files.items():
            zout.writestr(name, content)


@pytest.fixture
def sample_pptx_and_refs(tmp_path: Path) -> tuple[Path, Path]:
    ref_dir = tmp_path / "references"
    create_mock_paper_pdf(
        output_path=ref_dir / "Paper1_Cardiovaxin.pdf",
        title="Efficacy and Safety of Cardiovaxin in Patients with Chronic Heart Failure: A Phase 3 Randomized Trial",
        authors="Smith J, Park H, Tanaka K, et al.",
        journal_line="N Engl J Med. 2024;390(4):312-324.",
        doi="10.1056/NEJMoa2400123",
        pmid="38400101",
        pmcid="PMC10900101",
        abstract_lines=[
            "Methods: N=1,240 ITT patients randomized 1:1.",
            "Results: Primary endpoint HR 0.74, 95% CI 0.63-0.87, P=0.0002, median follow-up 24.5 months.",
        ],
        results_lines=[
            "Among N=1,240 randomized ITT patients, HR 0.74, 95% CI 0.63-0.87, P=0.0002, median follow-up 24.5 months.",
        ],
        subgroup_lines=[
            "Exploratory subgroup aged >=75 years (n=94): HR 0.89, 95% CI 0.64-1.24, P=0.48, not statistically significant.",
        ],
        safety_lines=[
            "Symptomatic hypotension 11.2% vs 4.1%.",
        ],
    )
    create_mock_paper_pdf(
        output_path=ref_dir / "Paper2_Oncozumab.pdf",
        title="Oncozumab Plus Standard Chemotherapy in Advanced Non-Small Cell Lung Cancer (ONCO-LUNG 3)",
        authors="Kim SH, Chen L, Patel R, et al.",
        journal_line="Lancet Oncol. 2023;24(11):1201-1212.",
        doi="10.1016/S1470-2045(23)00511-9",
        pmid="38001122",
        pmcid=None,
        abstract_lines=[
            "Methods: N=612 ITT patients in Phase 3 RCT.",
            "Results: Median PFS 14.8 months vs 9.2 months (HR 0.68, 95% CI 0.55-0.84, P=0.0004).",
        ],
        results_lines=[
            "In N=612 ITT patients, median PFS 14.8 months vs 9.2 months (HR 0.68, 95% CI 0.55-0.84, P=0.0004).",
        ],
        subgroup_lines=[],
        safety_lines=["Grade >=3 neutropenia 28.4%."],
    )
    pptx_path = tmp_path / "sample_lecture.pptx"
    create_sample_pptx(pptx_path)
    return pptx_path, ref_dir
