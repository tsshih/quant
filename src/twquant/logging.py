"""Standard library logging infrastructure with Asia/Taipei timestamps."""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import TextIO

from twquant.domain import TAIPEI_TZ

DEFAULT_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DEFAULT_DATE_FORMAT = "%Y-%m-%d %H:%M:%S%z"


@dataclass(frozen=True)
class LogConfig:
    """Immutable logging configuration."""

    level: str = "INFO"
    fmt: str = DEFAULT_LOG_FORMAT
    datefmt: str = DEFAULT_DATE_FORMAT
    propagate: bool = False


class TaipeiFormatter(logging.Formatter):
    """Log formatter emitting timestamps in Asia/Taipei timezone."""

    def formatTime(
        self,
        record: logging.LogRecord,
        datefmt: str | None = None,
    ) -> str:
        dt = datetime.fromtimestamp(record.created, tz=TAIPEI_TZ)
        if datefmt:
            return dt.strftime(datefmt)
        return dt.isoformat(timespec="seconds")


def configure_logging(
    config: LogConfig | None = None,
    *,
    stream: TextIO | None = None,
    logger_name: str = "twquant",
) -> logging.Logger:
    """Configure and return the specified logger without duplicate handlers."""
    cfg = config or LogConfig()
    level_value = logging.getLevelNamesMapping().get(cfg.level.upper())
    if level_value is None:
        raise ValueError(f"Unsupported logging level: {cfg.level!r}")

    logger = logging.getLogger(logger_name)
    logger.setLevel(level_value)
    logger.propagate = cfg.propagate

    # Replace existing StreamHandlers managed by TWQuant to avoid duplicate lines.
    for existing in list(logger.handlers):
        logger.removeHandler(existing)

    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setLevel(level_value)
    handler.setFormatter(TaipeiFormatter(fmt=cfg.fmt, datefmt=cfg.datefmt))
    logger.addHandler(handler)
    return logger


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the ``twquant`` namespace."""
    if not name or not name.strip():
        raise ValueError("Logger name must be a non-empty string")
    clean_name = name.strip()
    if clean_name == "twquant" or clean_name.startswith("twquant."):
        return logging.getLogger(clean_name)
    return logging.getLogger(f"twquant.{clean_name}")
