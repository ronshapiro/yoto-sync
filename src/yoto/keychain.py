"""macOS Keychain helpers for storing and retrieving Yoto credentials."""

from __future__ import annotations

import json
import subprocess
from typing import Any

KEYCHAIN_SERVICE = "yoto-api"
OAUTH_ACCOUNT = "oauth_tokens"


class KeychainError(RuntimeError):
  """Raised when reading or writing to the macOS Keychain fails."""


def save_secret(account: str, value: str, service: str = KEYCHAIN_SERVICE) -> None:
  """Store or update a generic password entry in the macOS Keychain."""
  result = subprocess.run(
    [
      "security",
      "add-generic-password",
      "-U",
      "-a",
      account,
      "-s",
      service,
      "-w",
      value,
    ],
    capture_output=True,
    text=True,
    check=False,
  )
  if result.returncode != 0:
    message = result.stderr.strip() or f"security exited with {result.returncode}"
    raise KeychainError(f"Failed to save Keychain item ({service}/{account}): {message}")


def load_secret(account: str, service: str = KEYCHAIN_SERVICE) -> str | None:
  """Load a generic password entry from the macOS Keychain, or None if missing."""
  result = subprocess.run(
    [
      "security",
      "find-generic-password",
      "-a",
      account,
      "-s",
      service,
      "-w",
    ],
    capture_output=True,
    text=True,
    check=False,
  )
  if result.returncode == 0:
    return result.stdout.rstrip("\r\n")
  if result.returncode == 44:  # errSecItemNotFound
    return None
  message = result.stderr.strip()
  if "could not be found" in message.lower():
    return None
  raise KeychainError(f"Failed to read Keychain item ({service}/{account}): {message}")


def delete_secret(account: str, service: str = KEYCHAIN_SERVICE) -> bool:
  """Delete a generic password entry from the macOS Keychain."""
  result = subprocess.run(
    [
      "security",
      "delete-generic-password",
      "-a",
      account,
      "-s",
      service,
    ],
    capture_output=True,
    text=True,
    check=False,
  )
  return result.returncode == 0


def save_token_bundle(bundle: dict[str, Any], service: str = KEYCHAIN_SERVICE) -> None:
  """Persist the OAuth token bundle JSON in the macOS Keychain."""
  save_secret(OAUTH_ACCOUNT, json.dumps(bundle), service=service)


def load_token_bundle(service: str = KEYCHAIN_SERVICE) -> dict[str, Any] | None:
  """Load the OAuth token bundle JSON from the macOS Keychain."""
  raw_value = load_secret(OAUTH_ACCOUNT, service=service)
  if not raw_value:
    return None
  try:
    parsed = json.loads(raw_value)
  except json.JSONDecodeError as error:
    raise KeychainError(f"Corrupt JSON in Keychain item ({service}/{OAUTH_ACCOUNT})") from error
  if not isinstance(parsed, dict):
    raise KeychainError(f"Unexpected payload type in Keychain item ({service}/{OAUTH_ACCOUNT})")
  return parsed
