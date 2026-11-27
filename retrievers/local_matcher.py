from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pymupdf as fitz  # PyMuPDF
from rapidfuzz import fuzz

from retrievers.paper_parser import extract_sections_from_pdf, extract_sections_from_xml
from schemas import ContentStatus, NormalizedCitation, RetrievalSource, RetrievedPaper

_DOI_IN_TEXT_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>]+)", re.IGNORECASE)


def _normalize_for_match(text: str) -> str:
    return re.sub(r"[^a-z0-9가-힣]+", " ", text.lower()).strip()


class LocalPaperMatcher:
    """
    지정된 로컬 폴더(--ref-dir)에서 PDF/XML 논문을 스캔·인덱싱하고
    파일명, DOI, PMID 또는 PDF 첫 2페이지 텍스트 유사도로 우선 매칭합니다.
    """

    def __init__(self, ref_dir: Path, cache_dir: Path) -> None:
        self.ref_dir = ref_dir
        self.cache_dir = cache_dir
        self.index_path = cache_dir / "local_index.json"
        self._index: Dict[str, dict] = {}
        self._loaded = False

    def _load_or_build_index(self) -> Dict[str, dict]:
        if self._loaded:
            return self._index

        cached: Dict[str, dict] = {}
        if self.index_path.exists():
            try:
                cached = json.loads(self.index_path.read_text(encoding="utf-8"))
            except Exception:
                cached = {}

        updated: Dict[str, dict] = {}
        if self.ref_dir.exists():
            candidates = sorted(
                p
                for p in self.ref_dir.rglob("*")
                if p.is_file() and p.suffix.lower() in {".pdf", ".xml"}
            )
            for file_path in candidates:
                key = str(file_path.resolve())
                stat = file_path.stat()
                prev = cached.get(key)
                if prev and prev.get("mtime") == stat.st_mtime and prev.get("size") == stat.st_size:
                    updated[key] = prev
                    continue

                entry = self._index_single_file(file_path, stat.st_mtime, stat.st_size)
                if entry:
                    updated[key] = entry

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.index_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
        self._index = updated
        self._loaded = True
        return self._index

    def _index_single_file(self, file_path: Path, mtime: float, size: int) -> Optional[dict]:
        first_pages_text = ""
        meta_doi: Optional[str] = None
        try:
            if file_path.suffix.lower() == ".pdf":
                with fitz.open(str(file_path)) as doc:
                    chunks: List[str] = []
                    for page_idx in range(min(2, len(doc))):
                        chunks.append(doc[page_idx].get_text("text") or "")
                    first_pages_text = "\n".join(chunks)
                    meta = doc.metadata or {}
                    meta_str = " ".join(str(v) for v in meta.values() if v)
                    doi_m = _DOI_IN_TEXT_RE.search(meta_str) or _DOI_IN_TEXT_RE.search(first_pages_text)
                    if doi_m:
                        meta_doi = doi_m.group(1).rstrip(".,;)")
            elif file_path.suffix.lower() == ".xml":
                raw_xml = file_path.read_text(encoding="utf-8", errors="replace")
                first_pages_text = re.sub(r"<[^>]+>", " ", raw_xml[:8000])
                doi_m = _DOI_IN_TEXT_RE.search(first_pages_text)
                if doi_m:
                    meta_doi = doi_m.group(1).rstrip(".,;)")
        except Exception:
            return None

        return {
            "file_path": str(file_path.resolve()),
            "filename": file_path.name,
            "stem": file_path.stem,
            "suffix": file_path.suffix.lower(),
            "mtime": mtime,
            "size": size,
            "doi": meta_doi,
            "first_pages_text": first_pages_text[:6000],
        }

    def match(self, citation: NormalizedCitation) -> Optional[RetrievedPaper]:
        """서지정보(NormalizedCitation)를 로컬 폴더 논문과 매칭합니다."""
        index = self._load_or_build_index()
        if not index:
            return None

        best_entry: Optional[dict] = None
        best_score = 0.0
        best_reason = ""

        cit_doi = citation.doi.lower() if citation.doi else None
        cit_pmid = citation.pmid.strip() if citation.pmid else None
        cit_title_norm = _normalize_for_match(citation.title) if citation.title else ""

        for entry in index.values():
            fname_lower = entry["filename"].lower()
            text = entry.get("first_pages_text", "")
            text_lower = text.lower()
            entry_doi = (entry.get("doi") or "").lower()

            # 1순위: DOI 정확 일치
            if cit_doi:
                doi_fname_token = cit_doi.replace("/", "_")
                if (
                    entry_doi == cit_doi
                    or cit_doi in text_lower
                    or cit_doi in fname_lower
                    or doi_fname_token in fname_lower
                ):
                    best_entry = entry
                    best_score = 1.0
                    best_reason = f"로컬 파일 DOI 정확 일치 ({citation.doi})"
                    break

            # 2순위: PMID 정확 일치
            if cit_pmid:
                if (
                    re.search(rf"\b{re.escape(cit_pmid)}\b", fname_lower)
                    or re.search(rf"\bPMID\s*[:#]?\s*{re.escape(cit_pmid)}\b", text, re.IGNORECASE)
                    or re.search(rf"\b{re.escape(cit_pmid)}\b", text[:1800])
                ):
                    if 0.98 > best_score:
                        best_entry = entry
                        best_score = 0.98
                        best_reason = f"로컬 파일 PMID 정확 일치 ({cit_pmid})"
                        continue

            # 3순위: 제목 유사도 매칭 (첫 2페이지 + 파일명)
            score = 0.0
            reason = ""
            text_norm = _normalize_for_match(text[:3500])
            stem_norm = _normalize_for_match(entry.get("stem", ""))

            if cit_title_norm and len(cit_title_norm) >= 12:
                title_in_text = fuzz.partial_ratio(cit_title_norm, text_norm)
                title_in_stem = fuzz.token_set_ratio(cit_title_norm, stem_norm) if stem_norm else 0
                raw_sim = max(title_in_text, title_in_stem)

                if raw_sim >= 85:
                    score = min(0.96, raw_sim / 100.0)
                    reason = f"로컬 PDF 첫 페이지/파일명 제목 유사도 매칭 (유사도 {raw_sim:.0f}%)"
                    if citation.year and str(citation.year) in text[:3000]:
                        score = min(0.97, score + 0.02)
                    if citation.first_author and citation.first_author.lower() in text_lower[:2000]:
                        score = min(0.98, score + 0.02)

            # 4순위: 저자 + 연도 + 저널 단축 인용 매칭
            if score < 0.80 and citation.first_author and citation.year:
                author_hit = citation.first_author.lower() in text_lower[:2500] or citation.first_author.lower() in fname_lower
                year_hit = str(citation.year) in text[:2500] or str(citation.year) in fname_lower
                journal_hit = False
                if citation.journal:
                    j_norm = _normalize_for_match(citation.journal)
                    if j_norm and (j_norm in text_norm or fuzz.partial_ratio(j_norm, text_norm) >= 85):
                        journal_hit = True
                if author_hit and year_hit and journal_hit:
                    score = 0.84
                    reason = f"로컬 파일 저자({citation.first_author})·연도({citation.year})·저널 매칭"

            if score > best_score:
                best_score = score
                best_entry = entry
                best_reason = reason

        if best_entry is None or best_score < 0.80:
            return None

        matched_path = Path(best_entry["file_path"])
        if matched_path.suffix.lower() == ".xml":
            abstract_text, sections = extract_sections_from_xml(
                matched_path.read_text(encoding="utf-8", errors="replace")
            )
        else:
            abstract_text, sections = extract_sections_from_pdf(matched_path)

        entry_text = best_entry.get("first_pages_text", "")
        pmid_m = re.search(r"\bPMID\s*[:#]?\s*(\d{5,9})\b", entry_text, re.IGNORECASE)
        enriched_citation = citation.model_copy(
            update={
                "doi": citation.doi or best_entry.get("doi"),
                "pmid": citation.pmid or (pmid_m.group(1) if pmid_m else None),
            }
        )

        return RetrievedPaper(
            ref_id=citation.ref_id,
            citation=enriched_citation,
            content_status=ContentStatus.FULLTEXT_AVAILABLE,
            retrieval_source=RetrievalSource.LOCAL_PDF,
            local_or_cached_path=str(matched_path),
            abstract_text=abstract_text,
            sections=sections,
            match_confidence=round(best_score, 3),
            retrieval_notes=[best_reason],
        )
