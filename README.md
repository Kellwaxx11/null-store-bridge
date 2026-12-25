# NULL_store Bridge

RuTracker source bridge for NULL_store. It serves game listings, translated topic details, covers, and torrent metadata to the PS4 app.

## Run with Docker Compose

1. Copy `.env.example` to `.env` and set `SECRET_PREFIX` to a long random value.
2. Set `RT_USERNAME` and `RT_PASSWORD` for RuTracker login, or set `RT_CF_CLEARANCE` and `RT_BB_SESSION` as cookie fallback.
3. Start the bridge and local translator:

   ```sh
   docker compose up -d --build
   ```

The bridge listens on port `8099`. Cached covers, metadata, and translations persist in the `null-store-bridge-data` Docker volume. The application prefix is the value of `SECRET_PREFIX`, for example `http://127.0.0.1:8099/<SECRET_PREFIX>/rt/games/`.

RuTracker account login may still require a valid Cloudflare clearance cookie when Cloudflare challenges the server.

## Tests

```sh
python -m pip install -r requirements.txt pytest
python -m pytest -q
```
