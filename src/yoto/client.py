"""HTTP client for the Yoto Developer API."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import httpx

from yoto.auth import get_valid_access_token

API_BASE_URL = "https://api.yotoplay.com"


class YotoApiError(RuntimeError):
  """Raised when a Yoto Developer API request fails."""


class YotoApiClient:
  """Synchronous client for Yoto MYO content and media upload endpoints."""

  def __init__(
    self,
    access_token: str | None = None,
    base_url: str = API_BASE_URL,
    http_client: httpx.Client | None = None,
  ) -> None:
    self._access_token = access_token
    self._base_url = base_url.rstrip("/")
    self._http_client = http_client or httpx.Client(timeout=120.0)
    self._owns_client = http_client is None
    self._token_lock = threading.Lock()

  def close(self) -> None:
    """Close the underlying HTTP client if owned by this instance."""
    if self._owns_client:
      self._http_client.close()

  def __enter__(self) -> YotoApiClient:
    return self

  def __exit__(self, *args: object) -> None:
    self.close()

  def _headers(self) -> dict[str, str]:
    with self._token_lock:
      token = self._access_token or get_valid_access_token(http_client=self._http_client)
      self._access_token = token
    return {
      "Authorization": f"Bearer {token}",
      "Accept": "application/json",
    }

  def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    url = f"{self._base_url}{path}"
    headers = self._headers()
    extra_headers = kwargs.pop("headers", None)
    if extra_headers:
      headers.update(extra_headers)
    response = self._http_client.request(method, url, headers=headers, **kwargs)
    if response.status_code >= 400:
      raise YotoApiError(f"Yoto API {method} {path} failed ({response.status_code}): {response.text}")
    if not response.content:
      return {}
    return response.json()

  def list_my_cards(self) -> list[dict[str, Any]]:
    """Return all non-deleted MYO cards/playlists for the authenticated user."""
    data = self._request("GET", "/content/mine")
    cards = data.get("cards", [])
    return [card for card in cards if not card.get("deleted")]

  def get_card(self, card_id: str) -> dict[str, Any]:
    """Fetch full details for a specific MYO card."""
    data = self._request("GET", f"/content/{card_id}")
    if "card" in data and isinstance(data["card"], dict):
      return data["card"]
    return data

  def find_card_by_title(self, title: str) -> dict[str, Any] | None:
    """Find an existing non-deleted MYO card matching the given title."""
    cards = self.list_my_cards()
    normalized = title.strip().lower()
    for card in cards:
      if str(card.get("title", "")).strip() == title.strip():
        return card
    for card in cards:
      if str(card.get("title", "")).strip().lower() == normalized:
        return card
    return None

  def request_upload_url(self) -> tuple[str, str]:
    """Request a presigned audio upload URL and uploadId from Yoto."""
    data = self._request("GET", "/media/transcode/audio/uploadUrl")
    upload = data.get("upload", data)
    upload_url = upload.get("uploadUrl")
    upload_id = upload.get("uploadId")
    if not upload_url or not upload_id:
      raise YotoApiError(f"Unexpected uploadUrl response: {data}")
    return str(upload_url), str(upload_id)

  def upload_audio_file(
    self,
    upload_url: str,
    audio_path: Path,
    content_type: str = "audio/mpeg",
    max_attempts: int = 3,
  ) -> None:
    """Upload a local audio file binary to the presigned S3 upload URL."""
    # Send raw bytes so httpx sets Content-Length instead of chunked encoding,
    # which S3 presigned URLs reject with 400 RequestTimeout.
    audio_bytes = audio_path.read_bytes()
    headers = {
      "Content-Type": content_type,
      "Content-Length": str(len(audio_bytes)),
      "Connection": "close",
    }

    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
      try:
        response = self._http_client.put(
          upload_url,
          content=audio_bytes,
          headers=headers,
          timeout=300.0,
        )
        if response.status_code < 400:
          return
        is_retryable = response.status_code >= 500 or "RequestTimeout" in response.text
        last_error = YotoApiError(f"Audio PUT upload failed ({response.status_code}): {response.text}")
        if not is_retryable or attempt == max_attempts:
          raise last_error
      except httpx.HTTPError as error:
        last_error = YotoApiError(f"Audio PUT upload failed: {error}")
        if attempt == max_attempts:
          raise last_error from error
      time.sleep(attempt)

    if last_error is not None:
      raise last_error

  def wait_for_transcode(
    self,
    upload_id: str,
    poll_interval_seconds: float = 1.0,
    timeout_seconds: float = 300.0,
  ) -> dict[str, Any]:
    """Poll Yoto until audio transcoding completes and return transcode metadata."""
    deadline = time.time() + timeout_seconds
    path = f"/media/upload/{upload_id}/transcoded?loudnorm=false"
    while time.time() < deadline:
      data = self._request("GET", path)
      transcode = data.get("transcode", {})
      if transcode.get("transcodedSha256"):
        return transcode
      time.sleep(poll_interval_seconds)
    raise YotoApiError(f"Timed out waiting for transcode of uploadId={upload_id}")

  def save_card(self, payload: dict[str, Any]) -> dict[str, Any]:
    """Create or update a MYO card/playlist via POST /content."""
    data = self._request("POST", "/content", json=payload)
    if "card" in data and isinstance(data["card"], dict):
      return data["card"]
    return data
