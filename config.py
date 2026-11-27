from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 실행 코드(main.py 등)가 위치한 앱 루트 디렉토리
APP_ROOT: Path = Path(__file__).resolve().parent


_PLACEHOLDER_EMAILS = {
    "your_email@example.com",
    "your_name@company.com",
    "user@example.com",
    "example@example.com",
    "your_email_here",
}


class AppSettings(BaseSettings):
    """애플리케이션 환경설정 (.env 및 OS 환경변수 로드, PC 이식성 지원)"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        validate_assignment=True,
    )

    # LLM Backend
    llm_backend: str = Field(default="antigravity", description="antigravity | gemini | vertex")
    gemini_api_key: Optional[str] = Field(default=None)
    gemini_model: str = Field(default="gemini-2.5-flash")
    gemini_fallback_models: Optional[str] = Field(default=None)
    google_cloud_project: Optional[str] = Field(default=None)
    google_cloud_location: str = Field(default="us-central1")
    offline_mode: bool = Field(default=False)

    # External Academic DBs
    ncbi_api_key: Optional[str] = Field(default=None)
    ncbi_email: Optional[str] = Field(default=None)
    unpaywall_email: Optional[str] = Field(default=None)
    enable_google_scholar: bool = Field(default=False)
    serpapi_api_key: Optional[str] = Field(default=None)

    # Network & Corporate SSL
    http_proxy: Optional[str] = Field(default=None)
    https_proxy: Optional[str] = Field(default=None)
    no_proxy: Optional[str] = Field(default=None)
    requests_ca_bundle: Optional[str] = Field(default=None)
    ssl_cert_file: Optional[str] = Field(default=None)
    ssl_verify: bool = Field(default=True)
    http_timeout: float = Field(default=20.0)
    scholar_timeout: float = Field(default=5.0)

    # Portable Project & Folder Locations
    project_root: Path = Field(default_factory=lambda: APP_ROOT)
    input_dir: Optional[Path] = Field(default=None)
    ref_dir: Optional[Path] = Field(default=None)
    output_dir: Optional[Path] = Field(default=None)
    cache_dir: Optional[Path] = Field(default=None)
    work_dir: Optional[Path] = Field(default=None)
    log_dir: Optional[Path] = Field(default=None)
    active_env_file: Optional[Path] = Field(default=None, exclude=True)

    @field_validator("llm_backend", mode="before")
    @classmethod
    def _normalize_backend(cls, value: str) -> str:
        normalized = str(value or "antigravity").strip().lower()
        if normalized not in {"antigravity", "gemini", "vertex"}:
            raise ValueError(
                f"Unsupported LLM_BACKEND '{value}'. Expected 'antigravity', 'gemini', or 'vertex'."
            )
        return normalized

    @field_validator(
        "gemini_api_key",
        "gemini_fallback_models",
        "google_cloud_project",
        "ncbi_api_key",
        "serpapi_api_key",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "requests_ca_bundle",
        "ssl_cert_file",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        stripped = str(value).strip()
        return stripped if stripped else None

    @field_validator("ncbi_email", "unpaywall_email", mode="before")
    @classmethod
    def _clean_email_placeholder(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        stripped = str(value).strip()
        if not stripped or stripped.lower() in _PLACEHOLDER_EMAILS:
            return None
        return stripped

    @field_validator(
        "input_dir",
        "ref_dir",
        "output_dir",
        "cache_dir",
        "work_dir",
        "log_dir",
        mode="before",
    )
    @classmethod
    def _empty_path_to_none(cls, value: object) -> Optional[Path]:
        if value is None:
            return None
        if isinstance(value, Path):
            return value
        s = str(value).strip()
        return Path(s) if s else None

    @field_validator("project_root", mode="before")
    @classmethod
    def _default_project_root(cls, value: object) -> Path:
        if value is None or (isinstance(value, str) and not value.strip()):
            return APP_ROOT
        return Path(str(value).strip()) if not isinstance(value, Path) else value

    @model_validator(mode="after")
    def _init_resolved_paths(self) -> "AppSettings":
        self.resolve_paths()
        return self

    def resolve_paths(self) -> None:
        """
        현재 실행 위치(CWD)에 의존하지 않도록 project_root를 기준으로
        모든 데이터 폴더 경로와 사설 SSL 인증서 경로를 절대 경로로 정규화합니다.
        """
        raw_root = self.project_root.expanduser()
        resolved_root = raw_root.resolve() if raw_root.is_absolute() else (APP_ROOT / raw_root).resolve()
        object.__setattr__(self, "project_root", resolved_root)

        def _resolve_sub(raw_val: Optional[Path], default_path: Path) -> Path:
            if raw_val is None:
                return default_path.resolve()
            expanded = raw_val.expanduser()
            if expanded.is_absolute():
                return expanded.resolve()
            return (resolved_root / expanded).resolve()

        resolved_input = _resolve_sub(self.input_dir, resolved_root / "input")
        object.__setattr__(self, "input_dir", resolved_input)
        object.__setattr__(self, "ref_dir", _resolve_sub(self.ref_dir, resolved_input / "references"))
        object.__setattr__(self, "output_dir", _resolve_sub(self.output_dir, resolved_root / "output"))
        object.__setattr__(self, "cache_dir", _resolve_sub(self.cache_dir, resolved_root / "cache"))
        object.__setattr__(self, "work_dir", _resolve_sub(self.work_dir, resolved_root / "workspace"))
        object.__setattr__(self, "log_dir", _resolve_sub(self.log_dir, resolved_root / "logs"))

        for ssl_attr in ("requests_ca_bundle", "ssl_cert_file"):
            ssl_val = getattr(self, ssl_attr)
            if ssl_val:
                ssl_p = Path(ssl_val).expanduser()
                if not ssl_p.is_absolute():
                    ssl_p = (resolved_root / ssl_p).resolve()
                object.__setattr__(self, ssl_attr, str(ssl_p))

    def ensure_directories(self) -> None:
        self.resolve_paths()
        for directory in (
            self.input_dir,
            self.ref_dir,
            self.output_dir,
            self.cache_dir,
            self.work_dir,
            self.log_dir,
        ):
            if directory is not None:
                directory.mkdir(parents=True, exist_ok=True)


def discover_env_file(
    explicit_env_file: Optional[Path] = None,
    project_dir: Optional[Path] = None,
) -> Optional[Path]:
    """
    다른 디렉토리나 다른 PC에서 실행해도 .env 파일을 일관되게 찾습니다.
    우선순위: 명시적 --env-file -> --project-dir/.env -> CWD/.env -> APP_ROOT/.env
    """
    if explicit_env_file is not None:
        candidate = explicit_env_file.expanduser().resolve()
        if not candidate.exists():
            raise FileNotFoundError(f"지정한 .env 파일을 찾을 수 없습니다: {candidate}")
        return candidate

    candidates: list[Path] = []
    if project_dir is not None:
        candidates.append(project_dir.expanduser().resolve() / ".env")
    candidates.append(Path.cwd().resolve() / ".env")
    candidates.append(APP_ROOT / ".env")

    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand
    return None


def load_app_settings(
    env_file: Optional[Path] = None,
    project_dir: Optional[Path] = None,
) -> AppSettings:
    """이식성 있는 경로 해석을 적용해 AppSettings를 로드합니다."""
    found_env = discover_env_file(explicit_env_file=env_file, project_dir=project_dir)
    if found_env is not None:
        settings = AppSettings(_env_file=found_env, _env_file_encoding="utf-8")
        object.__setattr__(settings, "active_env_file", found_env)
    else:
        settings = AppSettings(_env_file=None)
        object.__setattr__(settings, "active_env_file", None)

    if project_dir is not None:
        new_root = project_dir.expanduser().resolve()
        # project_dir 지정 시 하위 경로를 새 project_root 기준으로 재계산
        object.__setattr__(settings, "project_root", new_root)
        object.__setattr__(settings, "input_dir", None)
        object.__setattr__(settings, "ref_dir", None)
        object.__setattr__(settings, "output_dir", None)
        object.__setattr__(settings, "cache_dir", None)
        object.__setattr__(settings, "work_dir", None)
        object.__setattr__(settings, "log_dir", None)
        settings.resolve_paths()

    return settings
