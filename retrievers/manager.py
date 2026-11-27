from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Dict, List, Optional

import httpx

from config import AppSettings
from retrievers.local_matcher import LocalPaperMatcher
from retrievers.open_access_client import OpenAccessClient
from retrievers.pubmed_client import PubMedClient
from retrievers.scholar_client import ScholarClient
from schemas import (
    ContentStatus,
    NormalizedCitation,
    PaperSection,
    RetrievalSource,
    RetrievedPaper,
)
from utils.http_client import create_http_client


def _citation_cache_key(citation: NormalizedCitation) -> str:
    if citation.doi:
        basis = f"doi:{citation.doi.lower()}"
    elif citation.pmid:
        basis = f"pmid:{citation.pmid}"
    else:
        basis = f"raw:{' '.join(citation.raw_citation_text.lower().split())}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


class RetrievalManager:
    """
    2~3단계 논문 확보 오케스트레이터.
    우선순위:
      1) 로컬 폴더(--ref-dir) 우선 매칭
      2) ./cache/papers/ 로컬 캐시 확인
      3) PubMed E-utilities (메타데이터/초록/PMCID)
      4) Europe PMC / NCBI PMC / Unpaywall 합법적 Open Access 전문
      5) Google Scholar 보조 검색 (옵션 플래그 활성 시, 차단 시 즉시 안전 스킵)

    보안 원칙: 외부 DB 클라이언트에는 오직 NormalizedCitation(서지정보)만 전달합니다.
    """

    def __init__(
        self,
        settings: AppSettings,
        logger: logging.Logger,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self.settings = settings
        self.logger = logger
        self._owns_http_client = http_client is None
        self.http_client = http_client or create_http_client(settings)

        self.papers_cache_dir = settings.cache_dir / "papers"
        self.papers_cache_dir.mkdir(parents=True, exist_ok=True)

        self.local_matcher = LocalPaperMatcher(settings.ref_dir, settings.cache_dir)
        self.pubmed_client = PubMedClient(settings, self.http_client)
        self.oa_client = OpenAccessClient(settings, self.http_client)
        self.scholar_client = ScholarClient(settings, self.http_client)

    def close(self) -> None:
        if self._owns_http_client:
            try:
                self.http_client.close()
            except Exception:
                pass

    def retrieve_all(
        self,
        citations: List[NormalizedCitation],
    ) -> Dict[str, RetrievedPaper]:
        results: Dict[str, RetrievedPaper] = {}
        for cit in citations:
            paper = self.retrieve_paper(cit)
            results[cit.ref_id] = paper
        return results

    def retrieve_paper(
        self,
        citation: NormalizedCitation,
        bypass_cache: bool = False,
    ) -> RetrievedPaper:
        cache_key = _citation_cache_key(citation)
        paper_dir = self.papers_cache_dir / cache_key
        meta_path = paper_dir / "metadata.json"

        # 1. 로컬 참고문헌 폴더(--ref-dir) 최우선 탐색
        local_hit = self.local_matcher.match(citation)
        if local_hit is not None:
            self.logger.info(
                "[%s] 로컬 논문 매칭 성공 -> %s (신뢰도=%.2f)",
                citation.ref_id,
                local_hit.local_or_cached_path,
                local_hit.match_confidence,
            )
            self._save_cache(meta_path, local_hit)
            return local_hit

        # 2. ./cache/papers/ 캐시 재사용 (재실행 시 중복 외부 요청 방지)
        if not bypass_cache and meta_path.exists():
            try:
                cached = RetrievedPaper.model_validate_json(
                    meta_path.read_text(encoding="utf-8")
                )
                # 다른 PC에서 복사된 캐시 경로 무효화 방지: 기존 파일 경로 존재 여부 점검
                cached_path = cached.local_or_cached_path
                if cached_path and not Path(cached_path).exists():
                    cached = cached.model_copy(update={"local_or_cached_path": None})
                cached = cached.model_copy(update={"ref_id": citation.ref_id})
                if (
                    cached.content_status == ContentStatus.FULLTEXT_AVAILABLE
                    or self.settings.offline_mode
                ):
                    self.logger.info(
                        "[%s] 로컬 캐시 사용 (%s / %s)",
                        citation.ref_id,
                        cached.retrieval_source.value,
                        cached.content_status.value,
                    )
                    return cached
            except Exception:
                pass

        notes: List[str] = []
        if self.settings.offline_mode:
            notes.append("오프라인 모드(--offline)로 외부 DB 검색 생략; 로컬 폴더 미매칭")
            paper = RetrievedPaper(
                ref_id=citation.ref_id,
                citation=citation,
                content_status=ContentStatus.MISSING_FULLTEXT,
                retrieval_source=RetrievalSource.FAILED,
                retrieval_notes=notes,
            )
            self._save_cache(meta_path, paper)
            self.logger.warning("[%s] 원문 미확보 (오프라인 모드)", citation.ref_id)
            return paper

        working_citation = citation.model_copy()
        abstract_text: Optional[str] = None
        sections: List[PaperSection] = []
        retrieval_source = RetrievalSource.FAILED
        cached_file_path: Optional[str] = None
        confidence = 0.0

        # 3. 1순위: PubMed E-utilities
        pm_record, pm_notes = self.pubmed_client.fetch_metadata_and_abstract(working_citation)
        notes.extend(pm_notes)
        if pm_record is not None:
            confidence = 0.90
            abstract_text = pm_record.abstract_text
            working_citation = working_citation.model_copy(
                update={
                    "pmid": working_citation.pmid or pm_record.pmid,
                    "pmcid": working_citation.pmcid or pm_record.pmcid,
                    "doi": working_citation.doi or pm_record.doi,
                    "title": working_citation.title or pm_record.title,
                    "first_author": working_citation.first_author or pm_record.first_author,
                    "journal": working_citation.journal or pm_record.journal,
                    "year": working_citation.year or pm_record.year,
                }
            )
            if abstract_text:
                retrieval_source = RetrievalSource.PUBMED_ABSTRACT
                sections = [PaperSection(heading="PubMed Abstract", text=abstract_text)]

        # 4. 2순위: PMC / Europe PMC / Unpaywall 오픈액세스 전문
        oa_source, oa_path, oa_abs, oa_sections, oa_notes = self.oa_client.fetch_fulltext(
            working_citation,
            paper_dir,
        )
        notes.extend(oa_notes)
        if oa_source is not None and oa_sections:
            retrieval_source = oa_source
            cached_file_path = oa_path
            sections = oa_sections
            abstract_text = oa_abs or abstract_text
            confidence = max(confidence, 0.95)
            paper = RetrievedPaper(
                ref_id=citation.ref_id,
                citation=working_citation,
                content_status=ContentStatus.FULLTEXT_AVAILABLE,
                retrieval_source=retrieval_source,
                local_or_cached_path=cached_file_path,
                abstract_text=abstract_text,
                sections=sections,
                match_confidence=confidence,
                retrieval_notes=notes,
            )
            self._save_cache(meta_path, paper)
            self.logger.info(
                "[%s] 오픈액세스 전문 확보 성공 (%s)",
                citation.ref_id,
                retrieval_source.value,
            )
            return paper

        # 5. 3순위: Google Scholar 보조 검색 (옵션 활성 시에만, 차단 시 즉시 안전 스킵)
        if self.settings.enable_google_scholar:
            sch_path, sch_abs, sch_sections, sch_notes = self.scholar_client.search_and_fetch_pdf(
                working_citation,
                paper_dir,
            )
            notes.extend(sch_notes)
            if sch_sections:
                paper = RetrievedPaper(
                    ref_id=citation.ref_id,
                    citation=working_citation,
                    content_status=ContentStatus.FULLTEXT_AVAILABLE,
                    retrieval_source=RetrievalSource.GOOGLE_SCHOLAR,
                    local_or_cached_path=sch_path,
                    abstract_text=sch_abs or abstract_text,
                    sections=sch_sections,
                    match_confidence=max(confidence, 0.85),
                    retrieval_notes=notes,
                )
                self._save_cache(meta_path, paper)
                self.logger.info("[%s] Google Scholar PDF 확보 성공", citation.ref_id)
                return paper

        # 6. 상태 분류 (ABSTRACT_ONLY vs MISSING_FULLTEXT)
        if abstract_text:
            status = ContentStatus.ABSTRACT_ONLY
            retrieval_source = RetrievalSource.PUBMED_ABSTRACT
            self.logger.warning(
                "[%s] 전문 미확보(Paywall 등) -> ABSTRACT_ONLY 분류 (PubMed 초록 확보)",
                citation.ref_id,
            )
        else:
            status = ContentStatus.MISSING_FULLTEXT
            retrieval_source = RetrievalSource.FAILED
            self.logger.warning("[%s] 논문 확보 실패 -> MISSING_FULLTEXT", citation.ref_id)

        paper = RetrievedPaper(
            ref_id=citation.ref_id,
            citation=working_citation,
            content_status=status,
            retrieval_source=retrieval_source,
            local_or_cached_path=cached_file_path,
            abstract_text=abstract_text,
            sections=sections,
            match_confidence=confidence,
            retrieval_notes=notes,
        )
        self._save_cache(meta_path, paper)
        return paper

    def _save_cache(self, meta_path: Path, paper: RetrievedPaper) -> None:
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(paper.model_dump_json(indent=2), encoding="utf-8")
