# NULL_store Bridge

[![Tests](https://github.com/Kellwaxx11/null-store-bridge/actions/workflows/test.yml/badge.svg)](https://github.com/Kellwaxx11/null-store-bridge/actions/workflows/test.yml)

A configurable source bridge for [NULL_store](https://github.com/Kellwaxx11/null-store-ps4) on the PS4. Each upstream catalogue is described in `sites.json`. The bridge scrapes and caches listings, metadata, descriptions and covers without any upstream account. For RuTracker it uses the magnet links published on guest-visible topic pages (no account login; only an optional Cloudflare clearance cookie on networks that challenge anonymous requests), links them directly on game pages, resolves them into real `.torrent` files via tracker/DHT metadata exchange as a fallback, caches them, and serves everything through one stable HTTP API that NULL_store (or any browser) can use.

- Fast: pages are served from a local SQLite catalogue, never from a live upstream request.
- Polite: a separate worker refreshes the catalogue slowly in the background.
- Readable: release titles are parsed into platform, edition, region, languages and version, and releases of the same game are grouped.
- Official names: each game's PS4 title ID (CUSA…) is resolved to its clean official name from orbispatches.com — the same source NULL_store-PS4 uses — with the PlayStation Store API as fallback, then the andshrew/PlayStation-Titles list on GitHub; cards then show e.g. “Gran Turismo 7” instead of the bracket-heavy release title. Disable with `OFFICIAL_NAMES=0` (GitHub fallback alone: `OFFICIAL_GITHUB_NAMES=0`).
- Translated: Russian descriptions and field values are machine-translated with a local LibreTranslate container.
- Settings page: every environment variable is editable at `/settings/` (with its description and built-in default), plus one-click **clear/update** buttons for the covers and titles caches.

## Architecture

Docker Compose runs three containers from one project:

| Container | Role |
| --- | --- |
| `null-store-bridge` | Web app (gunicorn, 1 worker, 6 threads) on port `8099`. Serves everything below. |
| `null-store-refresh` | Refresh worker. Walks listing pages slowly and fills in topic metadata and covers. |
| `libretranslate` | Local Russian to English translator. Optional. |

The web app and the worker share one SQLite database and one data volume (`null-store-bridge-data`), so no state lives only in memory.

### Source layout

All application modules live in the `src/` package (`src/__init__.py`); the web app is `src.app:app` and the worker is `python -m src.refresh_worker`.

| File | Purpose |
| --- | --- |
| `src/app.py` | Flask app, rate limiter, admin-token gate, all routes |
| `src/core.py`, `src/config.py` | Shared settings/paths (`DATA_DIR`, `COVER_DIR`), `SITES`, store, caches, upstream page fetching |
| `src/titles.py` | Title parsing, parser patterns, release grouping |
| `src/topics.py` | Topic pages, post parsing, metadata storage, translation |
| `src/catalog.py` | Listing scrape, live search, saved-index paging, grouping cache |
| `src/media.py` | Covers, torrent cache, topic magnet links |
| `src/magnet.py` | Magnet parsing and magnet-to-`.torrent` resolution (trackers, DHT, BEP 9 metadata) |
| `src/official_names.py` | Official PS4 names by title ID (orbispatches.com, Sony store and GitHub-list fallbacks), cached per CUSA |
| `src/views.py` | HTML shell, CSS, card builders |
| `src/sites_admin.py` | `/sites/` web UI for custom sites and `null-store-ps4` JSON export |
| `src/runtime_settings.py`, `src/settings_admin.py` | `/settings/` page: all env variables editable (stored as overrides in the data volume), plus covers/titles cache clear/update actions |
| `src/storage.py` | SQLite persistence (index, metadata, job queue, refresh state) |
| `src/upstream.py` | Upstream HTTP client with browser impersonation and optional clearance cookie |
| `src/refresh_worker.py` | The background worker (`python -m src.refresh_worker`) |

## Quick start

1. Copy the example settings and fill in what you use:

   ```sh
   cp .env.example .env
   ```

2. Nothing is required for RuTracker access: no account login. Just copy `.env.example` if you want to change catalogue, cache or rate-limit defaults. (Only if the log shows `upstream returned 403`, set the optional `RT_CF_CLEARANCE`/`RT_UA` clearance pair — see “No login needed” below.)
3. Start everything (pulls the prebuilt image from GHCR — no build required):

   ```sh
   docker compose up -d
   ```

   If upgrading from an older root-owned `null-store-bridge-data` volume (the container now runs as non-root `appuser`, UID `999`), run this once first:

   ```sh
   docker run --rm -v null-store-bridge-data:/data alpine chown -R 999:999 /data
   ```

   To build from source instead, replace `image:` with `build: .` in `compose.yml` and run `docker compose up -d --build`.

4. Open `http://<mini-pc-ip>:8099/games/` (or `http://<mini-pc-ip>:8099/sites/` to add sources and export the JSON for NULL_store). The catalogue fills as the worker runs, so expect it to grow over the first hours.

Check the system at any time:

```sh
curl http://localhost:8099/health/
curl http://localhost:8099/status/
docker compose logs -f refresh-worker
```

## Configuration

All settings live in `.env` (see `.env.example` for comments). Each variable should appear once. `0` for any rate limit means unlimited.

Most variables can also be changed without editing `.env` or restarting: open **`/settings/`**, which lists every variable with its description, built-in default and current source. Saving writes only the fields you changed to `runtime-settings.json` in the data volume, so they survive rebuilds and reach the refresh worker on its next poll. Precedence is: settings page override > `.env`/container env > built-in default. Clearing a numeric field removes its override; secret fields (`RT_CF_CLEARANCE`, `TRANSLATE_KEY`) are never shown back — leave blank to keep, or tick *Clear saved secret*. Two fields are marked **restart**: `DATA_DIR`/`COVER_DIR` (read-only on the page — they select the volume layout; change them in `.env` with the compose volume) and `GUNICORN_CMD_ARGS` (the container's fixed startup command does not read it).

**Admin protection:** set `ADMIN_TOKEN` (in `.env` or on `/settings/`) to require a token for `/settings/*` and `/sites/*` only. Accepted credentials are HTTP Basic Auth (any user name, the token as password), a `Bearer` token, an `X-Admin-Token` header, or an `admin_token` form/query field; unauthenticated admin requests get `401`. Catalogue, cover, download and health routes stay open for the PS4 client.

The same page carries the cache buttons:

| Button | Effect |
| --- | --- |
| **Clear covers cache** | Deletes all cached cover images (topic slots + per-CUSA official icons) and queues every indexed game for a fresh cover download |
| **Update covers cache** | Keeps current images on screen, drops the cached official icons/marks, and queues every game to re-check for official/newer art |
| **Clear titles cache** | Deletes cached official names (per-CUSA files, GitHub list, stored names, parsed groups) and queues every game with a CUSA for re-resolution |
| **Update titles cache** | Keeps current titles on screen, deletes the name files/list, and queues every game to re-resolve its official name in the background |

| Variable | Default | Purpose |
| --- | --- | --- |
| `MAGNET_RESOLVE_TIMEOUT` | `15` | Seconds allowed to resolve one magnet link into a `.torrent` file |
| `RT_CF_CLEARANCE`, `RT_UA` | empty | Optional Cloudflare clearance + matching browser User-Agent; only needed if logs show `upstream returned 403` |
| `RT_IMPERSONATE` | empty | Optional curl_cffi browser impersonation target (debugging aid for 403s) |
| `CATALOG_ONLY` | `1` | Serve browsing from the saved catalogue only |
| `LIVE_SEARCH` | `0` | Search upstream from the games page search box and add new results |
| `LIVE_MIN_INTERVAL` | `6` | Seconds between live upstream searches |
| `SEARCH_PER_PAGE` | `60` | Page size for search results on `/<source>/games/` |
| `AUTO_FETCH_ENABLED` | `1` | `0` disables the worker for all sources |
| `REFRESH_NOW_COOLDOWN_SECONDS` | `3600` | Minimum seconds between manual Refresh Now presses per source; `0` = unlimited |
| `AUTO_FETCH_POLL_SECONDS` | `15` | Worker polling interval |
| `AUTO_FETCH_JOBS_PER_POLL` | `4` | Jobs started per poll |
| `TOPIC_REFRESH_DAYS` | `7` | Default topic metadata age limit (site setting wins) |
| `OFFICIAL_NAMES` | `1` | Resolve official PS4 names by title ID for card titles; `0` keeps parsed release titles |
| `OFFICIAL_GITHUB_NAMES` | `1` | GitHub PlayStation-Titles fallback list; `0` disables it |
| `OFFICIAL_GITHUB_TTL_DAYS` | `7` | Age before the cached GitHub title list is re-downloaded |
| `OFFICIAL_COVERS` | `1` | Cover order: official icon (orbispatches, then Sony store) before the website topic image; `0` = website covers only |
| `UPSTREAM_CONCURRENCY` | `2` | Simultaneous upstream requests |
| `COVER_MAX_AGE_DAYS` | `30` | Cover re-download age |
| `NONE_RETRY_DAYS` | `7` | Retry delay for games without a cover |
| `TORRENT_CACHE_DAYS` | `30` | Cached `.torrent` lifetime |
| `LIST_PER_IP_MIN` | `60` | Listing requests per IP per minute |
| `IMG_PER_IP_MIN` | `300` | Cover requests per IP per minute |
| `DL_PER_IP_HOUR` | `20` | Torrent downloads per IP per hour |
| `DL_GLOBAL_HOUR` | `60` | Torrent downloads per hour, all clients |
| `TRANSLATE_URL` | set by Compose | LibreTranslate address; empty disables translation |
| `TRANSLATE_KEY` | empty | API key for a keyed LibreTranslate |
| `LOG_LEVEL` | `INFO` | Log verbosity |
| `ADMIN_TOKEN` | empty | When set, protects `/settings/` and `/sites/` (Basic/Bearer/header/form token); empty leaves admin pages open |
| `TRUST_PROXY` | `0` | Set to `1` only when behind a reverse proxy to trust `X-Forwarded-For` |
| `GUNICORN_CMD_ARGS` | unset | Extra gunicorn flags, for example `--access-logfile -` (restart/command change needed) |
| `DATA_DIR` | `/data` | Persistent volume root in compose (database, settings, torrents, caches) |
| `COVER_DIR` | `<DATA_DIR>/covers` | Cover images; explicitly setting it selects the legacy single-root layout (`DATA_DIR=COVER_DIR`) |
| `SITES_FILE` | `sites.json` | Built-in sources file |

Keep `.env` out of version control. Account-login variables from older setups are no longer read and can be deleted. `RT_CF_CLEARANCE`/`RT_UA` are optional anti-bot clearance only (see “No login needed” below).

## Endpoints

`<source>` is a key from `sites.json` (the default is `rt`). Page routes end with a slash; the same path without it answers `308` and redirects. Use the slash form in NULL_store.

### System

| Method and path | Returns |
| --- | --- |
| `GET /health/` | `{"status":"ok"}`, used by the container health check (exempt from rate limiting) |
| `GET /status/` | JSON per source: last refresh, errors, deep-scan page, queued jobs, next refresh in seconds |
| `GET /sites/` | Web UI to add/remove custom sites (`_sites.json`) and generate `null-store-ps4` source JSON |
| `GET /sites/nullstore.json` | Downloads the ready-to-use `null-store-ps4` JSON (`?base=...&source=...`) |
| `POST /sites/save/`, `POST /sites/delete/` | Saves or deletes a custom site and reloads `SITES` without restarting |
| `GET /settings/` | Web UI: every environment variable (description + default + current source) and the covers/titles cache buttons |
| `POST /settings/save/` | Saves changed settings as overrides in `runtime-settings.json`; applies immediately (worker on next poll) |
| `POST /settings/cache/<clear-covers\|update-covers\|clear-titles\|update-titles>/` | Clears or updates the covers/titles cache and queues the affected games for background refill |
| `POST /settings/reset/` | Removes all browser-saved overrides (values fall back to `.env`/defaults) |

When `ADMIN_TOKEN` is set, every `/settings/*` and `/sites/*` route above requires HTTP Basic Auth (token as password), a `Bearer`/`X-Admin-Token` header, or an `admin_token` form/query field, and otherwise returns `401`. All other routes (catalogue, covers, downloads, `/health/`, `/status/`) remain open.

### Catalogue and browsing

| Method and path | Returns |
| --- | --- |
| `GET /games/` and `/games/page/<n>/` | Combined catalogue of every source. Optional `?source=<key>` filters to one source. With only one source configured, it forwards to that source's page |
| `GET /<source>/games/` | The one page for browsers and NULL_store. Bare, it lists games by latest upstream activity first (new releases and bumped topics, like the forum listing; legacy entries fall back to topic-id order), ungrouped (what NULL_store reads), with the search box on top. Query: `q` (search words), `view=grid\|list`, `group=0\|1` (group releases of one game; default `1` when searching), `page`. Paged form: `/<source>/games/page/<n>/` |
| `GET /<source>/g/<group-id>/` | One game with all of its releases (editions, regions, versions) |
| `POST /<source>/refresh-now/` | Asks the worker to re-fetch the newest page now (worker picks it up within one poll cycle). At most once per `REFRESH_NOW_COOLDOWN_SECONDS` (`429` + `Retry-After` otherwise; `0` disables the cooldown). Redirects back |

### Game pages and files

| Method and path | Returns |
| --- | --- |
| `GET /<source>/t/<id>/` | Game page: title, cover, fields, translated description, download button, magnet link. Includes `nullstore-field` and `nullstore-description` meta tags for the PS4 app |
| `GET /<source>/t/<id>/magnet` | `{"magnet": "magnet:?xt=..."}` or an empty string, read from the topic page |
| `GET /<source>/t/<id>/tr` | `{"translated": bool, "desc": "...", "fields": {...}}` translated metadata (JSON) |
| `GET /<source>/dl/<id>.torrent` | The `.torrent` file. For magnet-only sources (RuTracker) it is built from the topic magnet link and cached after the first download, so the first request for a game can take a few seconds. Uses the download rate limits |
| `GET /<source>/img/<id>.jpg` | Cover image (queued for download if missing; `404` if the game has none). Cached for 7 days by clients |

### Parser tools

| Method and path | Returns |
| --- | --- |
| `GET /<source>/check/` | Report of title tokens the parser does not recognise, with a form to classify each one |
| `POST /<source>/check/apply/` | Saves a classification (`token`, `kind` = region, language, flag or ignore, optional `lname`) to `patterns.json` and applies it immediately |
| `POST /<source>/check/refresh/` | Reloads `patterns.json` after you edit it by hand |

Rate limits apply per client IP: `/dl/` paths use `DL_PER_IP_HOUR` and `DL_GLOBAL_HOUR`, `/img/` paths use `IMG_PER_IP_MIN`, and everything else uses `LIST_PER_IP_MIN`. Exceeded limits return `429` with `Retry-After`.

## Using it from NULL_store

Add a custom source on the PS4 with your mini-PC's LAN IP as the base, for example `http://192.168.0.199:8099`. Use the IP, not a `.local` name, because the PS4 does not resolve mDNS names reliably. The listing is `/rt/games/` and further pages are `/rt/games/page/{page}/`. HTTP is supported by the patched fork on its `dev` branch. Game pages and covers are fetched from the same base.

## No login needed (magnet links)

RuTracker only allows `.torrent` downloads for logged-in users, but topic pages show magnet links to guests. The built-in `rt` source therefore uses `"magnet_only": true` and needs **no RuTracker account** (no username/password, no session cookie):

- Listing, topic and cover pages are fetched without an account (plus the optional clearance cookie when the network is challenged).
- When a game's magnet link is known, the game page's download button links it directly (`<a class="download-button" href="magnet:…">`). Magnet-capable NULL_store builds parse that anchor and fetch the torrent details from peers themselves (BEP 9, v1 hashes), exactly like built-in magnet sources.
- If the magnet is not known when the page is rendered, the button falls back to `/rt/dl/<id>.torrent`. The bridge then takes the topic magnet link, finds peers through its trackers and the BitTorrent DHT, fetches just the torrent metadata (no game data), verifies `SHA1(info)` against the magnet infohash, wraps it in a valid `.torrent`, caches it for `TORRENT_CACHE_DAYS`, and serves it — which also keeps older NULL_store builds (without magnet support) working through that fallback.

The first server-built `.torrent` request for a game may take a few seconds while peers are found; later requests are instant from cache. If a swarm has no reachable peers, that request returns `502` and succeeds later once peers appear. You can raise the budget with `MAGNET_RESOLVE_TIMEOUT`.

One exception: some networks get HTTP 403 from Cloudflare for anonymous requests (the log line is `topic magnet fetch failed … upstream returned 403`, and `/status/` shows the same `last_error`). That is anti-bot filtering, not authentication. If it happens, copy the `cf_clearance` cookie and the exact User-Agent from a real browser session on the same network into `RT_CF_CLEARANCE` / `RT_UA` in `.env` and recreate the containers. No account session cookie is involved — the magnets remain the guest-visible ones.

## Refresh worker

The worker refreshes the newest listing page on an interval, walks older pages one at a time, and queues topic metadata and cover jobs. The web app serves cached data meanwhile, so opening a game never waits on the upstream site. Failed jobs retry with growing delays (up to 24 hours).

| `auto_fetch` setting | Purpose | Default |
| --- | --- | ---: |
| `enabled` | Enable the worker for this source | `true` |
| `latest_interval_seconds` | Refresh the first listing page | `1800` |
| `archive_interval_seconds` | Advance through older pages | `600` |
| `max_pages` | Deepest upstream listing page to visit | `20` |
| `topic_refresh_days` | Refresh cached topic metadata after this age | `7` |
| `enrichment_batch` | Topic and cover jobs queued per listing fetch | `24` |
| `workers` | Concurrent enrichment jobs for this source | `2` |

Keep intervals respectful of each site's rules and capacity.

## Adding another upstream

Add an object to `sites.json` with a unique key and `id`, `label`, `base`, listing selectors and route templates.

| Key | Meaning |
| --- | --- |
| `listing_url` | Listing page URL; placeholders `{base}`, `{page}`, `{offset}` |
| `per_page`, `merge_pages` | Items per upstream page; upstream pages merged into one served page |
| `item`, `title`, `id_regex`, `size`, `require_size` | CSS selectors for each row, its title link, topic id pattern and size; skip rows without a size when `require_size` is true |
| `topics_section`, `exclude_icons` | Forum listings only (RuTracker `viewforum`): keep only rows at/after the section row with this exact text (e.g. `Темы`), and always skip rows whose icon `src` contains a listed token (`folder_sticky`, `folder_announce`, `folder_lock`) — rules/announcements/pinned topics above the topics section, including pinned rows that carry a torrent size. Excluded ids are purged from the saved index on the next refresh |
| `magnet_only` | `true` to use the magnet link from the topic page (see above): linked directly on game pages and resolved into a `.torrent` server-side as fallback, instead of downloading one |
| `download_url`, `referer_url`, `torrent_magic` | For non-magnet sources: torrent URL template, referer to send, and the first byte(s) a real torrent starts with |
| `cover` | `topic_url`, CSS `selector` and `attrs` to read the image address from |
| `topic` | `url`, `title`, `magnet` selectors and optional `post_body` selector for the description area |
| `labels` | Per-site map of field labels to canonical names |
| `translation` | `source` and `target` language codes (default `ru` to `en`) |
| `search` | Live search: `url` (`{q}`, `{offset}`), row selectors, `per_page`, `pages` |
| `cookies` | Optional map of cookie names to env vars holding anti-bot clearance values (e.g. `{"cf_clearance": "RT_CF_CLEARANCE"}`); no account session |
| `user_agent_env`, `impersonate`, `impersonate_env`, `accept_language` | Request identity settings (`impersonate_env` names an env var overriding `impersonate`) |
| `auto_fetch` | Worker settings (table above) |

Selectors and labels are per site, so markup differences need no site-specific code. Sources need no account login; a site may optionally map an anti-bot clearance cookie (for example Cloudflare `cf_clearance`) to an environment variable via `cookies`, as `rt` does.

## Parser patterns and grouping

Release titles such as `[PS4] Game (EUR) [CUSA12345] [v1.05] [Multi]` are parsed into platform, edition, region, languages, version and flags. Releases of one game are grouped by normalised name and by shared title IDs (CUSA codes).

- Open `/<source>/check/` to see unrecognised tokens and classify them with the form. Choices are saved in `patterns.json` and apply immediately.
- Optional `aliases.json` in the data volume lists names that should be merged into one group, as arrays of name lists.

## Translation

When `TRANSLATE_URL` is set, Cyrillic descriptions and field values are translated through LibreTranslate and cached on disk by text hash. Game pages use only cached translations so they open instantly, and a background thread translates anything missing. The PS4 does not run page JavaScript, so translations must be cached before the HTML is generated.

## Data and backups

Everything persistent is in the `null-store-bridge-data` volume, mounted at `/data` (`DATA_DIR`); cover images live under `/data/covers` (`COVER_DIR`):

| Path | Content |
| --- | --- |
| `/data/bridge.sqlite3` | Catalogue index, topic metadata, job queue, refresh state |
| `/data/covers/<source>_<id>.jpg` etc. | Cached covers; `.none` marks games without one |
| `/data/torrents/` | Cached `.torrent` files |
| `/data/_tr_*.txt` | Translation cache |
| `/data/_patterns.json`, `/data/_aliases.json` | Parser overrides |
| `/data/_sites.json` | Custom sites added via `/sites/` |
| `/data/runtime-settings.json` | Overrides saved on `/settings/` (contains any secrets you entered there — treat like `.env`) |
| `/data/official/`, `/data/covers/official-covers/` | Per-CUSA official name and cover caches |

Upgrade note: volumes from the older layout (mounted at `/data/covers`, everything in that one directory) keep working — either set `COVER_DIR=/data/covers` explicitly (legacy single-root layout, `DATA_DIR=COVER_DIR`) or leave it unset and the bridge detects the existing `covers/bridge.sqlite3` and keeps using that directory as the data root. With a named volume the old files instead appear at the volume root (`/data/rt_<id>.jpg`); on startup the bridge moves those stranded cover files and the `official-covers/` cache into `/data/covers/` so existing covers are not lost. Fresh volumes use the `/data` layout above.

Back up the volume before upgrades:

```sh
docker run --rm -v null-store-bridge-data:/data -v "$PWD":/backup alpine tar czf /backup/bridge-data.tgz -C /data .
```

## Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| Page returns `308` | Missing trailing slash. Use `/rt/games/` |
| PS4 shows no games but a browser works | Use the LAN IP in the source, not a `.local` name; check the port is reachable |
| `502 upstream returned 403` (also `{"magnet":""}`) | Cloudflare is challenging anonymous requests from this network. Optionally set `RT_CF_CLEARANCE` + `RT_UA` from a real browser (see “No login needed”), recreate the containers, and retry; check `/status/` for the recorded error |
| `502` on `/dl/<id>.torrent` for a magnet-only source | No peer serving torrent metadata was found within `MAGNET_RESOLVE_TIMEOUT`. Try again later, or raise the timeout in `.env` |
| Game page has no description | Topic not fetched yet. The worker queues it on first view; force one with a refresh job or wait for the next poll |
| Descriptions still Russian | Check `TRANSLATE_URL` and that the `libretranslate` container is running; translations appear after the first background pass |
| `429 Too many requests` | A rate limit was hit; raise it in `.env` or set it to `0` on a private LAN |
| Catalogue stays small | Worker disabled, `max_pages` low, or intervals long in `sites.json`; see `/status/` |

## Tests

```sh
python -m pip install -r requirements.txt pytest
python -m pytest -q
```

## Security notes

The bridge stores no upstream account credentials. The admin pages (`/settings/`, `/sites/`) can optionally be protected with `ADMIN_TOKEN` (see Configuration); while it is empty they are open to anyone who can reach them, who could change settings, clear caches, or use a saved `RT_CF_CLEARANCE`. Secrets entered there are stored in `runtime-settings.json` in the data volume (file mode `0600`) and are never rendered back into the page. If you set `RT_CF_CLEARANCE`, treat both `.env` and `runtime-settings.json` as secrets: anyone holding them can pass Cloudflare checks from your IP until they expire. Run the bridge on a trusted LAN and do not forward port `8099` to the internet: anyone who can reach it can browse the catalogue and make it fetch upstream pages and resolve magnet links. If you ever expose it, put it behind a reverse proxy with authentication first.

## License

This project is licensed under the MIT License — see [LICENSE](LICENSE).