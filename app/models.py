"""The data model -- the filing cabinet.

Four tables carry the whole core workflow:

    projects ---< boq_items
        |             |
        '---< certificates ---< certificate_lines >---'

A CertificateLine records exactly ONE fact: the cumulative quantity of one
BoQ item measured up to one certificate. Everything a certificate prints --
this-period quantities, line values, retention, carryover, net payable --
is arithmetic on those facts (performed by the valuation engine, Stage 4),
never data typed in twice. Single source of truth; derived figures cannot
disagree with their inputs.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db_types import SqliteDecimal, quantize_money
from .extensions import db

MONEY = SqliteDecimal(2)  # currency amounts
QTY = SqliteDecimal(3)    # quantities (m3, t, nr ...) -- 3 d.p. covers normal bills
RATE = SqliteDecimal(2)   # unit rates
PCT = SqliteDecimal(2)    # percentages stored as points: 10.00 means 10%


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Project(db.Model):
    """One construction contract: the parties, the value, the retention terms."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    employer: Mapped[str] = mapped_column(String(200))
    contractor: Mapped[str] = mapped_column(String(200))
    contract_ref: Mapped[Optional[str]] = mapped_column(String(100))
    currency: Mapped[str] = mapped_column(String(8))
    contract_value: Mapped[Decimal] = mapped_column(MONEY)
    retention_pct: Mapped[Decimal] = mapped_column(PCT, default=Decimal("10.00"))
    # Optional limit of retention, as a % of contract value (None = no cap).
    retention_cap_pct: Mapped[Optional[Decimal]] = mapped_column(PCT)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    boq_items: Mapped[list["BoQItem"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="BoQItem.sort_order",
    )
    certificates: Mapped[list["Certificate"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="Certificate.number",
    )

    @property
    def boq_locked(self) -> bool:
        """Rates freeze the moment certified work exists against them.

        Core scope has no variations or repricing: once certificate 1
        exists, retroactively editing a rate would silently rewrite
        certified history -- exactly the spreadsheet failure mode this
        tool is built against.
        """
        return len(self.certificates) > 0

    @property
    def boq_total(self) -> Decimal:
        """The bill cast: the sum of quantized line amounts.

        Often NOT equal to the contract value (lump-sum adjustments,
        rounding in the tender) -- the UI shows the difference instead of
        pretending they match.
        """
        return sum(
            (item.contract_amount for item in self.boq_items), Decimal("0.00")
        )

    @property
    def retention_cap_amount(self) -> Optional[Decimal]:
        """The limit of retention as money, or None when uncapped.

        Computed here, NOT in the engine: the engine takes a plain amount
        so it never needs to know what a contract value is.
        """
        if self.retention_cap_pct is None:
            return None
        return quantize_money(
            self.contract_value * self.retention_cap_pct / Decimal("100")
        )

    @property
    def latest_issued(self) -> "Certificate | None":
        issued = [c for c in self.certificates if c.is_issued]
        return issued[-1] if issued else None

    @property
    def percent_complete(self) -> Optional[Decimal]:
        """Latest certified work done as a % of contract value (1 d.p.),
        or None until something has been issued. Sourced from the issued
        SNAPSHOT, so the dashboard always agrees with the documents."""
        latest = self.latest_issued
        if latest is None or not self.contract_value:
            return None
        ratio = (latest.cumulative_work_done / self.contract_value) * Decimal("100")
        return ratio.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)

    @property
    def draft_certificate(self) -> "Certificate | None":
        """The open draft, if any (the workflow allows at most one)."""
        return next(
            (c for c in self.certificates if c.status == "draft"), None
        )

    def __repr__(self) -> str:
        return f"<Project {self.id} {self.name!r}>"


class BoQItem(db.Model):
    """One priced line of the Bill of Quantities."""

    __tablename__ = "boq_items"
    __table_args__ = (
        UniqueConstraint("project_id", "item_code", name="uq_boq_item_project_code"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    item_code: Mapped[str] = mapped_column(String(50))
    description: Mapped[str] = mapped_column(Text)
    unit: Mapped[str] = mapped_column(String(20))
    contract_qty: Mapped[Decimal] = mapped_column(QTY)
    unit_rate: Mapped[Decimal] = mapped_column(RATE)
    sort_order: Mapped[int] = mapped_column(default=0)

    project: Mapped["Project"] = relationship(back_populates="boq_items")

    @property
    def contract_amount(self) -> Decimal:
        """Contract qty x rate, quantized so the printed bill casts."""
        return quantize_money(self.contract_qty * self.unit_rate)

    def __repr__(self) -> str:
        return f"<BoQItem {self.item_code} {self.contract_qty} {self.unit} @ {self.unit_rate}>"


class Certificate(db.Model):
    """One Interim Payment Certificate.

    While status == 'draft', money figures are recomputed live from the
    lines. At the moment of issue the five summary columns are written and
    the record is frozen: a certificate is a commercial document, and its
    stored history must never move when later data changes. That snapshot
    IS the audit trail.
    """

    __tablename__ = "certificates"
    __table_args__ = (
        UniqueConstraint("project_id", "number", name="uq_certificate_project_number"),
        CheckConstraint("status IN ('draft', 'issued')", name="ck_certificate_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    number: Mapped[int] = mapped_column()
    period_ending: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(10), default="draft")
    issued_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    # Snapshot written at the moment of issue (None while draft):
    cumulative_work_done: Mapped[Optional[Decimal]] = mapped_column(MONEY)
    retention_held: Mapped[Optional[Decimal]] = mapped_column(MONEY)
    cumulative_due: Mapped[Optional[Decimal]] = mapped_column(MONEY)
    previous_certified: Mapped[Optional[Decimal]] = mapped_column(MONEY)
    net_payable: Mapped[Optional[Decimal]] = mapped_column(MONEY)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    project: Mapped["Project"] = relationship(back_populates="certificates")
    lines: Mapped[list["CertificateLine"]] = relationship(
        back_populates="certificate", cascade="all, delete-orphan"
    )

    @property
    def is_issued(self) -> bool:
        return self.status == "issued"

    def __repr__(self) -> str:
        return f"<Certificate {self.number} of project {self.project_id} [{self.status}]>"


class CertificateLine(db.Model):
    """The cumulative quantity of one BoQ item, measured up to one certificate.

    Every certificate stores a line for every BoQ item (untouched items
    simply carry the previous cumulative forward), so each certificate is a
    complete, self-contained snapshot of the measured bill at that date.
    """

    __tablename__ = "certificate_lines"
    __table_args__ = (
        UniqueConstraint(
            "certificate_id", "boq_item_id", name="uq_line_certificate_item"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    certificate_id: Mapped[int] = mapped_column(
        ForeignKey("certificates.id"), index=True
    )
    boq_item_id: Mapped[int] = mapped_column(ForeignKey("boq_items.id"), index=True)
    cumulative_qty: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))

    certificate: Mapped["Certificate"] = relationship(back_populates="lines")
    boq_item: Mapped["BoQItem"] = relationship()

    def __repr__(self) -> str:
        return (
            f"<Line cert={self.certificate_id} item={self.boq_item_id} "
            f"cum={self.cumulative_qty}>"
        )
