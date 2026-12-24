"""Acesso SQLite do serviço OMR."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3
from typing import Iterator


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize(path: Path, retention_days: int) -> None:
    with connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS classes (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS students (
                id TEXT PRIMARY KEY,
                class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                series TEXT NOT NULL,
                call_number INTEGER NOT NULL CHECK (call_number BETWEEN 0 AND 99),
                registration TEXT,
                UNIQUE(class_id, call_number)
            );
            CREATE TABLE IF NOT EXISTS exams (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                question_count INTEGER NOT NULL,
                choice_count INTEGER NOT NULL,
                answer_key_json TEXT NOT NULL,
                weights_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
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
            );
            CREATE TABLE IF NOT EXISTS sheets (
                id TEXT PRIMARY KEY,
                exam_id TEXT NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
                class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
                student_id TEXT NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                layout_id TEXT NOT NULL,
                job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL,
                UNIQUE(exam_id, student_id)
            );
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
                UNIQUE(exam_id, class_id, sha256)
            );
            CREATE INDEX IF NOT EXISTS scans_exam_class_created
                ON scans(exam_id, class_id, created_at);
            """
        )
        exam_columns = {row["name"] for row in connection.execute("PRAGMA table_info(exams)").fetchall()}
        if "annulled_policy" not in exam_columns:
            connection.execute("ALTER TABLE exams ADD COLUMN annulled_policy TEXT NOT NULL DEFAULT 'credit'")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(scans)").fetchall()}
        if "overlay_path" not in columns:
            connection.execute("ALTER TABLE scans ADD COLUMN overlay_path TEXT")
        if "sheet_id" not in columns:
            connection.execute("ALTER TABLE scans ADD COLUMN sheet_id TEXT REFERENCES sheets(id) ON DELETE SET NULL")
        if retention_days > 0:
            cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).isoformat()
            connection.execute("DELETE FROM scans WHERE created_at < ?", (cutoff,))
