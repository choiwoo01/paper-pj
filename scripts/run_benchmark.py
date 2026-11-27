from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from evals.benchmark_suite import run_benchmark

app = typer.Typer(add_completion=False, help="다질환·다포맷 팩트체크 정량 벤치마크 실행기")
console = Console()


@app.command()
def main(
    output_md: Optional[Path] = typer.Option(
        None,
        "--output-md",
        help="측정 결과를 마크다운 파일로 저장할 경로 (선택)",
    ),
) -> None:
    metrics = run_benchmark()

    table = Table(title="임상시험 팩트체크 정량 벤치마크 결과 (다질환·다포맷)")
    table.add_column("평가 지표", style="cyan")
    table.add_column("측정 결과", justify="right", style="bold green")

    table.add_row("평가 주장 수 (종양/심혈관/내분비·면역)", f"{metrics.total_claims}건")
    table.add_row("결함 검출률 (Recall)", f"{metrics.recall * 100:.1f}% ({metrics.true_positives}/{metrics.true_positives + metrics.false_negatives})")
    table.add_row("결함 정밀도 (Precision)", f"{metrics.precision * 100:.1f}%")
    table.add_row("정상 주장 오탐률 (False Positive Rate)", f"{metrics.false_positive_rate * 100:.1f}% ({metrics.false_positives}/{metrics.false_positives + metrics.true_negatives})")
    table.add_row("5단계 등급 정확 일치율", f"{metrics.exact_match_rate * 100:.1f}% ({metrics.exact_verdict_matches}/{metrics.total_claims})")
    table.add_row(
        "적대적 수치·부등호 환각 차단율",
        f"{metrics.numeric_hallucination_block_rate * 100:.1f}% ({metrics.adversarial_blocked}/{metrics.adversarial_total_block_cases})",
    )
    table.add_row(
        "표기 변형(대시·콤마·줄바꿈) 허용률",
        f"{metrics.formatting_tolerance_rate * 100:.1f}% ({metrics.adversarial_allowed}/{metrics.adversarial_total_allow_cases})",
    )
    table.add_row("2단 논문 PDF 표 추출", "PASS" if metrics.two_col_table_extracted_ok else "FAIL")
    table.add_row("반복 주장 병합", "PASS" if metrics.duplicate_claims_merged_ok else "FAIL")
    table.add_row("MLR 검토용 CSV 요약 생성", "PASS" if metrics.csv_export_ok else "FAIL")

    console.print(table)
    if metrics.misclassified_details:
        console.print("[bold red]오류/미분류 상세:[/bold red]")
        for item in metrics.misclassified_details:
            console.print(f"  - {item}")

    if output_md is not None:
        md_lines = [
            "# 정량 벤치마크 측정 결과",
            "",
            "| 평가 지표 | 결과 |",
            "| :--- | :---: |",
            f"| 평가 주장 수 | {metrics.total_claims}건 |",
            f"| 결함 검출률 (Recall) | {metrics.recall * 100:.1f}% |",
            f"| 결함 정밀도 (Precision) | {metrics.precision * 100:.1f}% |",
            f"| 정상 주장 오탐률 (FPR) | {metrics.false_positive_rate * 100:.1f}% |",
            f"| 5단계 등급 정확 일치율 | {metrics.exact_match_rate * 100:.1f}% |",
            f"| 적대적 수치·부등호 환각 차단율 | {metrics.numeric_hallucination_block_rate * 100:.1f}% ({metrics.adversarial_blocked}/{metrics.adversarial_total_block_cases}) |",
            f"| 정상 표기 변형 허용률 | {metrics.formatting_tolerance_rate * 100:.1f}% ({metrics.adversarial_allowed}/{metrics.adversarial_total_allow_cases}) |",
            f"| 2단 논문 PDF 통계 표 추출 | {'PASS' if metrics.two_col_table_extracted_ok else 'FAIL'} |",
            f"| 반복 주장 자동 병합 | {'PASS' if metrics.duplicate_claims_merged_ok else 'FAIL'} |",
        ]
        output_md.parent.mkdir(parents=True, exist_ok=True)
        output_md.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        console.print(f"마크다운 결과 저장: {output_md}")


if __name__ == "__main__":
    app()
