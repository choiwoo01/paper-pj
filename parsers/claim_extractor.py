from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Tuple

from retrievers.citation_normalizer import CitationNormalizer
from schemas import (
    ClaimItem,
    ExtractionResult,
    LLMPageClaimsResponse,
    NormalizedCitation,
    PageOrSlideContent,
    ParsedDocument,
    SourceLocationType,
)
from utils.llm_client import BaseLLMClient

_REF_PAGE_HEADER_RE = re.compile(
    r"^\s*(?:#*\s*)?(?:References?|Bibliography|Literature\s+Cited|참고\s*문헌)\s*:?\s*$",
    re.IGNORECASE,
)
_NUMBERED_REF_START_RE = re.compile(
    r"^\s*(?:\[\s*((?:fn:|en:)?\d+)\s*\]|\^\[\s*(\d+)\s*\]|(\d+)\s*[.)])\s+(.+)$"
)
_INLINE_MARKER_RE = re.compile(
    r"(\^\[\s*(?:fn:|en:)?[^\]]+\s*\]|\[\s*\d+(?:\s*[,–\-]\s*\d+)*\s*\])"
)
_AUTHOR_YEAR_MARKER_RE = re.compile(
    r"(\([A-Z][A-Za-z\-']+(?:\s+et\s+al\.?|\s+(?:&|and)\s+[A-Z][A-Za-z\-']+)?,\s*(?:19\d{2}|20[0-3]\d)[a-z]?\))"
)
_CLINICAL_SIGNAL_RE = re.compile(
    r"(?:\bN\s*=|\bn\s*=|\bHR\b|\bOR\b|\bRR\b|\bARR\b|\bRRR\b|\bNNT\b|\bNNH\b|Odd\s*rai?o|"
    r"\bp\s*[<=>≤≥]|\bCI\b|\bIQR\b|%|개월|months?|Phase\s*[1-4I]+|"
    r"중앙값|median|무진행|생존|발생률|도달률|위험|유의|비열등|우월성|위약|"
    r"mPFS|mOS|PFS|OS|DFS|EFS|ORR|DCR|DoR|RECIST|irAE|Grade\s*(?:≥|>=|>)?\s*[1-5]|"
    r"MACE|LDL-?C|HbA1c|eGFR|UACR|ACR20|ACR50|ACR70|PASI\s*\d+|EASI-?\d+|DAS28|"
    r"SAMS|이상반응|부작용|안전성|유효성|입증|mg\b|\[Chart:)",
    re.IGNORECASE,
)
_QUANT_OR_SENTENCE_RE = re.compile(
    r"(?:\bN\s*=|\bn\s*=|\bHR\b|\bOR\b|\bRR\b|\bNNT\b|\bIQR\b|Odd\s*rai?o|"
    r"\bp\s*[<=>≤≥]|%|개월|months?|주|weeks?|\d+(?:\.\d+)?\s*(?:mg|g|mcg|IU|mL)\b|"
    r"[.!?]$|(?:다|요|음|임)\.$|\[Chart:)",
    re.IGNORECASE,
)
_SLIDE_HEADING_RE = re.compile(r"^\s*\d+\.\s+[^.!?]+$")
_UNNUMBERED_JOURNAL_CITE_RE = re.compile(
    r"\b(?:19\d{2}|20[0-3]\d)(?:\s+[A-Za-z]{3,9})?\s*[;,]\s*\d{1,5}\s*(?:\([^)]+\))?\s*:\s*\d+"
)


def _expand_numeric_marker(marker: str) -> List[str]:
    """'^[1,2]', '[1-3]', '^[fn:1]' 같은 표기를 키 목록(['1','2'] 또는 ['fn:1'])으로 확장"""
    inner = marker.strip()
    if inner.startswith("^"):
        inner = inner[1:].strip()
    if inner.startswith("[") and inner.endswith("]"):
        inner = inner[1:-1].strip()

    if inner.startswith("fn:") or inner.startswith("en:"):
        return [inner]

    keys: List[str] = []
    for part in re.split(r"\s*,\s*", inner):
        part = part.strip()
        if not part:
            continue
        range_match = re.fullmatch(r"(\d+)\s*[–\-−]\s*(\d+)", part)
        if range_match:
            start_n, end_n = int(range_match.group(1)), int(range_match.group(2))
            if 0 < end_n - start_n <= 20:
                keys.extend(str(n) for n in range(start_n, end_n + 1))
                continue
        if part.isdigit():
            keys.append(part)
        else:
            keys.append(part)
    return keys


def _looks_like_bibliographic_citation(text: str) -> bool:
    if len(text.strip()) < 15:
        return False
    has_year = bool(re.search(r"\b(?:19\d{2}|20[0-3]\d)\b", text))
    has_id = bool(re.search(r"\b(?:10\.\d{4,9}/|PMID|PMC\d+)\b", text, re.IGNORECASE))
    has_author_style = bool(re.search(r"\bet\s+al\b|[A-Z][a-z]+\s+[A-Z]{1,3}[.,]", text))
    has_vol_page = bool(_UNNUMBERED_JOURNAL_CITE_RE.search(text))
    return has_id or has_vol_page or (has_year and (has_author_style or ";" in text or "." in text))


def _is_pure_citation_line(text: str) -> bool:
    stripped = text.strip()
    if not _looks_like_bibliographic_citation(stripped):
        return False
    # 임상 수치(HR/p-value/%) 주장이 섞여 있으면 순수 서지 줄로 간주하지 않음
    if re.search(r"\b(?:HR|OR|p\s*[<=>])\b|%", stripped, re.IGNORECASE):
        return False
    return bool(_UNNUMBERED_JOURNAL_CITE_RE.search(stripped) or re.search(r"\b(?:doi:|PMID:)", stripped, re.IGNORECASE))


def _split_clinical_sentences(text: str) -> List[str]:
    """
    소수점(0.74), 약어(et al., vs., Fig., e.g.)를 보호하며 문장/불릿 단위로 분리합니다.
    """
    protected = text
    abbrevs = ["et al.", "vs.", "Fig.", "Table.", "e.g.", "i.e.", "No.", "Dr.", "Prof.", "St."]
    placeholders: Dict[str, str] = {}
    for idx, abbr in enumerate(abbrevs):
        token = f"__ABBR_{idx}__"
        placeholders[token] = abbr
        protected = protected.replace(abbr, token)

    protected = re.sub(r"(\d)\.(\d)", r"\1__DOT__\2", protected)

    lines = [ln.strip() for ln in protected.splitlines() if ln.strip()]
    results: List[str] = []
    for line in lines:
        clean_line = re.sub(r"^[•▪▫▸‣\-–\*]\s+", "", line).strip()
        if clean_line.startswith("[Chart:"):
            restored_chart = clean_line.replace("__DOT__", ".")
            for token, abbr in placeholders.items():
                restored_chart = restored_chart.replace(token, abbr)
            results.append(restored_chart)
            continue

        marked = re.sub(
            r"([.!?](?:\^\[[^\]]+\]|\[\d+(?:[,–\-]\d+)*\])?)\s+(?=[A-Z가-힣0-9])",
            r"\1\n",
            clean_line,
        )
        parts = marked.split("\n")
        for part in parts:
            restored = part.replace("__DOT__", ".")
            for token, abbr in placeholders.items():
                restored = restored.replace(token, abbr)
            restored = restored.strip()
            if restored:
                results.append(restored)
    return results


def _dedupe_key(citation: NormalizedCitation) -> str:
    if citation.doi:
        return f"doi:{citation.doi.lower()}"
    if citation.pmid:
        return f"pmid:{citation.pmid}"
    if citation.pmcid:
        return f"pmcid:{citation.pmcid.upper()}"
    if citation.journal and citation.year and citation.volume and citation.pages:
        j_norm = re.sub(r"[^a-z0-9]", "", citation.journal.lower())
        return f"jvp:{j_norm}:{citation.year}:{citation.volume}:{citation.pages}"
    return f"raw:{' '.join(citation.raw_citation_text.lower().split())}"


class ClaimExtractor:
    """
    파싱된 문서(ParsedDocument)에서 참고문헌 목록을 통합 구조화하고,
    검증 가능한 개별 주장(ClaimItem)과 인용 서지정보(NormalizedCitation)를 매핑합니다.
    """

    def __init__(
        self,
        citation_normalizer: Optional[CitationNormalizer] = None,
        llm_client: Optional[BaseLLMClient] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.logger = logger
        self.normalizer = citation_normalizer or CitationNormalizer(
            llm_client=llm_client,
            logger=logger,
        )
        self.llm_client = llm_client

    def extract(self, parsed_doc: ParsedDocument, file_hash: str) -> ExtractionResult:
        references_by_id: Dict[str, NormalizedCitation] = {}
        dedupe_to_ref_id: Dict[str, str] = {}
        page_local_map: Dict[Tuple[int, str], str] = {}
        page_all_refs: Dict[int, List[str]] = {}
        page_explanatory_notes: Dict[int, List[str]] = {}
        global_map: Dict[str, str] = {}
        ref_pages: set[int] = set()

        def _register_citation(raw_text: str, marker_key: Optional[str], page_num: Optional[int]) -> str:
            temp_norm = self.normalizer.normalize("tmp", raw_text)
            dkey = _dedupe_key(temp_norm)
            if dkey in dedupe_to_ref_id:
                ref_id = dedupe_to_ref_id[dkey]
            else:
                ref_id = f"ref_{len(references_by_id) + 1:02d}"
                norm = temp_norm.model_copy(update={"ref_id": ref_id})
                references_by_id[ref_id] = norm
                dedupe_to_ref_id[dkey] = ref_id

            if page_num is not None:
                page_refs = page_all_refs.setdefault(page_num, [])
                if ref_id not in page_refs:
                    page_refs.append(ref_id)

            if marker_key:
                if page_num is not None and not marker_key.startswith(("fn:", "en:")):
                    page_local_map[(page_num, marker_key)] = ref_id
                else:
                    global_map[marker_key] = ref_id
                global_map.setdefault(marker_key, ref_id)
            return ref_id

        # 1) 각 페이지의 detected_citations, 각주(footnotes), 전용 참고문헌 섹션 수집
        for page in parsed_doc.pages:
            # 1a-0. Vision/상단 배너에서 직접 감지된 서지정보 등록
            for raw_cit in page.detected_citations:
                cleaned_cit = raw_cit.strip()
                if not cleaned_cit:
                    continue
                m = _NUMBERED_REF_START_RE.match(cleaned_cit)
                if m:
                    key = m.group(1) or m.group(2) or m.group(3)
                    _register_citation(m.group(4).strip(), key, page.page_or_slide)
                elif _looks_like_bibliographic_citation(cleaned_cit):
                    _register_citation(cleaned_cit, None, page.page_or_slide)

            # 1a. 페이지/슬라이드 각주 파싱 (서지 각주 vs 표 단서/약어 각주 분리)
            fn_key: Optional[str] = None
            fn_buf: List[str] = []

            def _flush_fn_entry() -> None:
                nonlocal fn_key, fn_buf
                if fn_buf:
                    full_fn = " ".join(fn_buf).strip()
                    if _looks_like_bibliographic_citation(full_fn):
                        target_page = (
                            None if (fn_key and fn_key.startswith(("fn:", "en:"))) else page.page_or_slide
                        )
                        _register_citation(full_fn, fn_key, target_page)
                    else:
                        label = f"[{fn_key}] " if fn_key else ""
                        page_explanatory_notes.setdefault(page.page_or_slide, []).append(f"{label}{full_fn}")
                fn_key = None
                fn_buf = []

            for fn_line in page.footnotes:
                stripped_fn = fn_line.strip()
                if not stripped_fn:
                    continue
                match = _NUMBERED_REF_START_RE.match(stripped_fn)
                if match:
                    _flush_fn_entry()
                    fn_key = match.group(1) or match.group(2) or match.group(3)
                    fn_buf = [match.group(4).strip()]
                elif fn_buf:
                    fn_buf.append(stripped_fn)
                elif _looks_like_bibliographic_citation(stripped_fn):
                    _register_citation(stripped_fn, None, page.page_or_slide)
                else:
                    page_explanatory_notes.setdefault(page.page_or_slide, []).append(stripped_fn)
            _flush_fn_entry()

            # 1b. 본문 내 전용 참고문헌 섹션/슬라이드 및 인라인 비번호 저널 배너 탐지
            all_body_lines: List[str] = []
            for blk in page.body_blocks:
                all_body_lines.extend(blk.splitlines())

            for ln in all_body_lines:
                if _is_pure_citation_line(ln):
                    _register_citation(ln.strip(), None, page.page_or_slide)

            ref_header_idx = next(
                (i for i, ln in enumerate(all_body_lines) if _REF_PAGE_HEADER_RE.match(ln.strip())),
                None,
            )
            if ref_header_idx is not None:
                if ref_header_idx == 0:
                    ref_pages.add(page.page_or_slide)
                current_key: Optional[str] = None
                current_buf: List[str] = []

                def _flush_ref_entry() -> None:
                    nonlocal current_key, current_buf
                    if current_buf:
                        full_entry = " ".join(current_buf).strip()
                        if _looks_like_bibliographic_citation(full_entry):
                            _register_citation(full_entry, current_key, None)
                    current_key = None
                    current_buf = []

                for ln in all_body_lines[ref_header_idx + 1 :]:
                    stripped = ln.strip()
                    if not stripped or _REF_PAGE_HEADER_RE.match(stripped):
                        continue
                    m = _NUMBERED_REF_START_RE.match(stripped)
                    if m:
                        _flush_ref_entry()
                        current_key = m.group(1) or m.group(2) or m.group(3)
                        current_buf = [m.group(4).strip()]
                    elif current_buf:
                        current_buf.append(stripped)
                    elif _looks_like_bibliographic_citation(stripped):
                        _register_citation(stripped, None, None)
                _flush_ref_entry()

        references = list(references_by_id.values())

        # 2) 페이지별 검증 대상 주장(Claim) 추출, 서지정보 매핑 및 중복 주장 병합
        claims: List[ClaimItem] = []
        seen_claim_index: Dict[Tuple[str, str, Tuple[str, ...]], int] = {}

        for page in parsed_doc.pages:
            if page.page_or_slide in ref_pages and not page.tables:
                continue

            page_claims = self._extract_page_claims(page)
            exp_notes = page_explanatory_notes.get(page.page_or_slide, [])

            for idx, raw_claim in enumerate(page_claims, start=1):
                claim_text, loc_type, context_text, markers = raw_claim
                ref_ids = self._resolve_markers(
                    markers=markers,
                    page_num=page.page_or_slide,
                    page_local_map=page_local_map,
                    global_map=global_map,
                    references=references,
                )

                # 단일 참고문헌 브로셔 또는 단일 문헌 페이지의 인용 번호 없는 주장에 대한 자동 연결
                if not ref_ids:
                    if len(references) == 1:
                        ref_ids = [references[0].ref_id]
                        markers = [*markers, "[문서 단일 참고문헌 자동연결]"]
                    elif len(page_all_refs.get(page.page_or_slide, [])) == 1:
                        ref_ids = [page_all_refs[page.page_or_slide][0]]
                        markers = [*markers, "[페이지 대표 참고문헌 자동연결]"]

                # 표 행이나 ^[a] 기호 각주가 포함된 주장에 페이지 설명 각주(모수 제한 등) 문맥 결합
                enriched_context = context_text
                if exp_notes and (
                    loc_type == SourceLocationType.TABLE
                    or "^[a]" in claim_text
                    or "^[b]" in claim_text
                    or "^[*]" in claim_text
                ):
                    notes_str = " | ".join(exp_notes)
                    enriched_context = (
                        f"{enriched_context}\n[표/페이지 각주 단서] {notes_str}"
                        if enriched_context
                        else f"[표/페이지 각주 단서] {notes_str}"
                    )

                dedupe_key = (
                    loc_type.value,
                    " ".join(claim_text.split()),
                    tuple(sorted(ref_ids)),
                )
                if dedupe_key in seen_claim_index:
                    first_item = claims[seen_claim_index[dedupe_key]]
                    pages_merged = list(
                        first_item.duplicate_pages or [first_item.page_or_slide]
                    )
                    if page.page_or_slide not in pages_merged:
                        pages_merged.append(page.page_or_slide)
                    merged_markers = list(
                        dict.fromkeys([*first_item.citation_markers, *markers])
                    )
                    claims[seen_claim_index[dedupe_key]] = first_item.model_copy(
                        update={
                            "duplicate_pages": pages_merged,
                            "citation_markers": merged_markers,
                        }
                    )
                    continue

                seen_claim_index[dedupe_key] = len(claims)
                claims.append(
                    ClaimItem(
                        claim_id=f"claim_p{page.page_or_slide:02d}_{idx:02d}",
                        page_or_slide=page.page_or_slide,
                        location_type=loc_type,
                        claim_text=claim_text,
                        context_text=enriched_context,
                        citation_markers=markers,
                        reference_ids=ref_ids,
                    )
                )

        return ExtractionResult(
            source_file=parsed_doc.source_file,
            file_hash=file_hash,
            total_pages_or_slides=parsed_doc.total_pages_or_slides,
            claims=claims,
            references=references,
        )

    def _extract_table_claims(
        self,
        tables: List[str],
    ) -> List[Tuple[str, SourceLocationType, Optional[str], List[str]]]:
        table_claims: List[Tuple[str, SourceLocationType, Optional[str], List[str]]] = []
        for tbl_md in tables:
            lines = [ln.strip() for ln in tbl_md.splitlines() if ln.strip()]
            if len(lines) < 3:
                continue
            header_line = lines[0]
            for row_line in lines[2:]:
                # 구분선 행이 중복 포함된 경우 건너뜀
                if re.fullmatch(r"[|\s:\-]+", row_line):
                    continue
                markers = self._find_citation_markers(row_line) or self._find_citation_markers(header_line)
                if markers or _CLINICAL_SIGNAL_RE.search(row_line) or re.search(r"\d", row_line):
                    table_claims.append(
                        (row_line, SourceLocationType.TABLE, f"Table Header: {header_line}", markers)
                    )
        return table_claims

    def _extract_page_claims(
        self,
        page: PageOrSlideContent,
    ) -> List[Tuple[str, SourceLocationType, Optional[str], List[str]]]:
        if self.llm_client is not None and not self.llm_client.is_offline and (page.body_blocks or page.tables):
            llm_claims = self._extract_with_llm(page)
            if llm_claims:
                # LLM이 표 행을 누락한 경우 결정적 표 추출기로 보완
                if page.tables and not any(loc == SourceLocationType.TABLE for _, loc, _, _ in llm_claims):
                    llm_claims.extend(self._extract_table_claims(page.tables))
                return llm_claims

        extracted: List[Tuple[str, SourceLocationType, Optional[str], List[str]]] = []

        for block in page.body_blocks:
            if _REF_PAGE_HEADER_RE.match(block.strip()):
                break
            if _is_pure_citation_line(block):
                continue
            sentences = _split_clinical_sentences(block)
            for idx, sent in enumerate(sentences):
                if _is_pure_citation_line(sent):
                    continue
                markers = self._find_citation_markers(sent)
                has_clinical = bool(_CLINICAL_SIGNAL_RE.search(sent))
                if not markers:
                    if _SLIDE_HEADING_RE.match(sent) or not (has_clinical and _QUANT_OR_SENTENCE_RE.search(sent)):
                        continue
                if len(sent) < 12:
                    continue
                prev_ctx = sentences[idx - 1] if idx > 0 else None
                extracted.append((sent, SourceLocationType.BODY, prev_ctx, markers))

        extracted.extend(self._extract_table_claims(page.tables))

        if page.slide_notes:
            for sent in _split_clinical_sentences(page.slide_notes):
                markers = self._find_citation_markers(sent)
                if markers or (_CLINICAL_SIGNAL_RE.search(sent) and len(sent) >= 20):
                    extracted.append((sent, SourceLocationType.SLIDE_NOTE, "Slide Speaker Notes", markers))

        return extracted

    def _extract_with_llm(
        self,
        page: PageOrSlideContent,
    ) -> List[Tuple[str, SourceLocationType, Optional[str], List[str]]]:
        body_str = "\n\n".join(page.body_blocks)
        tables_str = "\n\n".join(page.tables)
        notes_str = page.slide_notes or ""
        if not (body_str.strip() or tables_str.strip() or notes_str.strip()):
            return []

        prompt = (
            f"Page/Slide {page.page_or_slide}:\n"
            f"[Body & Charts]\n{body_str}\n\n"
            f"[Tables]\n{tables_str}\n\n"
            f"[Slide Notes]\n{notes_str}\n"
        )
        try:
            resp = self.llm_client.generate_structured(
                system_prompt=(
                    "You are extracting verifiable clinical/scientific claims from a medical brochure or lecture slide. "
                    "Split into self-contained claims that state clinical outcomes, chart findings ([Chart: ...]), "
                    "table rows (location_type='table'), numbers (N, n, HR, OR, p-value, CI, %, dosage), study design, or safety findings. "
                    "Keep the exact original wording (do not translate, fix typos, or paraphrase). "
                    "Preserve inline citation or footnote markers such as ^[1], [1], ^[1,2], ^[a], ^[fn:1], or (Author et al., 2024) in citation_markers. "
                    "Skip decorative titles, QR code notices, company addresses, or pure reference-only bibliographic lines."
                ),
                user_prompt=prompt,
                response_schema=LLMPageClaimsResponse,
            )
            results: List[Tuple[str, SourceLocationType, Optional[str], List[str]]] = []
            for item in resp.claims:
                txt = item.claim_text.strip()
                if not txt or _is_pure_citation_line(txt):
                    continue
                loc_str = item.location_type.strip().lower()
                if loc_str == "table":
                    loc = SourceLocationType.TABLE
                elif loc_str == "slide_note":
                    loc = SourceLocationType.SLIDE_NOTE
                else:
                    loc = SourceLocationType.BODY
                markers = item.citation_markers or self._find_citation_markers(txt)
                results.append((txt, loc, item.context_text, markers))
            return results
        except Exception as exc:
            if self.logger:
                self.logger.warning(
                    "[1단계] 페이지 %d LLM 주장 추출 실패 (규칙 기반 추출기로 폴백): %s",
                    page.page_or_slide,
                    exc,
                )
            return []

    def _find_citation_markers(self, text: str) -> List[str]:
        markers: List[str] = []
        for m in _INLINE_MARKER_RE.findall(text):
            if m not in markers:
                markers.append(m)
        for m in _AUTHOR_YEAR_MARKER_RE.findall(text):
            if m not in markers:
                markers.append(m)
        return markers

    def _resolve_markers(
        self,
        markers: List[str],
        page_num: int,
        page_local_map: Dict[Tuple[int, str], str],
        global_map: Dict[str, str],
        references: List[NormalizedCitation],
    ) -> List[str]:
        resolved: List[str] = []
        for marker in markers:
            if marker.startswith("("):
                yr_match = re.search(r"(19\d{2}|20[0-3]\d)", marker)
                author_match = re.match(r"^\(([A-Za-z\-']+)", marker)
                if yr_match and author_match:
                    yr = int(yr_match.group(1))
                    surname = author_match.group(1).lower()
                    for ref in references:
                        if ref.year == yr and (
                            (ref.first_author and surname in ref.first_author.lower())
                            or surname in ref.raw_citation_text.lower()
                        ):
                            if ref.ref_id not in resolved:
                                resolved.append(ref.ref_id)
                continue

            for key in _expand_numeric_marker(marker):
                # a, b 등 표 각주 기호는 서지 참고문헌 키가 아니므로 건너뜀
                if key in {"a", "b", "c", "d", "e", "*", "†", "‡", "§"}:
                    continue
                ref_id = page_local_map.get((page_num, key)) or global_map.get(key)
                if ref_id and ref_id not in resolved:
                    resolved.append(ref_id)
        return resolved
