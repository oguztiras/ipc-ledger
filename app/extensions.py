"""Shared extension objects.

`db` lives here (not in `app/__init__.py`) so that models and blueprints can
import it without circular imports.

The PRAGMA listener below fixes a classic SQLite gotcha: SQLite does NOT
enforce foreign-key constraints unless each connection explicitly switches
the feature on. Without this, a certificate_lines row could point at a
deleted certificate and SQLite would not complain. We hook the engine's
connect event and enable enforcement on every connection.
"""
import sqlite3

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Declarative base for all models (SQLAlchemy 2.0 typed style)."""


db = SQLAlchemy(model_class=Base)


@event.listens_for(Engine, "connect")
def _enforce_sqlite_foreign_keys(dbapi_connection, connection_record):
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
