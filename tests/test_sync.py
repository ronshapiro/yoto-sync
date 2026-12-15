"""Unit tests for RSS-to-Yoto playlist import and sync."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from yoto.sync import sync_rss_playlist

THREE_EPISODE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>Bedtime Stories</title>
    <description>Stories</description>
    <item>
      <guid>ep-3</guid>
      <title>Episode 3</title>
      <pubDate>Wed, 03 Jan 2024 10:00:00 GMT</pubDate>
      <itunes:duration>120</itunes:duration>
      <enclosure url="https://audio.example.com/3.mp3" type="audio/mpeg" length="1000"/>
    </item>
    <item>
      <guid>ep-2</guid>
      <title>Episode 2</title>
      <pubDate>Tue, 02 Jan 2024 10:00:00 GMT</pubDate>
      <itunes:duration>110</itunes:duration>
      <enclosure url="https://audio.example.com/2.mp3" type="audio/mpeg" length="1000"/>
    </item>
    <item>
      <guid>ep-1</guid>
      <title>Episode 1</title>
      <pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate>
      <itunes:duration>100</itunes:duration>
      <enclosure url="https://audio.example.com/1.mp3" type="audio/mpeg" length="1000"/>
    </item>
  </channel>
</rss>
"""


class FakeYotoApiClient:
  """In-memory stub for YotoApiClient."""

  def __init__(self, initial_card: dict[str, Any] | None = None) -> None:
    self.card = initial_card
    self.uploaded_urls: list[str] = []
    self.saved_payloads: list[dict[str, Any]] = []
    self._lock = threading.Lock()

  def find_card_by_title(self, title: str) -> dict[str, Any] | None:
    if self.card and self.card.get("title") == title:
      return self.card
    return None

  def get_card(self, card_id: str) -> dict[str, Any]:
    assert self.card is not None
    return self.card

  def request_upload_url(self) -> tuple[str, str]:
    with self._lock:
      index = len(self.uploaded_urls) + 1
      self.uploaded_urls.append(f"https://upload.example.com/{index}")
    return f"https://upload.example.com/{index}", f"upload-{index}"

  def upload_audio_file(self, upload_url: str, audio_path: Path, content_type: str = "audio/mpeg") -> None:
    return

  def wait_for_transcode(self, upload_id: str) -> dict[str, Any]:
    return {
      "transcodedSha256": f"sha-{upload_id}",
      "transcodedInfo": {"duration": 120, "fileSize": 1000, "format": "mp3", "channels": "stereo"},
    }

  def save_card(self, payload: dict[str, Any]) -> dict[str, Any]:
    self.saved_payloads.append(payload)
    card_id = payload.get("cardId") or "card-new"
    self.card = {"cardId": card_id, **payload}
    return self.card

  def close(self) -> None:
    return


def test_sync_rss_playlist_adds_new_and_evicts_oldest_when_limit_hit(tmp_path: Path) -> None:
  def http_handler(request: httpx.Request) -> httpx.Response:
    if str(request.url) == "https://feeds.example.com/rss.xml":
      return httpx.Response(200, text=THREE_EPISODE_RSS)
    if str(request.url).startswith("https://audio.example.com/"):
      return httpx.Response(200, content=b"fake-mp3-bytes")
    return httpx.Response(404)

  existing_card = {
    "cardId": "card-123",
    "title": "Bedtime Stories",
    "content": {
      "playbackType": "linear",
      "chapters": [
        {
          "key": "01",
          "title": "Episode 2",
          "tracks": [
            {
              "key": "01",
              "title": "Episode 2",
              "trackUrl": "yoto:#existing-sha-2",
              "duration": 110,
              "fileSize": 1000,
              "format": "mp3",
              "channels": "stereo",
            }
          ],
        },
        {
          "key": "02",
          "title": "Episode 1",
          "tracks": [
            {
              "key": "01",
              "title": "Episode 1",
              "trackUrl": "yoto:#existing-sha-1",
              "duration": 100,
              "fileSize": 1000,
              "format": "mp3",
              "channels": "stereo",
            }
          ],
        },
      ],
    },
  }

  fake_api = FakeYotoApiClient(initial_card=existing_card)
  with httpx.Client(transport=httpx.MockTransport(http_handler)) as http_client:
    summary = sync_rss_playlist(
      rss_url="https://feeds.example.com/rss.xml",
      playlist_name="Bedtime Stories",
      sync_existing=True,
      max_tracks=2,
      api_client=fake_api,  # type: ignore[arg-type]
      http_client=http_client,
      state_dir=tmp_path,
    )

  assert summary.card_id == "card-123"
  assert summary.total_in_feed == 3
  assert summary.kept_count == 2
  assert summary.added_count == 1
  assert summary.reused_count == 1
  assert summary.removed_count == 1

  saved_chapters = fake_api.saved_payloads[0]["content"]["chapters"]
  assert [ch["title"] for ch in saved_chapters] == ["Episode 3", "Episode 2"]
  assert saved_chapters[1]["tracks"][0]["trackUrl"] == "yoto:#existing-sha-2"


def test_parallel_download_and_upload_preserves_episode_order(tmp_path: Path) -> None:
  def http_handler(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url == "https://feeds.example.com/rss.xml":
      return httpx.Response(200, text=THREE_EPISODE_RSS)
    if url == "https://audio.example.com/3.mp3":
      # Force newest episode to finish slowest so parallel completion is out of order.
      time.sleep(0.05)
      return httpx.Response(200, content=b"audio-3")
    if url.startswith("https://audio.example.com/"):
      return httpx.Response(200, content=b"audio-fast")
    return httpx.Response(404)

  fake_api = FakeYotoApiClient()
  with httpx.Client(transport=httpx.MockTransport(http_handler)) as http_client:
    summary = sync_rss_playlist(
      rss_url="https://feeds.example.com/rss.xml",
      playlist_name="Parallel Test",
      sync_existing=False,
      max_tracks=3,
      max_workers=3,
      api_client=fake_api,  # type: ignore[arg-type]
      http_client=http_client,
      state_dir=tmp_path,
    )

  assert summary.added_count == 3
  assert len(fake_api.saved_payloads) >= 2
  assert fake_api.saved_payloads[0]["content"]["chapters"] == []
  saved_chapters = fake_api.saved_payloads[-1]["content"]["chapters"]
  assert [ch["title"] for ch in saved_chapters] == ["Episode 3", "Episode 2", "Episode 1"]
  assert [ch["key"] for ch in saved_chapters] == ["01", "02", "03"]


def test_creates_playlist_immediately_and_flushes_incrementally(tmp_path: Path) -> None:
  def http_handler(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url == "https://feeds.example.com/rss.xml":
      return httpx.Response(200, text=THREE_EPISODE_RSS)
    if url == "https://audio.example.com/1.mp3":
      time.sleep(0.12)
      return httpx.Response(200, content=b"audio-1")
    if url == "https://audio.example.com/2.mp3":
      time.sleep(0.06)
      return httpx.Response(200, content=b"audio-2")
    if url == "https://audio.example.com/3.mp3":
      return httpx.Response(200, content=b"audio-3")
    return httpx.Response(404)

  fake_api = FakeYotoApiClient()
  with httpx.Client(transport=httpx.MockTransport(http_handler)) as http_client:
    summary = sync_rss_playlist(
      rss_url="https://feeds.example.com/rss.xml",
      playlist_name="Incremental Test",
      sync_existing=False,
      max_tracks=3,
      max_workers=3,
      flush_interval_seconds=0.04,
      api_client=fake_api,  # type: ignore[arg-type]
      http_client=http_client,
      state_dir=tmp_path,
    )

  assert summary.added_count == 3
  chapter_counts = [len(payload["content"]["chapters"]) for payload in fake_api.saved_payloads]
  assert chapter_counts[0] == 0
  assert any(0 < count < 3 for count in chapter_counts[1:-1])
  assert chapter_counts[-1] == 3
  assert all(payload.get("cardId") == "card-new" for payload in fake_api.saved_payloads[1:])


def test_invalid_category_raises_immediately(tmp_path: Path) -> None:
  with pytest.raises(ValueError, match="Invalid category 'podcasts'"):
    sync_rss_playlist(
      rss_url="https://feeds.example.com/rss.xml",
      playlist_name="Invalid Category Test",
      category="podcasts",
      state_dir=tmp_path,
    )
