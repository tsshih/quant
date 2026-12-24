"""CLI entrypoint for EXP002A.5 Stage B Corporate Action Acquisition Pipeline.

Subcommands:
- ``dry-run``  : Generate manifest & report scope/estimates with ZERO network calls.
- ``start``    : Execute Stage B raw acquisition from scratch.
- ``resume``   : Safely resume interrupted acquisition reusing verified gzip cache.
- ``status``   : Report offline download progress & coverage counts.
- ``validate`` : Audit manifest, roles, 2026 guard, SHA-256 checksums, and secret redaction.

Authentication tokens are read ONLY from the environment variable specified by
``--finmind-token-env`` (default ``FINMIND_TOKEN``) and are never printed or persisted.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from experiments.exp002a_universe.stage_b_acquisition import (
    DEFAULT_OUTPUT_DIR,
    DEFAULT_STAGE_A_DIR,
    DEFAULT_STAGE_B_DIR,
    DEFAULT_UNION_CSV,
    StageBAcquisitionPipeline,
)


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--union-csv", type=Path, default=DEFAULT_UNION_CSV)
    parser.add_argument("--stage-a-dir", type=Path, default=DEFAULT_STAGE_A_DIR)
    parser.add_argument("--stage-b-dir", type=Path, default=DEFAULT_STAGE_B_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--finmind-token-env", type=str, default="FINMIND_TOKEN")
    parser.add_argument("--include-optional-settlement", action="store_true")
    parser.add_argument("--providers", type=str, default=None, help="Comma-separated filter")
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--backoff-base", type=float, default=1.0)


def _parse_providers(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    items = [p.strip().lower() for p in raw.split(",") if p.strip()]
    return items or None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="EXP002A.5 Stage B Corporate Action Acquisition Pipeline (dry-run ready)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_dry = sub.add_parser("dry-run", help="Build manifest & report estimates (0 HTTP calls)")
    _add_common_args(p_dry)

    p_start = sub.add_parser("start", help="Start Stage B acquisition from beginning")
    _add_common_args(p_start)
    p_start.add_argument("--max-requests", type=int, default=None)

    p_resume = sub.add_parser("resume", help="Resume Stage B acquisition reusing valid cache")
    _add_common_args(p_resume)
    p_resume.add_argument("--max-requests", type=int, default=None)

    p_status = sub.add_parser("status", help="Inspect offline progress & coverage summary")
    _add_common_args(p_status)

    p_val = sub.add_parser("validate", help="Audit manifest, SHA-256 integrity, and secret hygiene")
    _add_common_args(p_val)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    token = os.environ.get(args.finmind_token_env) or None
    providers = _parse_providers(args.providers)

    pipeline = StageBAcquisitionPipeline(
        stage_b_dir=args.stage_b_dir,
        union_csv=args.union_csv,
        stage_a_dir=args.stage_a_dir,
        output_dir=args.output_dir,
        finmind_token=token,
        include_optional_settlement=bool(args.include_optional_settlement),
        max_retries=args.max_retries,
        backoff_base_seconds=args.backoff_base,
    )

    result: dict[str, Any]
    exit_code = 0
    if args.command == "dry-run":
        result = pipeline.dry_run(providers_filter=providers, rebuild_manifest=True)
    elif args.command == "start":
        result = pipeline.run(
            resume=False, max_requests=args.max_requests, providers_filter=providers
        )
        if result["failed"] > 0 or result["interrupted"]:
            exit_code = 1
    elif args.command == "resume":
        result = pipeline.run(
            resume=True, max_requests=args.max_requests, providers_filter=providers
        )
        if result["failed"] > 0 or result["interrupted"]:
            exit_code = 1
    elif args.command == "status":
        result = pipeline.status()
    elif args.command == "validate":
        result = pipeline.validate()
        if not result["valid"]:
            exit_code = 1
    else:
        raise ValueError(f"Unsupported command: {args.command}")

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
