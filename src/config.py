"""Shared path settings used by the web app and the helper modules.

Layout (default): the persistent volume is mounted at ``/data``
(``DATA_DIR``). Catalogue/settings/cache state lives directly under
``DATA_DIR`` (``bridge.sqlite3``, ``runtime-settings.json``,
``torrents/``, ...), while cover images live under
``COVER_DIR = DATA_DIR/covers``.

Backwards compatibility: explicitly setting ``COVER_DIR`` (the old
single-root layout, e.g. ``COVER_DIR=/data/covers`` with the volume
mounted at ``/data``) makes ``DATA_DIR`` equal to ``COVER_DIR``, so an
existing volume keeps working unchanged. The same applies when a legacy
volume mounted at ``/data`` already has its database under ``covers/``
and none at the top level yet: the old directory is kept as the data
root instead of starting an empty catalogue.
"""

import os

_EXPLICIT_COVER_DIR = os.environ.get("COVER_DIR") or None
_EXPLICIT_DATA_DIR = os.environ.get("DATA_DIR") or None

if _EXPLICIT_COVER_DIR:
    DATA_DIR = _EXPLICIT_COVER_DIR
    COVER_DIR = _EXPLICIT_COVER_DIR
else:
    DATA_DIR = _EXPLICIT_DATA_DIR or "/data"
    COVER_DIR = os.path.join(DATA_DIR, "covers")
    if (
        not os.path.exists(os.path.join(DATA_DIR, "bridge.sqlite3"))
        and os.path.exists(os.path.join(COVER_DIR, "bridge.sqlite3"))
    ):
        # Legacy volume from the /data/covers mount era: keep using the
        # old root rather than silently starting over with an empty DB.
        DATA_DIR = COVER_DIR

# Optional admin token for /settings/ and /sites/ (see runtime_settings
# for the dynamic, browser-editable override).
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
