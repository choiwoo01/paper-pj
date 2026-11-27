from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import List, Optional

import httpx
from lxml import etree
from rapidfuzz import fuzz

from config import AppSettings
from schemas import NormalizedCitation

EUTILS_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


@dataclass
class PubMedRecord:
    pmid: str
    pmcid: Optional[str]
    doi: Optional[str]
    title: Optional[str]
    first_author: Optional[str]
    journal: Optional[str]
    year: Optional[int]
    abstract_text: Optional[str]


def _verify_candidate(
    record: PubMedRecord,
    citation: NormalizedCitation,
    used_vol_page_query: bool = False,
) -> bool:
    """PubMed 검색 후보가 요청한 인용 서지정보와 실제로 부합하는지 교차 검증합니다."""
    if citation.pmid and record.pmid == citation.pmid:
        return True
    if citation.doi and record.doi and citation.doi.lower() == record.doi.lower():
        return True

    if citation.year and record.year and abs(citation.year - record.year) > 1:
        return False

    author_ok = bool(
        citation.first_author
        and record.first_author
        and (
            citation.first_author.lower() in record.first_author.lower()
            or record.first_author.lower() in citation.first_author.lower()
        )
    )
    title_ok = bool(
        citation.title
        and record.title
        and fuzz.token_set_ratio(citation.title.lower(), record.title.lower()) >= 65
    )
    journal_ok = bool(
        citation.journal
        and record.journal
        and fuzz.partial_ratio(
            re.sub(r"[^a-z0-9]", "", citation.journal.lower()),
            re.sub(r"[^a-z0-9]", "", record.journal.lower()),
        )
        >= 80
    )

    if used_vol_page_query:
        return journal_ok or author_ok or title_ok
    if title_ok:
        return True
    if author_ok and (journal_ok or citation.year == record.year):
        return True
    return False


class PubMedClient:
    """
    NCBI E-utilities 기반 PubMed 검색 및 공식 메타데이터/초록 확보 클라이언트.
    Rate Limit(미설정 시 초당 3회, NCBI_API_KEY 설정 시 초당 10회)을 엄격히 준수합니다.
    """

    def __init__(self, settings: AppSettings, http_client: httpx.Client) -> None:
        self.settings = settings
        self.http_client = http_client
        self._min_interval = 0.11 if settings.ncbi_api_key else 0.35
        self._last_request_ts = 0.0

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < self._min_interval:
            time.sleep(self._min_interval - elapsed)
        self._last_request_ts = time.monotonic()

    def _base_params(self) -> dict[str, str]:
        params: dict[str, str] = {"tool": "ClinicalFactChecker"}
        if self.settings.ncbi_api_key:
            params["api_key"] = self.settings.ncbi_api_key
        if self.settings.ncbi_email:
            params["email"] = self.settings.ncbi_email
        return params

    def fetch_metadata_and_abstract(
        self,
        citation: NormalizedCitation,
    ) -> tuple[Optional[PubMedRecord], List[str]]:
        """서지정보만으로 PubMed에서 PMID, PMCID, DOI 및 공식 초록을 조회합니다."""
        notes: List[str] = []

        if citation.pmid:
            records, fetch_notes = self._efetch_pmids([citation.pmid])
            notes.extend(fetch_notes)
            if records:
                notes.append(f"PubMed 메타데이터/초록 확보 성공 (PMID: {records[0].pmid})")
                return records[0], notes
            return None, notes

        candidate_groups, search_notes = self._search_candidate_pmid_groups(citation)
        notes.extend(search_notes)
        if not candidate_groups:
            return None, notes

        for pmid_list, used_vol_page in candidate_groups:
            records, fetch_notes = self._efetch_pmids(pmid_list)
            notes.extend(fetch_notes)
            for rec in records:
                if _verify_candidate(rec, citation, used_vol_page_query=used_vol_page):
                    notes.append(f"PubMed 메타데이터/초록 확보 및 서지 검증 성공 (PMID: {rec.pmid})")
                    return rec, notes

        notes.append("PubMed 후보 논문 중 인용 서지와 일치하는 논문을 확인하지 못함")
        return None, notes

    def _efetch_pmids(self, pmids: List[str]) -> tuple[List[PubMedRecord], List[str]]:
        notes: List[str] = []
        if not pmids:
            return [], notes
        try:
            self._throttle()
            params = {
                **self._base_params(),
                "db": "pubmed",
                "id": ",".join(pmids),
                "retmode": "xml",
            }
            resp = self.http_client.get(f"{EUTILS_BASE}/efetch.fcgi", params=params)
            resp.raise_for_status()
            records = self._parse_pubmed_xml_list(resp.text, fallback_pmid=pmids[0])
            if not records:
                notes.append(f"PubMed efetch XML 파싱 결과 없음 (PMIDs: {','.join(pmids)})")
            return records, notes
        except Exception as exc:
            notes.append(f"PubMed efetch 조회 실패 (PMIDs: {','.join(pmids)}): {exc}")
            return [], notes

    def _search_candidate_pmid_groups(
        self,
        citation: NormalizedCitation,
    ) -> tuple[List[tuple[List[str], bool]], List[str]]:
        notes: List[str] = []
        queries: List[tuple[str, bool]] = []

        if citation.doi:
            queries.append((f"{citation.doi}[DOI]", False))

        first_page = None
        if citation.pages:
            first_page = re.split(r"[-–−]", citation.pages)[0].strip()

        # DOI가 없는 국내/유럽 브로셔 인용을 위한 Journal/Author + Year + Volume + Pagination 정밀 쿼리
        if citation.year and citation.volume and first_page:
            if citation.journal:
                queries.append(
                    (
                        f'"{citation.journal}"[Journal] AND {citation.year}[DP] '
                        f"AND {citation.volume}[Volume] AND {first_page}[Pagination]",
                        True,
                    )
                )
            if citation.first_author:
                queries.append(
                    (
                        f"{citation.first_author}[Author] AND {citation.year}[DP] "
                        f"AND {citation.volume}[Volume] AND {first_page}[Pagination]",
                        True,
                    )
                )

        if citation.title:
            clean_title = citation.title.replace('"', "").strip()
            if citation.first_author and citation.year:
                queries.append(
                    (
                        f'"{clean_title}"[Title] AND {citation.first_author}[Author] AND {citation.year}[DP]',
                        False,
                    )
                )
            queries.append((f'"{clean_title}"[Title]', False))
            queries.append((clean_title, False))
        elif citation.first_author and citation.year:
            parts = [f"{citation.first_author}[Author]", f"{citation.year}[DP]"]
            if citation.journal:
                parts.append(f'"{citation.journal}"[Journal]')
            queries.append((" AND ".join(parts), False))

        found_groups: List[tuple[List[str], bool]] = []
        for query, is_vol_page in queries:
            try:
                self._throttle()
                params = {
                    **self._base_params(),
                    "db": "pubmed",
                    "term": query,
                    "retmax": "3",
                    "retmode": "json",
                }
                resp = self.http_client.get(f"{EUTILS_BASE}/esearch.fcgi", params=params)
                resp.raise_for_status()
                data = resp.json()
                id_list = [str(x) for x in data.get("esearchresult", {}).get("idlist", [])]
                if id_list:
                    found_groups.append((id_list, is_vol_page))
                    # DOI 또는 Vol+Page 정밀 검색에서 적중하면 즉시 반환
                    if citation.doi or is_vol_page:
                        return found_groups, notes
            except Exception as exc:
                notes.append(f"PubMed esearch 오류 ({query[:50]}): {exc}")
                break

        if not found_groups:
            notes.append("PubMed 검색 결과 일치 논문 없음")
        return found_groups, notes

    def _parse_pubmed_xml(self, xml_text: str, fallback_pmid: str) -> Optional[PubMedRecord]:
        records = self._parse_pubmed_xml_list(xml_text, fallback_pmid=fallback_pmid)
        return records[0] if records else None

    def _parse_pubmed_xml_list(self, xml_text: str, fallback_pmid: str) -> List[PubMedRecord]:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True)
        root = etree.fromstring(xml_text.encode("utf-8"), parser=parser)
        records: List[PubMedRecord] = []

        for article in root.findall(".//PubmedArticle"):
            pmid_el = article.find(".//MedlineCitation/PMID")
            pmid = pmid_el.text.strip() if pmid_el is not None and pmid_el.text else fallback_pmid

            pmcid: Optional[str] = None
            doi: Optional[str] = None
            for aid in article.findall(".//PubmedData/ArticleIdList/ArticleId"):
                id_type = (aid.get("IdType") or "").lower()
                val = (aid.text or "").strip()
                if id_type == "pmc" and val:
                    pmcid = val.upper() if val.upper().startswith("PMC") else f"PMC{val}"
                elif id_type == "doi" and val:
                    doi = val

            title_el = article.find(".//Article/ArticleTitle")
            title = " ".join("".join(title_el.itertext()).split()) if title_el is not None else None

            journal_el = article.find(".//Article/Journal/ISOAbbreviation")
            if journal_el is None:
                journal_el = article.find(".//Article/Journal/Title")
            journal = " ".join("".join(journal_el.itertext()).split()) if journal_el is not None else None

            year: Optional[int] = None
            year_el = article.find(".//Article/Journal/JournalIssue/PubDate/Year")
            if year_el is not None and year_el.text and year_el.text.strip().isdigit():
                year = int(year_el.text.strip())

            first_author: Optional[str] = None
            author_el = article.find(".//Article/AuthorList/Author[1]/LastName")
            if author_el is not None and author_el.text:
                first_author = author_el.text.strip()

            abstract_parts: List[str] = []
            for abs_el in article.findall(".//Article/Abstract/AbstractText"):
                label = (abs_el.get("Label") or "").strip()
                txt = " ".join("".join(abs_el.itertext()).split())
                if txt:
                    abstract_parts.append(f"{label}: {txt}" if label else txt)
            abstract_text = "\n".join(abstract_parts) if abstract_parts else None

            records.append(
                PubMedRecord(
                    pmid=pmid,
                    pmcid=pmcid,
                    doi=doi,
                    title=title,
                    first_author=first_author,
                    journal=journal,
                    year=year,
                    abstract_text=abstract_text,
                )
            )
        return records
