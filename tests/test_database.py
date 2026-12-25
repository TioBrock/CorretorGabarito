from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from omr_api.database import normalize_database_url, resolve_database_url


class DatabaseUrlTests(unittest.TestCase):
    def test_normalizes_postgres_schemes_for_psycopg(self) -> None:
        self.assertEqual(
            normalize_database_url("postgres://user:pass@localhost:5432/omr"),
            "postgresql://user:pass@localhost:5432/omr",
        )
        self.assertEqual(
            normalize_database_url("postgresql+psycopg://user:pass@localhost:5432/omr"),
            "postgresql://user:pass@localhost:5432/omr",
        )

    def test_requires_tls_for_remote_neon_host(self) -> None:
        url = normalize_database_url(
            "postgresql://user:pass@ep-exemplo-pooler.us-east-2.aws.neon.tech/neondb"
        )
        self.assertEqual(
            url,
            "postgresql://user:pass@ep-exemplo-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require",
        )

    def test_preserves_existing_sslmode(self) -> None:
        url = normalize_database_url(
            "postgresql://user:pass@ep-exemplo.neon.tech/neondb?sslmode=verify-full&channel_binding=require"
        )
        self.assertEqual(
            url,
            "postgresql://user:pass@ep-exemplo.neon.tech/neondb?sslmode=verify-full&channel_binding=require",
        )

    def test_local_host_does_not_force_sslmode(self) -> None:
        self.assertEqual(
            normalize_database_url("postgresql://user:pass@127.0.0.1:5432/omr"),
            "postgresql://user:pass@127.0.0.1:5432/omr",
        )

    def test_rejects_sqlite_and_missing_url(self) -> None:
        with self.assertRaises(ValueError):
            normalize_database_url("sqlite:///data/corretor.sqlite3")
        with self.assertRaises(ValueError):
            normalize_database_url("")

    def test_resolve_prefers_omr_database_url(self) -> None:
        env = {
            "OMR_DATABASE_URL": "postgresql://user:pass@localhost:5432/omr_omr",
            "DATABASE_URL": "postgresql://user:pass@localhost:5432/omr_generic",
        }
        with patch.dict(os.environ, env, clear=False):
            self.assertEqual(resolve_database_url(), env["OMR_DATABASE_URL"])
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://user:pass@localhost:5432/omr_generic"}, clear=True):
            self.assertEqual(resolve_database_url(), "postgresql://user:pass@localhost:5432/omr_generic")
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                resolve_database_url()


if __name__ == "__main__":
    unittest.main()
