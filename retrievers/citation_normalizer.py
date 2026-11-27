from __future__ import annotations

import logging
import re
from typing import Optional

from schemas import LLMCitationParseResponse, NormalizedCitation
from utils.llm_client import BaseLLMClient

_DOI_RE = re.compile(
    r"(?:https?://(?:dx\.)?doi\.org/|doi\s*[:=]\s*)?(10\.\d{4,9}/[^\s\"'<>]+)",
    re.IGNORECASE,
)
_PMID_RE = re.compile(r"\bPMID\s*[:#]?\s*(\d{5,9})\b", re.IGNORECASE)
_PMCID_RE = re.compile(r"\b(PMC\d{5,9})\b", re.IGNORECASE)
_LEADING_NUM_RE = re.compile(r"^\s*(?:\[\s*(?:fn:|en:)?\d+\s*\]|\^\[\s*\d+\s*\]|\d+\s*[.)])\s*")
_YEAR_RE = re.compile(r"\b(19\d{2}|20[0-3]\d)\b")
_VOL_PAGE_RE = re.compile(
    r"\b(?:19\d{2}|20[0-3]\d)(?:\s+[A-Za-z]{3,9})?\s*[;,]\s*(\d{1,5})\s*(?:\([^)]+\))?\s*:\s*([A-Za-z0-9]+(?:\s*[–\-−]\s*[A-Za-z0-9]+)?)"
)
_ALT_VOL_PAGE_RE = re.compile(
    r"\b(\d{1,5})\s*\([^)]+\)\s*[,:]\s*(\d+(?:\s*[–\-−]\s*\d+)?)"
)
_QUOTED_TITLE_RE = re.compile(r'["“]([^"”]{10,})["”]')
_AUTHOR_SURNAME_RE = re.compile(r"^([A-Za-z가-힣][A-Za-z가-힣\-']{1,30})")
_INITIALS_TOKEN_RE = re.compile(r"^(?:[A-Z]\.?[-–]?){1,4}$")
_SUSPICIOUS_AUTHOR_WORDS = {"the", "a", "an", "efficacy", "effect", "effects", "safety", "study", "trial"}


def _clean_doi(raw_doi: str) -> str:
    doi = raw_doi.strip()
    while doi and doi[-1] in ".,;:]}'\"":
        doi = doi[:-1]
    while doi.endswith(")") and doi.count("(") < doi.count(")"):
        doi = doi[:-1]
    return doi


def _extract_first_author_surname(author_segment: str) -> Optional[str]:
    """
    'J-J Cha, et al.', 'Smith J, Lee K', 'Kim SH et al.' 등 다양한 저자 표기에서
    제1저자 성씨(Surname)를 정확히 추출합니다.
    """
    seg = author_segment.strip()
    if not seg:
        return None
    first_part = re.split(r"[,;]|\bet\s+al\b", seg, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    if not first_part:
        return None

    tokens = [t.rstrip(",.") for t in first_part.split() if t.rstrip(",.")]
    if not tokens:
        return None
    if len(tokens) == 1:
        match = _AUTHOR_SURNAME_RE.match(tokens[0])
        return match.group(1) if match else tokens[0]

    # "J-J Cha", "J.-J. Cha", "J. Smith" 처럼 앞 토큰이 이니셜이고 뒷 토큰이 성씨인 경우
    if _INITIALS_TOKEN_RE.match(tokens[0]) and not _INITIALS_TOKEN_RE.match(tokens[-1]):
        return tokens[-1]
    # "Smith J", "Kim SH", "Cha J-J" 처럼 뒷 토큰이 이니셜이고 앞 토큰이 성씨인 경우
    if _INITIALS_TOKEN_RE.match(tokens[-1]) and not _INITIALS_TOKEN_RE.match(tokens[0]):
        return tokens[0]
    # 둘 다 이니셜이 아닌 경우 소문자가 섞인 토큰 또는 첫 토큰
    return tokens[0]


def _looks_like_author_segment(segment: str) -> bool:
    s = segment.strip()
    if not s or len(s) > 120:
        return False
    if re.search(r"\bet\s+al\b", s, re.IGNORECASE):
        return True
    if re.search(r"^(?:[A-Z]\.?[-–]?){1,3}\s+[A-Z][a-z\-']+", s):
        return True
    if re.search(r"^[A-Z][a-z\-']+\s+[A-Z]{1,3}(?:,|\s|$)", s):
        return True
    return False


def _looks_like_journal_ref(segment: str) -> bool:
    s = segment.strip()
    if not s:
        return False
    if re.search(r"\b(?:19\d{2}|20[0-3]\d)\s*[;,:]", s):
        return True
    if len(s) <= 45 and re.search(
        r"\b(?:J|Med|Oncol|Cardiol|Lancet|BMJ|JAMA|NEJM|Engl|Clin|Ann|Arch|Eur|Am|Int|Intern)\b",
        s,
    ):
        return True
    return False


class CitationNormalizer:
    """
    원본 참고문헌 문자열에서 제목·제1저자·저널·연도·권·페이지·DOI·PMID·PMCID를 파싱합니다.
    보안 원칙상 참고문헌 텍스트만 입력받으며, 브로셔 본문 주장은 절대 처리하지 않습니다.
    """

    def __init__(
        self,
        llm_client: Optional[BaseLLMClient] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.llm_client = llm_client
        self.logger = logger

    def normalize(self, ref_id: str, raw_citation_text: str) -> NormalizedCitation:
        raw = " ".join(raw_citation_text.split())
        doi: Optional[str] = None
        pmid: Optional[str] = None
        pmcid: Optional[str] = None

        doi_match = _DOI_RE.search(raw)
        if doi_match:
            doi = _clean_doi(doi_match.group(1))

        pmid_match = _PMID_RE.search(raw)
        if pmid_match:
            pmid = pmid_match.group(1)

        pmcid_match = _PMCID_RE.search(raw)
        if pmcid_match:
            pmcid = pmcid_match.group(1).upper()

        working = raw
        working = re.sub(r"https?://\S+", " ", working)
        working = re.sub(r"\bdoi\s*[:=]\s*\S+", " ", working, flags=re.IGNORECASE)
        if doi:
            working = working.replace(doi, " ")
        working = re.sub(r"\bPMID\s*[:#]?\s*\d+\b", " ", working, flags=re.IGNORECASE)
        working = re.sub(r"\bPMCID?\s*[:#]?\s*PMC\d+\b", " ", working, flags=re.IGNORECASE)
        working = _LEADING_NUM_RE.sub("", working).strip()

        year: Optional[int] = None
        year_matches = _YEAR_RE.findall(working)
        if year_matches:
            year = int(
                year_matches[-1]
                if len(year_matches) > 1 and not re.search(r"\(\d{4}\)", working)
                else year_matches[0]
            )
            paren_yr = re.search(r"\((19\d{2}|20[0-3]\d)\)", working)
            semi_yr = re.search(r"\b(19\d{2}|20[0-3]\d)(?:\s+[A-Za-z]{3,9})?\s*[;:,]", working)
            if paren_yr:
                year = int(paren_yr.group(1))
            elif semi_yr:
                year = int(semi_yr.group(1))

        volume: Optional[str] = None
        pages: Optional[str] = None
        vp_match = _VOL_PAGE_RE.search(working) or _ALT_VOL_PAGE_RE.search(working)
        if vp_match:
            volume = vp_match.group(1).strip()
            pages = re.sub(r"\s+", "", vp_match.group(2)).replace("–", "-").replace("−", "-")

        first_author: Optional[str] = None
        title: Optional[str] = None
        journal: Optional[str] = None

        # 1) 따옴표로 감싼 제목 우선 처리
        quoted = _QUOTED_TITLE_RE.search(working)
        if quoted:
            title = quoted.group(1).strip().rstrip(".,")
            before_quote = working[: quoted.start()].strip(" .,")
            after_quote = working[quoted.end() :].strip(" .,")
            if before_quote:
                first_author = _extract_first_author_surname(before_quote)
            if after_quote:
                journal_candidate = re.split(r"[;,\d\(]", after_quote, maxsplit=1)[0].strip(" .,")
                if journal_candidate:
                    journal = journal_candidate

        # 2) Author (Year) 또는 Vancouver 또는 Title-First 형식
        if not title:
            paren_split = re.split(r"\(\s*(?:19\d{2}|20[0-3]\d)\s*\)\.?\s*", working, maxsplit=1)
            if len(paren_split) == 2 and paren_split[0].strip():
                first_author = _extract_first_author_surname(paren_split[0])
                rest = paren_split[1].strip()
                rest_parts = [p.strip() for p in re.split(r"\.\s+", rest) if p.strip()]
                if rest_parts:
                    if len(rest_parts) >= 2:
                        title = rest_parts[0].rstrip(".")
                        journal = re.split(r"[;,]", rest_parts[1], maxsplit=1)[0].strip(" .")
                    elif len(rest_parts[0]) >= 30:
                        title = rest_parts[0].rstrip(".")
                    else:
                        journal = re.split(r"[;,]", rest_parts[0], maxsplit=1)[0].strip(" .")
            else:
                pre_year = working
                if year is not None:
                    yr_idx = working.find(str(year))
                    if yr_idx > 0:
                        pre_year = working[:yr_idx].strip(" .,;(")

                segments = [s.strip() for s in re.split(r"\.\s+(?=[A-Z가-힣\"])", pre_year) if s.strip()]
                if not segments and pre_year:
                    segments = [pre_year]

                # Title-First 패턴: "Long Study Title. J-J Cha, et al. J Intern Med"
                if (
                    len(segments) >= 2
                    and not _looks_like_author_segment(segments[0])
                    and _looks_like_author_segment(segments[1])
                ):
                    title = segments[0].rstrip(".")
                    first_author = _extract_first_author_surname(segments[1])
                    if len(segments) >= 3:
                        journal = segments[2].rstrip(".")
                elif len(segments) >= 3:
                    first_author = _extract_first_author_surname(segments[0])
                    title = segments[1].rstrip(".")
                    journal = segments[2].rstrip(".")
                elif len(segments) == 2:
                    # 마침표 없이 "Title ... J-J Cha, et al" 과 "J Intern Med" 인 경우 분리 시도
                    inline_auth = re.search(
                        r"\s+((?:[A-Z]\.?[-–]?){1,4}\s+[A-Z][A-Za-z\-']+\s*,\s*et\s+al\.?)\s*$",
                        segments[0],
                        re.IGNORECASE,
                    )
                    if inline_auth and inline_auth.start() >= 25:
                        title = segments[0][: inline_auth.start()].strip(" .")
                        first_author = _extract_first_author_surname(inline_auth.group(1))
                        journal = segments[1].rstrip(".")
                    else:
                        first_author = _extract_first_author_surname(segments[0])
                        second = segments[1].rstrip(".")
                        if _looks_like_journal_ref(second) and len(second) < 40:
                            journal = second
                        else:
                            title = second
                elif len(segments) == 1:
                    comma_parts = [p.strip() for p in re.split(r"\bet\s+al\.?", segments[0], maxsplit=1, flags=re.IGNORECASE)]
                    if len(comma_parts) == 2:
                        first_author = _extract_first_author_surname(comma_parts[0])
                        if comma_parts[1].strip(" .,"):
                            journal = comma_parts[1].strip(" .,")
                    else:
                        first_author = _extract_first_author_surname(segments[0])

        if journal:
            journal = re.sub(r"\b(?:19\d{2}|20[0-3]\d)\b.*$", "", journal).strip(" .,;:")
            if not journal:
                journal = None

        # 3) 선택적 LLM 보조 (누락 필드나 의심스러운 파싱 결과 보완)
        author_suspicious = (
            not first_author
            or first_author.lower() in _SUSPICIOUS_AUTHOR_WORDS
            or bool(_INITIALS_TOKEN_RE.match(first_author))
        )
        needs_llm = (not title or not journal or author_suspicious) and len(raw) > 20
        if self.llm_client is not None and not self.llm_client.is_offline and needs_llm:
            try:
                parsed = self.llm_client.generate_structured(
                    system_prompt=(
                        "Extract structured bibliographic fields ONLY from the given citation string. "
                        "For first_author, return ONLY the surname (family name) of the first author (e.g., 'Cha' from 'J-J Cha'). "
                        "Do not invent fields that are not present in the citation."
                    ),
                    user_prompt=f"Citation string:\n{raw}",
                    response_schema=LLMCitationParseResponse,
                )
                if parsed.title and (not title or title.lower().startswith("j-j") or len(parsed.title) > len(title)):
                    title = parsed.title
                if parsed.first_author and author_suspicious:
                    first_author = _extract_first_author_surname(parsed.first_author) or parsed.first_author
                elif not first_author and parsed.first_author:
                    first_author = parsed.first_author
                journal = journal or parsed.journal
                year = year or parsed.year
                volume = volume or parsed.volume
                pages = pages or parsed.pages
                doi = doi or (_clean_doi(parsed.doi) if parsed.doi else None)
                pmid = pmid or parsed.pmid
                pmcid = pmcid or parsed.pmcid
            except Exception as exc:
                if self.logger:
                    self.logger.warning(
                        "[2단계] 서지정보(%s) LLM 보조 파싱 실패 (정규식 결과로 폴백): %s",
                        ref_id,
                        exc,
                    )

        return NormalizedCitation(
            ref_id=ref_id,
            raw_citation_text=raw_citation_text.strip(),
            title=title,
            first_author=first_author,
            journal=journal,
            year=year,
            volume=volume,
            pages=pages,
            doi=doi,
            pmid=pmid,
            pmcid=pmcid,
        )
