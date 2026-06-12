"""Stage 2: project creation -- the first write path.

The pattern these tests teach: hit the route like a browser would
(client.post with form data), then assert BOTH on the HTTP behaviour
(status, redirect, page content) AND on the database state. A green page
with a missing row, or a row behind an error page, are both bugs.
"""
from decimal import Decimal

from app.extensions import db
from app.forms import parse_decimal
from app.models import Project

VALID = {
    "name": "Marina Towers — Package 2",
    "employer": "Qatar Real Estate Co",
    "contractor": "Al-Bina Contracting WLL",
    "contract_ref": "C-2026-014",
    "currency": "qar",                    # lower case on purpose
    "contract_value": "48,500,000.00",    # thousands separators on purpose
    "retention_pct": "10",
}


def test_new_project_form_renders(client):
    response = client.get("/projects/new")
    assert response.status_code == 200
    assert b"Contract value" in response.data


def test_create_project_happy_path(client):
    response = client.post("/projects/new", data=VALID)
    assert response.status_code == 302  # PRG: success is a redirect

    project = db.session.scalars(db.select(Project)).one()
    assert project.currency == "QAR"                            # normalised
    assert project.contract_value == Decimal("48500000.00")     # commas stripped
    assert project.retention_pct == Decimal("10")
    assert project.contract_ref == "C-2026-014"

    follow = client.get(response.headers["Location"])
    assert "Marina Towers — Package 2".encode() in follow.data
    assert b"48,500,000.00" in follow.data   # the money filter at work
    assert "created.".encode() in follow.data  # flash survived the redirect


def test_missing_required_field_rerenders_with_error(client):
    response = client.post("/projects/new", data=dict(VALID, name=""))
    assert response.status_code == 400
    assert b"Project name is required." in response.data
    # nothing was written...
    assert db.session.scalars(db.select(Project)).first() is None
    # ...and the rest of the user's typing survived the round trip
    assert b"Qatar Real Estate Co" in response.data


def test_rejects_three_decimal_places_on_money(client):
    response = client.post(
        "/projects/new", data=dict(VALID, contract_value="100.555")
    )
    assert response.status_code == 400
    assert b"at most 2 decimal places" in response.data


def test_rejects_retention_over_100(client):
    response = client.post("/projects/new", data=dict(VALID, retention_pct="150"))
    assert response.status_code == 400
    assert db.session.scalars(db.select(Project)).first() is None


def test_rejects_nan_and_infinity(client):
    for sneaky in ("NaN", "Infinity", "-inf"):
        response = client.post(
            "/projects/new", data=dict(VALID, contract_value=sneaky)
        )
        assert response.status_code == 400, sneaky
    assert db.session.scalars(db.select(Project)).first() is None


def test_project_detail_404_for_unknown_id(client):
    assert client.get("/projects/999").status_code == 404


def test_parse_decimal_strips_thousands_separators():
    value, error = parse_decimal("1,234,567.89", places=2)
    assert error is None
    assert value == Decimal("1234567.89")


def test_parse_decimal_rejects_garbage():
    value, error = parse_decimal("12.3.4", places=2)
    assert value is None
    assert error


# ---- the retention cap field --------------------------------------------------


def test_create_project_with_retention_cap(client):
    response = client.post(
        "/projects/new", data=dict(VALID, retention_cap_pct="5")
    )
    assert response.status_code == 302
    project = db.session.scalars(db.select(Project)).one()
    assert project.retention_cap_pct == Decimal("5")
    # cap amount derives from contract value: 5% of 48,500,000
    assert project.retention_cap_amount == Decimal("2425000.00")


def test_blank_cap_means_no_limit(client):
    client.post("/projects/new", data=dict(VALID, retention_cap_pct="  "))
    project = db.session.scalars(db.select(Project)).one()
    assert project.retention_cap_pct is None
    assert project.retention_cap_amount is None


def test_cap_over_100_rejected(client):
    response = client.post(
        "/projects/new", data=dict(VALID, retention_cap_pct="120")
    )
    assert response.status_code == 400
    assert db.session.scalars(db.select(Project)).first() is None
