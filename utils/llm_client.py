from __future__ import annotations

import asyncio
import importlib
import json
import logging
import re
import uuid
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional, Type, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel

from config import AppSettings
from schemas import (
    LLMCitationParseResponse,
    LLMClaimVerificationResponse,
    LLMEvidenceQuote,
    LLMExtractedClaim,
    LLMPageClaimsResponse,
    VerdictLevel,
)
from utils.http_client import create_http_client

T = TypeVar("T", bound=BaseModel)

_FALLBACK_GEMINI_MODELS = (
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.0-flash",
)


def _is_fallback_worthy_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    signals = (
        "404",
        "not_found",
        "429",
        "500",
        "502",
        "503",
        "504",
        "unavailable",
        "deadline_exceeded",
        "high demand",
        "rate limit",
        "resource exhausted",
    )
    return any(sig in msg for sig in signals)


class BaseLLMClient(ABC):
    """LLM 구조화 응답 클라이언트 추상 인터페이스"""

    is_offline: bool = False

    @abstractmethod
    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: Type[T],
    ) -> T:
        """Pydantic 스키마를 준수하는 JSON 구조화 응답을 생성합니다."""

    def generate_structured_from_image(
        self,
        system_prompt: str,
        user_prompt: str,
        image_bytes: bytes,
        mime_type: str,
        response_schema: Type[T],
    ) -> T:
        """이미지(스캔 PDF 페이지 등)를 입력받아 구조화 응답을 생성합니다."""
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support multimodal image extraction."
        )

    def close(self) -> None:
        return None


class GoogleGenAIClient(BaseLLMClient):
    """google-genai 공식 SDK 기반 Gemini API / Vertex AI 통합 클라이언트"""

    is_offline: bool = False

    def __init__(
        self,
        settings: AppSettings,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.settings = settings
        self.model = settings.gemini_model
        self.logger = logger
        self._http_client = create_http_client(settings, timeout=120.0)
        http_options = types.HttpOptions(httpx_client=self._http_client)

        if settings.llm_backend == "vertex":
            if not settings.google_cloud_project or settings.google_cloud_project == "your_gcp_project_id":
                raise ValueError(
                    "LLM_BACKEND=vertex 사용 시 GOOGLE_CLOUD_PROJECT 환경변수를 설정해야 합니다."
                )
            self.client = genai.Client(
                vertexai=True,
                project=settings.google_cloud_project,
                location=settings.google_cloud_location,
                http_options=http_options,
            )
        else:
            if not settings.gemini_api_key or settings.gemini_api_key == "your_gemini_api_key_here":
                raise ValueError(
                    "LLM_BACKEND=gemini 사용 시 .env 또는 환경변수에 유효한 GEMINI_API_KEY를 설정하세요. "
                    "(오프라인 모의 검증 테스트에는 --offline 옵션을 사용할 수 있습니다.)"
                )
            self.client = genai.Client(
                api_key=settings.gemini_api_key,
                http_options=http_options,
            )

    def _candidate_models(self) -> List[str]:
        if self.settings.llm_backend != "gemini":
            return [self.model]
        candidates = [self.model]
        raw_fb = self.settings.gemini_fallback_models
        fallback_list = (
            [m.strip() for m in raw_fb.split(",") if m.strip()]
            if raw_fb
            else list(_FALLBACK_GEMINI_MODELS)
        )
        for fb in fallback_list:
            if fb not in candidates:
                candidates.append(fb)
        return candidates

    def _call_with_model_fallback(
        self,
        system_prompt: str,
        contents: object,
        response_schema: Type[T],
    ) -> T:
        last_exc: Optional[BaseException] = None
        candidates = self._candidate_models()
        for idx, model_name in enumerate(candidates):
            try:
                response = self.client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        response_mime_type="application/json",
                        response_schema=response_schema,
                        temperature=0.1,
                    ),
                )
                raw_text = getattr(response, "text", None)
                if raw_text:
                    return response_schema.model_validate_json(raw_text)

                parsed = getattr(response, "parsed", None)
                if parsed is not None:
                    return response_schema.model_validate(parsed)

                raise RuntimeError("Gemini/Vertex AI 응답에서 구조화된 JSON을 추출하지 못했습니다.")
            except Exception as exc:
                last_exc = exc
                if idx + 1 < len(candidates) and _is_fallback_worthy_error(exc):
                    next_model = candidates[idx + 1]
                    if self.logger:
                        self.logger.warning(
                            "모델 '%s' 일시 오류(%s) -> 대체 모델 '%s'로 전환 시도",
                            model_name,
                            str(exc)[:120],
                            next_model,
                        )
                    continue
                raise

        assert last_exc is not None
        raise last_exc

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: Type[T],
    ) -> T:
        return self._call_with_model_fallback(
            system_prompt=system_prompt,
            contents=user_prompt,
            response_schema=response_schema,
        )

    def generate_structured_from_image(
        self,
        system_prompt: str,
        user_prompt: str,
        image_bytes: bytes,
        mime_type: str,
        response_schema: Type[T],
    ) -> T:
        image_part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)
        return self._call_with_model_fallback(
            system_prompt=system_prompt,
            contents=[image_part, user_prompt],
            response_schema=response_schema,
        )

    def close(self) -> None:
        try:
            self._http_client.close()
        except Exception:
            pass


# ============================================================================
# 오프라인 드라이런 및 폐쇄망 테스트용 규칙 기반 휴리스틱 LLM 대체 클라이언트
# ============================================================================

_OFFLINE_HR_RE = re.compile(r"\b(?:HR|Hazard\s+Ratio)\s*[:=]?\s*(\d+\.\d+)\b", re.IGNORECASE)
_OFFLINE_OR_RE = re.compile(r"\b(?:OR|Odds\s+Ratio)\s*[:=]?\s*(\d+\.\d+)\b", re.IGNORECASE)
_OFFLINE_N_RE = re.compile(r"\bN\s*=\s*([\d,]+)\b", re.IGNORECASE)
_OFFLINE_P_RE = re.compile(r"\bp\s*([<=>≤≥])\s*(0\.\d+|\.\d+)", re.IGNORECASE)
_OFFLINE_CI_RE = re.compile(
    r"(?:95%\s*CI|CI)\s*[:=,]?\s*(\d+\.\d+)\s*(?:[–\-~]|to)\s*(\d+\.\d+)",
    re.IGNORECASE,
)
_OFFLINE_MONTHS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:개월|months?)", re.IGNORECASE)


def _extract_tag_block(text: str, tag: str) -> str:
    match = re.search(rf"<{tag}>(.*?)</{tag}>", text, re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _find_best_matching_sentence(paper_text: str, keywords: List[str]) -> tuple[str, str]:
    """논문 원문에서 핵심 키워드와 가장 많이 겹치는 원문 문장 및 위치 레이블을 추출합니다."""
    current_loc = "Document"
    best_sentence = ""
    best_loc = "Document"
    best_score = -1

    for line in paper_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(("--- Reference ", "Paper Title:", "Citation:")):
            continue
        if stripped.startswith("[Section:") and stripped.endswith("]"):
            current_loc = stripped[len("[Section:") : -1].strip()
            continue

        sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", stripped)
        for sent in sentences:
            s = sent.strip()
            if len(s) < 20:
                continue
            s_lower = s.lower()
            score = sum(1 for kw in keywords if kw and kw.lower() in s_lower)
            if score > best_score:
                best_score = score
                best_sentence = s
                best_loc = current_loc

    if not best_sentence:
        first_line = next(
            (
                ln.strip()
                for ln in paper_text.splitlines()
                if ln.strip()
                and not ln.strip().startswith(("[", "--- Reference ", "Paper Title:", "Citation:"))
            ),
            "",
        )
        best_sentence = first_line[:300]
    return best_sentence, best_loc


class OfflineHeuristicLLMClient(BaseLLMClient):
    """
    --offline 옵션 사용 시 API 키 없이도 파이프라인 전 단계(파싱~리포트)를 검증할 수 있도록
    결정적 규칙 기반 비교 결과를 반환하는 오프라인 클라이언트입니다.
    """

    is_offline: bool = True

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: Type[T],
    ) -> T:
        if response_schema is LLMClaimVerificationResponse:
            return self._verify_claim_offline(user_prompt)  # type: ignore[return-value]
        if response_schema is LLMPageClaimsResponse:
            return LLMPageClaimsResponse(claims=[])  # type: ignore[return-value]
        if response_schema is LLMCitationParseResponse:
            return LLMCitationParseResponse()  # type: ignore[return-value]
        raise ValueError(f"OfflineHeuristicLLMClient does not support schema: {response_schema.__name__}")

    def generate_structured_from_image(
        self,
        system_prompt: str,
        user_prompt: str,
        image_bytes: bytes,
        mime_type: str,
        response_schema: Type[T],
    ) -> T:
        raise RuntimeError(
            "스캔/이미지 기반 PDF 페이지는 --offline 모드에서 파싱할 수 없습니다. "
            "--offline 옵션을 제거하고 Gemini API 또는 Vertex AI를 연결하세요."
        )

    def _verify_claim_offline(self, user_prompt: str) -> LLMClaimVerificationResponse:
        claim_text = _extract_tag_block(user_prompt, "claim_text") or user_prompt
        ref_id = _extract_tag_block(user_prompt, "primary_ref_id") or "ref_01"
        paper_text = _extract_tag_block(user_prompt, "reference_content") or user_prompt
        content_status = _extract_tag_block(user_prompt, "content_status")

        paper_lower = paper_text.lower()
        claim_lower = claim_text.lower()

        mismatches: List[str] = []
        issue_categories: List[str] = []

        # 1) N수 비교
        claim_n = [m.replace(",", "") for m in _OFFLINE_N_RE.findall(claim_text)]
        paper_n = [m.replace(",", "") for m in _OFFLINE_N_RE.findall(paper_text)]
        for cn in claim_n:
            if paper_n and cn not in paper_n:
                mismatches.append(f"대상자 수 불일치: 자료 'N={cn}' vs 원문 N={', '.join(dict.fromkeys(paper_n))}")
                issue_categories.append("수치 오기")

        # 2) HR 비교
        claim_hrs = _OFFLINE_HR_RE.findall(claim_text)
        paper_hrs = _OFFLINE_HR_RE.findall(paper_text)
        for chr_val in claim_hrs:
            if paper_hrs and chr_val not in paper_hrs:
                mismatches.append(f"Hazard Ratio 불일치: 자료 'HR {chr_val}' vs 원문 HR {', '.join(dict.fromkeys(paper_hrs))}")
                issue_categories.append("수치 오기")

        # 2b) OR 비교
        claim_ors = _OFFLINE_OR_RE.findall(claim_text)
        paper_ors = _OFFLINE_OR_RE.findall(paper_text)
        for cor_val in claim_ors:
            if paper_ors and cor_val not in paper_ors:
                mismatches.append(f"Odds Ratio 불일치: 자료 'OR {cor_val}' vs 원문 OR {', '.join(dict.fromkeys(paper_ors))}")
                issue_categories.append("수치 오기")

        # 3) 95% CI 비교
        claim_cis = _OFFLINE_CI_RE.findall(claim_text)
        paper_cis = _OFFLINE_CI_RE.findall(paper_text)
        for c_lo, c_hi in claim_cis:
            if paper_cis and (c_lo, c_hi) not in paper_cis:
                paper_ci_str = ", ".join(f"{lo}-{hi}" for lo, hi in dict.fromkeys(paper_cis))
                mismatches.append(f"95% 신뢰구간 불일치: 자료 '{c_lo}-{c_hi}' vs 원문 '{paper_ci_str}'")
                issue_categories.append("수치 오기")

        # 4) 중앙값/기간(개월) 비교
        claim_months = _OFFLINE_MONTHS_RE.findall(claim_text)
        paper_months = _OFFLINE_MONTHS_RE.findall(paper_text)
        for cm in claim_months:
            if paper_months and cm not in paper_months:
                mismatches.append(f"기간/중앙값(개월) 불일치: 자료 '{cm}개월' vs 원문 '{', '.join(dict.fromkeys(paper_months))} months'")
                issue_categories.append("수치 오기")

        # 5) p-value 비교
        claim_ps = _OFFLINE_P_RE.findall(claim_text)
        paper_ps = _OFFLINE_P_RE.findall(paper_text)
        for c_op, c_val in claim_ps:
            c_float = float(c_val)
            matched_p = any(
                (p_op == c_op and p_val == c_val)
                or (c_op == "<" and float(p_val) < c_float and float(p_val) > 0 and p_val != c_val and abs(float(p_val) - c_float) < 0.0005)
                for p_op, p_val in paper_ps
            )
            # 엄격 비교: 자료에 p<0.001 인데 원문에 P=0.0004 라면 p<0.001 자체는 참이지만 다른 수치 오기와 함께 체크;
            # 반면 원문 p값이 자료와 명백히 다르거나 유의성 방향이 반대면 불일치 기록
            if paper_ps and not any(p_val == c_val for _, p_val in paper_ps):
                # 예: 자료 p<0.001 인데 원문이 P=0.48 또는 P=0.0004
                if any(float(pv) >= 0.05 for _, pv in paper_ps) and c_float <= 0.05:
                    mismatches.append(f"p-value 유의성 불일치: 자료 'p{c_op}{c_val}' vs 원문 '{', '.join(op+v for op, v in paper_ps)}'")
                    issue_categories.append("통계 과장")
                elif c_op == "=" or any(float(pv) >= c_float for _, pv in paper_ps):
                    mismatches.append(f"p-value 수치 불일치: 자료 'p{c_op}{c_val}' vs 원문 '{', '.join(op+v for op, v in paper_ps)}'")
                    issue_categories.append("수치 오기")

        # 6) 통계적 유의성 및 하위군/탐색적 분석 과장 체크
        exaggeration_cues = ("1차 평가변수", "primary endpoint", "입증", "유의하게 개선", "통계적으로 유의", "확실한 생존 이득", "proven")
        subgroup_cues = ("고령", "75세", "75", "하위군", "서브그룹", "subgroup", "exploratory", "post-hoc")
        claim_asserts_efficacy = any(cue in claim_lower for cue in exaggeration_cues)
        claim_mentions_subgroup = any(cue in claim_lower for cue in subgroup_cues)

        if claim_mentions_subgroup and ("exploratory" in paper_lower or "subgroup" in paper_lower):
            # 원문의 subgroup 관련 문장에서 p >= 0.05 또는 not statistically significant 탐색
            for line in paper_text.splitlines():
                ln_low = line.lower()
                if any(sc in ln_low for sc in ("subgroup", "exploratory", ">=75", "75 years", "post-hoc")):
                    p_hits = _OFFLINE_P_RE.findall(line)
                    is_ns = "not statistically significant" in ln_low or "no significant" in ln_low or any(
                        float(pv) >= 0.05 for _, pv in p_hits
                    )
                    if is_ns and claim_asserts_efficacy:
                        mismatches.append(
                            "탐색적/하위군 분석(비유의적 결과, p>=0.05)을 1차 평가변수 또는 통계적으로 입증된 효과처럼 과장 해석함"
                        )
                        issue_categories.append("통계 과장")
                        break

        issue_categories = list(dict.fromkeys(issue_categories))

        # 근거 인용 문장 선택
        search_kws = claim_n + claim_hrs + claim_months + [v for _, v in claim_ps]
        if claim_mentions_subgroup:
            search_kws.extend(["75", "subgroup", "exploratory", "0.48", "not statistically significant"])
        if not search_kws:
            search_kws = ["primary", "endpoint", "randomized", "overall", "pfs"]

        quote_text, quote_loc = _find_best_matching_sentence(paper_text, search_kws)
        evidence = (
            [LLMEvidenceQuote(ref_id=ref_id, verbatim_quote=quote_text, location=quote_loc)]
            if quote_text
            else []
        )

        if mismatches:
            verdict = VerdictLevel.MISMATCH.value
            rationale = "[오프라인 규칙 기반 검증] " + " / ".join(mismatches)
            suggested_revision = f"원문({quote_loc})의 실제 수치 및 분석 범위를 반영하여 다음과 같이 수정 권고: \"{quote_text}\""
            num_eval = "; ".join(m for m in mismatches if "과장" not in m) or "원문과 수치 비교 완료"
            stat_eval = "; ".join(m for m in mismatches if "과장" in m or "유의성" in m) or "원문 통계 해석 비교 완료"
        elif content_status == "ABSTRACT_ONLY":
            verdict = VerdictLevel.ABSTRACT_ONLY.value
            rationale = "[오프라인 규칙 기반 검증] 초록 범위 내 주요 수치 모순은 발견되지 않았으나 전문(Full-Text) 확인이 필요합니다."
            suggested_revision = None
            num_eval = "초록 내 확인 가능한 수치와 일치"
            stat_eval = "초록 범위 내 특이 과장 미발견 (전문에서 1차/하위군 확인 필요)"
        else:
            verdict = VerdictLevel.VERIFIED.value
            rationale = "[오프라인 규칙 기반 검증] 제시된 주요 임상 수치(N, HR, 95% CI, p-value 등)가 논문 원문과 일치합니다."
            suggested_revision = None
            num_eval = "원문 수치와 일치 확인"
            stat_eval = "통계적 유의성 및 평가변수 해석 일치"

        return LLMClaimVerificationResponse(
            verdict=verdict,
            issue_categories=issue_categories,
            numerical_accuracy=num_eval,
            statistical_interpretation=stat_eval,
            study_design_and_population="원문 내 연구 설계 및 분석 집단(ITT/PP) 대조 확인 (정밀 검토는 Gemini/Vertex 온라인 모드 권장)",
            safety_and_caveats="이상반응 및 단서 조항 생략 여부 확인 (정밀 문맥 검토는 Gemini/Vertex 온라인 모드 권장)",
            rationale=rationale,
            evidence_quotes=evidence,
            suggested_revision=suggested_revision,
        )


def _strip_json_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", cleaned, re.DOTALL | re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    return cleaned


def _run_coro_sync(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class AntigravitySDKClient(BaseLLMClient):
    """
    Antigravity 공식 Python SDK(google-antigravity)를 통해
    외부 API 키 없이 로컬 Antigravity 런타임의 모델과 사용량으로 실행하는 클라이언트.
    """

    is_offline: bool = False

    def __init__(
        self,
        settings: AppSettings,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.settings = settings
        self.logger = logger
        try:
            self._sdk = importlib.import_module("google.antigravity")
        except ImportError as exc:
            raise RuntimeError(
                "현재 기본 백엔드가 'antigravity'(API 키 불필요 IDE 자체 모델 모드)로 설정되어 있습니다.\n"
                "  • [가장 간편한 방법 - 추천] Antigravity IDE 채팅창에서 "
                "\"input 폴더의 브로셔 팩트체크해줘\"라고 요청하면 워크스페이스 스킬(.agents/skills/clinical-factcheck)이 "
                "IDE의 현재 모델과 사용량으로 즉시 실행합니다.\n"
                "  • [터미널 단독 실행] 공식 SDK(`pip install google-antigravity`)를 설치하거나, "
                "기존 API 키를 사용하려면 `--backend gemini` 또는 `--backend vertex` 옵션을 붙여서 실행하세요."
            ) from exc

    def _run_agent_json(
        self,
        system_prompt: str,
        prompt: str,
        response_schema: Type[T],
    ) -> T:
        schema_json = json.dumps(response_schema.model_json_schema(), ensure_ascii=False)
        full_prompt = (
            f"{prompt}\n\n"
            f"Respond ONLY with valid JSON matching this JSON Schema (no extra commentary):\n{schema_json}"
        )

        Agent = getattr(self._sdk, "Agent")
        LocalAgentConfig = getattr(self._sdk, "LocalAgentConfig")

        async def _invoke() -> str:
            cfg = LocalAgentConfig(system_instructions=system_prompt)
            chunks: List[str] = []
            async with Agent(cfg) as agent:
                resp = await agent.chat(full_prompt)
                async for token in resp:
                    chunks.append(str(token))
            return "".join(chunks)

        raw = _run_coro_sync(_invoke())
        return response_schema.model_validate_json(_strip_json_fences(raw))

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: Type[T],
    ) -> T:
        return self._run_agent_json(system_prompt, user_prompt, response_schema)

    def generate_structured_from_image(
        self,
        system_prompt: str,
        user_prompt: str,
        image_bytes: bytes,
        mime_type: str,
        response_schema: Type[T],
    ) -> T:
        ext = ".jpg" if "jpeg" in mime_type.lower() or "jpg" in mime_type.lower() else ".png"
        tmp_dir = (self.settings.work_dir or Path("./workspace")) / "_tmp_vision"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_img = tmp_dir / f"vision_{uuid.uuid4().hex[:8]}{ext}"
        tmp_img.write_bytes(image_bytes)
        try:
            prompt = (
                f"Read the image file at `{tmp_img.resolve()}` using your file reading capability.\n\n"
                f"{user_prompt}"
            )
            return self._run_agent_json(system_prompt, prompt, response_schema)
        finally:
            try:
                tmp_img.unlink(missing_ok=True)
            except Exception:
                pass


def build_llm_client(
    settings: AppSettings,
    logger: Optional[logging.Logger] = None,
) -> BaseLLMClient:
    """설정에 따라 AntigravitySDKClient, GoogleGenAIClient 또는 OfflineHeuristicLLMClient를 생성합니다."""
    if settings.offline_mode:
        return OfflineHeuristicLLMClient()
    if settings.llm_backend == "antigravity":
        return AntigravitySDKClient(settings, logger=logger)
    return GoogleGenAIClient(settings, logger=logger)
