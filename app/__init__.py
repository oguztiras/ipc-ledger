"""Application factory.

create_app() builds and configures the Flask application. Keeping
construction inside a function (the "app factory" pattern) means tests can
build a throwaway app wired to an in-memory database, while run.py builds
the real one against the SQLite file in instance/.
"""
import os

import click
from flask import Flask

from .extensions import db


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object("config.Config")
    if test_config:
        app.config.update(test_config)

    os.makedirs(app.instance_path, exist_ok=True)

    db.init_app(app)

    from . import models  # noqa: F401  -- registers the tables with SQLAlchemy
    from .certificate_routes import bp as certificates_bp
    from .routes import bp

    app.register_blueprint(bp)
    app.register_blueprint(certificates_bp)

    @app.template_filter("money")
    def money(value):
        """Format a Decimal as a grouped 2 d.p. figure: 1234567.5 -> 1,234,567.50"""
        if value is None:
            return "\u2014"
        return f"{value:,.2f}"

    @app.template_filter("qty")
    def qty(value):
        """Format a quantity: up to 3 d.p., trailing zeros trimmed."""
        if value is None:
            return "\u2014"
        text = f"{value:,.3f}".rstrip("0").rstrip(".")
        return text or "0"

    @app.template_filter("qty_plain")
    def qty_plain(value):
        """Quantity for an <input>: plain decimal, no thousands separators."""
        if value is None:
            return ""
        text = f"{value:.3f}".rstrip("0").rstrip(".")
        return text or "0"

    @app.cli.command("init-db")
    def init_db() -> None:
        """Create all database tables (idempotent)."""
        db.create_all()
        click.echo(f"Database ready at {db.engine.url}")

    return app
