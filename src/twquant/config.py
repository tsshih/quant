"""Strict Pydantic v2 configuration models and YAML loader for TWQuant."""

from __future__ import annotations

import hashlib
import math
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
    model_validator,
)

WEIGHT_SUM_TOLERANCE: float = 1e-6


class ConfigError(ValueError):
    """Raised when a configuration file cannot be parsed into a valid mapping."""


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("boolean value is not allowed for a numeric field")
    return value


def _validate_date_input(value: Any) -> Any:
    if isinstance(value, bool | int | float | datetime):
        raise ValueError("date field must be an ISO YYYY-MM-DD string or datetime.date")
    return value


def _validate_non_empty_str(value: Any) -> Any:
    if not isinstance(value, str):
        raise ValueError("value must be a string")
    stripped = value.strip()
    if not stripped:
        raise ValueError("string value must not be empty")
    return stripped


FiniteFloat = Annotated[float, BeforeValidator(_reject_bool)]
StrictDate = Annotated[date, BeforeValidator(_validate_date_input)]
NonEmptyStr = Annotated[str, BeforeValidator(_validate_non_empty_str)]


class StrictConfigModel(BaseModel):
    """Base configuration model rejecting unknown fields, NaN/Inf, and mutation."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        allow_inf_nan=False,
        validate_default=True,
    )


class ExperimentConfig(StrictConfigModel):
    """Experiment identification and determinism configuration."""

    name: NonEmptyStr
    seed: StrictInt = Field(ge=0)
    synthetic: bool = False


class DataConfig(StrictConfigModel):
    """Data provider and local storage settings."""

    provider: NonEmptyStr
    storage: Literal["parquet", "duckdb", "memory"]
    path: Path

    @field_validator("path", mode="before")
    @classmethod
    def _validate_path(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            raise ValueError("data.path must not be empty")
        return value


class BacktestConfig(StrictConfigModel):
    """Backtest date range, capital, benchmark, and rebalance cadence."""

    start_date: StrictDate
    end_date: StrictDate | None = None
    initial_capital: FiniteFloat = Field(gt=0.0)
    benchmark: NonEmptyStr
    rebalance: Literal["daily", "weekly", "monthly"]

    @model_validator(mode="after")
    def _check_date_order(self) -> BacktestConfig:
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError(
                f"backtest.end_date ({self.end_date}) must be on or after "
                f"backtest.start_date ({self.start_date})"
            )
        return self


class UniverseConfig(StrictConfigModel):
    """Investable equity universe screening criteria."""

    markets: tuple[Literal["TWSE", "TPEX"], ...] = Field(min_length=1)
    min_listing_days: StrictInt = Field(ge=0)
    min_price: FiniteFloat = Field(ge=0.0)
    min_avg_turnover: FiniteFloat = Field(ge=0.0)
    turnover_window: StrictInt = Field(gt=0)

    @field_validator("markets")
    @classmethod
    def _check_unique_markets(
        cls,
        value: tuple[Literal["TWSE", "TPEX"], ...],
    ) -> tuple[Literal["TWSE", "TPEX"], ...]:
        if len(set(value)) != len(value):
            raise ValueError("universe.markets must not contain duplicate entries")
        return value


class WinsorizeConfig(StrictConfigModel):
    """Explicit cross-sectional winsorization parameters."""

    method: Literal["quantile", "mad"] = "quantile"
    lower: FiniteFloat = 0.01
    upper: FiniteFloat = 0.99

    @model_validator(mode="after")
    def _check_bounds(self) -> WinsorizeConfig:
        if self.method == "quantile":
            if not (0.0 < self.lower < self.upper < 1.0):
                raise ValueError(
                    "factors.winsorize quantile bounds must satisfy 0 < lower < upper < 1"
                )
        elif self.lower <= 0.0 or self.upper <= 0.0:
            raise ValueError("factors.winsorize mad bounds must be strictly positive")
        return self


class FactorItemConfig(StrictConfigModel):
    """Single factor specification inside the multi-factor engine."""

    id: NonEmptyStr
    name: NonEmptyStr
    window: StrictInt | None = Field(default=None, gt=0)
    weight: FiniteFloat = Field(ge=0.0)
    higher_is_better: bool | None = None


class FactorsConfig(StrictConfigModel):
    """Cross-sectional factor preprocessing and weighting configuration."""

    normalization: Literal["percentile_rank", "zscore", "none"]
    missing_policy: Literal["exclude", "median", "zero"]
    winsorize: WinsorizeConfig | FiniteFloat | None = None
    items: tuple[FactorItemConfig, ...] = Field(min_length=1)

    @field_validator("winsorize")
    @classmethod
    def _check_winsorize_float(
        cls,
        value: WinsorizeConfig | float | None,
    ) -> WinsorizeConfig | float | None:
        if isinstance(value, float) and not (0.0 < value < 0.5):
            raise ValueError(
                "factors.winsorize as a symmetric quantile float must satisfy 0 < value < 0.5"
            )
        return value

    @model_validator(mode="after")
    def _check_items(self) -> FactorsConfig:
        seen: set[str] = set()
        duplicates: list[str] = []
        for item in self.items:
            if item.id in seen:
                duplicates.append(item.id)
            seen.add(item.id)
        if duplicates:
            dup_str = ", ".join(sorted(set(duplicates)))
            raise ValueError(f"factors.items contains duplicate factor id(s): {dup_str}")

        total_weight = sum(item.weight for item in self.items)
        if not math.isfinite(total_weight) or not math.isclose(
            total_weight, 1.0, rel_tol=0.0, abs_tol=WEIGHT_SUM_TOLERANCE
        ):
            raise ValueError(
                f"factors.items weights must sum to 1.0 (got {total_weight:.8f}; "
                "weights are not normalized automatically)"
            )
        return self


class StrategyConfig(StrictConfigModel):
    """Cross-sectional ranking selection strategy parameters."""

    type: NonEmptyStr
    top_k: StrictInt = Field(gt=0)
    exit_rank: StrictInt = Field(gt=0)

    @model_validator(mode="after")
    def _check_rank_bounds(self) -> StrategyConfig:
        if self.exit_rank < self.top_k:
            raise ValueError(
                f"strategy.exit_rank ({self.exit_rank}) must be >= strategy.top_k ({self.top_k})"
            )
        return self


class PortfolioConfig(StrictConfigModel):
    """Portfolio weighting and risk exposure constraints."""

    weighting: Literal["equal", "score_weighted", "inverse_volatility"]
    max_positions: StrictInt = Field(gt=0)
    max_position_weight: FiniteFloat = Field(gt=0.0, le=1.0)
    max_industry_weight: FiniteFloat = Field(gt=0.0, le=1.0)
    cash_reserve: FiniteFloat = Field(ge=0.0, lt=1.0)
    leverage: FiniteFloat = Field(gt=0.0, le=1.0)


class OddLotConfig(StrictConfigModel):
    """Separate execution assumptions for Taiwan odd-lot trading (< 1 board lot)."""

    enabled: bool = False
    price_proxy: Literal["next_open", "close"] = "next_open"
    min_commission: FiniteFloat = Field(default=1.0, ge=0.0)
    slippage: FiniteFloat | None = Field(default=None, ge=0.0, lt=1.0)


class ExecutionConfig(StrictConfigModel):
    """Execution pricing, board-lot sizing, fees, taxes, and slippage."""

    price: Literal["next_open"]
    lot_size: StrictInt = Field(gt=0)
    commission_rate: FiniteFloat = Field(ge=0.0, lt=1.0)
    commission_discount: FiniteFloat = Field(ge=0.0, le=1.0)
    min_commission: FiniteFloat = Field(ge=0.0)
    sell_tax: FiniteFloat = Field(ge=0.0, lt=1.0)
    slippage: FiniteFloat = Field(ge=0.0, lt=1.0)
    odd_lot: OddLotConfig = Field(default_factory=OddLotConfig)


class AnalysisConfig(StrictConfigModel):
    """Factor analysis and performance evaluation parameters."""

    forward_periods: tuple[StrictInt, ...] = Field(min_length=1)
    quantiles: StrictInt = Field(ge=2)
    annualization_days: StrictInt = Field(gt=0)
    risk_free_rate: FiniteFloat = Field(ge=-1.0, le=1.0)

    @field_validator("forward_periods")
    @classmethod
    def _check_forward_periods(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if any(period <= 0 for period in value):
            raise ValueError("analysis.forward_periods must contain strictly positive integers")
        if len(set(value)) != len(value):
            raise ValueError("analysis.forward_periods must not contain duplicate horizons")
        return value


class AppConfig(StrictConfigModel):
    """Root application configuration combining all TWQuant subsystems."""

    experiment: ExperimentConfig
    data: DataConfig
    backtest: BacktestConfig
    universe: UniverseConfig
    factors: FactorsConfig
    strategy: StrategyConfig
    portfolio: PortfolioConfig
    execution: ExecutionConfig
    analysis: AnalysisConfig

    @model_validator(mode="after")
    def _check_cross_section_invariants(self) -> AppConfig:
        if self.strategy.top_k > self.portfolio.max_positions:
            raise ValueError(
                f"strategy.top_k ({self.strategy.top_k}) must be <= "
                f"portfolio.max_positions ({self.portfolio.max_positions})"
            )
        return self

    def config_hash(self) -> str:
        """Return a deterministic SHA-256 hex digest of the validated configuration."""
        canonical_json = self.model_dump_json()
        return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def load_config(path: str | Path) -> AppConfig:
    """Load and validate a TWQuant YAML configuration file using yaml.safe_load.

    Raises:
        FileNotFoundError: If ``path`` does not exist.
        ConfigError: If YAML syntax is invalid or the root node is not a mapping.
        pydantic.ValidationError: If any field fails schema or domain validation.
    """
    config_path = Path(path)
    if not config_path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {config_path}")

    raw_text = config_path.read_text(encoding="utf-8")
    try:
        parsed = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML syntax in {config_path}: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ConfigError(
            f"Configuration root in {config_path} must be a YAML mapping, "
            f"got {type(parsed).__name__}"
        )

    return AppConfig.model_validate(parsed)
