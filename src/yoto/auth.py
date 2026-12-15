"""OAuth 2.0 authentication and token refresh for the Yoto Developer API."""

from __future__ import annotations

import base64
import hashlib
import html
import http.server
import secrets
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from typing import Any

import httpx

from yoto.keychain import KEYCHAIN_SERVICE, load_token_bundle, save_token_bundle

AUTHORIZE_URL = "https://login.yotoplay.com/authorize"
DEVICE_CODE_URL = "https://login.yotoplay.com/oauth/device/code"
TOKEN_URL = "https://login.yotoplay.com/oauth/token"
API_AUDIENCE = "https://api.yotoplay.com"
DEFAULT_SCOPES = "openid profile offline_access user:content:manage family:library:view"
DEFAULT_REDIRECT_PORT = 8787
DEFAULT_REDIRECT_PATH = "/callback"
TOKEN_EXPIRY_BUFFER_SECONDS = 60


class AuthError(RuntimeError):
  """Raised when Yoto OAuth authentication or token refresh fails."""


@dataclass(frozen=True)
class PkcePair:
  """PKCE code verifier and S256 code challenge."""

  verifier: str
  challenge: str


def generate_pkce_pair() -> PkcePair:
  """Generate a cryptographically random PKCE verifier and S256 challenge."""
  verifier = secrets.token_urlsafe(64)
  digest = hashlib.sha256(verifier.encode("ascii")).digest()
  challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
  return PkcePair(verifier=verifier, challenge=challenge)


def build_authorize_url(
  client_id: str,
  redirect_uri: str,
  code_challenge: str,
  state: str,
  scopes: str = DEFAULT_SCOPES,
) -> str:
  """Build the Yoto OAuth 2.0 authorization URL with PKCE parameters."""
  query = urllib.parse.urlencode(
    {
      "audience": API_AUDIENCE,
      "scope": scopes,
      "response_type": "code",
      "client_id": client_id,
      "code_challenge": code_challenge,
      "code_challenge_method": "S256",
      "redirect_uri": redirect_uri,
      "state": state,
    }
  )
  return f"{AUTHORIZE_URL}?{query}"


def _build_token_bundle(client_id: str, token_payload: dict[str, Any], previous_refresh_token: str | None = None) -> dict[str, Any]:
  """Normalize an OAuth token response into a Keychain-storable dictionary."""
  access_token = token_payload.get("access_token")
  if not access_token:
    raise AuthError(f"Token response missing access_token: {token_payload}")
  expires_in = int(token_payload.get("expires_in", 86400))
  refresh_token = token_payload.get("refresh_token") or previous_refresh_token
  return {
    "client_id": client_id,
    "access_token": access_token,
    "refresh_token": refresh_token,
    "token_type": token_payload.get("token_type", "Bearer"),
    "scope": token_payload.get("scope", DEFAULT_SCOPES),
    "expires_at": int(time.time()) + expires_in,
  }


def exchange_authorization_code(
  client_id: str,
  code: str,
  code_verifier: str,
  redirect_uri: str,
  http_client: httpx.Client | None = None,
) -> dict[str, Any]:
  """Exchange an authorization code and PKCE verifier for OAuth tokens."""
  payload = {
    "grant_type": "authorization_code",
    "client_id": client_id,
    "code_verifier": code_verifier,
    "code": code,
    "redirect_uri": redirect_uri,
  }
  client = http_client or httpx.Client(timeout=30.0)
  should_close = http_client is None
  try:
    response = client.post(TOKEN_URL, json=payload)
    data = response.json()
  finally:
    if should_close:
      client.close()

  if response.status_code >= 400:
    detail = data.get("error_description") or data.get("error") or response.text
    raise AuthError(f"Authorization code exchange failed ({response.status_code}): {detail}")
  return _build_token_bundle(client_id, data)


def refresh_access_token(
  client_id: str,
  refresh_token: str,
  http_client: httpx.Client | None = None,
) -> dict[str, Any]:
  """Refresh an expired access token using the stored refresh token."""
  payload = {
    "grant_type": "refresh_token",
    "client_id": client_id,
    "refresh_token": refresh_token,
  }
  client = http_client or httpx.Client(timeout=30.0)
  should_close = http_client is None
  try:
    response = client.post(TOKEN_URL, json=payload)
    data = response.json()
  finally:
    if should_close:
      client.close()

  if response.status_code >= 400:
    detail = data.get("error_description") or data.get("error") or response.text
    raise AuthError(f"Token refresh failed ({response.status_code}): {detail}")
  return _build_token_bundle(client_id, data, previous_refresh_token=refresh_token)


def login_with_browser(
  client_id: str,
  port: int = DEFAULT_REDIRECT_PORT,
  timeout_seconds: int = 180,
  open_browser: bool = True,
) -> dict[str, Any]:
  """Run a local loopback PKCE OAuth login flow and save tokens to Keychain."""
  pkce = generate_pkce_pair()
  state = secrets.token_urlsafe(24)
  redirect_uri = f"http://127.0.0.1:{port}{DEFAULT_REDIRECT_PATH}"
  authorize_url = build_authorize_url(
    client_id=client_id,
    redirect_uri=redirect_uri,
    code_challenge=pkce.challenge,
    state=state,
  )

  callback_result: dict[str, str | None] = {"code": None, "state": None, "error": None}
  callback_received = threading.Event()

  class CallbackHandler(http.server.BaseHTTPRequestHandler):
    """Minimal HTTP handler to capture the OAuth callback."""

    def do_GET(self) -> None:  # noqa: N802
      parsed = urllib.parse.urlparse(self.path)
      if parsed.path != DEFAULT_REDIRECT_PATH:
        self.send_response(404)
        self.end_headers()
        return

      params = urllib.parse.parse_qs(parsed.query)
      callback_result["code"] = params.get("code", [None])[0]
      callback_result["state"] = params.get("state", [None])[0]
      callback_result["error"] = params.get("error_description", params.get("error", [None]))[0]

      self.send_response(200)
      self.send_header("Content-Type", "text/html; charset=utf-8")
      self.end_headers()
      if callback_result["error"]:
        body = f"<h1>Yoto Login Failed</h1><p>{html.escape(str(callback_result['error']))}</p>"
      else:
        body = "<h1>Yoto Login Successful</h1><p>You can close this window and return to the terminal.</p>"
      self.wfile.write(body.encode("utf-8"))
      callback_received.set()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
      return

  server = http.server.HTTPServer(("127.0.0.1", port), CallbackHandler)
  server_thread = threading.Thread(target=server.serve_forever, daemon=True)
  server_thread.start()

  try:
    print(f"Open this URL in your browser to sign in to Yoto:\n{authorize_url}")
    if open_browser:
      webbrowser.open(authorize_url)

    if not callback_received.wait(timeout=timeout_seconds):
      raise AuthError(f"Timed out after {timeout_seconds}s waiting for OAuth callback on {redirect_uri}")
  finally:
    server.shutdown()
    server.server_close()

  if callback_result["error"]:
    raise AuthError(f"OAuth authorization error: {callback_result['error']}")
  if callback_result["state"] != state:
    raise AuthError("OAuth state mismatch; aborting login.")
  if not callback_result["code"]:
    raise AuthError("OAuth callback did not include an authorization code.")

  bundle = exchange_authorization_code(
    client_id=client_id,
    code=callback_result["code"],
    code_verifier=pkce.verifier,
    redirect_uri=redirect_uri,
  )
  save_token_bundle(bundle)
  return bundle


def login_with_device_code(
  client_id: str,
  scopes: str = DEFAULT_SCOPES,
  http_client: httpx.Client | None = None,
) -> dict[str, Any]:
  """Run the OAuth 2.0 Device Authorization Grant flow and save tokens to Keychain."""
  client = http_client or httpx.Client(timeout=30.0)
  should_close = http_client is None
  try:
    start_response = client.post(
      DEVICE_CODE_URL,
      data={
        "client_id": client_id,
        "scope": scopes,
        "audience": API_AUDIENCE,
      },
    )
    start_data = start_response.json()
    if start_response.status_code >= 400:
      detail = start_data.get("error_description") or start_data.get("error") or start_response.text
      raise AuthError(f"Device code request failed ({start_response.status_code}): {detail}")

    verification_url = start_data.get("verification_uri_complete") or start_data.get("verification_uri")
    user_code = start_data.get("user_code")
    device_code = start_data["device_code"]
    interval = int(start_data.get("interval", 5))
    expires_in = int(start_data.get("expires_in", 300))

    print(f"Visit {verification_url} and confirm code: {user_code}")
    deadline = time.time() + expires_in

    while time.time() < deadline:
      time.sleep(interval)
      poll_response = client.post(
        TOKEN_URL,
        data={
          "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
          "device_code": device_code,
          "client_id": client_id,
        },
      )
      poll_data = poll_response.json()
      if poll_response.status_code == 200 and "access_token" in poll_data:
        bundle = _build_token_bundle(client_id, poll_data)
        save_token_bundle(bundle)
        return bundle

      error_code = poll_data.get("error")
      if error_code == "authorization_pending":
        continue
      if error_code == "slow_down":
        interval += 5
        continue
      detail = poll_data.get("error_description") or error_code or poll_response.text
      raise AuthError(f"Device code login failed: {detail}")

    raise AuthError("Device code flow timed out before authorization completed.")
  finally:
    if should_close:
      client.close()


def get_valid_access_token(
  service: str = KEYCHAIN_SERVICE,
  http_client: httpx.Client | None = None,
) -> str:
  """Return a valid Yoto access token from Keychain, refreshing if expired."""
  bundle = load_token_bundle(service=service)
  if not bundle:
    raise AuthError("No Yoto credentials found in Keychain. Run `yoto auth login --client-id <ID>` first.")

  expires_at = int(bundle.get("expires_at", 0))
  access_token = bundle.get("access_token")
  if access_token and time.time() < (expires_at - TOKEN_EXPIRY_BUFFER_SECONDS):
    return str(access_token)

  refresh_token = bundle.get("refresh_token")
  client_id = bundle.get("client_id")
  if not refresh_token or not client_id:
    raise AuthError("Stored Yoto token is expired and cannot be refreshed. Run `yoto auth login` again.")

  refreshed = refresh_access_token(
    client_id=str(client_id),
    refresh_token=str(refresh_token),
    http_client=http_client,
  )
  save_token_bundle(refreshed, service=service)
  return str(refreshed["access_token"])
