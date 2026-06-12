"""Boot-level checks: the app builds, the schema exists, pages render."""
from decimal import Decimal

from sqlalchemy import inspect

from app.extensions import db
from app.models import Project


def test_all_core_tables_exist(app):
    names = set(inspect(db.engine).get_table_names())
    assert {"projects", "boq_items", "certificates", "certificate_lines"} <= names


def test_index_shows_empty_state(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"No projects yet" in response.data


def test_index_lists_projects_with_formatted_money(client):
    db.session.add(Project(
        name="Marina Towers", employer="Qatar Real Estate Co",
        contractor="Al-Bina Contracting", currency="QAR",
        contract_value=Decimal("48500000.00"), retention_pct=Decimal("10.00"),
    ))
    db.session.commit()

    response = client.get("/")
    assert b"Marina Towers" in response.data
    assert b"48,500,000.00" in response.data
