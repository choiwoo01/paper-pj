from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from config import APP_ROOT, AppSettings
from scripts.generate_samples import create_mock_paper_pdf
from scripts.ide_helper import app as ide_app
from tests.test_zero_trust_and_portability import _create_image_only_pdf
from utils.llm_client import AntigravitySDKClient, build_llm_client
from schemas import ExtractionResult, LLMClaimVerificationResponse, VerdictLevel


def test_default_backend_is_antigravity() -> None:
    settings = AppSettings(_env_file=None)
    assert settings.llm_backend == "antigravity"


def test_antigravity_sdk_client_with_mock_sdk_and_missing_sdk_guidance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = AppSettings(
        _env_file=None,
        llm_backend="antigravity",
        offline_mode=False,
        work_dir=tmp_path / "workspace",
    )

    # 1) google.antigravity 미설치 시 명확한 한글 안내와 함께 RuntimeError 발생
    import importlib

    real_import_module = importlib.import_module
    monkeypatch.delitem(sys.modules, "google.antigravity", raising=False)

    def _fake_import_module(name: str, package=None):
        if name == "google.antigravity":
            raise ImportError("No module named 'google.antigravity'")
        return real_import_module(name, package)

    with monkeypatch.context() as m:
        m.setattr(importlib, "import_module", _fake_import_module)
        with pytest.raises(RuntimeError, match="Antigravity IDE"):
            build_llm_client(settings)

    # 2) google.antigravity 모의 SDK가 있을 때 텍스트 및 이미지 구조화 응답 정상 파싱
    fake_mod = types.ModuleType("google.antigravity")

    class FakeLocalAgentConfig:
        def __init__(self, system_instructions: str = "", **kwargs) -> None:
            self.system_instructions = system_instructions

    class FakeResponseStream:
        def __init__(self, payload: str) -> None:
            self._tokens = [payload[:20], payload[20:]]

        def __aiter__(self):
            self._idx = 0
            return self

        async def __anext__(self) -> str:
            if self._idx >= len(self._tokens):
                raise StopAsyncIteration
            tok = self._tokens[self._idx]
            self._idx += 1
            return tok

    class FakeAgent:
        def __init__(self, config: FakeLocalAgentConfig) -> None:
            self.config = config

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def chat(self, prompt: str) -> FakeResponseStream:
            payload = json.dumps(
                {
                    "verdict": "일치 (Verified)",
                    "issue_categories": [],
                    "numerical_accuracy": "일치",
                    "statistical_interpretation": "일치",
                    "study_design_and_population": "일치",
                    "safety_and_caveats": "일치",
                    "rationale": "SDK 검증 통과",
                    "evidence_quotes": [
                        {
                            "ref_id": "ref_01",
                            "verbatim_quote": "HR 0.74, p=0.0002",
                            "location": "Results",
                        }
                    ],
                    "suggested_revision": None,
                },
                ensure_ascii=False,
            )
            return FakeResponseStream(f"```json\n{payload}\n```")

    fake_mod.Agent = FakeAgent  # type: ignore[attr-defined]
    fake_mod.LocalAgentConfig = FakeLocalAgentConfig  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "google.antigravity", fake_mod)

    # 샌드박스 환경의 Windows ProactorEventLoop socketpair 블로킹을 우회해 순수 코루틴 실행 경로 검증
    def _drive_coro_sync(coro):
        try:
            while True:
                coro.send(None)
        except StopIteration as stop:
            return stop.value

    monkeypatch.setattr("utils.llm_client._run_coro_sync", _drive_coro_sync)

    client = AntigravitySDKClient(settings)
    res1 = client.generate_structured("sys", "usr", LLMClaimVerificationResponse)
    assert res1.verdict == "일치 (Verified)"

    res2 = client.generate_structured_from_image(
        "sys", "extract", b"fake-jpeg-bytes", "image/jpeg", LLMClaimVerificationResponse
    )
    assert res2.evidence_quotes[0].verbatim_quote == "HR 0.74, p=0.0002"


def test_ide_helper_end_to_end_without_any_api_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 외부 API 키가 전혀 없는 환경 시뮬레이션
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    project_dir = tmp_path / "ide_project"
    input_dir = project_dir / "input"
    ref_dir = input_dir / "references"
    input_dir.mkdir(parents=True)
    ref_dir.mkdir(parents=True)

    # 스캔 이미지 브로셔 + 로컬 논문 PDF 생성
    brochure_pdf = input_dir / "scan_brochure.pdf"
    _create_image_only_pdf(brochure_pdf)

    create_mock_paper_pdf(
        output_path=ref_dir / "SaveSAMS_Mock.pdf",
        title="Effects of Rosuvastatin plus Ezetimibe on SAMS in Older ASCVD Patients",
        authors="Cha J-J, Park H.",
        journal_line="J Intern Med. 2025;297(4):400-408.",
        doi="10.1111/joim.20029",
        pmid="39709592",
        pmcid=None,
        abstract_lines=["Primary endpoint SAMS incidence 0.7% vs 5.7% (OR 0.12, p=0.005)."],
        results_lines=["Positive SAMS occurred in 0.7% vs 5.7% (OR 0.12, 95% CI 0.03-0.53, p=0.005)."],
        subgroup_lines=[],
        safety_lines=["No myopathy or rhabdomyolysis was reported."],
    )

    runner = CliRunner()

    # 1) inspect (API 키 없이 페이지 이미지 렌더링)
    res_inspect = runner.invoke(
        ide_app,
        ["inspect", "--input", "scan_brochure.pdf", "--project-dir", str(project_dir)],
    )
    assert res_inspect.exit_code == 0, res_inspect.output

    work_subdirs = list((project_dir / "workspace").iterdir())
    assert len(work_subdirs) == 1
    job_dir = work_subdirs[0]
    inspect_data = json.loads((job_dir / "step0_inspect.json").read_text(encoding="utf-8"))
    assert "1" in inspect_data["rendered_page_images"]
    assert Path(inspect_data["rendered_page_images"]["1"]).is_file()

    # 2) IDE 에이전트가 시각 판독 결과(step1_claims.json) 기록 후 fetch-papers 실행
    extraction = ExtractionResult(
        source_file=inspect_data["source_file"],
        file_hash=inspect_data["file_hash"],
        total_pages_or_slides=1,
        claims=[
            {
                "claim_id": "claim_p01_01",
                "page_or_slide": 1,
                "location_type": "body",
                "claim_text": "SAMS 발생률이 0.7% vs 5.7% (OR 0.12, p=0.005)로 유의하게 낮았음.",
                "citation_markers": ["[문서 단일 참고문헌 자동연결]"],
                "reference_ids": ["ref_01"],
            },
            {
                "claim_id": "claim_p01_02",
                "page_or_slide": 1,
                "location_type": "body",
                "claim_text": "허위 인용구 테스트 주장",
                "citation_markers": ["[문서 단일 참고문헌 자동연결]"],
                "reference_ids": ["ref_01"],
            },
        ],
        references=[
            {
                "ref_id": "ref_01",
                "raw_citation_text": "J-J Cha, et al. J Intern Med. 2025 Apr;297(4):400-408.",
            }
        ],
    )
    (job_dir / "step1_claims.json").write_text(extraction.model_dump_json(indent=2), encoding="utf-8")

    res_fetch = runner.invoke(
        ide_app,
        ["fetch-papers", "--job-dir", str(job_dir), "--project-dir", str(project_dir)],
    )
    assert res_fetch.exit_code == 0, res_fetch.output
    assert (job_dir / "step2_3_papers.json").is_file()
    assert (job_dir / "step3_verification_inputs.json").is_file()

    # 3) IDE 에이전트가 step4_raw_verifications.json 기록 후 finalize-report 실행
    raw_ver = {
        "claim_p01_01": {
            "verdict": "일치 (Verified)",
            "issue_categories": [],
            "numerical_accuracy": "일치",
            "statistical_interpretation": "일치",
            "study_design_and_population": "일치",
            "safety_and_caveats": "일치",
            "rationale": "원문 수치와 일치함",
            "evidence_quotes": [
                {
                    "ref_id": "ref_01",
                    "verbatim_quote": "Positive SAMS occurred in 0.7% vs 5.7% (OR 0.12, 95% CI 0.03-0.53, p=0.005).",
                    "location": "Results (Page 1)",
                }
            ],
            "suggested_revision": None,
        },
        "claim_p01_02": {
            "verdict": "일치 (Verified)",
            "issue_categories": [],
            "numerical_accuracy": "일치",
            "statistical_interpretation": "일치",
            "study_design_and_population": "일치",
            "safety_and_caveats": "일치",
            "rationale": "일치 주장",
            "evidence_quotes": [
                {
                    "ref_id": "ref_01",
                    "verbatim_quote": "Fabricated quote not in the PDF anywhere at all.",
                    "location": "Results",
                }
            ],
            "suggested_revision": None,
        },
    }
    (job_dir / "step4_raw_verifications.json").write_text(
        json.dumps(raw_ver, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    res_final = runner.invoke(
        ide_app,
        [
            "finalize-report",
            "--job-dir",
            str(job_dir),
            "--project-dir",
            str(project_dir),
            "--model-label",
            "Antigravity IDE (Test)",
        ],
    )
    assert res_final.exit_code == 0, res_final.output

    reports = list((project_dir / "output").glob("report_*.md"))
    assert len(reports) == 1
    report_txt = reports[0].read_text(encoding="utf-8")
    assert "Antigravity IDE (Test)" in report_txt
    assert "DOI:10.1111/joim.20029" in report_txt
    assert "PMID:39709592" in report_txt
    # claim_p01_01은 실제 인용구가 있으므로 VERIFIED, claim_p01_02는 허위 인용구이므로 PARTIALLY_MATCHED로 강등 확인
    ver_final = json.loads((job_dir / "step4_verifications.json").read_text(encoding="utf-8"))
    assert ver_final["claim_p01_01"]["verdict"] == VerdictLevel.VERIFIED.value
    assert ver_final["claim_p01_02"]["verdict"] == VerdictLevel.PARTIALLY_MATCHED.value


def test_skill_and_gemini_md_files_exist_and_valid() -> None:
    gemini_md = APP_ROOT / "GEMINI.md"
    skill_md = APP_ROOT / ".agents" / "skills" / "clinical-factcheck" / "SKILL.md"
    assert gemini_md.is_file()
    assert skill_md.is_file()

    gem_txt = gemini_md.read_text(encoding="utf-8")
    assert not gem_txt.lstrip().startswith("---")
    assert len(gem_txt.encode("utf-8")) < 24000

    skill_txt = skill_md.read_text(encoding="utf-8")
    assert skill_txt.lstrip().startswith("---")
    assert "name: clinical-factcheck" in skill_txt
    assert "description:" in skill_txt
