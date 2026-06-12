"""Shared pytest fixtures.

The app fixture builds a throwaway application wired to an IN-MEMORY SQLite
database ("sqlite://" with no path) -- created fresh for every test, gone
when it ends. Tests never touch the real instance/ipc.sqlite file.
"""
from decimal import Decimal

import pytest

from app import create_app
from app.extensions import db
from app.models import Project


@pytest.fixture()
def app():
    app = create_app(
        {"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://"}
    )
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def project(app):
    """A committed project, ready to receive a bill."""
    p = Project(
        name="Corniche Substation",
        employer="Public Works Authority",
        contractor="Delta JV",
        currency="QAR",
        contract_value=Decimal("100000.00"),
        retention_pct=Decimal("10.00"),
    )
    db.session.add(p)
    db.session.commit()
    return p


@pytest.fixture()
def project_with_bill(project):
    """The golden-scenario bill (same numbers as test_valuation.py)."""
    from app.models import BoQItem

    items = [
        ("A.01", "Excavation in all soils", "m3", "1200", "18.50"),
        ("A.02", "Blinding concrete 75mm", "m2", "450.5", "32.00"),
        ("B.01", "Reinforced concrete C40", "m3", "890.250", "615.75"),
    ]
    for order, (code, desc, unit, qty, rate) in enumerate(items):
        db.session.add(BoQItem(
            project_id=project.id, item_code=code, description=desc,
            unit=unit, contract_qty=Decimal(qty), unit_rate=Decimal(rate),
            sort_order=order,
        ))
    db.session.commit()
    return project
