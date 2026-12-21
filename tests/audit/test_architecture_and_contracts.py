"""Independent architecture, dependency direction, and contract audit tests."""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import fields as dataclass_fields
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

from tests.fixtures.synthetic_market import generate_synthetic_market
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.schemas import DatasetName
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline
from twquant.data.validator import DataValidator
from twquant.domain import TAIPEI_TZ, Currency, MarketDataView
from twquant.interfaces import DataProvider

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "twquant"


def _collect_internal_import_graph() -> dict[str, set[str]]:
    graph: dict[str, set[str]] = defaultdict(set)
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        rel = py_file.relative_to(REPO_ROOT / "src").with_suffix("")
        mod_name = ".".join(rel.parts)
        if mod_name.endswith(".__init__"):
            mod_name = mod_name[: -len(".__init__")]
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "twquant" or alias.name.startswith("twquant."):
                        graph[mod_name].add(alias.name)
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and (node.module == "twquant" or node.module.startswith("twquant."))
            ):
                graph[mod_name].add(node.module)
    return graph


def test_no_circular_dependencies_in_twquant() -> None:
    graph = _collect_internal_import_graph()
    visited: set[str] = set()
    stack: list[str] = []
    cycles: list[list[str]] = []

    def dfs(node: str) -> None:
        visited.add(node)
        stack.append(node)
        for nxt in sorted(graph.get(node, ())):
            if nxt in stack:
                idx = stack.index(nxt)
                cycles.append([*stack[idx:], nxt])
            elif nxt not in visited:
                dfs(nxt)
        stack.pop()

    for mod in sorted(graph):
        if mod not in visited:
            dfs(mod)

    assert cycles == [], f"Circular imports detected: {cycles}"


def test_domain_objects_independent_of_providers_storage_and_io() -> None:
    domain_file = SRC_ROOT / "domain.py"
    tree = ast.parse(domain_file.read_text(encoding="utf-8"))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])

    forbidden = {"twquant", "duckdb", "pyarrow", "urllib", "requests", "yaml", "pydantic"}
    assert imported_roots.isdisjoint(forbidden), (
        f"domain.py must not depend on providers/storage/config: {imported_roots & forbidden}"
    )


def test_new_data_provider_can_be_plugged_without_modifying_downstream(tmp_path: Path) -> None:
    class _CustomVendorProvider:
        @property
        def name(self) -> str:
            return "custom_vendor"

        def fetch(
            self,
            dataset: str,
            start_date: date,
            end_date: date | None = None,
            symbols: Sequence[str] | None = None,
        ) -> pd.DataFrame:
            assert dataset == DatasetName.DAILY_PRICES.value
            return pd.DataFrame(
                [
                    {
                        "date": date(2024, 1, 2),
                        "symbol": "2330",
                        "open": 590.0,
                        "high": 595.0,
                        "low": 589.0,
                        "close": 593.0,
                        "volume": 25_000_000,
                        "turnover": 14_825_000_000.0,
                        "is_halted": False,
                        "currency": Currency.TWD.value,
                    }
                ]
            )

    provider = _CustomVendorProvider()
    assert isinstance(provider, DataProvider)

    cal = TaiwanTradingCalendar.from_trading_days((date(2024, 1, 2),))
    storage = ParquetDuckDBStorage(tmp_path / "data")
    pipeline = DataSyncPipeline(provider=provider, storage=storage, calendar=cal)
    sync_res = pipeline.sync_dataset(
        DatasetName.DAILY_PRICES,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 2),
    )
    assert sync_res.processed_written is True

    loader = PointInTimeDataLoader(storage=storage, calendar=cal, is_synthetic=True)
    view = loader.view(datetime(2024, 1, 2, 13, 30, tzinfo=TAIPEI_TZ))
    assert list(view.symbols()) == ["2330"]
    assert view.prices["close"].iloc[0] == pytest.approx(593.0)


def test_market_data_view_exposes_valuations_for_phase2_pe_pb_factors(tmp_path: Path) -> None:
    """Audit ISSUE-008: P2 PE/PB factors must read valuations via MarketDataView without DB I/O."""
    view_field_names = {f.name for f in dataclass_fields(MarketDataView)}
    assert "valuations" in view_field_names, (
        "MarketDataView lacks a 'valuations' field even though DatasetName.VALUATIONS is stored "
        "separately by FinMindProvider; Phase 2 PE/PB factors cannot read valuations via view()"
    )


def test_synthetic_fixture_security_master_conforms_to_canonical_schema() -> None:
    """Audit ISSUE-017: Synthetic fixture security_master must satisfy DATASET_SCHEMAS."""
    bundle = generate_synthetic_market(seed=42)
    issues, _ = DataValidator().validate_dataframe(
        DatasetName.SECURITY_MASTER,
        bundle.security_master,
    )
    error_msgs = [i.message for i in issues if i.severity.value == "ERROR"]
    assert error_msgs == [], f"synthetic_market.security_master fails validator: {error_msgs}"
