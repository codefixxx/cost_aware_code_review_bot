import argparse
import asyncio
import json
from pathlib import Path

from app.core.config import (
    ExecutionMode,
    Settings,
    load_models_config,
    load_pricing_config,
    load_routing_config,
)
from app.evaluation.importer import sample_hf_codereview_rows
from app.evaluation.manifest import load_manifest, validate_manifest
from app.evaluation.report import compute_evaluation_metrics, format_markdown_report
from app.evaluation.runner import ExperimentKind, load_fixtures_from_dir, run_evaluation
from app.integrations.llm.factory import build_llm_provider


def _cmd_validate(manifest_path: Path, base_dir: Path) -> int:
    manifest = load_manifest(manifest_path)
    errors = validate_manifest(manifest, base_dir=base_dir)
    if errors:
        for err in errors:
            print(f"ERROR: {err}")
        return 1
    print(f"OK: {len(manifest.cases)} cases validated in {manifest_path}")
    return 0


def _cmd_import_hf(
    input_jsonl: Path,
    output_dir: Path,
    manifest_out: Path,
    target_total: int,
    seed: int,
) -> int:
    rows = [
        json.loads(line)
        for line in input_jsonl.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    manifest = sample_hf_codereview_rows(
        rows,
        output_dir=output_dir,
        target_total=target_total,
        seed=seed,
    )
    manifest_out.parent.mkdir(parents=True, exist_ok=True)
    manifest_out.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    print(f"Imported {len(manifest.cases)} stratified cases to {manifest_out}")
    return 0


def _cmd_run(
    manifest_path: Path,
    base_dir: Path,
    experiment: ExperimentKind,
    mode: ExecutionMode,
    fixtures_dir: Path,
    delay_seconds: float,
    max_new_calls: int | None,
) -> int:
    settings = Settings(execution_mode=mode)
    models_cfg = load_models_config(settings.models_config_path)
    routing_cfg = load_routing_config(settings.routing_config_path)
    pricing_cfg = load_pricing_config(settings.pricing_config_path)
    fixtures = load_fixtures_from_dir(fixtures_dir) if mode == ExecutionMode.EVALUATION else None
    provider = build_llm_provider(settings, models_cfg, fixtures=fixtures)
    manifest = load_manifest(manifest_path)

    run_result = asyncio.run(
        run_evaluation(
            manifest=manifest,
            base_dir=base_dir,
            experiment=experiment,
            execution_mode=mode,
            provider=provider,
            models_cfg=models_cfg,
            routing_cfg=routing_cfg,
            pricing_cfg=pricing_cfg,
            delay_seconds=delay_seconds,
            max_new_calls=max_new_calls,
            fixtures_dir=fixtures_dir if mode == ExecutionMode.LIVE else None,
        )
    )
    metrics = compute_evaluation_metrics(run_result)
    print(format_markdown_report(metrics))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Cost-Aware Code Review Bot Evaluation CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate benchmark manifest and diff files")
    p_val.add_argument("--manifest", type=Path, default=Path("datasets/manifests/v1.json"))
    p_val.add_argument("--base-dir", type=Path, default=Path("datasets"))

    p_imp = sub.add_parser("import-hf", help="Stratified-sample from HF JSONL export")
    p_imp.add_argument("--input-jsonl", type=Path, required=True)
    p_imp.add_argument("--output-dir", type=Path, default=Path("datasets"))
    p_imp.add_argument("--manifest-out", type=Path, default=Path("datasets/manifests/hf-v1.json"))
    p_imp.add_argument("--target-total", type=int, default=80)
    p_imp.add_argument("--seed", type=int, default=42)

    p_run = sub.add_parser("run", help="Run an evaluation experiment")
    p_run.add_argument("--manifest", type=Path, default=Path("datasets/manifests/v1.json"))
    p_run.add_argument("--base-dir", type=Path, default=Path("datasets"))
    p_run.add_argument("--experiment", type=ExperimentKind, required=True)
    p_run.add_argument("--mode", type=ExecutionMode, default=ExecutionMode.TEST)
    p_run.add_argument("--fixtures-dir", type=Path, default=Path("datasets/fixtures"))
    p_run.add_argument("--delay-seconds", type=float, default=0.0)
    p_run.add_argument("--max-new-calls", type=int, default=None)

    args = parser.parse_args()
    if args.command == "validate":
        return _cmd_validate(args.manifest, args.base_dir)
    if args.command == "import-hf":
        return _cmd_import_hf(
            args.input_jsonl, args.output_dir, args.manifest_out, args.target_total, args.seed
        )
    return _cmd_run(
        args.manifest,
        args.base_dir,
        args.experiment,
        args.mode,
        args.fixtures_dir,
        args.delay_seconds,
        args.max_new_calls,
    )


if __name__ == "__main__":
    raise SystemExit(main())
