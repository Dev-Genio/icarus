"""Publish the dashboard's read data without moving collector or visitor state."""

import json
import logging
import sqlite3
from contextlib import ExitStack, contextmanager

import psycopg
from psycopg.rows import dict_row

from .emotions import expressed_emotion
from .hashtags import extract_hashtags
from .store import database, now, stamp


# Only fields used by the public API are copied to Neon.
TABLES = {
    "events": ("id", "id title category location lat:double lon:double summary url publisher occurred_at"),
    "news_topics": ("event_id", "event_id topic"),
    "event_reports": ("url", "url event_id title publisher reported_at"),
    "event_stories": ("event_id", "event_id story_id"),
    "event_story_tags": ("event_id tag", "event_id tag"),
    "event_discussion_links": ("event_id platform source_id", "event_id platform source_id title url"),
    "reactions": ("platform source_id event_id", "platform source_id event_id person_category sentiment reaction url "
                  "posted_at analysis_method sentiment_target sentiment_reason context_reviewed:integer author_name "
                  "decision_context emotion emotion_method hashtags"),
    "regional_trends": ("region keyword started_at", "region keyword label started_at observed_at volume previous_volume previous_at"),
    "trend_articles": ("region keyword started_at url", "region keyword started_at url"),
    "trend_article_dates": ("url", "url"),
    "nmt_title_translations": ("language original", "language original translated"),
    "source_state": ("source", "source state detail updated_at"),
}


def connect(url, read=False):
    db = psycopg.connect(url, connect_timeout=5, keepalives_idle=30, keepalives_interval=10,
                         keepalives_count=3, row_factory=dict_row)
    try:
        transaction = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY;" if read else ""
        timeout = "12s" if read else "60s"
        db.execute(f"""{transaction}
            SET LOCAL search_path TO icarus, pg_catalog;
            SET LOCAL statement_timeout TO '{timeout}';
        """)
        return db
    except BaseException:
        db.close()
        raise


class PublishedDatabase:
    postgres = True

    def __init__(self, db, as_of):
        self.db, self.as_of = db, as_of

    def execute(self, statement, params=()):
        # The read transaction is already open. Shared queries use SQLite's parameter spelling.
        if statement == "BEGIN":
            return None
        return self.db.execute(statement.replace("?", "%s"), params)

    def executemany(self, statement, params):
        with self.db.cursor() as cursor:
            cursor.executemany(statement.replace("?", "%s"), params)


class PublicationUnavailable(Exception):
    pass


@contextmanager
def open_public_data(path, url=None):
    with ExitStack() as stack:
        publication = None
        if url:
            try:
                db = stack.enter_context(connect(url, read=True))
                row = db.execute("SELECT as_of FROM icarus.publication WHERE singleton=1").fetchone()
                if row:
                    publication = PublishedDatabase(db, row["as_of"])
            except (psycopg.OperationalError, psycopg.errors.UndefinedTable) as error:
                logging.warning("Neon data unavailable (%s); using local data.", type(error).__name__)
        if publication is not None:
            yield publication
        elif path is not None:
            yield stack.enter_context(database(path))
        else:
            raise PublicationUnavailable("No published Icarus data is available.")


def initialize_publication(db):
    db.execute("CREATE SCHEMA IF NOT EXISTS icarus")
    db.execute("CREATE TABLE IF NOT EXISTS publication (singleton integer PRIMARY KEY, as_of text NOT NULL)")
    for table, (keys, layout) in TABLES.items():
        definitions = []
        for field in layout.split():
            column, _, sql_type = field.partition(":")
            definitions.append(f"{column} {'double precision' if sql_type == 'double' else sql_type or 'text'}")
        if table in {"events", "event_reports"}:
            body = "title || ' ' || publisher"
            if table == "events":
                body += " || ' ' || summary || ' ' || coalesce(location, '')"
            definitions.append(f"search_document tsvector GENERATED ALWAYS AS (to_tsvector('simple', {body})) STORED")
        definitions.append(f"PRIMARY KEY ({', '.join(keys.split())})")
        db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(definitions)})")
    db.execute("""
        DO $grant$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='icarus_vercel') THEN
                IF NOT has_table_privilege('icarus_vercel', 'icarus.nmt_title_translations', 'SELECT') THEN
                    GRANT SELECT ON icarus.nmt_title_translations TO icarus_vercel;
                END IF;
            END IF;
        END;
        $grant$;
        ALTER TABLE reactions ADD COLUMN IF NOT EXISTS hashtags text;
        CREATE INDEX IF NOT EXISTS events_search_idx ON events USING gin(search_document);
        CREATE INDEX IF NOT EXISTS event_reports_search_idx ON event_reports USING gin(search_document);
        CREATE INDEX IF NOT EXISTS events_time_idx ON events(occurred_at DESC, id);
        CREATE INDEX IF NOT EXISTS events_url_idx ON events(url);
        CREATE INDEX IF NOT EXISTS reports_event_time_idx ON event_reports(event_id, reported_at DESC);
        CREATE INDEX IF NOT EXISTS stories_canonical_idx ON event_stories(story_id);
        CREATE INDEX IF NOT EXISTS tags_lookup_idx ON event_story_tags(lower(tag));
        CREATE INDEX IF NOT EXISTS reactions_time_idx ON reactions(posted_at, event_id);
        CREATE INDEX IF NOT EXISTS reactions_event_time_idx ON reactions(event_id, posted_at DESC);
        CREATE INDEX IF NOT EXISTS trends_started_idx ON regional_trends(started_at);
        CREATE INDEX IF NOT EXISTS trend_articles_url_idx ON trend_articles(url);
    """)


def public_rows(local, table, columns):
    if table == "reactions":
        for row in local.execute(f"""
            SELECT {columns.removesuffix(", hashtags")}, source_text FROM reactions WHERE analysis_method != 'excluded'
        """):
            reaction = dict(row)
            source_text = reaction.pop("source_text")
            text = reaction["reaction"] if source_text is None else source_text
            if reaction["emotion"] is None:
                if emotion := expressed_emotion(text):
                    reaction.update(emotion=emotion, emotion_method="explicit")
            yield (*reaction.values(), json.dumps(extract_hashtags(text), ensure_ascii=False))
    else:
        yield from local.execute(f"SELECT {columns} FROM {table}")


def synchronize_table(db, local, table, keys, layout):
    fields = [field.split(":")[0] for field in layout.split()]
    key_columns = keys.split()
    columns = ", ".join(fields)
    index = ", ".join(key_columns)
    stage = f"incoming_{table}"
    db.execute(f"CREATE TEMP TABLE {stage} ON COMMIT DROP AS SELECT {columns} FROM {table} WITH NO DATA")
    count = 0
    with db.cursor().copy(f"COPY {stage} ({columns}) FROM STDIN") as copy:
        for row in public_rows(local, table, columns):
            copy.write_row(tuple(value.replace("\x00", "\ufffd") if isinstance(value, str) else value for value in row))
            count += 1
    changes = [field for field in fields if field not in key_columns]
    conflict = "DO NOTHING"
    if changes:
        setters = ", ".join(f"{field}=excluded.{field}" for field in changes)
        current = ", ".join(f"{table}.{field}" for field in changes)
        incoming = ", ".join(f"excluded.{field}" for field in changes)
        conflict = f"DO UPDATE SET {setters} WHERE ROW({current}) IS DISTINCT FROM ROW({incoming})"
    db.execute(f"INSERT INTO {table} ({columns}) SELECT {columns} FROM {stage} ON CONFLICT ({index}) {conflict}")
    match = " AND ".join(f"incoming.{key}={table}.{key}" for key in key_columns)
    db.execute(f"DELETE FROM {table} WHERE NOT EXISTS (SELECT 1 FROM {stage} incoming WHERE {match})")
    return count


def publish(path, url):
    with connect(url) as db:
        if not db.execute("SELECT pg_try_advisory_xact_lock(9417102026) AS acquired").fetchone()["acquired"]:
            return None
        schema = db.execute("""
            SELECT to_regclass('icarus.publication') IS NOT NULL AND EXISTS (
                SELECT 1 FROM pg_attribute
                WHERE attrelid=to_regclass('icarus.reactions')
                    AND attname='hashtags' AND NOT attisdropped
            ) AS ready
        """).fetchone()
        if not schema["ready"]:
            initialize_publication(db)
            db.commit()
            db.execute("SET LOCAL search_path TO icarus, pg_catalog; SET LOCAL statement_timeout TO '60s';")
            if not db.execute("SELECT pg_try_advisory_xact_lock(9417102026) AS acquired").fetchone()["acquired"]:
                return None
        with database(path) as local:
            local.execute("BEGIN")
            if not local.execute("SELECT 1 FROM events LIMIT 1").fetchone():
                return None
            counts = {table: synchronize_table(db, local, table, keys, layout)
                      for table, (keys, layout) in TABLES.items()}
        db.execute("""
            INSERT INTO publication VALUES (1, %s)
            ON CONFLICT (singleton) DO UPDATE SET as_of=excluded.as_of
        """, (stamp(now()),))
        return counts


def publish_loop(path, url, stop):
    while not stop.is_set():
        try:
            publish(path, url)
        except (OSError, psycopg.Error, sqlite3.Error) as error:
            logging.warning("Neon publication failed (%s). Keeping the previous publication.", type(error).__name__)
        stop.wait(60)
