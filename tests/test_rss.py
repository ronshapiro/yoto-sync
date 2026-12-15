"""Unit tests for podcast RSS parsing."""

from __future__ import annotations

from yoto.rss import parse_itunes_duration, parse_rss_feed

SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>Test Kids Podcast</title>
    <description>Stories for bedtime</description>
    <itunes:image href="https://example.com/cover.png"/>
    <item>
      <guid>ep-1</guid>
      <title>Older Episode</title>
      <pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate>
      <itunes:duration>05:30</itunes:duration>
      <enclosure url="https://example.com/ep1.mp3" type="audio/mpeg" length="12345"/>
    </item>
    <item>
      <guid>ep-2</guid>
      <title>Newer Episode</title>
      <pubDate>Tue, 02 Jan 2024 10:00:00 GMT</pubDate>
      <itunes:duration>1:02:03</itunes:duration>
      <enclosure url="https://example.com/ep2.mp3" type="audio/mpeg" length="23456"/>
    </item>
  </channel>
</rss>
"""


def test_parse_itunes_duration_formats() -> None:
  assert parse_itunes_duration("90") == 90
  assert parse_itunes_duration("05:30") == 330
  assert parse_itunes_duration("1:02:03") == 3723
  assert parse_itunes_duration("") is None
  assert parse_itunes_duration("invalid") is None


def test_parse_rss_feed_sorts_newest_first() -> None:
  feed = parse_rss_feed(SAMPLE_RSS)
  assert feed.title == "Test Kids Podcast"
  assert feed.image_url == "https://example.com/cover.png"
  assert [ep.guid for ep in feed.episodes] == ["ep-2", "ep-1"]
  assert feed.episodes[0].duration_seconds == 3723
  assert feed.episodes[1].duration_seconds == 330
  assert feed.episodes[0].file_size == 23456
