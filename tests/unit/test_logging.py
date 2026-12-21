"""Unit tests for TWQuant logging infrastructure."""

from __future__ import annotations

import io
import logging

import pytest

from twquant.logging import LogConfig, configure_logging, get_logger


def test_configure_logging_formats_taipei_timezone_and_avoids_duplicates() -> None:
    buffer = io.StringIO()
    logger_name = "twquant.test_logging_isolated"
    cfg = LogConfig(level="DEBUG", propagate=False)

    logger = configure_logging(cfg, stream=buffer, logger_name=logger_name)
    # Re-configuring must replace handler instead of duplicating lines
    logger = configure_logging(cfg, stream=buffer, logger_name=logger_name)
    assert len(logger.handlers) == 1

    logger.info("synthetic check")
    output = buffer.getvalue()
    assert "+0800" in output
    assert "INFO" in output
    assert "synthetic check" in output
    assert len(output.strip().splitlines()) == 1

    # Clean up test logger handlers
    logger.handlers.clear()


def test_configure_logging_rejects_unknown_level() -> None:
    with pytest.raises(ValueError, match="Unsupported logging level"):
        configure_logging(LogConfig(level="NOT_A_LEVEL"), logger_name="twquant.test_bad")


def test_get_logger_namespaces_under_twquant() -> None:
    child = get_logger("config")
    assert isinstance(child, logging.Logger)
    assert child.name == "twquant.config"

    already_prefixed = get_logger("twquant.domain")
    assert already_prefixed.name == "twquant.domain"

    with pytest.raises(ValueError, match="non-empty"):
        get_logger("   ")
