from __future__ import annotations

import importlib.util
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from config import APP_ROOT, AppSettings, load_app_settings
from pipeline import FactCheckPipeline
from schemas import VerdictLevel
from utils.logger import setup_logger

app = typer.Typer(
    add_completion=False,
    rich_markup_mode="rich",
    help="임상시험 논문을 인용한 브로셔/강연자료 자동 팩트체크 CLI",
)
console = Console()


def _resolve_input_path(raw_input: Path, settings: AppSettings) -> Path:
    """
    다른 PC/작업 폴더에서 파일명 또는 상대 경로만 전달해도
    현재 폴더 -> input_dir -> project_root 순서로 입력 문서를 찾습니다.
    """
    expanded = raw_input.expanduser()
    candidates = [expanded]
    if not expanded.is_absolute():
        if settings.input_dir is not None:
            candidates.append(settings.input_dir / expanded)
        candidates.append(settings.project_root / expanded)

    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand.resolve()

    searched = ", ".join(str(c) for c in candidates)
    raise FileNotFoundError(f"입력 파일을 찾을 수 없습니다: {raw_input} (탐색 경로: {searched})")


def _run_setup_command(settings: AppSettings, explicit_project_dir: Optional[Path]) -> None:
    """새 PC 또는 사용자 지정 프로젝트 폴더의 디렉토리 구조와 .env 파일을 초기화합니다."""
    settings.ensure_directories()

    if explicit_project_dir is not None:
        target_env = settings.project_root / ".env"
    else:
        target_env = settings.active_env_file or (APP_ROOT / ".env")
    example_env = APP_ROOT / ".env.example"

    created_env = False
    if not target_env.exists():
        if example_env.exists():
            target_env.write_text(example_env.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            target_env.write_text("LLM_BACKEND=gemini\nGEMINI_API_KEY=\n", encoding="utf-8")
        created_env = True

    if explicit_project_dir is not None and target_env.exists():
        env_text = target_env.read_text(encoding="utf-8")
        new_line = f"PROJECT_ROOT={settings.project_root}"
        if re.search(r"^PROJECT_ROOT=.*$", env_text, flags=re.MULTILINE):
            env_text = re.sub(
                r"^PROJECT_ROOT=.*$",
                lambda _: new_line,
                env_text,
                flags=re.MULTILINE,
            )
        else:
            env_text = env_text.rstrip() + f"\n{new_line}\n"
        target_env.write_text(env_text, encoding="utf-8")

    table = Table(title="프로젝트 폴더 및 환경 초기 설정 완료")
    table.add_column("항목", style="cyan")
    table.add_column("경로 / 상태", style="green")
    table.add_row("앱 코드 루트 (APP_ROOT)", str(APP_ROOT))
    table.add_row("데이터 프로젝트 루트 (PROJECT_ROOT)", str(settings.project_root))
    table.add_row("입력 브로셔 폴더 (INPUT_DIR)", str(settings.input_dir))
    table.add_row("로컬 참고논문 폴더 (REF_DIR)", str(settings.ref_dir))
    table.add_row("보고서 출력 폴더 (OUTPUT_DIR)", str(settings.output_dir))
    table.add_row("논문 캐시 폴더 (CACHE_DIR)", str(settings.cache_dir))
    table.add_row("재개 작업 폴더 (WORK_DIR)", str(settings.work_dir))
    table.add_row("실행 로그 폴더 (LOG_DIR)", str(settings.log_dir))
    table.add_row(
        ".env 설정 파일",
        f"{target_env} ({'신규 생성됨' if created_env else '기존 파일 유지'})",
    )
    console.print(table)
    console.print(
        f"[bold]다음 단계:[/bold] `{target_env}`에 API 키를 입력한 뒤 "
        f"`{settings.input_dir}` 폴더에 브로셔 파일을 넣고 실행하세요."
    )


def _print_config_diagnostics(settings: AppSettings) -> None:
    """현재 PC의 경로 해석, Python 환경 및 API/프록시 설정을 진단 출력합니다."""
    has_gemini_key = bool(
        settings.gemini_api_key and settings.gemini_api_key != "your_gemini_api_key_here"
    )
    has_gcp = bool(
        settings.google_cloud_project and settings.google_cloud_project != "your_gcp_project_id"
    )
    has_agy_sdk = importlib.util.find_spec("google.antigravity") is not None

    table = Table(title="현재 실행 환경 및 경로 진단 (--check-config)")
    table.add_column("설정 항목", style="cyan")
    table.add_column("해석된 값 / 상태")
    table.add_row("Python 실행기", sys.executable)
    table.add_row("앱 코드 루트 (APP_ROOT)", str(APP_ROOT))
    table.add_row("데이터 프로젝트 루트 (PROJECT_ROOT)", str(settings.project_root))
    table.add_row("활성 .env 파일", str(settings.active_env_file or "없음 (기본값/OS 환경변수 사용)"))
    table.add_row("입력 브로셔 폴더 (INPUT_DIR)", f"{settings.input_dir} (존재={settings.input_dir.exists()})")
    table.add_row("참고논문 폴더 (REF_DIR)", f"{settings.ref_dir} (존재={settings.ref_dir.exists()})")
    table.add_row("보고서 출력 폴더 (OUTPUT_DIR)", str(settings.output_dir))
    table.add_row("논문 캐시 폴더 (CACHE_DIR)", str(settings.cache_dir))
    table.add_row("재개 작업 폴더 (WORK_DIR)", str(settings.work_dir))
    table.add_row("실행 로그 폴더 (LOG_DIR)", str(settings.log_dir))
    if settings.llm_backend == "antigravity":
        backend_desc = (
            "antigravity (IDE 자체 모델·사용량 기본 모드 / API 키 불필요 | "
            f"SDK 설치됨={has_agy_sdk})"
        )
    else:
        backend_desc = f"{settings.llm_backend} / {settings.gemini_model}"
    table.add_row("LLM 백엔드 / 모델", backend_desc)
    table.add_row(
        "Gemini API 키 / GCP 프로젝트",
        f"GEMINI_API_KEY={'설정됨' if has_gemini_key else '미설정'} | GCP_PROJECT={'설정됨' if has_gcp else '미설정'}",
    )
    table.add_row(
        "프록시 / SSL",
        f"HTTPS_PROXY={settings.https_proxy or '미설정'} | CA_BUNDLE={settings.requests_ca_bundle or settings.ssl_cert_file or '시스템 기본'}",
    )
    console.print(table)


@app.command()
def main(
    input_file: Optional[Path] = typer.Option(
        None,
        "--input",
        "-i",
        help="검증할 브로셔 또는 강연자료 경로 (.pdf, .pptx, .docx; 파일명만 입력 시 INPUT_DIR에서도 탐색)",
    ),
    project_dir: Optional[Path] = typer.Option(
        None,
        "--project-dir",
        "-p",
        help="데이터 폴더(input, output, cache, workspace, logs)의 기준 루트 경로 지정",
    ),
    env_file: Optional[Path] = typer.Option(
        None,
        "--env-file",
        help="사용할 .env 설정 파일 직접 지정",
    ),
    ref_dir: Optional[Path] = typer.Option(
        None,
        "--ref-dir",
        "-r",
        help="사전 준비된 참고 논문 PDF 폴더 경로 (미지정 시 PROJECT_ROOT/input/references)",
    ),
    output_dir: Optional[Path] = typer.Option(
        None,
        "--output",
        "-o",
        help="마크다운(.md) 검사 보고서 출력 폴더 (미지정 시 PROJECT_ROOT/output)",
    ),
    cache_dir: Optional[Path] = typer.Option(
        None,
        "--cache-dir",
        help="확보한 논문 및 로컬 인덱스 캐시 폴더",
    ),
    work_dir: Optional[Path] = typer.Option(
        None,
        "--work-dir",
        help="중단 지점 재개(--resume)용 중간 산출물 폴더",
    ),
    log_dir: Optional[Path] = typer.Option(
        None,
        "--log-dir",
        help="실행 로그 저장 폴더",
    ),
    setup: bool = typer.Option(
        False,
        "--setup",
        help="새 PC 또는 지정된 --project-dir 경로에 폴더 구조와 .env 초기 파일을 생성",
    ),
    check_config: bool = typer.Option(
        False,
        "--check-config",
        help="현재 적용된 프로젝트 루트, 데이터 폴더 경로 및 API/프록시 설정 진단 출력",
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        help="이전 작업 폴더(workspace)의 중간 산출물에서 이어서 실행",
    ),
    enable_scholar: Optional[bool] = typer.Option(
        None,
        "--enable-scholar/--disable-scholar",
        help="Google Scholar 보조 검색 활성화/비활성화 (차단 시 즉시 안전 스킵)",
    ),
    backend: Optional[str] = typer.Option(
        None,
        "--backend",
        help="LLM 백엔드 덮어쓰기 (antigravity | gemini | vertex)",
    ),
    model: Optional[str] = typer.Option(
        None,
        "--model",
        help="사용할 Gemini 모델명 덮어쓰기 (예: gemini-2.5-flash, gemini-2.5-pro)",
    ),
    offline: bool = typer.Option(
        False,
        "--offline",
        help="외부 API 및 LLM 네트워크 호출 없이 로컬 참고문헌만으로 오프라인 검증 수행",
    ),
) -> None:
    """임상시험 문헌 인용 자료의 팩트체크 파이프라인(1~5단계)을 실행합니다."""
    try:
        settings = load_app_settings(env_file=env_file, project_dir=project_dir)
    except Exception as exc:
        console.print(f"[bold red][ERROR][/bold red] 설정 로드 실패: {exc}")
        raise typer.Exit(code=1) from exc

    if ref_dir is not None:
        settings.ref_dir = ref_dir.expanduser().resolve()
    if output_dir is not None:
        settings.output_dir = output_dir.expanduser().resolve()
    if cache_dir is not None:
        settings.cache_dir = cache_dir.expanduser().resolve()
    if work_dir is not None:
        settings.work_dir = work_dir.expanduser().resolve()
    if log_dir is not None:
        settings.log_dir = log_dir.expanduser().resolve()

    settings.offline_mode = offline
    if enable_scholar is not None:
        settings.enable_google_scholar = enable_scholar
    if backend is not None:
        settings.llm_backend = backend.strip().lower()
    if model is not None:
        settings.gemini_model = model.strip()

    if setup:
        _run_setup_command(settings, explicit_project_dir=project_dir)
        return

    if check_config:
        _print_config_diagnostics(settings)
        return

    if input_file is None:
        console.print(
            "[bold red][ERROR][/bold red] 검증할 입력 파일을 `--input`으로 지정하거나 "
            "`--setup` / `--check-config` 옵션을 사용하세요."
        )
        raise typer.Exit(code=2)

    try:
        resolved_input = _resolve_input_path(input_file, settings)
    except FileNotFoundError as exc:
        console.print(f"[bold red][ERROR][/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    run_id = f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    logger = setup_logger(settings.log_dir, run_id=run_id)

    logger.info("=== 임상시험 팩트체크 파이프라인 시작 ===")
    logger.info(
        "프로젝트 루트: %s | 입력 파일: %s | 로컬 논문 폴더: %s | 백엔드: %s",
        settings.project_root,
        resolved_input,
        settings.ref_dir,
        "offline" if offline else settings.llm_backend,
    )

    try:
        pipeline = FactCheckPipeline(settings=settings, logger=logger)
        summary = pipeline.run(input_path=resolved_input, resume=resume)
    except Exception as exc:
        logger.exception("파이프라인 실행 중 오류가 발생했습니다: %s", exc)
        console.print(f"[bold red][ERROR][/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    counts = Counter(v.verdict for v in summary.verifications)
    table = Table(title="임상시험 팩트체크 결과 요약")
    table.add_column("판정 등급", style="cyan")
    table.add_column("건수", justify="right", style="bold")
    for level in VerdictLevel:
        table.add_row(level.value, str(counts.get(level, 0)))

    console.print(table)
    console.print(f"[bold green]보고서 생성 완료:[/bold green] {summary.report_path}")
    if summary.csv_report_path is not None:
        console.print(f"[bold green]CSV 요약 생성 완료:[/bold green] {summary.csv_report_path}")
    if summary.resumed_claims_skipped:
        console.print(f"[dim](--resume 재사용 주장: {summary.resumed_claims_skipped}건)[/dim]")


if __name__ == "__main__":
    app()
