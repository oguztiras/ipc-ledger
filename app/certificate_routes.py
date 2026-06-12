"""Certificate routes -- deliberately thin.

Every handler follows the same shape: parse the request, call the service,
turn CertificateWorkflowError into a flash message, redirect. The workflow
rules themselves live in app/certificates.py; nothing here decides
anything commercial.
"""
from datetime import date
from decimal import Decimal

from flask import Blueprint, flash, redirect, render_template, request, url_for

from . import certificates as service
from .certificates import CertificateWorkflowError
from .extensions import db
from .forms import parse_decimal
from .models import Certificate, Project

bp = Blueprint("certificates", __name__)


def _rows(cert, valuation):
    """Pair each valued line with its database line, in bill order, so the
    template can render figures and name its inputs in one loop."""
    return list(zip(valuation.lines, service.ordered_lines(cert)))


@bp.post("/projects/<int:project_id>/certificates")
def create_certificate(project_id: int):
    project = db.get_or_404(Project, project_id)
    try:
        period_ending = date.fromisoformat(request.form.get("period_ending", ""))
    except ValueError:
        flash("Choose a valid period-ending date.", "error")
        return redirect(url_for("main.project_detail", project_id=project.id))

    try:
        cert = service.create_draft(project, period_ending)
    except CertificateWorkflowError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.project_detail", project_id=project.id))

    flash(f"Draft certificate {cert.number} created.", "success")
    return redirect(url_for("certificates.view_certificate", certificate_id=cert.id))


@bp.get("/certificates/<int:certificate_id>")
def view_certificate(certificate_id: int):
    cert = db.get_or_404(Certificate, certificate_id)
    valuation = service.valuation_for(cert)
    return render_template(
        "certificate.html",
        cert=cert,
        v=valuation,
        rows=_rows(cert, valuation),
        errors={},
        entered={},
    )


@bp.post("/certificates/<int:certificate_id>/quantities")
def save_quantities(certificate_id: int):
    cert = db.get_or_404(Certificate, certificate_id)
    if cert.is_issued:
        flash("This certificate is issued and cannot be changed.", "error")
        return redirect(
            url_for("certificates.view_certificate", certificate_id=cert.id)
        )

    quantities: dict[int, Decimal] = {}
    errors: dict[int, str] = {}
    entered: dict[int, str] = {}
    for line in cert.lines:
        raw = request.form.get(f"qty_{line.id}", "")
        entered[line.id] = raw
        value, error = parse_decimal(raw, places=3, minimum=Decimal("0"))
        if error:
            errors[line.id] = error
        else:
            quantities[line.id] = value

    if errors:
        # Valuation columns show the last SAVED state; the inputs keep the
        # attempted values so the user can fix them in place.
        valuation = service.valuation_for(cert)
        return render_template(
            "certificate.html",
            cert=cert,
            v=valuation,
            rows=_rows(cert, valuation),
            errors=errors,
            entered=entered,
        ), 400

    service.save_quantities(cert, quantities)
    flash("Quantities saved -- certificate revalued.", "success")
    return redirect(url_for("certificates.view_certificate", certificate_id=cert.id))


@bp.post("/certificates/<int:certificate_id>/issue")
def issue_certificate(certificate_id: int):
    cert = db.get_or_404(Certificate, certificate_id)
    try:
        service.issue(cert)
    except CertificateWorkflowError as exc:
        flash(str(exc), "error")
    else:
        flash(
            f"Certificate {cert.number} issued -- figures are now frozen.",
            "success",
        )
    return redirect(url_for("certificates.view_certificate", certificate_id=cert.id))


@bp.post("/certificates/<int:certificate_id>/discard")
def discard_certificate(certificate_id: int):
    cert = db.get_or_404(Certificate, certificate_id)
    project_id = cert.project_id
    number = cert.number
    try:
        service.discard(cert)
    except CertificateWorkflowError as exc:
        flash(str(exc), "error")
        return redirect(
            url_for("certificates.view_certificate", certificate_id=cert.id)
        )
    flash(f"Draft certificate {number} discarded.", "success")
    return redirect(url_for("main.project_detail", project_id=project_id))
