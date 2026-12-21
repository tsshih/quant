"""Root pytest configuration exposing deterministic offline fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.fixtures.synthetic_market import (
    SyntheticMarketBundle,
    build_synthetic_config,
    generate_synthetic_market,
)
from twquant.config import AppConfig

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "configs" / "default.yaml"


@pytest.fixture(scope="session")
def default_config_path() -> Path:
    """Path to the repository's default YAML configuration."""
    return DEFAULT_CONFIG_PATH


@pytest.fixture(scope="session")
def synthetic_market() -> SyntheticMarketBundle:
    """Deterministic synthetic Taiwan market dataset (fixed seed=42)."""
    return generate_synthetic_market(seed=42)


@pytest.fixture(scope="session")
def synthetic_config() -> AppConfig:
    """Short-window AppConfig explicitly tagged synthetic=True."""
    return build_synthetic_config(seed=42)
