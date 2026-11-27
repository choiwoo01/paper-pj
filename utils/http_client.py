from __future__ import annotations

import os
import ssl
from pathlib import Path
from typing import Optional

import httpx

from config import AppSettings


def apply_corporate_network_env(settings: AppSettings) -> None:
    """
    .env 파일에만 지정된 프록시 및 SSL 환경변수를 프로세스 환경변수에 반영해
    httpx 및 google-genai SDK가 사내 프록시/NO_PROXY/CA 번들을 일관되게 따르도록 합니다.
    """
    env_pairs = {
        "HTTP_PROXY": settings.http_proxy,
        "HTTPS_PROXY": settings.https_proxy,
        "NO_PROXY": settings.no_proxy,
        "REQUESTS_CA_BUNDLE": settings.requests_ca_bundle,
        "SSL_CERT_FILE": settings.ssl_cert_file,
    }
    for key, val in env_pairs.items():
        if val and not os.environ.get(key):
            os.environ[key] = val


def build_ssl_verify(settings: AppSettings) -> ssl.SSLContext | bool:
    """
    SSL_VERIFY, REQUESTS_CA_BUNDLE, SSL_CERT_FILE 설정을 조합해
    httpx가 인식할 수 있는 ssl.SSLContext 또는 bool 값을 반환합니다.
    """
    if not settings.ssl_verify:
        return False

    ca_bundle = (
        settings.requests_ca_bundle
        or settings.ssl_cert_file
        or os.environ.get("REQUESTS_CA_BUNDLE")
        or os.environ.get("SSL_CERT_FILE")
    )
    if ca_bundle:
        ca_path = Path(ca_bundle)
        if not ca_path.exists():
            raise FileNotFoundError(
                f"설정된 사설 SSL 인증서(CA Bundle) 경로를 찾을 수 없습니다: {ca_path}"
            )
        return ssl.create_default_context(cafile=str(ca_path))

    return True


def create_http_client(
    settings: AppSettings,
    timeout: Optional[float] = None,
    headers: Optional[dict[str, str]] = None,
) -> httpx.Client:
    """사내 프록시(HTTP_PROXY/HTTPS_PROXY) 및 사설 인증서(REQUESTS_CA_BUNDLE)를 준수하는 httpx.Client"""
    apply_corporate_network_env(settings)
    verify = build_ssl_verify(settings)
    effective_timeout = timeout if timeout is not None else settings.http_timeout

    default_headers = {
        "User-Agent": "ClinicalFactChecker/0.1 (Internal MLR Verification CLI)",
    }
    if headers:
        default_headers.update(headers)

    return httpx.Client(
        verify=verify,
        trust_env=True,
        follow_redirects=True,
        timeout=httpx.Timeout(effective_timeout),
        headers=default_headers,
    )
