"""Unified CLI for Yoto Player automation scripts."""

from __future__ import annotations

import argparse

from yoto.auth_cli import build_auth_parser, handle_auth_command
from yoto.logging_config import configure_logging
from yoto.rss_cli import build_rss_parser, handle_rss_command


def main(argv: list[str] | None = None) -> int:
  """Dispatch `yoto` subcommands."""
  parser = argparse.ArgumentParser(prog="yoto", description="Scripts and automations for Yoto Player")
  parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose debug logging")
  subparsers = parser.add_subparsers(dest="command", required=True)

  build_auth_parser(subparsers)
  build_rss_parser(subparsers)

  args = parser.parse_args(argv)
  configure_logging(verbose=args.verbose)
  if args.command == "auth":
    return handle_auth_command(args)
  if args.command == "rss-sync":
    return handle_rss_command(args)
  return 1


if __name__ == "__main__":
  raise SystemExit(main())
