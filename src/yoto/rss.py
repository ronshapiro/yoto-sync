"""Podcast RSS XML parser for Yoto audio import."""

from __future__ import annotations

import email.utils
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

ITUNES_NS = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"


class RssParseError(RuntimeError):
  """Raised when an RSS feed cannot be fetched or parsed."""


@dataclass(frozen=True)
class PodcastEpisode:
  """Normalized podcast episode extracted from an RSS <item>."""

  guid: str
  title: str
  audio_url: str
  content_type: str
  published_at: datetime
  duration_seconds: int | None = None
  file_size: int | None = None


@dataclass(frozen=True)
class PodcastFeed:
  """Normalized podcast feed metadata and episodes."""

  title: str
  description: str
  image_url: str | None
  episodes: list[PodcastEpisode]


def parse_itunes_duration(raw_duration: str | None) -> int | None:
  """Parse an itunes:duration string (SS, MM:SS, or HH:MM:SS) into integer seconds."""
  if not raw_duration:
    return None
  cleaned = raw_duration.strip()
  if not cleaned:
    return None
  if cleaned.isdigit():
    return int(cleaned)
  parts = cleaned.split(":")
  if len(parts) not in (2, 3):
    return None
  try:
    numbers = [int(float(part)) for part in parts]
  except ValueError:
    return None
  if len(numbers) == 2:
    minutes, seconds = numbers
    return minutes * 60 + seconds
  hours, minutes, seconds = numbers
  return hours * 3600 + minutes * 60 + seconds


def parse_pub_date(raw_date: str | None) -> datetime:
  """Parse an RFC 2822 pubDate string into a UTC-aware datetime."""
  if not raw_date or not raw_date.strip():
    return datetime.fromtimestamp(0, tz=timezone.utc)
  try:
    parsed = email.utils.parsedate_to_datetime(raw_date.strip())
  except (TypeError, ValueError):
    return datetime.fromtimestamp(0, tz=timezone.utc)
  if parsed.tzinfo is None:
    return parsed.replace(tzinfo=timezone.utc)
  return parsed.astimezone(timezone.utc)


def _find_text(element: ET.Element, tag: str) -> str:
  child = element.find(tag)
  if child is None or child.text is None:
    return ""
  return child.text.strip()


def parse_rss_feed(xml_text: str) -> PodcastFeed:
  """Parse podcast RSS 2.0 XML into a PodcastFeed sorted newest-first."""
  try:
    root = ET.fromstring(xml_text)
  except ET.ParseError as error:
    raise RssParseError(f"Invalid RSS XML: {error}") from error

  channel = root.find("channel")
  if channel is None:
    raise RssParseError("RSS XML missing <channel> element")

  feed_title = _find_text(channel, "title") or "Podcast Playlist"
  feed_description = _find_text(channel, "description")

  image_url: str | None = None
  itunes_image = channel.find(f"{ITUNES_NS}image")
  if itunes_image is not None and itunes_image.attrib.get("href"):
    image_url = itunes_image.attrib["href"].strip()
  if not image_url:
    image_el = channel.find("image")
    if image_el is not None:
      image_url = _find_text(image_el, "url") or None

  episodes: list[PodcastEpisode] = []
  for item in channel.findall("item"):
    enclosure = item.find("enclosure")
    if enclosure is None:
      continue
    audio_url = enclosure.attrib.get("url", "").strip()
    if not audio_url:
      continue

    title = _find_text(item, "title") or "Untitled Episode"
    guid = _find_text(item, "guid") or audio_url
    content_type = enclosure.attrib.get("type", "audio/mpeg").strip() or "audio/mpeg"
    published_at = parse_pub_date(_find_text(item, "pubDate"))
    duration_seconds = parse_itunes_duration(_find_text(item, f"{ITUNES_NS}duration"))

    raw_length = enclosure.attrib.get("length", "").strip()
    file_size = int(raw_length) if raw_length.isdigit() else None

    episodes.append(
      PodcastEpisode(
        guid=guid,
        title=title,
        audio_url=audio_url,
        content_type=content_type,
        published_at=published_at,
        duration_seconds=duration_seconds,
        file_size=file_size,
      )
    )

  episodes.sort(key=lambda ep: ep.published_at, reverse=True)
  return PodcastFeed(
    title=feed_title,
    description=feed_description,
    image_url=image_url,
    episodes=episodes,
  )


def fetch_rss_feed(rss_url: str, http_client: httpx.Client | None = None) -> PodcastFeed:
  """Download and parse an RSS feed URL."""
  client = http_client or httpx.Client(timeout=30.0, follow_redirects=True)
  should_close = http_client is None
  try:
    response = client.get(rss_url)
    response.raise_for_status()
    return parse_rss_feed(response.text)
  except httpx.HTTPError as error:
    raise RssParseError(f"Failed to fetch RSS feed {rss_url}: {error}") from error
  finally:
    if should_close:
      client.close()
