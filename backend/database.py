import os
import sqlite3
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg.IntegrityError)

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY, email TEXT UNIQUE, password TEXT, profile TEXT NOT NULL,
        cart TEXT DEFAULT '{}', rules TEXT DEFAULT '{}', version INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS previews (
        id TEXT PRIMARY KEY, uid TEXT REFERENCES users(id), snapshot TEXT,
        created DOUBLE PRECISION, expires DOUBLE PRECISION, stage INTEGER DEFAULT 0,
        challenge TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS orders (
        id TEXT PRIMARY KEY, uid TEXT REFERENCES users(id), snapshot TEXT,
        created DOUBLE PRECISION, cancelled INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS password_resets (
        uid TEXT PRIMARY KEY REFERENCES users(id), token_hash TEXT UNIQUE,
        requested_at BIGINT NOT NULL, expires BIGINT,
        session_version INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS oauth_records (
        kind TEXT NOT NULL, key TEXT NOT NULL, payload TEXT NOT NULL,
        expires BIGINT, family TEXT, PRIMARY KEY (kind, key)
    )""",
    "CREATE INDEX IF NOT EXISTS oauth_records_family ON oauth_records(family)",
    "CREATE INDEX IF NOT EXISTS oauth_records_expiry ON oauth_records(expires)",
)


class PostgresSession:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, parameters=()):
        return self.connection.execute(query.replace("?", "%s"), parameters)


@contextmanager
def db(*, lock_user=None):
    url = os.getenv("DATABASE_URL")
    if url:
        # Unnamed statements also work with transaction-mode Postgres poolers.
        with psycopg.connect(
            url, row_factory=dict_row, connect_timeout=10, prepare_threshold=None
        ) as connection:
            session = PostgresSession(connection)
            session.execute("SET LOCAL search_path TO twiggy")
            if lock_user is not None:
                session.execute(
                    "SELECT id FROM users WHERE id=? FOR UPDATE", (lock_user,)
                )
            yield session
        return

    connection = sqlite3.connect(os.getenv("DB_PATH", "twiggy.db"), timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
    finally:
        connection.close()


def setup():
    with db() as connection:
        if os.getenv("DATABASE_URL"):
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtext('twiggy-schema'))"
            )
            connection.execute("CREATE SCHEMA IF NOT EXISTS twiggy")
            connection.execute("REVOKE ALL ON SCHEMA twiggy FROM PUBLIC")
        for statement in SCHEMA:
            connection.execute(statement)
