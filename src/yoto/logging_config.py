"""Logging configuration for Yoto CLI and scheduled scripts."""

from __future__ import annotations

import logging
import sys


def configure_logging(verbose: bool = False) -> None:
  """Configure timestamped console logging for interactive and scheduled runs."""
  level = logging.DEBUG if verbose else logging.INFO
  logging.basicConfig(
    level=level,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stdout,
    force=True,
  )
  # Keep third-party HTTP client logs quiet unless verbose debugging is enabled.
  if not verbose:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
