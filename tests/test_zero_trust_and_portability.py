from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import List, Type, TypeVar

import httpx
import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw
from pydantic import BaseModel
from typer.testing import CliRunner

from config import APP_ROOT, AppSettings, load_app_settings
from main import app as cli_app
from parsers.base import get_parser, normalize_unicode_superscripts
from parsers.claim_extractor import ClaimExtractor
from pipeline import FactCheckPipeline
from reporter.markdown_reporter import MarkdownReporter
from retrievers.citation_normalizer import CitationNormalizer
from retrievers.pubmed_client import PubMedClient
from schemas import (
    ClaimItem,
    ContentStatus,
    ExtractionResult,
    LLMClaimVerificationResponse,
    LLMEvidenceQuote,
    LLMVisionPageParseResponse,
    NormalizedCitation,
    PaperSection,
    RetrievalSource,
    RetrievedPaper,
    VerdictLevel,
)
from utils.llm_client import BaseLLMClient, OfflineHeuristicLLMClient
from verifier.engine import VerificationEngine

T = TypeVar("T", bound=BaseModel)


class MockVisionLLMClient(BaseLLMClient):
    """스캔 이미지 PDF Vision 추출 테스트용 모의 LLM 클라이언트"""

    is_offline: bool = False

    def __init__(self, vision_response: LLMVisionPageParseResponse) -> None:
        self.vision_response = vision_response
        self.image_calls = 0

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: Type[T],
    ) -> T:
        raise RuntimeError("Should fall back to deterministic rule-based claim extractor in this test")

    def generate_structured_from_image(
        self,
        system_prompt: str,
        user_prompt: str,
        image_bytes: bytes,
        mime_type: str,
        response_schema: Type[T],
    ) -> T:
        self.image_calls += 1
        assert mime_type in {"image/jpeg", "image/png"}
        assert len(image_bytes) > 100
        return self.vision_response  # type: ignore[return-value]


class FakeVerifyLLMClient(BaseLLMClient):
    def __init__(self, response: LLMClaimVerificationResponse) -> None:
        self.response = response

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: Type[T],
    ) -> T:
        return self.response  # type: ignore[return-value]

    def generate_structured_from_image(
        self,
        system_prompt: str,
        user_prompt: str,
        image_bytes: bytes,
        mime_type: str,
        response_schema: Type[T],
    ) -> T:
        raise NotImplementedError


def _create_image_only_pdf(pdf_path: Path) -> None:
    """텍스트 레이어가 전혀 없는 통이미지 스캔 PDF 픽스처를 생성합니다."""
    img = Image.new("RGB", (600, 800), color="white")
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 560, 120], fill=(20, 60, 120))
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_image(page.rect, stream=buf.getvalue())
    doc.save(str(pdf_path))
    doc.close()


def test_scanned_image_pdf_fails_fast_offline_and_parses_with_vision(
    tmp_path: Path,
    test_logger: logging.Logger,
) -> None:
    pdf_path = tmp_path / "scanned_brochure.pdf"
    _create_image_only_pdf(pdf_path)

    # 1) 오프라인 모드에서는 조용히 0건으로 끝내지 않고 즉시 RuntimeError로 차단해야 함
    with pytest.raises(RuntimeError, match="스캔/이미지"):
        get_parser(pdf_path, llm_client=OfflineHeuristicLLMClient(), logger=test_logger).parse(pdf_path)

    # 2) 온라인 Vision 클라이언트 연결 시 이미지 렌더링 + 본문/표/각주/상단 서지정보 추출 및 단일 문헌 자동 매핑
    vision_resp = LLMVisionPageParseResponse(
        body_blocks=[
            "로수바미브정은 고강도 스타틴 단독요법 대비 SAMS 발생 위험이 유의하게 낮았음.",
            "[Chart: Incidence of SAMS] Rosuvastatin 20mg 5.7% vs Rosuvastatin 5mg + Ezetimibe 10mg 0.7%, Odd raio, 0.12(95% CI, 0.03-0.53), p=0.005",
        ],
        tables=[
            "| Endpoint | High-intensity statin (n=282) | ROSUVAMIBE (n=279) | OR (95% CI) | P value |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| New-onset diabetes mellitus^[a] | 23(15.9) | 11(7.1) | 0.41(0.19-0.86) | 0.027 |"
        ],
        footnotes=[
            "[a] Evaluated in patients without diabetes mellitus (n = 300), high-intensity statin (n = 145), and combination therapy (n = 155)."
        ],
        detected_citations=[
            "The effects of high-dose StAtin Vs. low-dose statin plus Ezetimibe on SAMS and on reaching target LDL-cholesterol levels among older patients with ASCVD. J-J Cha, et al. J Intern Med. 2025 Apr;297(4):400-408."
        ],
    )
    mock_vision = MockVisionLLMClient(vision_resp)
    parsed = get_parser(pdf_path, llm_client=mock_vision, logger=test_logger).parse(pdf_path)

    assert mock_vision.image_calls == 1
    assert len(parsed.pages[0].detected_citations) == 1

    extraction = ClaimExtractor(logger=test_logger).extract(parsed, file_hash="scan1234")
    assert len(extraction.references) == 1
    assert extraction.references[0].first_author == "Cha"
    assert extraction.references[0].volume == "297"
    assert extraction.references[0].pages == "400-408"
    assert len(extraction.claims) >= 3
    # 인용 번호가 없는 브로셔 주장도 단일 문헌으로 자동 연결되어야 함
    assert all(c.reference_ids == ["ref_01"] for c in extraction.claims)
    # ^[a] 표 각주 단서 문맥이 표 주장 context_text에 보존되어야 함
    tbl_claims = [c for c in extraction.claims if "New-onset diabetes" in c.claim_text]
    assert tbl_claims and "n = 300" in (tbl_claims[0].context_text or "")


def test_empty_claims_never_prints_false_assurance_and_pipeline_fails_fast(
    tmp_path: Path,
    temp_settings: AppSettings,
    test_logger: logging.Logger,
) -> None:
    # 1) Reporter 가드레일: claims=0일 때 절대 '일치합니다'를 출력하지 않고 검증 실패 경고 출력
    extraction = ExtractionResult(
        source_file="empty.pdf",
        file_hash="00001111",
        total_pages_or_slides=2,
        claims=[],
        references=[],
    )
    report_path = MarkdownReporter().generate(
        output_dir=tmp_path,
        extraction=extraction,
        papers_by_id={},
        verifications=[],
        backend_label="gemini / gemini-2.5-flash",
    )
    txt = report_path.read_text(encoding="utf-8")
    assert "모든 검증 대상 주장이 참고 논문과 일치합니다" not in txt
    assert "검증 실패 (추출된 주장 0건)" in txt

    # 2) Pipeline Fail-Fast: 빈 PDF 실행 시 예외 발생 (exit 0 차단)
    empty_pdf = tmp_path / "blank.pdf"
    doc = fitz.open()
    doc.new_page()
    doc.save(str(empty_pdf))
    doc.close()

    pipeline = FactCheckPipeline(settings=temp_settings, logger=test_logger)
    with pytest.raises(RuntimeError, match="0건 추출"):
        pipeline.run(empty_pdf, resume=False)


def test_hyphenated_korean_author_title_first_citation_and_pubmed_vol_page_query(
    temp_settings: AppSettings,
) -> None:
    norm = CitationNormalizer()

    cit1 = norm.normalize("r1", "J-J Cha, et al. J Intern Med. 2025 Apr;297(4):400-408.")
    assert cit1.first_author == "Cha"
    assert cit1.journal == "J Intern Med"
    assert cit1.year == 2025
    assert cit1.volume == "297"
    assert cit1.pages == "400-408"

    cit2 = norm.normalize(
        "r2",
        "The effects of high-dose StAtin Vs. low-dose statin plus Ezetimibe on SAMS and on reaching target LDL-cholesterol levels among older patients with ASCVD. J-J Cha, et al. J Intern Med. 2025 Apr;297(4):400-408.",
    )
    assert cit2.first_author == "Cha"
    assert cit2.title is not None and "StAtin" in cit2.title
    assert cit2.journal == "J Intern Med"
    assert cit2.volume == "297"
    assert cit2.pages == "400-408"

    # PubMedClient가 Journal+Year+Volume+Pagination 정밀 검색 및 후보 검증을 수행하는지 확인
    seen_terms: List[str] = []
    pubmed_xml = """<?xml version="1.0"?>
    <PubmedArticleSet>
      <PubmedArticle>
        <MedlineCitation>
          <PMID>39900400</PMID>
          <Article>
            <Journal><ISOAbbreviation>J Intern Med</ISOAbbreviation><JournalIssue><PubDate><Year>2025</Year></PubDate></JournalIssue></Journal>
            <ArticleTitle>The effects of high-dose StAtin Vs. low-dose statin plus Ezetimibe on SAMS among older patients with ASCVD.</ArticleTitle>
            <Abstract><AbstractText>Positive SAMS occurred in 0.7% vs 5.7% (OR 0.12, p=0.005).</AbstractText></Abstract>
            <AuthorList><Author><LastName>Cha</LastName></Author></AuthorList>
          </Article>
        </MedlineCitation>
        <PubmedData><ArticleIdList><ArticleId IdType="doi">10.1111/joim.20001</ArticleId></ArticleIdList></PubmedData>
      </PubmedArticle>
    </PubmedArticleSet>"""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "esearch.fcgi" in url:
            seen_terms.append(request.url.params.get("term", ""))
            return httpx.Response(200, json={"esearchresult": {"idlist": ["39900400"]}})
        if "efetch.fcgi" in url:
            return httpx.Response(200, text=pubmed_xml)
        return httpx.Response(404)

    pm_client = PubMedClient(temp_settings, httpx.Client(transport=httpx.MockTransport(handler)))
    record, _ = pm_client.fetch_metadata_and_abstract(cit2)
    assert record is not None
    assert record.pmid == "39900400"
    assert record.doi == "10.1111/joim.20001"
    assert any("297[Volume]" in t and "400[Pagination]" in t for t in seen_terms)


def test_unverified_quote_downgrades_verified_verdict(test_logger: logging.Logger) -> None:
    fake_llm = FakeVerifyLLMClient(
        LLMClaimVerificationResponse(
            verdict="일치 (Verified)",
            issue_categories=[],
            numerical_accuracy="일치",
            statistical_interpretation="일치",
            study_design_and_population="일치",
            safety_and_caveats="일치",
            rationale="일치합니다.",
            evidence_quotes=[
                LLMEvidenceQuote(
                    ref_id="ref_01",
                    verbatim_quote="Completely hallucinated quote not present in source text.",
                    location="Results",
                )
            ],
        )
    )
    engine = VerificationEngine(llm_client=fake_llm, logger=test_logger)
    paper = RetrievedPaper(
        ref_id="ref_01",
        citation=NormalizedCitation(ref_id="ref_01", raw_citation_text="Cha J-J, 2025"),
        content_status=ContentStatus.FULLTEXT_AVAILABLE,
        retrieval_source=RetrievalSource.EUROPE_PMC_FULLTEXT,
        sections=[PaperSection(heading="Results", text="Positive SAMS occurred in 0.7% vs 5.7% (OR 0.12, p=0.005).")],
    )
    claim = ClaimItem(
        claim_id="c1",
        page_or_slide=2,
        claim_text="SAMS 발생률 0.7% vs 5.7% (OR 0.12, p=0.005)",
        reference_ids=["ref_01"],
    )
    res = engine.verify_claim(claim, {"ref_01": paper})
    assert res.verdict == VerdictLevel.PARTIALLY_MATCHED
    assert res.severity_rank == 2
    assert "인용구 원문 대조 미확인" in res.issue_categories


def test_letter_superscript_normalization_and_portable_setup_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert normalize_unicode_superscripts("New-onset diabetes mellitusᵃ") == "New-onset diabetes mellitus^[a]"

    # 다른 작업 디렉토리(tmp_path/other_cwd)에서 실행해도 --setup --project-dir이 정상 동작해야 함
    custom_project = tmp_path / "portable_workspace"
    other_cwd = tmp_path / "unrelated_dir"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    runner = CliRunner()
    res_setup = runner.invoke(cli_app, ["--setup", "--project-dir", str(custom_project)])
    assert res_setup.exit_code == 0, res_setup.output

    for sub in ("input", "input/references", "output", "cache", "workspace", "logs"):
        assert (custom_project / sub).is_dir()
    assert (custom_project / ".env").is_file()
    assert f"PROJECT_ROOT={custom_project.resolve()}" in (custom_project / ".env").read_text(encoding="utf-8")

    # 로드된 설정이 CWD가 아니라 custom_project를 가리키는지 검증
    loaded = load_app_settings(project_dir=custom_project)
    assert loaded.project_root == custom_project.resolve()
    assert loaded.output_dir == (custom_project / "output").resolve()
    assert APP_ROOT.exists()

    res_check = runner.invoke(cli_app, ["--check-config", "--project-dir", str(custom_project)])
    assert res_check.exit_code == 0, res_check.output
