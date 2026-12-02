"""Database schema, pool bootstrap."""
import os

import psycopg
from psycopg_pool import ConnectionPool

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://ccdev:ccdev@127.0.0.1:5432/ccdev"
)
FORMS_SCHEMA = os.environ.get("FORMS_SCHEMA", "forms")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS form_definition (
    id            uuid PRIMARY KEY,
    name          text NOT NULL,
    description   text NOT NULL DEFAULT '',
    definition    jsonb,
    revision      integer NOT NULL DEFAULT 0,
    status        text NOT NULL DEFAULT 'draft',
    updated_at    timestamptz NOT NULL DEFAULT now(),
    updated_by    text NOT NULL DEFAULT '',
    CONSTRAINT form_status_chk CHECK (status IN ('draft','published')),
    CONSTRAINT form_rev_chk CHECK (revision >= 0)
);

CREATE TABLE IF NOT EXISTS form_version (
    id               uuid PRIMARY KEY,
    form_id          uuid NOT NULL REFERENCES form_definition(id) ON DELETE CASCADE,
    revision         integer NOT NULL,
    definition       jsonb NOT NULL,
    definition_hash  text NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    created_by       text NOT NULL DEFAULT '',
    published_engine text NOT NULL DEFAULT 'compiled',
    UNIQUE (form_id, revision)
);

CREATE TABLE IF NOT EXISTS plan_entry (
    version_id       uuid PRIMARY KEY REFERENCES form_version(id) ON DELETE CASCADE,
    definition_hash  text NOT NULL,
    engine_version   integer NOT NULL,
    plan             jsonb,
    status           text NOT NULL DEFAULT 'pending',
    built_at         timestamptz,
    build_ms         numeric,
    verified_probes  integer NOT NULL DEFAULT 0,
    verify_detail    jsonb,
    CONSTRAINT plan_status_chk CHECK (status IN ('pending','ready','failed'))
);

CREATE TABLE IF NOT EXISTS draft (
    id             uuid PRIMARY KEY,
    form_id        uuid NOT NULL REFERENCES form_definition(id) ON DELETE CASCADE,
    version_id     uuid NOT NULL REFERENCES form_version(id) ON DELETE CASCADE,
    answers        jsonb NOT NULL DEFAULT '{}'::jsonb,
    stash          jsonb NOT NULL DEFAULT '{}'::jsonb,
    revision       integer NOT NULL DEFAULT 0,
    created_by     text NOT NULL DEFAULT '',
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS submission (
    id              uuid PRIMARY KEY,
    form_id         uuid NOT NULL REFERENCES form_definition(id) ON DELETE CASCADE,
    version_id      uuid NOT NULL REFERENCES form_version(id) ON DELETE CASCADE,
    version_revision integer NOT NULL,
    draft_id        uuid REFERENCES draft(id) ON DELETE SET NULL,
    draft_revision  integer NOT NULL,
    request_no      text NOT NULL,
    payload_hash    text NOT NULL,
    answers         jsonb NOT NULL,
    effective       jsonb NOT NULL,
    engine_used     text NOT NULL DEFAULT 'compiled',
    created_by      text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (created_by, request_no)
);

CREATE INDEX IF NOT EXISTS submission_form_idx ON submission(form_id, created_at DESC);

CREATE TABLE IF NOT EXISTS bench_run (
    id           uuid PRIMARY KEY,
    version_id   uuid NOT NULL REFERENCES form_version(id) ON DELETE CASCADE,
    mode         text NOT NULL,
    fills        integer NOT NULL,
    branches     integer NOT NULL,
    total_ms     numeric NOT NULL,
    per_fill_ms  numeric NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- Test records (coverage / regression runs) are flagged so they never appear
-- in the formal submission list or the designer's form list.
ALTER TABLE submission ADD COLUMN IF NOT EXISTS is_test boolean NOT NULL DEFAULT false;
ALTER TABLE form_definition ADD COLUMN IF NOT EXISTS is_test boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS coverage_regression (
    id                   uuid PRIMARY KEY,
    form_id              uuid NOT NULL REFERENCES form_definition(id) ON DELETE CASCADE,
    version_id           uuid NOT NULL REFERENCES form_version(id) ON DELETE CASCADE,
    name                 text NOT NULL DEFAULT '',
    definition_fingerprint jsonb NOT NULL,
    cases                jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_by           text NOT NULL DEFAULT '',
    created_at           timestamptz NOT NULL DEFAULT now()
);
"""

_pool: ConnectionPool | None = None


def _configure(conn):
    with conn.cursor() as cur:
        cur.execute(f"SET search_path TO {FORMS_SCHEMA}, public")
    conn.commit()


def get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            DATABASE_URL,
            min_size=1,
            max_size=8,
            configure=_configure,
            open=True,
        )
        _install_schema(_pool)
    return _pool


def _install_schema(pool: ConnectionPool):
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {FORMS_SCHEMA}")
        conn.commit()
    with pool.connection() as conn:
        _configure(conn)
        with conn.cursor() as cur:
            cur.execute(SCHEMA_SQL)
        conn.commit()


def close_pool():
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def ensure_schema(conn: psycopg.Connection):
    with conn.cursor() as cur:
        cur.execute(SCHEMA_SQL)
    conn.commit()
