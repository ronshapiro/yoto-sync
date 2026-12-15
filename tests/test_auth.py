"""Unit tests for Yoto Keychain and OAuth helpers."""

from __future__ import annotations

import base64
import hashlib
import time
import urllib.parse

import httpx
import pytest

from yoto import auth


def test_generate_pkce_pair_matches_s256() -> None:
  pair = auth.generate_pkce_pair()
  expected_digest = hashlib.sha256(pair.verifier.encode("ascii")).digest()
  expected_challenge = base64.urlsafe_b64encode(expected_digest).rstrip(b"=").decode("ascii")
  assert pair.challenge == expected_challenge
  assert len(pair.verifier) >= 43


def test_build_authorize_url_contains_required_params() -> None:
  url = auth.build_authorize_url(
    client_id="client-123",
    redirect_uri="http://127.0.0.1:8787/callback",
    code_challenge="challenge-abc",
    state="state-xyz",
  )
  parsed = urllib.parse.urlparse(url)
  params = urllib.parse.parse_qs(parsed.query)
  assert parsed.scheme == "https"
  assert parsed.netloc == "login.yotoplay.com"
  assert params["client_id"] == ["client-123"]
  assert params["code_challenge"] == ["challenge-abc"]
  assert params["code_challenge_method"] == ["S256"]
  assert params["state"] == ["state-xyz"]
  assert params["audience"] == [auth.API_AUDIENCE]


def test_get_valid_access_token_returns_cached_when_unexpired(monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.setattr(
    auth,
    "load_token_bundle",
    lambda service=auth.KEYCHAIN_SERVICE: {
      "client_id": "client-123",
      "access_token": "valid-token",
      "refresh_token": "refresh-1",
      "expires_at": int(time.time()) + 3600,
    },
  )
  assert auth.get_valid_access_token() == "valid-token"


def test_get_valid_access_token_refreshes_and_saves_when_expired(monkeypatch: pytest.MonkeyPatch) -> None:
  saved_bundles: list[dict[str, object]] = []
  monkeypatch.setattr(
    auth,
    "load_token_bundle",
    lambda service=auth.KEYCHAIN_SERVICE: {
      "client_id": "client-123",
      "access_token": "expired-token",
      "refresh_token": "old-refresh",
      "expires_at": int(time.time()) - 10,
    },
  )
  monkeypatch.setattr(
    auth,
    "save_token_bundle",
    lambda bundle, service=auth.KEYCHAIN_SERVICE: saved_bundles.append(bundle),
  )

  def handler(request: httpx.Request) -> httpx.Response:
    assert request.url == httpx.URL(auth.TOKEN_URL)
    return httpx.Response(
      200,
      json={
        "access_token": "new-access",
        "refresh_token": "new-refresh",
        "expires_in": 7200,
      },
    )

  transport = httpx.MockTransport(handler)
  with httpx.Client(transport=transport) as client:
    token = auth.get_valid_access_token(http_client=client)

  assert token == "new-access"
  assert len(saved_bundles) == 1
  assert saved_bundles[0]["refresh_token"] == "new-refresh"
