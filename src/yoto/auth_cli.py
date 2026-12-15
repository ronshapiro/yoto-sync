"""CLI entrypoint for Yoto Keychain authentication."""

from __future__ import annotations

import argparse
import os
import sys

from yoto.auth import (
  DEFAULT_REDIRECT_PORT,
  get_valid_access_token,
  login_with_browser,
  login_with_device_code,
)
from yoto.keychain import KEYCHAIN_SERVICE, OAUTH_ACCOUNT, delete_secret, load_token_bundle
from yoto.logging_config import configure_logging


def build_auth_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser] | None = None) -> argparse.ArgumentParser:
  """Create the argument parser for `yoto auth` or standalone `yoto-auth`."""
  if subparsers is not None:
    parser = subparsers.add_parser("auth", help="Manage Yoto OAuth credentials in macOS Keychain")
  else:
    parser = argparse.ArgumentParser(prog="yoto-auth", description="Manage Yoto OAuth credentials in macOS Keychain")

  auth_subparsers = parser.add_subparsers(dest="auth_command", required=True)

  login_parser = auth_subparsers.add_parser("login", help="Sign in to Yoto and save tokens in Keychain")
  login_parser.add_argument(
    "--client-id",
    default=os.environ.get("YOTO_CLIENT_ID"),
    help="Yoto Developer client ID (or set YOTO_CLIENT_ID, or reuse stored client_id)",
  )
  login_parser.add_argument(
    "--device-code",
    action="store_true",
    help="Use OAuth Device Code flow instead of local browser callback",
  )
  login_parser.add_argument(
    "--port",
    type=int,
    default=DEFAULT_REDIRECT_PORT,
    help=f"Local callback port for browser PKCE flow (default: {DEFAULT_REDIRECT_PORT})",
  )
  login_parser.add_argument(
    "--no-open",
    action="store_true",
    help="Print the authorization URL instead of opening the browser automatically",
  )

  auth_subparsers.add_parser("status", help="Check Keychain token status and test refresh")
  auth_subparsers.add_parser("logout", help="Remove stored Yoto credentials from Keychain")
  return parser


def handle_auth_command(args: argparse.Namespace) -> int:
  """Execute the selected auth subcommand."""
  if args.auth_command == "login":
    client_id = args.client_id
    if not client_id:
      existing = load_token_bundle()
      if existing and existing.get("client_id"):
        client_id = str(existing["client_id"])
    if not client_id:
      client_id = input("Yoto Developer Client ID (from https://dashboard.yoto.dev): ").strip()
    if not client_id:
      print("Error: a Yoto Developer client ID is required.", file=sys.stderr)
      return 1

    if args.device_code:
      login_with_device_code(client_id=client_id)
    else:
      login_with_browser(
        client_id=client_id,
        port=args.port,
        open_browser=not args.no_open,
      )
    print(f"Saved Yoto OAuth tokens to macOS Keychain ({KEYCHAIN_SERVICE}/{OAUTH_ACCOUNT}).")
    return 0

  if args.auth_command == "status":
    bundle = load_token_bundle()
    if not bundle:
      print("Not logged in (no Yoto credentials in Keychain).")
      return 1
    get_valid_access_token()
    print(f"Authenticated (client_id={bundle.get('client_id')}, stored in {KEYCHAIN_SERVICE}/{OAUTH_ACCOUNT}).")
    return 0

  if args.auth_command == "logout":
    removed = delete_secret(OAUTH_ACCOUNT)
    if removed:
      print(f"Removed {KEYCHAIN_SERVICE}/{OAUTH_ACCOUNT} from Keychain.")
    else:
      print("No stored Yoto credentials found in Keychain.")
    return 0

  return 1


def main(argv: list[str] | None = None) -> int:
  """Standalone entrypoint for `yoto-auth`."""
  parser = build_auth_parser()
  parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose debug logging")
  args = parser.parse_args(argv)
  configure_logging(verbose=args.verbose)
  return handle_auth_command(args)


if __name__ == "__main__":
  raise SystemExit(main())
