"""The decimal layer is load-bearing: if these fail, no certificate can be
trusted, so they are the first tests in the repo."""
from decimal import Decimal

from app.db_types import SqliteDecimal, quantize_money
from app.extensions import db
from app.models import Project


def test_bind_scales_decimal_to_exact_integer():
    t = SqliteDecimal(2)
    # 2.675 is the classic float trap: float(2.675) is really 2.67499...,
    # so float-based rounding gives 2.67. Decimal + HALF_UP gives 2.68.
    assert t.process_bind_param(Decimal("2.675"), None) == 268
    assert t.process_bind_param(Decimal("1234567.89"), None) == 123456789
    assert t.process_bind_param(None, None) is None


def test_result_restores_decimal_exactly():
    t = SqliteDecimal(2)
    assert t.process_result_value(268, None) == Decimal("2.68")
    assert t.process_result_value(None, None) is None


def test_three_dp_scale_for_quantities():
    t = SqliteDecimal(3)
    assert t.process_bind_param(Decimal("12.345"), None) == 12345
    assert t.process_result_value(12345, None) == Decimal("12.345")


def test_quantize_money_rounds_half_up():
    assert quantize_money(Decimal("10.005")) == Decimal("10.01")
    assert quantize_money(Decimal("10.004")) == Decimal("10.00")


def test_money_round_trips_through_the_database(app):
    p = Project(
        name="T", employer="E", contractor="C", currency="QAR",
        contract_value=Decimal("9876543.21"), retention_pct=Decimal("10.00"),
    )
    db.session.add(p)
    db.session.commit()
    db.session.expire_all()  # force a re-read from SQLite, not the cache

    got = db.session.get(Project, p.id)
    assert got.contract_value == Decimal("9876543.21")
    assert isinstance(got.contract_value, Decimal)
