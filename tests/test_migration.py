"""The additive startup migration on a database created by the previous version."""

from __future__ import annotations

import sqlite3

from sqlalchemy import create_engine

from agentpostgate.config import Config
from agentpostgate.context import AppContext
from agentpostgate.db import Base
from agentpostgate.migrate import add_missing_columns

# The profiles table exactly as version 0.1.0 created it.
OLD_PROFILES = """
CREATE TABLE profiles (
    id INTEGER NOT NULL,
    name VARCHAR(64) NOT NULL,
    description TEXT NOT NULL,
    enabled BOOLEAN NOT NULL,
    ig_session TEXT,
    expected_username VARCHAR(64) NOT NULL,
    device JSON,
    dry_run BOOLEAN NOT NULL,
    ig_state JSON NOT NULL,
    account JSON,
    policies JSON NOT NULL,
    inbound JSON NOT NULL,
    required_disclosure VARCHAR(200) NOT NULL,
    auto_captions BOOLEAN NOT NULL,
    notify_mode VARCHAR(8) NOT NULL,
    last_write_at DATETIME,
    next_write_gap FLOAT NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (name)
)
"""
NEW_COLUMNS = {"backend", "graph_flavor", "graph_token", "graph_token_expires_at", "graph_user_id", "graph_app_id",
               "graph_app_secret", "graph_state", "ai_label"}


def _old_database(path):
    """Every table of the old schema: profiles from its old DDL, the unchanged ones from the metadata."""
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        conn.exec_driver_sql(OLD_PROFILES)
    unchanged = [t for name, t in Base.metadata.tables.items() if name not in ("profiles", "staged_media")]
    Base.metadata.create_all(engine, tables=unchanged)
    engine.dispose()
    con = sqlite3.connect(path)
    con.execute("INSERT INTO profiles (name, description, enabled, ig_session, expected_username, dry_run, ig_state, "
                "policies, inbound, required_disclosure, auto_captions, notify_mode, next_write_gap, created_at, "
                "updated_at) VALUES ('nova', 'kept', 1, 'enc:v1:x', 'nova_test', 0, '{}', '{}', '{}', '', 0, 'add', "
                "0, '2026-12-01 10:00:00', '2026-12-01 10:00:00')")
    con.commit()
    con.close()


def _columns(path):
    con = sqlite3.connect(path)
    try:
        return {row[1]: row for row in con.execute("PRAGMA table_info(profiles)")}
    finally:
        con.close()


def test_startup_adds_missing_columns_to_an_old_database(tmp_path):
    db_path = tmp_path / "agentpostgate.db"
    _old_database(db_path)
    assert not NEW_COLUMNS & set(_columns(db_path))
    ctx = AppContext(Config(data_dir=tmp_path, admin_password="test-password-123", secret_key="k",
                            worker_enabled=False))
    ctx.init_db()
    columns = _columns(db_path)
    assert NEW_COLUMNS <= set(columns)
    assert columns["backend"][3] == 1 and columns["ai_label"][3] == 1  # NOT NULL (with defaults)
    con = sqlite3.connect(db_path)
    row = con.execute("SELECT name, description, ig_session, auto_captions, backend, graph_flavor, ai_label, "
                      "graph_token FROM profiles").fetchone()
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    assert row == ("nova", "kept", "enc:v1:x", 0, "app", "instagram", 1, None)
    assert "staged_media" in tables
    # idempotent: a second start adds nothing and keeps working
    assert add_missing_columns(ctx.engine) == []
    ctx.init_db()
    from agentpostgate.models import Profile  # noqa: PLC0415

    with ctx.session() as db:
        p = db.query(Profile).one()
        assert p.backend == "app" and p.ai_label is True and p.graph_state is None
    ctx.close()


def test_current_schema_needs_nothing(tmp_path):
    ctx = AppContext(Config(data_dir=tmp_path, admin_password="test-password-123", secret_key="k",
                            worker_enabled=False))
    ctx.init_db()
    assert add_missing_columns(ctx.engine) == []
    ctx.close()
