"""RSS-to-Yoto playlist importer and incremental syncer."""

from __future__ import annotations

import json
import logging
import re
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from mutagen import File as MutagenFile

from yoto.client import YotoApiClient
from yoto.rss import PodcastEpisode, PodcastFeed, fetch_rss_feed

logger = logging.getLogger(__name__)

DEFAULT_MAX_TRACKS = 100
DEFAULT_MAX_WORKERS = 4
DEFAULT_FLUSH_INTERVAL_SECONDS = 15.0
DEFAULT_CATEGORY = "podcast"
VALID_CATEGORIES = ("none", "stories", "music", "radio", "podcast", "sfx", "activities", "alarms")
DEFAULT_STATE_DIR = Path.home() / ".local" / "share" / "yoto" / "rss_state"


@dataclass(frozen=True)
class SyncSummary:
  """Summary of an RSS import or sync run."""

  playlist_name: str
  card_id: str | None
  total_in_feed: int
  kept_count: int
  added_count: int
  reused_count: int
  removed_count: int


def _slugify(value: str) -> str:
  cleaned = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
  return cleaned or "playlist"


def _state_path_for(playlist_name: str, state_dir: Path = DEFAULT_STATE_DIR) -> Path:
  return state_dir / f"{_slugify(playlist_name)}.json"


def _load_state(path: Path) -> dict[str, Any]:
  if not path.exists():
    return {"episodes": {}}
  try:
    data = json.loads(path.read_text(encoding="utf-8"))
  except (OSError, json.JSONDecodeError):
    return {"episodes": {}}
  if not isinstance(data, dict):
    return {"episodes": {}}
  data.setdefault("episodes", {})
  return data


def _save_state(path: Path, state: dict[str, Any]) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _infer_format(content_type: str, audio_url: str) -> str:
  lowered_type = content_type.lower()
  if "aac" in lowered_type or "mp4" in lowered_type or audio_url.lower().endswith(".m4a"):
    return "aac"
  if "ogg" in lowered_type or audio_url.lower().endswith(".ogg"):
    return "ogg"
  return "mp3"


def _probe_audio_metadata(audio_path: Path) -> tuple[int, str]:
  """Inspect local audio file for (duration_seconds, channels)."""
  try:
    parsed = MutagenFile(audio_path)
  except Exception:
    return 0, "stereo"
  if parsed is None or parsed.info is None:
    return 0, "stereo"
  duration = int(round(getattr(parsed.info, "length", 0) or 0))
  channels_count = getattr(parsed.info, "channels", 2) or 2
  channels = "mono" if channels_count == 1 else "stereo"
  return duration, channels


def _download_audio(url: str, destination: Path, http_client: httpx.Client) -> int:
  with http_client.stream("GET", url, follow_redirects=True) as response:
    response.raise_for_status()
    total_bytes = 0
    with destination.open("wb") as output_file:
      for chunk in response.iter_bytes(chunk_size=65536):
        output_file.write(chunk)
        total_bytes += len(chunk)
  return total_bytes


def _extract_existing_tracks_by_title(card: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
  """Index existing Yoto tracks by normalized title so we can reuse their sha256."""
  if not card:
    return {}
  content = card.get("content") or {}
  chapters = content.get("chapters") or []
  by_title: dict[str, dict[str, Any]] = {}
  for chapter in chapters:
    for track in chapter.get("tracks") or []:
      title = str(track.get("title") or chapter.get("title") or "").strip().lower()
      track_url = str(track.get("trackUrl") or "")
      if title and track_url.startswith("yoto:#"):
        by_title[title] = {
          "sha256": track_url.removeprefix("yoto:#"),
          "duration": int(track.get("duration") or 0),
          "file_size": int(track.get("fileSize") or 0),
          "format": str(track.get("format") or "mp3"),
          "channels": str(track.get("channels") or "stereo"),
        }
  return by_title


def _build_chapter(index: int, title: str, track_meta: dict[str, Any]) -> dict[str, Any]:
  key = f"{index:02d}"
  duration = int(track_meta.get("duration") or 0)
  file_size = int(track_meta.get("file_size") or 0)
  audio_format = str(track_meta.get("format") or "mp3")
  channels = str(track_meta.get("channels") or "stereo")
  sha256 = str(track_meta["sha256"])
  return {
    "key": key,
    "title": title,
    "overlayLabel": str(index),
    "duration": duration,
    "fileSize": file_size,
    "tracks": [
      {
        "key": "01",
        "title": title,
        "trackUrl": f"yoto:#{sha256}",
        "type": "audio",
        "format": audio_format,
        "duration": duration,
        "fileSize": file_size,
        "channels": channels,
      }
    ],
  }


def _download_and_upload_episode(
  index: int,
  total_kept: int,
  episode: PodcastEpisode,
  temp_dir: Path,
  downloader: httpx.Client,
  client: YotoApiClient,
) -> dict[str, Any]:
  """Download, upload, and transcode a single podcast episode."""
  audio_format = _infer_format(episode.content_type, episode.audio_url)
  local_path = temp_dir / f"episode_{index}.{audio_format}"
  logger.info("[%d/%d] Downloading: %s", index, total_kept, episode.title)
  downloaded_bytes = _download_audio(episode.audio_url, local_path, downloader)
  probed_duration, channels = _probe_audio_metadata(local_path)
  duration = episode.duration_seconds or probed_duration
  logger.info(
    "[%d/%d] Downloaded %.2f MB; uploading to Yoto...",
    index,
    total_kept,
    downloaded_bytes / (1024 * 1024),
  )

  upload_url, upload_id = client.request_upload_url()
  client.upload_audio_file(upload_url, local_path, content_type=episode.content_type)
  logger.info("[%d/%d] Waiting for Yoto transcoding (uploadId=%s)...", index, total_kept, upload_id)
  transcode = client.wait_for_transcode(upload_id)

  transcoded_info = transcode.get("transcodedInfo") or {}
  sha256 = str(transcode["transcodedSha256"])
  logger.info("[%d/%d] Transcode complete (sha256=%s...)", index, total_kept, sha256[:12])
  return {
    "sha256": sha256,
    "duration": int(transcoded_info.get("duration") or duration or 0),
    "file_size": int(transcoded_info.get("fileSize") or downloaded_bytes),
    "format": str(transcoded_info.get("format") or audio_format),
    "channels": str(transcoded_info.get("channels") or channels),
    "title": episode.title,
    "published_at": episode.published_at.isoformat(),
  }


def _build_playlist_payload(
  playlist_name: str,
  rss_url: str,
  feed: PodcastFeed,
  chapters: list[dict[str, Any]],
  card_id: str | None,
  existing_card: dict[str, Any] | None,
  category: str = DEFAULT_CATEGORY,
) -> dict[str, Any]:
  """Build the POST /content payload for creating or updating a Yoto playlist."""
  payload: dict[str, Any] = {
    "title": playlist_name,
    "content": {
      "playbackType": "linear",
      "chapters": chapters,
    },
    "metadata": {
      "description": feed.description[:500] if feed.description else f"Synced from {rss_url}",
      "category": category,
    },
  }
  if card_id:
    payload["cardId"] = card_id
  if existing_card and existing_card.get("metadata"):
    merged_metadata = dict(existing_card["metadata"])
    merged_metadata.update(payload["metadata"])
    payload["metadata"] = merged_metadata
  elif feed.image_url:
    payload["metadata"]["cover"] = {"imageL": feed.image_url}
  return payload


def _collect_ready_chapters_and_state(
  kept_episodes: list[PodcastEpisode],
  track_meta_by_index: dict[int, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
  """Collect completed episodes in playlist order and re-key chapters sequentially."""
  chapters: list[dict[str, Any]] = []
  episode_state: dict[str, dict[str, Any]] = {}
  chapter_number = 0
  for index, episode in enumerate(kept_episodes, start=1):
    track_meta = track_meta_by_index.get(index)
    if not track_meta:
      continue
    chapter_number += 1
    episode_state[episode.guid] = track_meta
    chapters.append(_build_chapter(chapter_number, episode.title, track_meta))
  return chapters, episode_state


def _flush_playlist(
  client: YotoApiClient,
  state_path: Path,
  playlist_name: str,
  rss_url: str,
  feed: PodcastFeed,
  kept_episodes: list[PodcastEpisode],
  track_meta_by_index: dict[int, dict[str, Any]],
  card_id: str | None,
  existing_card: dict[str, Any] | None,
  category: str = DEFAULT_CATEGORY,
) -> str:
  """Persist the current ready chapters to Yoto and update local state."""
  chapters, episode_state = _collect_ready_chapters_and_state(kept_episodes, track_meta_by_index)
  payload = _build_playlist_payload(
    playlist_name=playlist_name,
    rss_url=rss_url,
    feed=feed,
    chapters=chapters,
    card_id=card_id,
    existing_card=existing_card,
    category=category,
  )
  saved_card = client.save_card(payload)
  resolved_card_id = str(saved_card.get("cardId") or card_id or "")
  _save_state(
    state_path,
    {
      "playlist_name": playlist_name,
      "rss_url": rss_url,
      "card_id": resolved_card_id,
      "episodes": episode_state,
    },
  )
  return resolved_card_id


def sync_rss_playlist(
  rss_url: str,
  playlist_name: str,
  sync_existing: bool = False,
  max_tracks: int = DEFAULT_MAX_TRACKS,
  max_workers: int = DEFAULT_MAX_WORKERS,
  flush_interval_seconds: float = DEFAULT_FLUSH_INTERVAL_SECONDS,
  category: str = DEFAULT_CATEGORY,
  dry_run: bool = False,
  api_client: YotoApiClient | None = None,
  http_client: httpx.Client | None = None,
  state_dir: Path = DEFAULT_STATE_DIR,
) -> SyncSummary:
  """Import a podcast RSS feed into a Yoto playlist, optionally syncing an existing one."""
  if category not in VALID_CATEGORIES:
    raise ValueError(f"Invalid category '{category}'. Must be one of: {', '.join(VALID_CATEGORIES)}")
  if max_tracks < 1 or max_tracks > 100:
    raise ValueError("max_tracks must be between 1 and 100 (Yoto playlist limit)")
  if max_workers < 1:
    raise ValueError("max_workers must be at least 1")
  if flush_interval_seconds <= 0:
    raise ValueError("flush_interval_seconds must be positive")

  downloader = http_client or httpx.Client(timeout=120.0, follow_redirects=True)
  owns_downloader = http_client is None
  client = api_client or YotoApiClient(http_client=downloader)
  owns_client = api_client is None

  try:
    logger.info("Fetching RSS feed: %s", rss_url)
    feed: PodcastFeed = fetch_rss_feed(rss_url, http_client=downloader)
    kept_episodes: list[PodcastEpisode] = feed.episodes[:max_tracks]
    logger.info(
      "Parsed feed '%s': %d episode(s) found, keeping %d (limit=%d)",
      feed.title,
      len(feed.episodes),
      len(kept_episodes),
      max_tracks,
    )

    existing_card: dict[str, Any] | None = None
    card_id: str | None = None
    state_path = _state_path_for(playlist_name, state_dir=state_dir)
    state = _load_state(state_path) if sync_existing else {"episodes": {}}

    if sync_existing:
      logger.info("Checking Yoto library for existing playlist '%s'...", playlist_name)
      summary_card = client.find_card_by_title(playlist_name)
      if summary_card and summary_card.get("cardId"):
        card_id = str(summary_card["cardId"])
        existing_card = client.get_card(card_id)
        logger.info("Found existing playlist '%s' (cardId=%s)", playlist_name, card_id)
      else:
        logger.info("No existing playlist named '%s'; a new playlist will be created", playlist_name)

    existing_by_title = _extract_existing_tracks_by_title(existing_card)
    known_episodes: dict[str, dict[str, Any]] = dict(state.get("episodes", {}))

    track_meta_by_index: dict[int, dict[str, Any]] = {}
    pending_uploads: list[tuple[int, PodcastEpisode]] = []
    added_count = 0
    reused_count = 0
    total_kept = len(kept_episodes)

    for index, episode in enumerate(kept_episodes, start=1):
      cached = known_episodes.get(episode.guid)
      if not cached:
        cached = existing_by_title.get(episode.title.strip().lower())

      if cached and cached.get("sha256"):
        logger.info("[%d/%d] Reusing already-uploaded episode: %s", index, total_kept, episode.title)
        track_meta_by_index[index] = cached
        reused_count += 1
      elif dry_run:
        logger.info("[%d/%d] [DRY RUN] Would download and upload: %s", index, total_kept, episode.title)
        track_meta_by_index[index] = {
          "sha256": "dry-run",
          "duration": episode.duration_seconds or 0,
          "file_size": episode.file_size or 0,
          "format": _infer_format(episode.content_type, episode.audio_url),
          "channels": "stereo",
        }
        added_count += 1
      else:
        pending_uploads.append((index, episode))

    kept_titles = {episode.title.strip().lower() for episode in kept_episodes}
    removed_count = sum(1 for old_title in existing_by_title if old_title not in kept_titles)
    if removed_count > 0:
      logger.info("Removing %d older episode(s) no longer in the top %d", removed_count, max_tracks)

    dirty = False
    if not dry_run and not card_id:
      logger.info("Creating playlist '%s' right away...", playlist_name)
      card_id = _flush_playlist(
        client=client,
        state_path=state_path,
        playlist_name=playlist_name,
        rss_url=rss_url,
        feed=feed,
        kept_episodes=kept_episodes,
        track_meta_by_index=track_meta_by_index,
        card_id=None,
        existing_card=existing_card,
        category=category,
      )
      logger.info("Created playlist '%s' (cardId=%s)", playlist_name, card_id)
    elif not dry_run and (reused_count > 0 or removed_count > 0):
      dirty = True

    last_flush = time.monotonic()

    if pending_uploads:
      worker_count = min(max_workers, len(pending_uploads))
      logger.info(
        "Downloading and uploading %d new episode(s) using %d parallel worker(s) (flushing every %.0fs)...",
        len(pending_uploads),
        worker_count,
        flush_interval_seconds,
      )
      with tempfile.TemporaryDirectory(prefix="yoto-rss-") as temp_dir_str:
        temp_dir = Path(temp_dir_str)
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
          future_to_index = {
            executor.submit(
              _download_and_upload_episode,
              index,
              total_kept,
              episode,
              temp_dir,
              downloader,
              client,
            ): index
            for index, episode in pending_uploads
          }
          pending_futures = set(future_to_index.keys())
          while pending_futures:
            wait_timeout = max(0.05, min(1.0, flush_interval_seconds - (time.monotonic() - last_flush)))
            done_futures, pending_futures = wait(
              pending_futures,
              timeout=wait_timeout,
              return_when=FIRST_COMPLETED,
            )
            for future in done_futures:
              episode_index = future_to_index[future]
              track_meta_by_index[episode_index] = future.result()
              added_count += 1
              dirty = True

            if dirty and (time.monotonic() - last_flush) >= flush_interval_seconds:
              logger.info(
                "Updating playlist '%s' with %d/%d ready episode(s)...",
                playlist_name,
                len(track_meta_by_index),
                total_kept,
              )
              card_id = _flush_playlist(
                client=client,
                state_path=state_path,
                playlist_name=playlist_name,
                rss_url=rss_url,
                feed=feed,
                kept_episodes=kept_episodes,
                track_meta_by_index=track_meta_by_index,
                card_id=card_id,
                existing_card=existing_card,
                category=category,
              )
              dirty = False
              last_flush = time.monotonic()

    if not dry_run and (dirty or not state_path.exists()):
      logger.info(
        "Saving final playlist '%s' with %d episode(s)...",
        playlist_name,
        len(track_meta_by_index),
      )
      card_id = _flush_playlist(
        client=client,
        state_path=state_path,
        playlist_name=playlist_name,
        rss_url=rss_url,
        feed=feed,
        kept_episodes=kept_episodes,
        track_meta_by_index=track_meta_by_index,
        card_id=card_id,
        existing_card=existing_card,
        category=category,
      )

    return SyncSummary(
      playlist_name=playlist_name,
      card_id=card_id,
      total_in_feed=len(feed.episodes),
      kept_count=len(kept_episodes),
      added_count=added_count,
      reused_count=reused_count,
      removed_count=removed_count,
    )
  finally:
    if owns_client:
      client.close()
    if owns_downloader:
      downloader.close()
