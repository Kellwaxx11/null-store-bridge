# NULL_store Bridge

A configurable source bridge for NULL_store. Each upstream catalog is defined in `sites.json`; the bridge serves listings, metadata, descriptions, covers, and download metadata through the same source API.

## Run with Docker Compose

1. Copy `.env.example` to `.env` and set the source credentials you use.
2. Set credentials or cookies for each upstream that needs authentication. The checked-in `.env.example` contains only empty placeholders.
3. Start the bridge and local translator:

   ```sh
   docker compose up -d --build
   ```

The bridge listens on port `8099`. SQLite state, covers, and translation cache persist in the `null-store-bridge-data` Docker volume. The root catalogue combines cached entries from configured scrapers: `http://127.0.0.1:8099/games/`. Use its source filter to view one scraper, or open a source directly at `/rt/games/`.

Compose runs a separate refresh worker. It refreshes the newest listing on a configured interval, walks older pages at a slower pace, and queues topic metadata and cover refreshes. The web app serves cached metadata while those jobs run, so opening a game does not need to wait for the upstream site. Failed jobs retry with increasing delays. `/status/` reports source refresh times, errors, page position, and queued work; `/health/` is the container health endpoint.

Open `/auth/` in a desktop or Android browser to update RuTracker cookies manually. Copy `cf_clearance` and `bb_session` from the browser's cookie storage and paste them into the form. It tests the connection, updates `.env`, and updates the running bridge and worker without a restart. The browser pages show a warning when a source check reports an authentication failure. The PS4 Catalog source window checks the bridge status during catalogue refresh and shows the same warning.

The cookie form is served over the bridge's HTTP connection. Use it only on a trusted home network, and do not share the cookie values.

## Adding another upstream

Add a site object to `sites.json` with a unique key and `id`, `label`, `base`, listing selectors, and route templates. The `auto_fetch` block controls polling and enrichment for that site. Optional `topic`, `cover`, and `search` blocks describe its corresponding pages. Selectors and field labels are per site, so markup differences do not need RuTracker-specific code.

For authenticated sites, configure `login` with `url`, `username_env`, `password_env`, and form `fields`; optional `encoding`, `success_cookie`, and `session_seconds` control form login behavior. Or define a `cookies` map from cookie names to environment variable names. Login and configured cookies are both supported, with cookies used as a fallback if a login session fails. Put credentials only in the local `.env` file.

Refresh options per site:

| Setting | Purpose | Default |
| --- | --- | ---: |
| `enabled` | Enable the worker for this source | `true` |
| `latest_interval_seconds` | Refresh the first listing page | `1800` |
| `archive_interval_seconds` | Advance through older pages | `600` |
| `max_pages` | Deepest upstream listing page to visit | `20` |
| `topic_refresh_days` | Refresh cached topic metadata after this age | `7` |
| `enrichment_batch` | Maximum topic and cover jobs queued per listing fetch | `24` |
| `workers` | Concurrent enrichment jobs for this source | `2` |

`AUTO_FETCH_ENABLED=0` disables the worker globally. Keep refresh intervals respectful of each site's rules and capacity.

Some sites may still require a valid anti-bot clearance cookie even after a successful account login.

## Tests

```sh
python -m pip install -r requirements.txt pytest
python -m pytest -q
```
