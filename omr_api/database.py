"""Acesso PostgreSQL (Neon) do serviço OMR."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
try:
    from dotenv import load_dotenv

    load_dotenv(_ENV_FILE, override=False)
except ImportError:  # pragma: no cover - dependência opcional em instalações antigas
    pass

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_SCHEMA_LOCK_KEY = 671_204_921

_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS classes (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS students (
        id TEXT PRIMARY KEY,
        class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        series TEXT NOT NULL,
        call_number INTEGER NOT NULL CHECK (call_number BETWEEN 0 AND 99),
        registration TEXT,
        UNIQUE (class_id, call_number)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS exams (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        question_count INTEGER NOT NULL,
        choice_count INTEGER NOT NULL,
        answer_key_json TEXT NOT NULL,
        weights_json TEXT NOT NULL,
        annulled_policy TEXT NOT NULL DEFAULT 'credit',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        progress INTEGER NOT NULL DEFAULT 0,
        total INTEGER NOT NULL DEFAULT 0,
        report_json TEXT NOT NULL DEFAULT '[]',
        output_path TEXT,
        created_at TEXT NOT NULL,
        finished_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sheets (
        id TEXT PRIMARY KEY,
        exam_id TEXT NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
        class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
        student_id TEXT NOT NULL REFERENCES students(id) ON DELETE CASCADE,
        layout_id TEXT NOT NULL,
        job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL,
        UNIQUE (exam_id, student_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS scans (
        id TEXT PRIMARY KEY,
        exam_id TEXT NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
        class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
        student_id TEXT REFERENCES students(id) ON DELETE SET NULL,
        sheet_id TEXT REFERENCES sheets(id) ON DELETE SET NULL,
        sha256 TEXT NOT NULL,
        overlay_path TEXT,
        original_result_json TEXT NOT NULL,
        result_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        reviewed_at TEXT,
        UNIQUE (exam_id, class_id, sha256)
    )
    """,
    "ALTER TABLE exams ADD COLUMN IF NOT EXISTS annulled_policy TEXT NOT NULL DEFAULT 'credit'",
    "ALTER TABLE scans ADD COLUMN IF NOT EXISTS overlay_path TEXT",
    "ALTER TABLE scans ADD COLUMN IF NOT EXISTS sheet_id TEXT REFERENCES sheets(id) ON DELETE SET NULL",
    "CREATE INDEX IF NOT EXISTS scans_exam_class_created ON scans (exam_id, class_id, created_at)",
    "CREATE INDEX IF NOT EXISTS scans_exam_student ON scans (exam_id, student_id)",
)


def normalize_database_url(value: str | None) -> str:
    """Normaliza a URL do PostgreSQL e exige TLS fora de localhost."""
    raw = (value or "").strip()
    if not raw:
        raise ValueError(
            "Configure OMR_DATABASE_URL (ou DATABASE_URL) com a URL PostgreSQL do Neon, "
            "por exemplo postgresql://usuario:senha@host.neon.tech/neondb?sslmode=require."
        )
    if raw.startswith("sqlite:"):
        raise ValueError("O SQLite foi removido deste serviço; use uma URL PostgreSQL (Neon).")
    for prefix in ("postgresql+psycopg://", "postgresql+psycopg2://", "postgres://"):
        if raw.startswith(prefix):
            raw = "postgresql://" + raw[len(prefix):]
            break
    if not raw.startswith("postgresql://"):
        raise ValueError("A URL do banco deve começar com postgresql:// (ou postgres://).")
    parts = urlsplit(raw)
    if not parts.hostname:
        raise ValueError("A URL do banco não informa o host PostgreSQL.")
    query = parts.query.lower()
    has_sslmode = any(item.split("=", 1)[0].strip() == "sslmode" for item in query.split("&") if item)
    if parts.hostname not in _LOCAL_HOSTS and not has_sslmode:
        raw = f"{raw}{'&' if parts.query else '?'}sslmode=require"
    return raw


def resolve_database_url(explicit: str | None = None) -> str:
    """Resolve a URL do banco a partir do argumento ou do ambiente."""
    raw = explicit or os.environ.get("OMR_DATABASE_URL") or os.environ.get("DATABASE_URL")
    return normalize_database_url(raw)


@contextmanager
def connect(database_url: str) -> Iterator[Connection[dict[str, Any]]]:
    connection = psycopg.connect(
        database_url,
        row_factory=dict_row,
        connect_timeout=15,
        prepare_threshold=None,
        application_name="corretor-gabarito",
    )
    try:
        yield connection
        connection.commit()
    except BaseException:
        try:
            connection.rollback()
        except Exception:
            pass
        raise
    finally:
        connection.close()


def initialize(database_url: str, retention_days: int) -> None:
    with connect(database_url) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK_KEY,))
        for statement in _SCHEMA_STATEMENTS:
            connection.execute(statement)
        if retention_days > 0:
            cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).isoformat()
            connection.execute("DELETE FROM scans WHERE created_at < %s", (cutoff,))
