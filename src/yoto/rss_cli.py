"""CLI entrypoint for importing and syncing podcast RSS feeds to Yoto playlists."""

from __future__ import annotations

import argparse

from yoto.logging_config import configure_logging
from yoto.sync import (
  DEFAULT_CATEGORY,
  DEFAULT_FLUSH_INTERVAL_SECONDS,
  DEFAULT_MAX_TRACKS,
  DEFAULT_MAX_WORKERS,
  VALID_CATEGORIES,
  sync_rss_playlist,
)


def build_rss_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser] | None = None) -> argparse.ArgumentParser:
  """Create the argument parser for `yoto rss-sync` or standalone `yoto-rss`."""
  if subparsers is not None:
    parser = subparsers.add_parser("rss-sync", help="Import or sync a podcast RSS feed to a Yoto playlist")
  else:
    parser = argparse.ArgumentParser(
      prog="yoto-rss",
      description="Import or sync a podcast RSS feed to a Yoto playlist",
    )

  parser.add_argument("rss_url", help="Podcast RSS XML URL")
  parser.add_argument(
    "--playlist-name",
    "-n",
    required=True,
    help="Target Yoto playlist name",
  )
  parser.add_argument(
    "--sync",
    action="store_true",
    help="Sync an existing playlist (add new episodes and remove oldest beyond --limit)",
  )
  parser.add_argument(
    "--limit",
    type=int,
    default=DEFAULT_MAX_TRACKS,
    help=f"Maximum number of episodes to keep in the playlist (1-100, default: {DEFAULT_MAX_TRACKS})",
  )
  parser.add_argument(
    "--workers",
    "-w",
    type=int,
    default=DEFAULT_MAX_WORKERS,
    help=f"Number of parallel download/upload workers (default: {DEFAULT_MAX_WORKERS})",
  )
  parser.add_argument(
    "--flush-interval",
    type=float,
    default=DEFAULT_FLUSH_INTERVAL_SECONDS,
    help=f"Seconds between incremental playlist updates while uploading (default: {DEFAULT_FLUSH_INTERVAL_SECONDS:.0f})",
  )
  parser.add_argument(
    "--category",
    "-c",
    choices=VALID_CATEGORIES,
    default=DEFAULT_CATEGORY,
    help=f"Yoto playlist category (default: {DEFAULT_CATEGORY})",
  )
  parser.add_argument(
    "--dry-run",
    action="store_true",
    help="Preview episodes to add/reuse/remove without uploading or modifying Yoto",
  )
  return parser


def handle_rss_command(args: argparse.Namespace) -> int:
  """Execute the RSS import/sync command."""
  summary = sync_rss_playlist(
    rss_url=args.rss_url,
    playlist_name=args.playlist_name,
    sync_existing=args.sync,
    max_tracks=args.limit,
    max_workers=args.workers,
    flush_interval_seconds=args.flush_interval,
    category=args.category,
    dry_run=args.dry_run,
  )
  prefix = "[DRY RUN] " if args.dry_run else ""
  print(
    f"{prefix}Playlist '{summary.playlist_name}' (cardId={summary.card_id or 'new'}): "
    f"{summary.kept_count}/{summary.total_in_feed} episodes kept, "
    f"{summary.added_count} added, {summary.reused_count} reused, {summary.removed_count} removed."
  )
  return 0


def main(argv: list[str] | None = None) -> int:
  """Standalone entrypoint for `yoto-rss`."""
  parser = build_rss_parser()
  parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose debug logging")
  args = parser.parse_args(argv)
  configure_logging(verbose=args.verbose)
  return handle_rss_command(args)


if __name__ == "__main__":
  raise SystemExit(main())
