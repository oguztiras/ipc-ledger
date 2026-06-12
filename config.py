"""Application configuration.

A relative sqlite:/// path is resolved by Flask-SQLAlchemy into the Flask
`instance/` folder -- the conventional home for data that belongs to this
installation rather than to the codebase (it is .gitignore'd).
"""
import os


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me")
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL", "sqlite:///ipc.sqlite")
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # uploads capped at 5 MB; Flask answers 413 beyond it
