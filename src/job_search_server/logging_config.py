"""Logging setup that routes all output strictly to `sys.stderr`.

MCP servers communicating over `stdio` must reserve `sys.stdout` exclusively
for JSON-RPC protocol frames.
"""

import logging
import sys

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# Third-party loggers that are noisy at INFO level during normal operation.
_NOISY_LOGGERS = ("httpx", "httpcore", "aiosqlite")

_LOG_LEVELS: dict[str, int] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Configure root logging to write exclusively to `sys.stderr`.

    Uses `force=True` so repeated calls or earlier library imports cannot
    attach duplicate or stdout-bound handlers.
    """
    normalized = level.strip().upper()
    numeric_level = _LOG_LEVELS.get(normalized)
    if numeric_level is None:
        raise ValueError(f"Unsupported log level: {level!r}")

    logging.basicConfig(
        level=numeric_level,
        format=LOG_FORMAT,
        datefmt=LOG_DATE_FORMAT,
        stream=sys.stderr,
        force=True,
    )

    if numeric_level > logging.DEBUG:
        for logger_name in _NOISY_LOGGERS:
            logging.getLogger(logger_name).setLevel(logging.WARNING)

    return logging.getLogger("job_search_server")
