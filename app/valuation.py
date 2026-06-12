"""The valuation engine -- the commercial heart of the application.

Pure module: no Flask, no database. Bill lines + measured cumulative
quantities + the previous certificate's figures go in; a fully computed
certificate comes out. Everything is decimal.Decimal, rounded half-up.

Three rules carry all the correctness, and a checking QS will test the
printed certificate against every one of them:

CASTS DOWN.  Each line's cumulative value is quantized to 2 d.p. FIRST,
    and the certificate total is the sum of those quantized lines -- so
    adding the printed column reproduces the printed total exactly.

CASTS ACROSS.  A line's this-period value is the DIFFERENCE of its
    quantized cumulative and previous values, never an independent
    (period qty x rate) rounding -- so previous + this period = cumulative
    on every printed row, to the smallest unit.

TELESCOPES.  Net payable = this certificate's cumulative amount due
    (work done less retention) minus the PREVIOUS certificate's cumulative
    amount due. Summing net payables over the whole job therefore equals
    the final cumulative due -- nothing is ever double-counted or lost.

Retention is computed on the cumulative-work-done total (one line on the
certificate summary), not per bill item, matching standard practice. An
optional CAP (the "limit of retention") may be supplied AS AN AMOUNT OF
MONEY: once uncapped retention would exceed it, the certificate holds the
cap and not a fils more. The engine deliberately does not know about
contract values or percentages-of-contract -- the caller computes the cap
amount, keeping this module pure arithmetic.

Input validation here is a programmer's contract, not user-facing
politeness: the Stage 5 forms validate user input BEFORE it reaches this
module, so anything invalid arriving here is a bug upstream -- hence
ValueError, loudly, rather than a problems list.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional, Sequence

from .db_types import quantize_money

ZERO = Decimal("0")
HUNDRED = Decimal("100")


@dataclass(frozen=True)
class LineInput:
    """One bill item as the engine needs it: identity, contract figures,
    and the measured cumulative quantities (this certificate and last)."""

    item_code: str
    description: str
    unit: str
    contract_qty: Decimal
    unit_rate: Decimal
    cumulative_qty: Decimal
    previous_cumulative_qty: Decimal = ZERO


@dataclass(frozen=True)
class LineValuation:
    """One fully valued bill row, render-ready for the certificate."""

    item_code: str
    description: str
    unit: str
    contract_qty: Decimal
    unit_rate: Decimal
    previous_qty: Decimal
    cumulative_qty: Decimal
    this_period_qty: Decimal
    contract_amount: Decimal
    previous_value: Decimal
    cumulative_value: Decimal
    this_period_value: Decimal
    overrun: bool  # cumulative measured beyond the contract quantity

    @property
    def pct_complete(self) -> Optional[Decimal]:
        """Line progress as a percentage, or None for zero-amount items."""
        if self.contract_amount == ZERO:
            return None
        ratio = (self.cumulative_value / self.contract_amount) * HUNDRED
        return ratio.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class CertificateValuation:
    """The computed certificate: valued lines plus the summary figures."""

    lines: tuple[LineValuation, ...]
    cumulative_work_done: Decimal
    retention_pct: Decimal
    retention_held: Decimal
    retention_capped: bool  # True when the cap, not the %, set the figure
    cumulative_due: Decimal
    previous_certified: Decimal
    net_payable: Decimal

    @property
    def any_overrun(self) -> bool:
        return any(line.overrun for line in self.lines)


def value_certificate(
    lines: Sequence[LineInput],
    *,
    retention_pct: Decimal,
    previous_certified: Decimal = ZERO,
    retention_cap: Decimal | None = None,
) -> CertificateValuation:
    """Value one interim certificate.

    `previous_certified` is the PREVIOUS certificate's cumulative amount
    due (net of retention); pass 0 for certificate no. 1. Net payable may
    legitimately come out negative -- a large downward re-measure can
    produce a negative certificate, and the engine reports it rather than
    hiding it.
    """
    if not (ZERO <= retention_pct <= HUNDRED):
        raise ValueError("retention_pct must be between 0 and 100")
    if retention_cap is not None and retention_cap < ZERO:
        raise ValueError("retention_cap cannot be negative")
    if previous_certified < ZERO:
        raise ValueError("previous_certified cannot be negative")
    if not lines:
        raise ValueError("a certificate must value at least one bill line")

    valued: list[LineValuation] = []
    for line in lines:
        if line.cumulative_qty < ZERO:
            raise ValueError(
                f"{line.item_code}: cumulative quantity cannot be negative"
            )
        if line.previous_cumulative_qty < ZERO:
            raise ValueError(
                f"{line.item_code}: previous cumulative quantity cannot be negative"
            )

        contract_amount = quantize_money(line.contract_qty * line.unit_rate)
        # CASTS DOWN: quantize each value before any summing.
        previous_value = quantize_money(
            line.previous_cumulative_qty * line.unit_rate
        )
        cumulative_value = quantize_money(line.cumulative_qty * line.unit_rate)

        valued.append(LineValuation(
            item_code=line.item_code,
            description=line.description,
            unit=line.unit,
            contract_qty=line.contract_qty,
            unit_rate=line.unit_rate,
            previous_qty=line.previous_cumulative_qty,
            cumulative_qty=line.cumulative_qty,
            this_period_qty=line.cumulative_qty - line.previous_cumulative_qty,
            contract_amount=contract_amount,
            previous_value=previous_value,
            cumulative_value=cumulative_value,
            # CASTS ACROSS: the period value is the difference of the two
            # quantized cumulatives, so previous + period == cumulative
            # exactly. Quantizing (period qty x rate) independently could
            # disagree by 0.01 -- the classic certificate-checking catch.
            this_period_value=cumulative_value - previous_value,
            overrun=line.cumulative_qty > line.contract_qty,
        ))

    # CASTS DOWN, certificate level: the total is the sum of the printed
    # (quantized) line values, so the column adds up to the fils.
    work_done = sum((line.cumulative_value for line in valued), Decimal("0.00"))
    uncapped_retention = quantize_money(work_done * retention_pct / HUNDRED)
    # The limit of retention: once the percentage would exceed the cap,
    # the certificate holds the cap -- retention stops accruing, and all
    # further growth in work done flows through to net payable in full.
    if retention_cap is not None and uncapped_retention > retention_cap:
        retention_held = retention_cap
        retention_capped = True
    else:
        retention_held = uncapped_retention
        retention_capped = False
    cumulative_due = work_done - retention_held
    # TELESCOPES: deduct the previous certificate's cumulative due.
    net_payable = cumulative_due - previous_certified

    return CertificateValuation(
        lines=tuple(valued),
        cumulative_work_done=work_done,
        retention_pct=retention_pct,
        retention_held=retention_held,
        retention_capped=retention_capped,
        cumulative_due=cumulative_due,
        previous_certified=previous_certified,
        net_payable=net_payable,
    )
