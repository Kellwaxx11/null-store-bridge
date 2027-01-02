"""SQLite persistence shared by the web app and the refresh worker."""

import json
import os
import sqlite3
import time
from contextlib import contextmanager


class BridgeStore:
    def __init__(self, data_dir):
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "bridge.sqlite3")
        self._init_db()

    @staticmethod
    def _configure(db):
        """Apply the concurrency pragmas to *every* connection, so the
        gunicorn threads and the refresh worker (separate process) wait
        on each other's locks instead of failing with
        ``database is locked``."""
        db.execute("PRAGMA journal_mode=WAL").fetchone()
        db.execute("PRAGMA synchronous=NORMAL").fetchone()
        db.execute("PRAGMA busy_timeout=5000").fetchone()

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        self._configure(db)
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _init_db(self):
        with self.connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS index_entries (
                    site TEXT NOT NULL, iid TEXT NOT NULL, title TEXT NOT NULL,
                    size TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL,
                    activity_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(site, iid)
                );
                CREATE TABLE IF NOT EXISTS topic_meta (
                    site TEXT NOT NULL, iid TEXT NOT NULL,
                    fields_json TEXT NOT NULL DEFAULT '{}', cusa_json TEXT NOT NULL DEFAULT '[]',
                    description TEXT NOT NULL DEFAULT '', topic_title TEXT NOT NULL DEFAULT '',
                    official_name TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(site, iid)
                );
                CREATE TABLE IF NOT EXISTS refresh_jobs (
                    site TEXT NOT NULL, iid TEXT NOT NULL, kind TEXT NOT NULL,
                    next_due REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    locked_until REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(site, iid, kind)
                );
                CREATE INDEX IF NOT EXISTS refresh_jobs_due
                    ON refresh_jobs(next_due, locked_until);
                CREATE TABLE IF NOT EXISTS refresh_state (
                    site TEXT PRIMARY KEY, state_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS bridge_meta (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                """
            )
            columns = {row[1] for row in db.execute("PRAGMA table_info(index_entries)")}
            if "activity_at" not in columns:
                db.execute(
                    "ALTER TABLE index_entries ADD COLUMN activity_at REAL NOT NULL DEFAULT 0"
                )
            meta_columns = {row[1] for row in db.execute("PRAGMA table_info(topic_meta)")}
            if "official_name" not in meta_columns:
                db.execute(
                    "ALTER TABLE topic_meta ADD COLUMN official_name TEXT NOT NULL DEFAULT ''"
                )

    def migrate_json_once(self, sites, data_dir):
        """Import the old per-site JSON files once; SQLite is authoritative after this."""
        with self.connect() as db:
            if db.execute("SELECT 1 FROM bridge_meta WHERE key='json_migration_v1'").fetchone():
                return
            now = time.time()
            for name in sites:
                for iid, value in self._read_json(os.path.join(data_dir, f"_index_{name}.json")).items():
                    if not isinstance(value, list) or not value or not value[0]:
                        continue
                    db.execute(
                        "INSERT OR IGNORE INTO index_entries(site,iid,title,size,updated_at) VALUES(?,?,?,?,?)",
                        (name, str(iid), str(value[0]), str(value[1]) if len(value) > 1 else "", now),
                    )
                for iid, value in self._read_json(os.path.join(data_dir, f"_meta_{name}.json")).items():
                    if not isinstance(value, dict):
                        continue
                    db.execute(
                        """INSERT OR IGNORE INTO topic_meta
                           (site,iid,fields_json,cusa_json,description,topic_title,updated_at)
                           VALUES(?,?,?,?,?,?,?)""",
                        # updated_at=0 forces the refresh worker to re-enrich migrated records.
                        (name, str(iid), json.dumps(value.get("fields", {}), ensure_ascii=False),
                         json.dumps(value.get("cusa", []), ensure_ascii=False),
                         str(value.get("description", "")), str(value.get("topic_title", "")), 0),
                    )
            db.execute("INSERT INTO bridge_meta(key,value) VALUES('json_migration_v1',?)", (str(now),))

    @staticmethod
    def _read_json(path):
        try:
            with open(path, encoding="utf-8") as handle:
                value = json.load(handle)
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def load_index(self, site):
        with self.connect() as db:
            rows = db.execute(
                "SELECT iid,title,size,activity_at FROM index_entries WHERE site=?"
                " ORDER BY activity_at DESC, CAST(iid AS INTEGER) DESC",
                (site,),
            ).fetchall()
        return {
            row["iid"]: [row["title"], row["size"], float(row["activity_at"] or 0)]
            for row in rows
        }

    def update_index(self, site, items, activity_at=None):
        now = time.time()
        base = now if activity_at is None else float(activity_at)
        with self.connect() as db:
            db.executemany(
                """INSERT INTO index_entries(site,iid,title,size,updated_at,activity_at)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(site,iid) DO UPDATE SET title=excluded.title,
                   size=excluded.size,
                   updated_at=CASE WHEN index_entries.title!=excluded.title
                                   OR index_entries.size!=excluded.size
                                   THEN excluded.updated_at ELSE index_entries.updated_at END,
                   activity_at=excluded.activity_at""",
                [
                    (site, str(iid), str(title), str(size or ""), now, base - pos * 0.001)
                    for pos, (iid, title, size) in enumerate(items)
                ],
            )

    def delete_entries(self, site, iids):
        """Delete index rows (plus metadata/jobs) for excluded topics.

        Returns how many index rows were removed.
        """
        ids = [str(i) for i in iids]
        if not ids:
            return 0
        deleted = 0
        with self.connect() as db:
            for iid in ids:
                cur = db.execute(
                    "DELETE FROM index_entries WHERE site=? AND iid=?", (site, iid)
                )
                deleted += max(0, cur.rowcount)
                db.execute("DELETE FROM topic_meta WHERE site=? AND iid=?", (site, iid))
                db.execute("DELETE FROM refresh_jobs WHERE site=? AND iid=?", (site, iid))
        return deleted

    def load_meta(self, site):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM topic_meta WHERE site=?", (site,)).fetchall()
        result = {}
        for row in rows:
            try:
                fields = json.loads(row["fields_json"])
                cusa = json.loads(row["cusa_json"])
            except ValueError:
                fields, cusa = {}, []
            result[row["iid"]] = {
                "fields": fields if isinstance(fields, dict) else {},
                "cusa": cusa if isinstance(cusa, list) else [],
                "description": row["description"],
                "topic_title": row["topic_title"],
                "official_name": row["official_name"] or "",
                "_updated_at": row["updated_at"],
            }
        return result

    def get_index_entry(self, site, iid):
        with self.connect() as db:
            row = db.execute(
                "SELECT title,size FROM index_entries WHERE site=? AND iid=?", (site, str(iid))
            ).fetchone()
        return [row["title"], row["size"]] if row else None

    def get_meta(self, site, iid):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM topic_meta WHERE site=? AND iid=?", (site, str(iid))
            ).fetchone()
        if not row:
            return None
        try:
            fields = json.loads(row["fields_json"])
            cusa = json.loads(row["cusa_json"])
        except ValueError:
            fields, cusa = {}, []
        return {
            "fields": fields if isinstance(fields, dict) else {},
            "cusa": cusa if isinstance(cusa, list) else [],
            "description": row["description"],
            "topic_title": row["topic_title"],
            "official_name": row["official_name"] or "",
            "_updated_at": row["updated_at"],
        }

    def revision(self, site):
        with self.connect() as db:
            row = db.execute(
                """SELECT MAX(updated_at) FROM (
                     SELECT updated_at FROM index_entries WHERE site=?
                     UNION ALL SELECT updated_at FROM topic_meta WHERE site=?
                   )""",
                (site, site),
            ).fetchone()
        return float(row[0] or 0)

    def activity_revision(self, site):
        with self.connect() as db:
            row = db.execute(
                "SELECT MAX(activity_at) FROM index_entries WHERE site=?", (site,)
            ).fetchone()
        return float(row[0] or 0)

    def save_meta(self, site, iid, fields, cusa, description, topic_title, official_name=None):
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT fields_json,cusa_json,description,topic_title,official_name"
                " FROM topic_meta WHERE site=? AND iid=?",
                (site, str(iid)),
            ).fetchone()
            old_fields, old_cusa = {}, []
            if old:
                try:
                    old_fields = json.loads(old["fields_json"])
                    old_cusa = json.loads(old["cusa_json"])
                except ValueError:
                    pass
            merged_fields = dict(old_fields) if isinstance(old_fields, dict) else {}
            merged_fields.update(fields)
            merged_cusa = sorted(set((old_cusa if isinstance(old_cusa, list) else []) + list(cusa)))
            merged_official = (
                str(official_name) if official_name is not None
                else ((old["official_name"] or "") if old else "")
            )
            db.execute(
                """INSERT INTO topic_meta
                   (site,iid,fields_json,cusa_json,description,topic_title,official_name,updated_at)
                   VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(site,iid) DO UPDATE SET fields_json=excluded.fields_json,
                   cusa_json=excluded.cusa_json,description=excluded.description,
                   topic_title=excluded.topic_title,official_name=excluded.official_name,
                   updated_at=excluded.updated_at""",
                (site, str(iid), json.dumps(merged_fields, ensure_ascii=False),
                 json.dumps(merged_cusa, ensure_ascii=False),
                 description or (old["description"] if old else ""),
                 topic_title or (old["topic_title"] if old else ""),
                 merged_official, now),
            )

    def enqueue(self, site, iid, kind, due=None):
        due = time.time() if due is None else float(due)
        with self.connect() as db:
            db.execute(
                """INSERT INTO refresh_jobs(site,iid,kind,next_due) VALUES(?,?,?,?)
                   ON CONFLICT(site,iid,kind) DO NOTHING""",
                (site, str(iid), kind, due),
            )

    def enqueue_many(self, site, iids, kind, due=None):
        """Queue one job kind for many topics in a single transaction.
        Returns how many topic ids were given (duplicates removed)."""
        due = time.time() if due is None else float(due)
        unique = list(dict.fromkeys(str(i) for i in iids))
        if not unique:
            return 0
        with self.connect() as db:
            db.executemany(
                """INSERT INTO refresh_jobs(site,iid,kind,next_due) VALUES(?,?,?,?)
                   ON CONFLICT(site,iid,kind) DO NOTHING""",
                [(site, iid, kind, due) for iid in unique],
            )
        return len(unique)

    def clear_official_names(self, site=None):
        """Blank every stored official name (titles cache maintenance).
        updated_at is bumped so cached release groups are rebuilt."""
        now = time.time()
        with self.connect() as db:
            if site:
                cur = db.execute(
                    "UPDATE topic_meta SET official_name='', updated_at=?"
                    " WHERE site=? AND official_name<>''",
                    (now, site),
                )
            else:
                cur = db.execute(
                    "UPDATE topic_meta SET official_name='', updated_at=?"
                    " WHERE official_name<>''",
                    (now,),
                )
            return max(0, cur.rowcount)

    def job_exists(self, site, iid, kind):
        with self.connect() as db:
            row = db.execute(
                "SELECT 1 FROM refresh_jobs WHERE site=? AND iid=? AND kind=?",
                (site, str(iid), kind),
            ).fetchone()
        return row is not None

    def claim_job(self, lease_seconds=300):
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT site,iid,kind,attempts FROM refresh_jobs
                   WHERE next_due<=? AND locked_until<=? ORDER BY next_due LIMIT 1""",
                (now, now),
            ).fetchone()
            if not row:
                return None
            db.execute(
                "UPDATE refresh_jobs SET locked_until=?,attempts=attempts+1 WHERE site=? AND iid=? AND kind=?",
                (now + lease_seconds, row["site"], row["iid"], row["kind"]),
            )
            return dict(row)

    def finish_job(self, job, error=""):
        with self.connect() as db:
            if not error:
                db.execute("DELETE FROM refresh_jobs WHERE site=? AND iid=? AND kind=?",
                           (job["site"], job["iid"], job["kind"]))
                return
            delay = min(3600 * 24, 60 * (2 ** min(job["attempts"], 10)))
            db.execute(
                """UPDATE refresh_jobs SET next_due=?,locked_until=0,last_error=?
                   WHERE site=? AND iid=? AND kind=?""",
                (time.time() + delay, str(error)[:500], job["site"], job["iid"], job["kind"]),
            )

    def job_count(self, site):
        with self.connect() as db:
            row = db.execute("SELECT COUNT(*) FROM refresh_jobs WHERE site=?", (site,)).fetchone()
        return int(row[0])

    def get_state(self, site):
        with self.connect() as db:
            row = db.execute("SELECT state_json FROM refresh_state WHERE site=?", (site,)).fetchone()
        if not row:
            return {}
        try:
            state = json.loads(row["state_json"])
            return state if isinstance(state, dict) else {}
        except ValueError:
            return {}

    def update_state(self, site, **updates):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state_json FROM refresh_state WHERE site=?", (site,)).fetchone()
            state = {}
            if row:
                try:
                    state = json.loads(row["state_json"])
                except ValueError:
                    pass
            if not isinstance(state, dict):
                state = {}
            state.update(updates)
            db.execute(
                "INSERT INTO refresh_state(site,state_json) VALUES(?,?) "
                "ON CONFLICT(site) DO UPDATE SET state_json=excluded.state_json",
                (site, json.dumps(state, ensure_ascii=False)),
            )
            return state
