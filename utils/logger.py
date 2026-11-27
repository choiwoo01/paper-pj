from __future__ import annotations

import logging
import sys
from pathlib import Path


def setup_logger(log_dir: Path, run_id: str, level: int = logging.INFO) -> logging.Logger:
    """콘솔(stdout) 및 ./logs/ 파일에 UTF-8 구조화 로그를 기록하는 로거 생성"""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"{run_id}.log"

    logger_name = f"clinical_fact_checker.{run_id}"
    logger = logging.getLogger(logger_name)
    logger.setLevel(level)
    logger.propagate = False

    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)

    # Windows cp949 콘솔 환경에서도 UTF-8 이모지/기호/한글이 깨지지 않도록 stdout 스트림 보정
    stream = sys.stdout
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    console_handler = logging.StreamHandler(stream)
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger
