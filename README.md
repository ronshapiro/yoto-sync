# yoto-sync

CLI tool for authenticating with the Yoto Developer API (storing OAuth tokens in the macOS Keychain) and importing or syncing podcast RSS feeds into Yoto Make Your Own (MYO) playlists.

## Features

- **macOS Keychain OAuth**: Browser PKCE login (and `--device-code` fallback) with automatic token refresh.
- **Podcast RSS Sync**: Imports episodes from any podcast RSS XML feed into a Yoto playlist, reusing already-uploaded tracks and removing the oldest episodes when `--limit` is reached (up to Yoto's 100-track playlist maximum).
- **Fast & Incremental**: Downloads and uploads episodes in parallel (`--workers 4` by default), creates the playlist immediately, and flushes newly ready tracks every 15 seconds.

## Installation

Requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/) on macOS:

```bash
git clone https://github.com/ronshapiro/yoto-sync.git
cd yoto-sync
uv sync
```

## 1. Authenticate

1. Create an application on the [Yoto Developer Dashboard](https://dashboard.yoto.dev/) and add `http://127.0.0.1:8787/callback` as an allowed callback URL.
2. Sign in and save your OAuth tokens in the macOS Keychain (`yoto-api` / `oauth_tokens`):

```bash
uv run yoto auth login --client-id <YOUR_CLIENT_ID>
```

For headless environments, pass `--device-code` to use the OAuth Device Code flow instead of a local browser callback.

Check status or remove stored credentials:

```bash
uv run yoto auth status
uv run yoto auth logout
```

## 2. Import or Sync a Podcast RSS Feed

Create a new playlist from a podcast RSS feed:

```bash
uv run yoto rss-sync "https://example.com/podcast/feed.xml" \
  --playlist-name "My Kids Podcast"
```

Keep an existing playlist in sync (reuses already-uploaded episodes, adds new ones, and removes the oldest episodes beyond `--limit`):

```bash
uv run yoto rss-sync "https://example.com/podcast/feed.xml" \
  --playlist-name "My Kids Podcast" \
  --sync
```

### Options

- `--playlist-name`, `-n`: Target Yoto playlist name (required).
- `--sync`: Update an existing playlist with the same name (or create it if it does not exist yet).
- `--limit`: Maximum number of episodes to keep (`1`–`100`, default: `100`).
- `--workers`, `-w`: Parallel download/upload workers (default: `4`).
- `--flush-interval`: Seconds between incremental playlist updates while uploading (default: `15`).
- `--category`, `-c`: Yoto playlist category (`none`, `stories`, `music`, `radio`, `podcast`, `sfx`, `activities`, `alarms`; default: `podcast`).
- `--dry-run`: Preview episodes that would be added, reused, or removed without modifying Yoto.
- `--verbose`, `-v`: Enable debug logging.

## Development

```bash
uv run pytest
```
