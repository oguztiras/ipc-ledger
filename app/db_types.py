"""Exact decimal arithmetic and storage.

Why this module exists: money must never be a float. Binary floats cannot
represent most decimal fractions (0.1 + 0.2 == 0.30000000000000004), and an
Interim Payment Certificate that is out by a fils is a certificate the
checking QS bounces. SQLite makes this worse: it has no true DECIMAL column
type, so SQLAlchemy's generic Numeric quietly stores a REAL (a float) when
the backend is SQLite.

The fix is `SqliteDecimal`: values are `decimal.Decimal` everywhere in
Python, and are persisted as exact *scaled integers* -- 2.68 at scale=2 is
stored as the integer 268. Integers round-trip exactly; nothing drifts.

Rounding convention for the whole application: ROUND_HALF_UP at the stated
scale -- the rounding a QS expects because it is what Excel does. Python's
own default (banker's rounding, half-to-even) would quietly disagree with
the spreadsheet being checked against.
"""
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import types

TWO_DP = Decimal("0.01")


def quantize_money(value: Decimal) -> Decimal:
    """Round a Decimal to 2 d.p. using commercial (half-up) rounding."""
    return value.quantize(TWO_DP, rounding=ROUND_HALF_UP)


class SqliteDecimal(types.TypeDecorator):
    """Store a fixed-scale Decimal as an exact scaled BigInteger.

    scale=2 -> 1234567.89 is stored as 123456789
    scale=3 ->     12.345 is stored as 12345

    BigInteger gives headroom of ~9.2e18 minor units -- comfortably more
    than any contract value this tool will ever see.
    """

    impl = types.BigInteger
    cache_ok = True

    def __init__(self, scale: int):
        super().__init__()
        self.scale = scale

    def process_bind_param(self, value, dialect):
        """Python -> database. Accepts Decimal (preferred), int, or str."""
        if value is None:
            return None
        d = value if isinstance(value, Decimal) else Decimal(str(value))
        return int(d.scaleb(self.scale).to_integral_value(rounding=ROUND_HALF_UP))

    def process_result_value(self, value, dialect):
        """Database -> Python. Always returns a Decimal."""
        if value is None:
            return None
        return Decimal(value).scaleb(-self.scale)
