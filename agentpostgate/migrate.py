"""Additive schema migration, run at startup.

The gate has no migration framework: ``create_all`` creates missing tables but never touches existing
ones. This adds the columns a newer version introduced to tables created by an older one
(``ALTER TABLE ... ADD COLUMN``), and is a no-op when the schema is current. It only ever adds
columns: nothing is renamed, retyped or dropped, so existing data stays as it is.
"""

from __future__ import annotations

import logging

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.schema import Column

from .db import Base

log = logging.getLogger("agentpostgate")


def _literal(value) -> str | None:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return None


def _default_sql(column: Column) -> str | None:
    if column.server_default is not None:
        arg = getattr(column.server_default, "arg", None)
        if isinstance(arg, str):
            return _literal(arg) if not arg.isdigit() else arg
        if arg is not None:
            return str(getattr(arg, "text", arg))
    default = column.default
    if default is not None and getattr(default, "is_scalar", False):
        return _literal(default.arg)
    return None


def column_ddl(column: Column, engine: Engine) -> str:
    """``name TYPE [NOT NULL] [DEFAULT x]`` for ``ALTER TABLE ... ADD COLUMN``."""
    ddl = f'"{column.name}" {column.type.compile(dialect=engine.dialect)}'
    default = _default_sql(column)
    if default is not None:
        ddl += f" DEFAULT {default}"
    if not column.nullable:
        if default is None:  # SQLite refuses NOT NULL without a default on existing rows
            log.warning("Column %s.%s added as nullable: it has no default.", column.table.name, column.name)
        else:
            ddl += " NOT NULL"
    return ddl


def add_missing_columns(engine: Engine) -> list[str]:
    """Add every model column missing from an existing table. Returns ``["table.column", ...]`` added."""
    added: list[str] = []
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            present = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in present or column.primary_key:
                    continue
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN {column_ddl(column, engine)}'))
                added.append(f"{table.name}.{column.name}")
    if added:
        log.warning("Database schema updated: added %s.", ", ".join(added))
    return added
