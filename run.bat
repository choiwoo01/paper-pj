@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1

set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%"

set "NEED_SETUP=0"
if not exist ".venv\Scripts\python.exe" (
    set "NEED_SETUP=1"
) else (
    .\.venv\Scripts\python.exe -c "import sys, google.genai, pymupdf, rapidfuzz, typer" >nul 2>&1
    if errorlevel 1 (
        echo [WARN] 기존 .venv가 다른 PC 경로를 참조하거나 손상되어 재생성합니다...
        rmdir /s /q ".venv"
        set "NEED_SETUP=1"
    )
)

if "%NEED_SETUP%"=="1" (
    echo [INFO] 현재 PC에 맞는 Python 가상환경(.venv)을 생성하고 패키지를 설치합니다...
    where py >nul 2>&1
    if not errorlevel 1 (
        py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
    if errorlevel 1 (
        echo [ERROR] Python 3.10 이상이 설치되어 있고 PATH에 등록되어 있는지 확인하세요.
        exit /b 1
    )
    .\.venv\Scripts\python.exe -m pip install --upgrade pip
    .\.venv\Scripts\pip.exe install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] 패키지 설치에 실패했습니다. 사내 프록시 또는 SSL 인증서 설정을 확인하세요.
        exit /b 1
    )
)

if not exist ".env" (
    echo [WARN] .env 파일이 없습니다. 'run.bat --setup'을 먼저 실행해 초기 폴더와 .env를 생성하세요.
)

set "PYTHONUTF8=1"
set "FIRST_ARG=%~1"
if not "%FIRST_ARG%"=="" (
    if not "%FIRST_ARG:~0,1%"=="-" (
        if exist "%FIRST_ARG%" (
            if not exist "%FIRST_ARG%\*" (
                .\.venv\Scripts\python.exe main.py --input %*
                exit /b %errorlevel%
            )
        )
    )
)
.\.venv\Scripts\python.exe main.py %*
exit /b %errorlevel%
