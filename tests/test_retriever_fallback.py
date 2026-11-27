from __future__ import annotations

import logging
from pathlib import Path
from typing import List

import httpx
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from config import AppSettings
from retrievers.manager import RetrievalManager
from schemas import ContentStatus, NormalizedCitation, RetrievalSource


def _make_pdf_bytes(text: str, tmp_path: Path) -> bytes:
    pdf_file = tmp_path / "oa_temp.pdf"
    c = canvas.Canvas(str(pdf_file), pagesize=letter)
    c.drawString(50, 720, text)
    c.save()
    return pdf_file.read_bytes()


def test_retriever_fallback_pubmed_to_europepmc_and_cache(
    temp_settings: AppSettings,
    test_logger: logging.Logger,
) -> None:
    temp_settings.offline_mode = False
    seen_urls: List[str] = []

    jats_xml = """<?xml version="1.0"?>
    <article>
      <front><article-meta><abstract><p>Abstract summary of trial.</p></abstract></article-meta></front>
      <body>
        <sec><title>Results</title><p>Primary endpoint HR 0.74 (95% CI 0.63-0.87, P=0.0002).</p></sec>
      </body>
    </article>"""

    pubmed_xml = """<?xml version="1.0"?>
    <PubmedArticleSet>
      <PubmedArticle>
        <MedlineCitation>
          <PMID>38400101</PMID>
          <Article>
            <Journal><Title>N Engl J Med</Title><JournalIssue><PubDate><Year>2024</Year></PubDate></JournalIssue></Journal>
            <ArticleTitle>Cardiovaxin Trial</ArticleTitle>
            <Abstract><AbstractText Label="RESULTS">HR 0.74, P=0.0002.</AbstractText></Abstract>
            <AuthorList><Author><LastName>Smith</LastName></Author></AuthorList>
          </Article>
        </MedlineCitation>
        <PubmedData>
          <ArticleIdList>
            <ArticleId IdType="doi">10.1056/NEJMoa2400123</ArticleId>
            <ArticleId IdType="pmc">PMC10900101</ArticleId>
          </ArticleIdList>
        </PubmedData>
      </PubmedArticle>
    </PubmedArticleSet>"""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_urls.append(url)
        if "esearch.fcgi" in url:
            return httpx.Response(200, json={"esearchresult": {"idlist": ["38400101"]}})
        if "efetch.fcgi" in url and "db=pubmed" in url:
            return httpx.Response(200, text=pubmed_xml)
        if "europepmc/webservices/rest/PMC10900101/fullTextXML" in url:
            return httpx.Response(200, text=jats_xml)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    mgr = RetrievalManager(temp_settings, test_logger, http_client=client)

    cit = NormalizedCitation(
        ref_id="ref_01",
        raw_citation_text="Smith J, et al. Cardiovaxin Trial. N Engl J Med. 2024. doi:10.1056/NEJMoa2400123",
        title="Cardiovaxin Trial",
        first_author="Smith",
        year=2024,
        doi="10.1056/NEJMoa2400123",
    )

    paper1 = mgr.retrieve_paper(cit)
    assert paper1.content_status == ContentStatus.FULLTEXT_AVAILABLE
    assert paper1.retrieval_source == RetrievalSource.EUROPE_PMC_FULLTEXT
    assert any("HR 0.74" in s.text for s in paper1.sections)
    calls_after_first = len(seen_urls)
    assert calls_after_first >= 2

    # 재실행 시 ./cache/에서 즉시 로드하여 중복 HTTP 요청이 없어야 함
    paper2 = mgr.retrieve_paper(cit)
    assert paper2.content_status == ContentStatus.FULLTEXT_AVAILABLE
    assert len(seen_urls) == calls_after_first


def test_retriever_paywall_and_scholar_captcha_safe_skip(
    temp_settings: AppSettings,
    test_logger: logging.Logger,
) -> None:
    temp_settings.offline_mode = False
    temp_settings.enable_google_scholar = True
    temp_settings.unpaywall_email = "mlr@example.com"

    seen_urls: List[str] = []
    pubmed_xml = """<?xml version="1.0"?>
    <PubmedArticleSet>
      <PubmedArticle>
        <MedlineCitation>
          <PMID>99900011</PMID>
          <Article>
            <ArticleTitle>Paywalled Oncology Trial</ArticleTitle>
            <Abstract><AbstractText>Median PFS 14.8 months (HR 0.68, P=0.0004).</AbstractText></Abstract>
          </Article>
        </MedlineCitation>
      </PubmedArticle>
    </PubmedArticleSet>"""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_urls.append(url)
        if "efetch.fcgi" in url and "db=pubmed" in url:
            return httpx.Response(200, text=pubmed_xml)
        if "europepmc/webservices/rest/search" in url:
            return httpx.Response(200, json={"resultList": {"result": []}})
        if "api.unpaywall.org" in url:
            return httpx.Response(200, json={"is_oa": False})
        if "scholar.google.com" in url:
            return httpx.Response(429, text="Our systems have detected unusual traffic / CAPTCHA")
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    mgr = RetrievalManager(temp_settings, test_logger, http_client=client)

    cit = NormalizedCitation(
        ref_id="ref_02",
        raw_citation_text="Kim SH. Paywalled Oncology Trial. Lancet Oncol. 2023. doi:10.1016/paywall.123 PMID: 99900011",
        title="Paywalled Oncology Trial",
        doi="10.1016/paywall.123",
        pmid="99900011",
    )

    paper = mgr.retrieve_paper(cit)
    # Google Scholar 429/CAPTCHA 차단에도 중단되지 않고 ABSTRACT_ONLY로 안전 분류
    assert paper.content_status == ContentStatus.ABSTRACT_ONLY
    assert paper.retrieval_source == RetrievalSource.PUBMED_ABSTRACT
    assert paper.abstract_text is not None and "14.8 months" in paper.abstract_text
    assert any("차단/CAPTCHA" in n for n in paper.retrieval_notes)

    # 보안 격리 검증: 브로셔 내부 문구 문자열이 외부 요청 URL에 절대 전달되지 않음
    assert all("CONFIDENTIAL_BROCHURE" not in u for u in seen_urls)


def test_retriever_unpaywall_oa_pdf_download(
    temp_settings: AppSettings,
    test_logger: logging.Logger,
    tmp_path: Path,
) -> None:
    temp_settings.offline_mode = False
    temp_settings.unpaywall_email = "mlr@example.com"
    pdf_bytes = _make_pdf_bytes("Results: Overall response rate 52.3% (P=0.001).", tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "esearch.fcgi" in url:
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})
        if "europepmc/webservices/rest/search" in url:
            return httpx.Response(200, json={"resultList": {"result": []}})
        if "api.unpaywall.org" in url:
            return httpx.Response(
                200,
                json={"is_oa": True, "best_oa_location": {"url_for_pdf": "https://oa.example.org/paper.pdf"}},
            )
        if "oa.example.org/paper.pdf" in url:
            return httpx.Response(200, content=pdf_bytes)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    mgr = RetrievalManager(temp_settings, test_logger, http_client=client)

    cit = NormalizedCitation(
        ref_id="ref_03",
        raw_citation_text="Park H. OA Study. 2024. doi:10.1000/oa.test",
        title="OA Study",
        doi="10.1000/oa.test",
    )

    paper = mgr.retrieve_paper(cit)
    assert paper.content_status == ContentStatus.FULLTEXT_AVAILABLE
    assert paper.retrieval_source == RetrievalSource.UNPAYWALL_PDF
    assert any("52.3%" in s.text for s in paper.sections)
