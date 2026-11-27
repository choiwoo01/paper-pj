from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional, Tuple

import httpx

from config import AppSettings
from retrievers.paper_parser import extract_sections_from_pdf
from schemas import NormalizedCitation, PaperSection

SCHOLAR_URL = "https://scholar.google.com/scholar"
SERPAPI_URL = "https://serpapi.com/search.json"
_ANTI_BOT_SIGNALS = (
    "captcha",
    "recaptcha",
    "unusual traffic",
    "not a robot",
    "/sorry/index",
    "automated queries",
)
_PDF_LINK_RE = re.compile(r'href="(https?://[^"]+\.pdf(?:\?[^"]*)?)"', re.IGNORECASE)


class ScholarBlockedError(RuntimeError):
    """사내 IP 차단, Rate Limit(429), 또는 CAPTCHA 감지 시 즉시 상위로 알리는 예외"""


class ScholarClient:
    """
    Google Scholar 보조 PDF 링크 검색 클라이언트.
    - ENABLE_GOOGLE_SCHOLAR=true 일 때만 활성화됩니다.
    - SERPAPI_API_KEY 설정 시 안정적인 SerpAPI 경유 검색을 우선 사용합니다.
    - 직접 요청 시 짧은 타임아웃(기본 5초)과 즉시 차단/CAPTCHA 감지 시 우회 없이 안전하게 중단합니다.
    """

    def __init__(self, settings: AppSettings, http_client: httpx.Client) -> None:
        self.settings = settings
        self.http_client = http_client

    def search_and_fetch_pdf(
        self,
        citation: NormalizedCitation,
        paper_cache_dir: Path,
    ) -> Tuple[Optional[str], Optional[str], List[PaperSection], List[str]]:
        notes: List[str] = []
        if not self.settings.enable_google_scholar:
            notes.append("Google Scholar 보조 검색 비활성화 상태 (ENABLE_GOOGLE_SCHOLAR=false)")
            return None, None, [], notes

        query = self._build_query(citation)
        if not query:
            notes.append("Google Scholar 검색용 서지정보 부족")
            return None, None, [], notes

        try:
            if self.settings.serpapi_api_key:
                pdf_url = self._search_via_serpapi(query, notes)
            else:
                pdf_url = self._search_direct(query, notes)

            if not pdf_url:
                return None, None, [], notes

            pdf_resp = self.http_client.get(
                pdf_url,
                timeout=httpx.Timeout(self.settings.scholar_timeout),
            )
            pdf_resp.raise_for_status()
            if not pdf_resp.content.startswith(b"%PDF"):
                notes.append(f"Google Scholar 링크가 PDF 바이너리가 아님 ({pdf_url})")
                return None, None, [], notes

            paper_cache_dir.mkdir(parents=True, exist_ok=True)
            pdf_path = paper_cache_dir / "scholar_paper.pdf"
            pdf_path.write_bytes(pdf_resp.content)
            abstract_text, sections = extract_sections_from_pdf(pdf_path)
            if not sections:
                notes.append("Google Scholar PDF 텍스트 추출 실패")
                return None, None, [], notes

            notes.append(f"Google Scholar PDF 확보 성공 ({pdf_url})")
            return str(pdf_path), abstract_text, sections, notes

        except ScholarBlockedError as exc:
            notes.append(f"Google Scholar 차단/CAPTCHA 감지로 즉시 안전 중단: {exc}")
            return None, None, [], notes
        except httpx.TimeoutException:
            notes.append(
                f"Google Scholar 타임아웃({self.settings.scholar_timeout}초)으로 안전 건너뜀"
            )
            return None, None, [], notes
        except Exception as exc:
            notes.append(f"Google Scholar 검색 예외로 안전 건너뜀: {exc}")
            return None, None, [], notes

    def _build_query(self, citation: NormalizedCitation) -> str:
        if citation.title:
            parts = [f'"{citation.title}"']
            if citation.first_author:
                parts.append(citation.first_author)
            return " ".join(parts)
        if citation.doi:
            return citation.doi
        parts = [p for p in (citation.first_author, citation.journal, str(citation.year or "")) if p]
        return " ".join(parts).strip()

    def _search_via_serpapi(self, query: str, notes: List[str]) -> Optional[str]:
        resp = self.http_client.get(
            SERPAPI_URL,
            params={
                "engine": "google_scholar",
                "q": query,
                "api_key": self.settings.serpapi_api_key,
                "num": "3",
            },
            timeout=httpx.Timeout(self.settings.scholar_timeout),
        )
        if resp.status_code in {401, 403, 429}:
            raise ScholarBlockedError(f"SerpAPI HTTP {resp.status_code}")
        resp.raise_for_status()
        data = resp.json()
        for res in data.get("organic_results", []):
            for resource in res.get("resources", []):
                if (resource.get("file_format") or "").upper() == "PDF" and resource.get("link"):
                    return str(resource["link"])
        notes.append("SerpAPI Google Scholar 결과에서 PDF 링크 미발견")
        return None

    def _search_direct(self, query: str, notes: List[str]) -> Optional[str]:
        resp = self.http_client.get(
            SCHOLAR_URL,
            params={"q": query, "hl": "en"},
            timeout=httpx.Timeout(self.settings.scholar_timeout),
        )
        if resp.status_code in {403, 429, 503}:
            raise ScholarBlockedError(f"HTTP {resp.status_code} 차단 응답")

        body_lower = resp.text.lower()
        for sig in _ANTI_BOT_SIGNALS:
            if sig in body_lower:
                raise ScholarBlockedError(f"안티봇/CAPTCHA 신호 감지 ('{sig}')")

        resp.raise_for_status()
        match = _PDF_LINK_RE.search(resp.text)
        if match:
            return match.group(1)
        notes.append("Google Scholar 직접 검색 결과에 무료 PDF 링크 없음")
        return None
