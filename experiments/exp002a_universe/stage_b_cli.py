"""CLI entrypoint for EXP002A.5 / EXP002A.6 Stage B Corporate Action Acquisition Pipeline.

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
import contextlib
import json
import logging
import os
import signal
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
    parser.add_argument("--request-ids", type=str, default=None, help="Comma-separated IDs")
    parser.add_argument("--symbols", type=str, default=None, help="Comma-separated symbols")
    parser.add_argument("--progress-every", type=int, default=25)
    parser.add_argument("--pid-file", type=Path, default=None)
    parser.add_argument("--log-file", type=Path, default=None)
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--backoff-base", type=float, default=1.0)


def _parse_csv_arg(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    items = [p.strip() for p in raw.split(",") if p.strip()]
    return items or None


def _parse_providers(raw: str | None) -> list[str] | None:
    items = _parse_csv_arg(raw)
    return [p.lower() for p in items] if items else None


def _configure_logging(log_file: Path | None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
        force=True,
    )


def _install_sigterm_handler() -> None:
    def _handle_sigterm(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt(f"Received signal {signum}")

    with contextlib.suppress(ValueError):
        signal.signal(signal.SIGTERM, _handle_sigterm)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="EXP002A.5/6 Stage B Corporate Action Acquisition Pipeline"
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
    p_val.add_argument(
        "--allow-incomplete",
        action="store_true",
        help=(
            "Exit 0 for incomplete dry-run/partial runs if manifest, cache, and payloads are valid"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in ("start", "resume"):
        _configure_logging(args.log_file)
        _install_sigterm_handler()

    token = os.environ.get(args.finmind_token_env) or None
    providers = _parse_providers(args.providers)
    request_ids = _parse_csv_arg(args.request_ids)
    symbols = _parse_csv_arg(args.symbols)

    if args.pid_file is not None and args.command in ("start", "resume"):
        args.pid_file.parent.mkdir(parents=True, exist_ok=True)
        args.pid_file.write_text(str(os.getpid()), encoding="utf-8")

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
    try:
        if args.command == "dry-run":
            result = pipeline.dry_run(providers_filter=providers, rebuild_manifest=True)
        elif args.command == "start":
            result = pipeline.run(
                resume=False,
                max_requests=args.max_requests,
                providers_filter=providers,
                request_ids=request_ids,
                symbols=symbols,
                progress_every=args.progress_every,
            )
            if result["failed"] > 0 or result["interrupted"]:
                exit_code = 1
        elif args.command == "resume":
            result = pipeline.run(
                resume=True,
                max_requests=args.max_requests,
                providers_filter=providers,
                request_ids=request_ids,
                symbols=symbols,
                progress_every=args.progress_every,
            )
            if result["failed"] > 0 or result["interrupted"]:
                exit_code = 1
        elif args.command == "status":
            result = pipeline.status()
        elif args.command == "validate":
            result = pipeline.validate(allow_incomplete=bool(args.allow_incomplete))
            ok = (
                (
                    result["manifest_valid"]
                    and result["cache_integrity_valid"]
                    and result["payload_valid"]
                )
                if args.allow_incomplete
                else result["valid"]
            )
            if not ok:
                exit_code = 1
        else:
            raise ValueError(f"Unsupported command: {args.command}")
    finally:
        if args.pid_file is not None and args.command in ("start", "resume"):
            args.pid_file.unlink(missing_ok=True)

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
