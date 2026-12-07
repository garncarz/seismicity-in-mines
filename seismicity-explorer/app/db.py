import json
from pathlib import Path

import psycopg
from flask import current_app


def connect() -> psycopg.Connection:
    return psycopg.connect(**current_app.config["DATABASE"])


def migrate() -> None:
    migrations = (
        (1, "001_initial.sql"),
        (2, "002_panel_exclude_from_processing.sql"),
    )
    with connect() as connection:
        connection.execute("CREATE EXTENSION IF NOT EXISTS postgis")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        for version, filename in migrations:
            applied = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE version = %s", (version,)
            ).fetchone()
            if not applied:
                migration = Path(__file__).parent / "migrations" / filename
                connection.execute(migration.read_text())
                connection.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s)", (version,)
                )


def geojson_value(value: str | None) -> dict | None:
    return json.loads(value) if value is not None else None
