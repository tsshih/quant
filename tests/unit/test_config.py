"""Unit tests for strict Pydantic configuration models and YAML loader."""

from __future__ import annotations

import copy
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from twquant.config import AppConfig, ConfigError, load_config


def _load_default_dict(default_config_path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(default_config_path.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return copy.deepcopy(raw)


def test_load_default_yaml_config(default_config_path: Path) -> None:
    cfg = load_config(default_config_path)

    assert isinstance(cfg, AppConfig)
    assert cfg.experiment.name == "multifactor_v1"
    assert cfg.experiment.seed == 42
    assert cfg.experiment.synthetic is False
    assert cfg.data.provider == "finmind"
    assert cfg.data.storage == "parquet"
    assert cfg.data.path == Path("./data")
    assert cfg.backtest.start_date == date(2015, 1, 1)
    assert cfg.backtest.end_date is None
    assert cfg.backtest.initial_capital == 1_000_000.0
    assert cfg.backtest.benchmark == "0050"
    assert cfg.backtest.rebalance == "weekly"
    assert cfg.universe.markets == ("TWSE", "TPEX")
    assert cfg.universe.min_listing_days == 252
    assert cfg.universe.turnover_window == 20
    assert len(cfg.factors.items) == 4
    assert cfg.factors.items[0].id == "mom_60"
    assert cfg.factors.items[0].window == 60
    assert cfg.factors.items[1].window is None
    assert cfg.strategy.top_k == 10
    assert cfg.strategy.exit_rank == 15
    assert cfg.portfolio.max_positions == 10
    assert cfg.execution.price == "next_open"
    assert cfg.execution.lot_size == 1000
    assert cfg.execution.odd_lot.enabled is False
    assert cfg.analysis.forward_periods == (1, 5, 10, 20, 60)

    # Deterministic hash across reloads
    cfg_again = load_config(default_config_path)
    assert cfg.config_hash() == cfg_again.config_hash()


def test_load_config_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "does_not_exist.yaml")


def test_load_config_invalid_yaml_raises_config_error(tmp_path: Path) -> None:
    bad_yaml = tmp_path / "broken.yaml"
    bad_yaml.write_text("experiment: [unterminated", encoding="utf-8")
    with pytest.raises(ConfigError, match="Invalid YAML syntax"):
        load_config(bad_yaml)


def test_load_config_non_mapping_root_raises_config_error(tmp_path: Path) -> None:
    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- item1\n- item2\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="YAML mapping"):
        load_config(list_yaml)


@pytest.mark.parametrize(
    ("section", "extra_key"),
    [
        (None, "unknown_root_key"),
        ("experiment", "extra_field"),
        ("data", "token_secret"),
        ("backtest", "slippage_override"),
        ("universe", "min_market_cap"),
        ("factors", "unknown_norm"),
        ("strategy", "rebalance_days"),
        ("portfolio", "target_beta"),
        ("execution", "allow_short"),
        ("analysis", "bootstrap_runs"),
    ],
)
def test_reject_unknown_fields_at_every_layer(
    default_config_path: Path,
    section: str | None,
    extra_key: str,
) -> None:
    raw = _load_default_dict(default_config_path)
    if section is None:
        raw[extra_key] = 123
    else:
        raw[section][extra_key] = 123

    with pytest.raises(ValidationError) as exc_info:
        AppConfig.model_validate(raw)

    assert extra_key in str(exc_info.value)


def test_reject_unknown_field_in_factor_item(default_config_path: Path) -> None:
    raw = _load_default_dict(default_config_path)
    raw["factors"]["items"][0]["extra_param"] = True

    with pytest.raises(ValidationError) as exc_info:
        AppConfig.model_validate(raw)

    assert "extra_param" in str(exc_info.value)


def test_reject_invalid_date_order(default_config_path: Path) -> None:
    raw = _load_default_dict(default_config_path)
    raw["backtest"]["start_date"] = "2020-06-01"
    raw["backtest"]["end_date"] = "2020-05-31"

    with pytest.raises(ValidationError) as exc_info:
        AppConfig.model_validate(raw)

    msg = str(exc_info.value)
    assert "end_date" in msg
    assert "start_date" in msg


def test_reject_non_positive_capital_and_windows(default_config_path: Path) -> None:
    raw_cap = _load_default_dict(default_config_path)
    raw_cap["backtest"]["initial_capital"] = 0
    with pytest.raises(ValidationError, match="initial_capital"):
        AppConfig.model_validate(raw_cap)

    raw_win = _load_default_dict(default_config_path)
    raw_win["universe"]["turnover_window"] = 0
    with pytest.raises(ValidationError, match="turnover_window"):
        AppConfig.model_validate(raw_win)

    raw_fwin = _load_default_dict(default_config_path)
    raw_fwin["factors"]["items"][0]["window"] = -5
    with pytest.raises(ValidationError, match="window"):
        AppConfig.model_validate(raw_fwin)

    raw_fwd = _load_default_dict(default_config_path)
    raw_fwd["analysis"]["forward_periods"] = [1, 0, 5]
    with pytest.raises(ValidationError, match="forward_periods"):
        AppConfig.model_validate(raw_fwd)


def test_reject_out_of_range_fees_and_exposure(default_config_path: Path) -> None:
    cases = [
        ("execution", "commission_rate", -0.001),
        ("execution", "commission_rate", 1.0),
        ("execution", "commission_discount", 1.5),
        ("execution", "sell_tax", -0.01),
        ("execution", "slippage", 1.0),
        ("execution", "min_commission", -1.0),
        ("portfolio", "max_position_weight", 0.0),
        ("portfolio", "max_position_weight", 1.2),
        ("portfolio", "max_industry_weight", 0.0),
        ("portfolio", "cash_reserve", 1.0),
        ("portfolio", "leverage", 1.5),
        ("portfolio", "leverage", 0.0),
    ]
    for section, field_name, bad_value in cases:
        raw = _load_default_dict(default_config_path)
        raw[section][field_name] = bad_value
        with pytest.raises(ValidationError, match=field_name):
            AppConfig.model_validate(raw)


def test_reject_non_finite_or_negative_or_unnormalized_weights(
    default_config_path: Path,
) -> None:
    # Weights do not sum to 1 (must NOT be silently normalized)
    raw_sum = _load_default_dict(default_config_path)
    raw_sum["factors"]["items"][0]["weight"] = 0.5
    with pytest.raises(ValidationError, match="weight"):
        AppConfig.model_validate(raw_sum)

    # Negative weight
    raw_neg = _load_default_dict(default_config_path)
    raw_neg["factors"]["items"][0]["weight"] = -0.1
    raw_neg["factors"]["items"][1]["weight"] = 0.7
    with pytest.raises(ValidationError, match="weight"):
        AppConfig.model_validate(raw_neg)

    # NaN / Inf weight
    raw_nan = _load_default_dict(default_config_path)
    raw_nan["factors"]["items"][0]["weight"] = float("nan")
    with pytest.raises(ValidationError, match="weight"):
        AppConfig.model_validate(raw_nan)


def test_reject_duplicate_factor_ids(default_config_path: Path) -> None:
    raw = _load_default_dict(default_config_path)
    raw["factors"]["items"][1]["id"] = "mom_60"

    with pytest.raises(ValidationError) as exc_info:
        AppConfig.model_validate(raw)

    assert "mom_60" in str(exc_info.value)


def test_reject_exit_rank_less_than_top_k(default_config_path: Path) -> None:
    raw = _load_default_dict(default_config_path)
    raw["strategy"]["top_k"] = 10
    raw["strategy"]["exit_rank"] = 9

    with pytest.raises(ValidationError) as exc_info:
        AppConfig.model_validate(raw)

    msg = str(exc_info.value)
    assert "exit_rank" in msg
    assert "top_k" in msg


def test_reject_top_k_exceeding_max_positions(default_config_path: Path) -> None:
    raw = _load_default_dict(default_config_path)
    raw["strategy"]["top_k"] = 10
    raw["portfolio"]["max_positions"] = 8

    with pytest.raises(ValidationError) as exc_info:
        AppConfig.model_validate(raw)

    msg = str(exc_info.value)
    assert "top_k" in msg
    assert "max_positions" in msg


def test_reject_same_close_execution_price(default_config_path: Path) -> None:
    raw = _load_default_dict(default_config_path)
    raw["execution"]["price"] = "close"

    with pytest.raises(ValidationError, match="price"):
        AppConfig.model_validate(raw)


def test_reject_boolean_for_numeric_fields(default_config_path: Path) -> None:
    raw = _load_default_dict(default_config_path)
    raw["backtest"]["initial_capital"] = True

    with pytest.raises(ValidationError, match="initial_capital"):
        AppConfig.model_validate(raw)


def test_config_is_frozen_immutable(default_config_path: Path) -> None:
    cfg = load_config(default_config_path)
    with pytest.raises(ValidationError):
        cfg.strategy.top_k = 20  # type: ignore[misc]


def test_winsorize_valid_and_invalid_configurations(default_config_path: Path) -> None:
    raw_float = _load_default_dict(default_config_path)
    raw_float["factors"]["winsorize"] = 0.01
    cfg_float = AppConfig.model_validate(raw_float)
    assert cfg_float.factors.winsorize == 0.01

    raw_bad_float = _load_default_dict(default_config_path)
    raw_bad_float["factors"]["winsorize"] = 0.5
    with pytest.raises(ValidationError, match="winsorize"):
        AppConfig.model_validate(raw_bad_float)

    raw_struct = _load_default_dict(default_config_path)
    raw_struct["factors"]["winsorize"] = {"method": "quantile", "lower": 0.02, "upper": 0.98}
    cfg_struct = AppConfig.model_validate(raw_struct)
    assert cfg_struct.factors.winsorize is not None

    raw_bad_struct = _load_default_dict(default_config_path)
    raw_bad_struct["factors"]["winsorize"] = {"method": "quantile", "lower": 0.9, "upper": 0.1}
    with pytest.raises(ValidationError, match="winsorize"):
        AppConfig.model_validate(raw_bad_struct)
