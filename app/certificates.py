"""Certificate workflow -- the domain rules of the monthly cycle.

This is a SERVICE module: routes translate HTTP into calls to these
functions and translate CertificateWorkflowError back into flash messages.
Keeping the rules here (not in routes) means they are enforced identically
no matter which page triggers them, and they can be tested without HTTP.

The workflow invariants, in QS terms:

- No certificate without a bill: there is nothing to measure against.
- One open valuation at a time: certificate n+1 cannot start until n is
  issued or discarded, because n+1's previous-cumulative column IS n.
- New drafts prefill each item with the previous certificate's cumulative
  quantity -- untouched work carries forward; prefilling zero would
  silently reverse everything not re-typed.
- Periods advance: a certificate's period-ending date must be after the
  previous certificate's.
- Issue freezes: the five summary figures are written onto the row and the
  record never changes again. Drafts may be discarded; issued certificates
  are payment history and may not.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from .extensions import db
from .models import Certificate, CertificateLine, Project, utcnow
from .valuation import CertificateValuation, LineInput, value_certificate

ZERO = Decimal("0")


class CertificateWorkflowError(Exception):
    """A domain rule said no. The message is written for the user."""


def open_draft(project: Project) -> Certificate | None:
    return next(
        (c for c in project.certificates if c.status == "draft"), None
    )


def latest_issued(project: Project) -> Certificate | None:
    issued = [c for c in project.certificates if c.is_issued]
    return issued[-1] if issued else None  # relationship is ordered by number


def previous_certificate(cert: Certificate) -> Certificate | None:
    if cert.number == 1:
        return None
    return next(
        c for c in cert.project.certificates if c.number == cert.number - 1
    )


def create_draft(project: Project, period_ending: date) -> Certificate:
    if not project.boq_items:
        raise CertificateWorkflowError(
            "Import the bill of quantities first -- certificates measure against it."
        )
    draft = open_draft(project)
    if draft is not None:
        raise CertificateWorkflowError(
            f"Certificate {draft.number} is still a draft -- issue or "
            "discard it before starting the next period."
        )
    previous = latest_issued(project)
    if previous is not None and period_ending <= previous.period_ending:
        raise CertificateWorkflowError(
            f"Period ending must be after certificate {previous.number}'s "
            f"({previous.period_ending.strftime('%d %b %Y')})."
        )

    previous_qty = (
        {line.boq_item_id: line.cumulative_qty for line in previous.lines}
        if previous else {}
    )
    cert = Certificate(
        project=project,
        number=(previous.number + 1) if previous else 1,
        period_ending=period_ending,
    )
    for item in project.boq_items:
        cert.lines.append(CertificateLine(
            boq_item_id=item.id,
            # The prefill rule: untouched work carries forward.
            cumulative_qty=previous_qty.get(item.id, ZERO),
        ))
    db.session.add(cert)
    db.session.commit()
    return cert


def ordered_lines(cert: Certificate) -> list[CertificateLine]:
    """The certificate's lines in bill order (the printed order)."""
    by_item = {line.boq_item_id: line for line in cert.lines}
    return [by_item[item.id] for item in cert.project.boq_items]


def line_inputs(cert: Certificate) -> list[LineInput]:
    previous = previous_certificate(cert)
    previous_qty = (
        {line.boq_item_id: line.cumulative_qty for line in previous.lines}
        if previous else {}
    )
    by_item = {line.boq_item_id: line for line in cert.lines}
    return [
        LineInput(
            item_code=item.item_code,
            description=item.description,
            unit=item.unit,
            contract_qty=item.contract_qty,
            unit_rate=item.unit_rate,
            cumulative_qty=by_item[item.id].cumulative_qty,
            previous_cumulative_qty=previous_qty.get(item.id, ZERO),
        )
        for item in cert.project.boq_items
    ]


def valuation_for(cert: Certificate) -> CertificateValuation:
    """Run the engine for this certificate.

    ONE calculation path: the live draft preview, the issue snapshot, and
    the rendering of an issued certificate all come through here, so the
    preview and the document can never disagree.
    """
    previous = previous_certificate(cert)
    previous_due = previous.cumulative_due if previous else ZERO
    return value_certificate(
        line_inputs(cert),
        retention_pct=cert.project.retention_pct,
        previous_certified=previous_due,
        retention_cap=cert.project.retention_cap_amount,
    )


def save_quantities(cert: Certificate, quantities: dict[int, Decimal]) -> None:
    """Update line cumulative quantities (keyed by CertificateLine.id)."""
    if cert.is_issued:
        raise CertificateWorkflowError(
            "This certificate is issued and cannot be changed."
        )
    for line in cert.lines:
        if line.id in quantities:
            line.cumulative_qty = quantities[line.id]
    db.session.commit()


def issue(cert: Certificate) -> CertificateValuation:
    """Freeze the certificate: write the snapshot, set the status."""
    if cert.is_issued:
        raise CertificateWorkflowError("This certificate is already issued.")
    valuation = valuation_for(cert)
    cert.cumulative_work_done = valuation.cumulative_work_done
    cert.retention_held = valuation.retention_held
    cert.cumulative_due = valuation.cumulative_due
    cert.previous_certified = valuation.previous_certified
    cert.net_payable = valuation.net_payable
    cert.status = "issued"
    cert.issued_at = utcnow()
    db.session.commit()
    return valuation


def discard(cert: Certificate) -> None:
    if cert.is_issued:
        raise CertificateWorkflowError(
            "Issued certificates are payment history and cannot be deleted."
        )
    project = cert.project
    project.certificates.remove(cert)  # delete-orphan cascade removes lines
    db.session.commit()
