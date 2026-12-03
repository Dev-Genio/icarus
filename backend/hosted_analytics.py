import argparse
import os
import secrets
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from .neon_store import PublishedDatabase


def initialize_hosted_analytics(db):
    db.execute("""
        CREATE SCHEMA IF NOT EXISTS icarus_metrics;
        SET LOCAL search_path TO icarus_metrics, pg_catalog;
        CREATE TABLE IF NOT EXISTS analytics_visits (
            id text PRIMARY KEY, visitor_id text NOT NULL, started_at text NOT NULL, last_seen text NOT NULL,
            language text NOT NULL, timezone text NOT NULL, device text NOT NULL, referrer text NOT NULL
        );
        CREATE INDEX IF NOT EXISTS analytics_visits_seen ON analytics_visits(last_seen);
        CREATE TABLE IF NOT EXISTS analytics_browser_counts (
            browser_id text NOT NULL, day text NOT NULL, last_seen text NOT NULL, PRIMARY KEY (browser_id, day)
        );
        CREATE INDEX IF NOT EXISTS analytics_browser_day ON analytics_browser_counts(day);
        CREATE INDEX IF NOT EXISTS analytics_browser_seen ON analytics_browser_counts(last_seen);
        CREATE TABLE IF NOT EXISTS analytics_browser_preferences (
            browser_id text PRIMARY KEY, language text NOT NULL, timezone text NOT NULL, day text NOT NULL
        );
        CREATE TABLE IF NOT EXISTS analytics_lifetime (
            singleton integer PRIMARY KEY CHECK (singleton=1), registers bytea NOT NULL
        );
        CREATE TABLE IF NOT EXISTS analytics_pages (
            id text PRIMARY KEY, visit_id text NOT NULL REFERENCES analytics_visits(id) ON DELETE CASCADE,
            visible_seconds integer NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS analytics_pages_visit ON analytics_pages(visit_id);
        CREATE TABLE IF NOT EXISTS analytics_clicks (
            page_id text NOT NULL REFERENCES analytics_pages(id) ON DELETE CASCADE,
            action text NOT NULL, count integer NOT NULL, PRIMARY KEY (page_id, action)
        );
        CREATE TABLE IF NOT EXISTS stats_sessions (token_hash text PRIMARY KEY, expires_at text NOT NULL);
        CREATE TABLE IF NOT EXISTS launch_alert_signups (email text PRIMARY KEY NOT NULL, signed_up_at text NOT NULL);
        CREATE INDEX IF NOT EXISTS launch_signups_recent_idx ON launch_alert_signups(signed_up_at DESC, email);
    """)


@contextmanager
def open_hosted_analytics(url, *, read=False):
    with psycopg.connect(url, connect_timeout=5, row_factory=dict_row) as db:
        if read:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY; "
                       "SET LOCAL search_path TO icarus_metrics, pg_catalog")
        else:
            db.execute("""
                SET LOCAL search_path TO icarus_metrics, pg_catalog;
                SET LOCAL statement_timeout TO '5s';
                SELECT pg_advisory_xact_lock(9417102027);
            """)
        yield PublishedDatabase(db, None)


def provision(url, credential_file):
    role = "icarus_vercel"
    password = secrets.token_urlsafe(30)
    address = urlsplit(url)
    host = address.netloc.rsplit("@", 1)[-1]
    credential = urlunsplit(address._replace(netloc=f"{role}:{password}@{host}"))
    descriptor = os.open(credential_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with psycopg.connect(url, connect_timeout=8) as db:
            initialize_hosted_analytics(db)
            db.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))
            db.execute("""
                GRANT USAGE ON SCHEMA icarus, icarus_metrics TO icarus_vercel;
                GRANT SELECT ON ALL TABLES IN SCHEMA icarus TO icarus_vercel;
                GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA icarus_metrics TO icarus_vercel;
            """)
        os.write(descriptor, (credential + "\n").encode())
    except BaseException:
        credential_file.unlink()
        raise
    finally:
        os.close(descriptor)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create the restricted Icarus hosting role in Neon.")
    parser.add_argument("credential_file", type=Path)
    args = parser.parse_args()
    url = os.environ.get("DATABASE_URL")
    if not url:
        parser.error("Load the Neon owner connection as DATABASE_URL first.")
    try:
        provision(url, args.credential_file)
    except psycopg.Error as error:
        raise SystemExit(f"Hosting role setup failed ({type(error).__name__}, {error.sqlstate}).") from None
    print("Created the hosting role and saved its restricted credential.")
