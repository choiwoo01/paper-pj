from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import quote

import httpx

from config import AppSettings
from retrievers.paper_parser import extract_sections_from_pdf, extract_sections_from_xml
from schemas import NormalizedCitation, PaperSection, RetrievalSource

EUROPE_PMC_SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
EUROPE_PMC_FULLTEXT = "https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML"
NCBI_PMC_EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
UNPAYWALL_API = "https://api.unpaywall.org/v2/{doi}"
OPENALEX_WORKS_API = "https://api.openalex.org/works/https://doi.org/{doi}"


def _is_valid_contact_email(email: Optional[str]) -> bool:
    if not email or "@" not in email:
        return False
    local, domain = email.strip().split("@", 1)
    return bool(local and "." in domain)


class OpenAccessClient:
    """
    Europe PMC, NCBI PMC, Unpaywall 및 OpenAlex API를 통해 합법적인 Open Access
    Full-Text XML 또는 PDF 원문을 확보합니다.
    """

    def __init__(self, settings: AppSettings, http_client: httpx.Client) -> None:
        self.settings = settings
        self.http_client = http_client

    def fetch_fulltext(
        self,
        citation: NormalizedCitation,
        paper_cache_dir: Path,
    ) -> Tuple[
        Optional[RetrievalSource],
        Optional[str],
        Optional[str],
        List[PaperSection],
        List[str],
    ]:
        notes: List[str] = []
        pmcid = citation.pmcid

        # 1) PMCID 미확보 시 Europe PMC 검색으로 PMCID 조회
        if not pmcid and (citation.doi or citation.pmid or citation.title):
            discovered_pmcid, search_notes = self._discover_pmcid_europe_pmc(citation)
            notes.extend(search_notes)
            if discovered_pmcid:
                pmcid = discovered_pmcid

        # 2) Europe PMC Full-Text XML 시도
        if pmcid:
            res = self._try_europe_pmc_xml(pmcid, paper_cache_dir, notes)
            if res is not None:
                return res

            # 3) NCBI PMC Full-Text XML 폴백
            res = self._try_ncbi_pmc_xml(pmcid, paper_cache_dir, notes)
            if res is not None:
                return res

        # 4) Unpaywall API 합법적 OA PDF 다운로드
        if citation.doi:
            res = self._try_unpaywall_pdf(citation.doi, paper_cache_dir, notes)
            if res is not None:
                return res

            # 5) OpenAlex Works API 합법적 OA PDF 폴백 (이메일 미설정 시에도 동작)
            res = self._try_openalex_pdf(citation.doi, paper_cache_dir, notes)
            if res is not None:
                return res

        return None, None, None, [], notes

    def _discover_pmcid_europe_pmc(
        self,
        citation: NormalizedCitation,
    ) -> Tuple[Optional[str], List[str]]:
        notes: List[str] = []
        query = None
        if citation.doi:
            query = f'DOI:"{citation.doi}"'
        elif citation.pmid:
            query = f"EXT_ID:{citation.pmid} AND SRC:MED"
        elif citation.title:
            clean_title = citation.title.replace('"', "").strip()
            query = f'TITLE:"{clean_title}"'

        if not query:
            return None, notes

        try:
            resp = self.http_client.get(
                EUROPE_PMC_SEARCH,
                params={"query": query, "format": "json", "pageSize": "3", "resultType": "core"},
            )
            resp.raise_for_status()
            results = resp.json().get("resultList", {}).get("result", [])
            for item in results:
                pmcid = item.get("pmcid")
                if pmcid:
                    notes.append(f"Europe PMC에서 PMCID 확인 ({pmcid})")
                    return str(pmcid).upper(), notes
        except Exception as exc:
            notes.append(f"Europe PMC 검색 오류: {exc}")
        return None, notes

    def _try_europe_pmc_xml(
        self,
        pmcid: str,
        paper_cache_dir: Path,
        notes: List[str],
    ) -> Optional[Tuple[RetrievalSource, str, Optional[str], List[PaperSection], List[str]]]:
        url = EUROPE_PMC_FULLTEXT.format(pmcid=pmcid)
        try:
            resp = self.http_client.get(url)
            if resp.status_code != 200 or "<body" not in resp.text.lower():
                notes.append(f"Europe PMC 전문 XML 미제공 (status={resp.status_code}, {pmcid})")
                return None
            abstract_text, sections = extract_sections_from_xml(resp.text)
            body_sections = [s for s in sections if s.heading.lower() != "abstract"]
            if not body_sections:
                notes.append(f"Europe PMC XML 내 본문 섹션 비어 있음 ({pmcid})")
                return None

            paper_cache_dir.mkdir(parents=True, exist_ok=True)
            xml_path = paper_cache_dir / f"{pmcid}_europepmc.xml"
            xml_path.write_text(resp.text, encoding="utf-8")
            notes.append(f"Europe PMC Full-Text XML 다운로드 성공 ({pmcid})")
            return (
                RetrievalSource.EUROPE_PMC_FULLTEXT,
                str(xml_path),
                abstract_text,
                sections,
                notes,
            )
        except Exception as exc:
            notes.append(f"Europe PMC XML 다운로드 오류 ({pmcid}): {exc}")
            return None

    def _try_ncbi_pmc_xml(
        self,
        pmcid: str,
        paper_cache_dir: Path,
        notes: List[str],
    ) -> Optional[Tuple[RetrievalSource, str, Optional[str], List[PaperSection], List[str]]]:
        params = {"db": "pmc", "id": pmcid, "retmode": "xml"}
        if self.settings.ncbi_api_key:
            params["api_key"] = self.settings.ncbi_api_key
        try:
            resp = self.http_client.get(NCBI_PMC_EFETCH, params=params)
            if resp.status_code != 200 or "<body" not in resp.text.lower():
                notes.append(f"NCBI PMC 전문 XML 미제공 (status={resp.status_code}, {pmcid})")
                return None
            abstract_text, sections = extract_sections_from_xml(resp.text)
            body_sections = [s for s in sections if s.heading.lower() != "abstract"]
            if not body_sections:
                notes.append(f"NCBI PMC XML 내 본문 섹션 미포함/엠바고 ({pmcid})")
                return None

            paper_cache_dir.mkdir(parents=True, exist_ok=True)
            xml_path = paper_cache_dir / f"{pmcid}_pmc.xml"
            xml_path.write_text(resp.text, encoding="utf-8")
            notes.append(f"NCBI PMC Full-Text XML 다운로드 성공 ({pmcid})")
            return (
                RetrievalSource.PMC_FULLTEXT,
                str(xml_path),
                abstract_text,
                sections,
                notes,
            )
        except Exception as exc:
            notes.append(f"NCBI PMC XML 다운로드 오류 ({pmcid}): {exc}")
            return None

    def _try_unpaywall_pdf(
        self,
        doi: str,
        paper_cache_dir: Path,
        notes: List[str],
    ) -> Optional[Tuple[RetrievalSource, str, Optional[str], List[PaperSection], List[str]]]:
        email = self.settings.unpaywall_email or self.settings.ncbi_email
        if not _is_valid_contact_email(email):
            notes.append("유효한 UNPAYWALL_EMAIL 미설정으로 Unpaywall 조회 생략 (OpenAlex 폴백 시도)")
            return None

        api_url = UNPAYWALL_API.format(doi=quote(doi, safe="/"))
        try:
            resp = self.http_client.get(api_url, params={"email": email})
            if resp.status_code != 200:
                notes.append(f"Unpaywall 조회 결과 없음 (status={resp.status_code}, DOI={doi})")
                return None
            data = resp.json()
            if not data.get("is_oa"):
                notes.append(f"Unpaywall 유료(Paywall) 논문 확인 (is_oa=false, DOI={doi})")
                return None

            pdf_url: Optional[str] = None
            best_loc = data.get("best_oa_location") or {}
            pdf_url = best_loc.get("url_for_pdf")
            if not pdf_url:
                for loc in data.get("oa_locations") or []:
                    if loc.get("url_for_pdf"):
                        pdf_url = loc["url_for_pdf"]
                        break

            if not pdf_url:
                notes.append(f"Unpaywall OA이나 직접 PDF URL 없음 (DOI={doi})")
                return None

            return self._download_and_parse_oa_pdf(
                pdf_url=pdf_url,
                source=RetrievalSource.UNPAYWALL_PDF,
                cache_path=paper_cache_dir / "unpaywall_paper.pdf",
                source_label="Unpaywall",
                notes=notes,
            )
        except Exception as exc:
            notes.append(f"Unpaywall 조회/다운로드 오류 (DOI={doi}): {exc}")
            return None

    def _try_openalex_pdf(
        self,
        doi: str,
        paper_cache_dir: Path,
        notes: List[str],
    ) -> Optional[Tuple[RetrievalSource, str, Optional[str], List[PaperSection], List[str]]]:
        api_url = OPENALEX_WORKS_API.format(doi=quote(doi, safe="/"))
        email = self.settings.unpaywall_email or self.settings.ncbi_email
        params = {"mailto": email} if _is_valid_contact_email(email) else {}
        try:
            resp = self.http_client.get(api_url, params=params)
            if resp.status_code != 200:
                notes.append(f"OpenAlex 조회 결과 없음 (status={resp.status_code}, DOI={doi})")
                return None
            data = resp.json()
            oa_info = data.get("open_access") or {}
            if not oa_info.get("is_oa"):
                notes.append(f"OpenAlex 비오픈액세스/유료 논문 확인 (is_oa=false, DOI={doi})")
                return None

            pdf_url: Optional[str] = None
            best_loc = data.get("best_oa_location") or {}
            pdf_url = best_loc.get("pdf_url")
            if not pdf_url:
                for loc in data.get("locations") or []:
                    if loc.get("pdf_url"):
                        pdf_url = loc["pdf_url"]
                        break
            if not pdf_url and isinstance(oa_info.get("oa_url"), str) and ".pdf" in oa_info["oa_url"].lower():
                pdf_url = oa_info["oa_url"]

            if not pdf_url:
                notes.append(f"OpenAlex OA이나 직접 PDF URL 없음 (DOI={doi})")
                return None

            return self._download_and_parse_oa_pdf(
                pdf_url=pdf_url,
                source=RetrievalSource.OPENALEX_PDF,
                cache_path=paper_cache_dir / "openalex_paper.pdf",
                source_label="OpenAlex",
                notes=notes,
            )
        except Exception as exc:
            notes.append(f"OpenAlex 조회/다운로드 오류 (DOI={doi}): {exc}")
            return None

    def _download_and_parse_oa_pdf(
        self,
        pdf_url: str,
        source: RetrievalSource,
        cache_path: Path,
        source_label: str,
        notes: List[str],
    ) -> Optional[Tuple[RetrievalSource, str, Optional[str], List[PaperSection], List[str]]]:
        pdf_resp = self.http_client.get(pdf_url)
        pdf_resp.raise_for_status()
        if not pdf_resp.content.startswith(b"%PDF"):
            notes.append(f"{source_label} PDF 링크가 유효한 PDF 바이너리를 반환하지 않음 ({pdf_url})")
            return None

        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_bytes(pdf_resp.content)
        abstract_text, sections = extract_sections_from_pdf(cache_path)
        if not sections:
            notes.append(f"{source_label} PDF 텍스트 추출 결과 없음")
            return None

        notes.append(f"{source_label} 합법적 OA PDF 다운로드 성공 ({pdf_url})")
        return (
            source,
            str(cache_path),
            abstract_text,
            sections,
            notes,
        )
