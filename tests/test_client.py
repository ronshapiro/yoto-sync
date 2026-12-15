"""Unit tests for YotoApiClient S3 upload handling."""

from __future__ import annotations

from pathlib import Path

import httpx

from yoto.client import YotoApiClient


def test_upload_audio_file_sets_content_length_and_retries_request_timeout(tmp_path: Path) -> None:
  audio_file = tmp_path / "episode.mp3"
  audio_file.write_bytes(b"mp3-test-payload")

  attempts = 0
  seen_headers: list[httpx.Headers] = []

  def handler(request: httpx.Request) -> httpx.Response:
    nonlocal attempts
    attempts += 1
    seen_headers.append(request.headers)
    if attempts == 1:
      return httpx.Response(400, text="<Error><Code>RequestTimeout</Code></Error>")
    return httpx.Response(200)

  with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
    client = YotoApiClient(access_token="token", http_client=http_client)
    client.upload_audio_file("https://s3.example.com/upload", audio_file, content_type="audio/mpeg")

  assert attempts == 2
  assert seen_headers[0]["content-length"] == str(len(b"mp3-test-payload"))
  assert "transfer-encoding" not in seen_headers[0]
