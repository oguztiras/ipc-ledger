"""Stage 5: the certificate workflow.

Service-level tests exercise the domain rules directly; the HTTP tests
then drive the full monthly cycle through the browser-facing routes using
the SAME golden numbers as test_valuation.py -- if both suites agree, the
engine and the web layer cannot have drifted apart.

Note on sessions: routes commit inside their own request context, so
before asserting on model state after a client call we expire the test
session's cache (db.session.expire_all()) to force a re-read.
"""
from datetime import date
from decimal import Decimal

import pytest

from app.certificates import (
    CertificateWorkflowError, create_draft, discard, issue, valuation_for,
)
from app.extensions import db
from app.models import Certificate

D = Decimal
JAN, FEB, MAR = date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)


def _set_quantities(cert, by_code):
    for line in cert.lines:
        code = line.boq_item.item_code
        if code in by_code:
            line.cumulative_qty = D(by_code[code])
    db.session.commit()


# ---- service rules ----------------------------------------------------------


def test_no_certificate_without_a_bill(project):
    with pytest.raises(CertificateWorkflowError):
        create_draft(project, JAN)


def test_draft_one_starts_at_zero_draft_two_prefills_previous(project_with_bill):
    cert1 = create_draft(project_with_bill, JAN)
    assert cert1.number == 1
    assert all(line.cumulative_qty == 0 for line in cert1.lines)

    _set_quantities(cert1, {"A.01": "600", "B.01": "100"})
    issue(cert1)

    cert2 = create_draft(project_with_bill, FEB)
    assert cert2.number == 2
    prefilled = {l.boq_item.item_code: l.cumulative_qty for l in cert2.lines}
    assert prefilled == {"A.01": D("600"), "A.02": D("0"), "B.01": D("100")}


def test_only_one_open_draft(project_with_bill):
    create_draft(project_with_bill, JAN)
    with pytest.raises(CertificateWorkflowError, match="still a draft"):
        create_draft(project_with_bill, FEB)


def test_period_must_advance(project_with_bill):
    cert1 = create_draft(project_with_bill, FEB)
    issue(cert1)
    with pytest.raises(CertificateWorkflowError, match="must be after"):
        create_draft(project_with_bill, JAN)


def test_issue_writes_the_snapshot_and_freezes(project_with_bill):
    cert1 = create_draft(project_with_bill, JAN)
    _set_quantities(cert1, {"A.01": "600", "B.01": "100"})
    issue(cert1)

    # Golden certificate 1 figures:
    assert cert1.status == "issued"
    assert cert1.issued_at is not None
    assert cert1.cumulative_work_done == D("72675.00")
    assert cert1.retention_held == D("7267.50")
    assert cert1.cumulative_due == D("65407.50")
    assert cert1.previous_certified == D("0.00")
    assert cert1.net_payable == D("65407.50")

    with pytest.raises(CertificateWorkflowError, match="already issued"):
        issue(cert1)


def test_issued_snapshot_always_matches_a_recompute(project_with_bill):
    cert1 = create_draft(project_with_bill, JAN)
    _set_quantities(cert1, {"A.01": "600", "B.01": "100"})
    issue(cert1)

    recomputed = valuation_for(cert1)
    assert recomputed.cumulative_work_done == cert1.cumulative_work_done
    assert recomputed.retention_held == cert1.retention_held
    assert recomputed.cumulative_due == cert1.cumulative_due
    assert recomputed.net_payable == cert1.net_payable


def test_previous_certified_telescopes_from_the_snapshot(project_with_bill):
    cert1 = create_draft(project_with_bill, JAN)
    _set_quantities(cert1, {"A.01": "600", "B.01": "100"})
    issue(cert1)

    cert2 = create_draft(project_with_bill, FEB)
    _set_quantities(cert2, {"A.01": "1250", "A.02": "450.5", "B.01": "500.250"})
    issue(cert2)

    assert cert2.previous_certified == D("65407.50")
    assert cert2.cumulative_due == D("311012.95")
    assert cert2.net_payable == D("245605.45")


def test_discard_draft_yes_issued_no(project_with_bill):
    cert1 = create_draft(project_with_bill, JAN)
    discard(cert1)
    assert db.session.scalars(db.select(Certificate)).first() is None

    cert1 = create_draft(project_with_bill, JAN)
    issue(cert1)
    with pytest.raises(CertificateWorkflowError, match="payment history"):
        discard(cert1)


# ---- the full cycle over HTTP ------------------------------------------------


def _form_for(cert, by_code):
    lines = {l.boq_item.item_code: l for l in cert.lines}
    return {f"qty_{lines[code].id}": value for code, value in by_code.items()}


def test_http_golden_flow(client, project_with_bill):
    pid = project_with_bill.id

    # Create the draft for January.
    response = client.post(
        f"/projects/{pid}/certificates", data={"period_ending": "2026-01-31"}
    )
    assert response.status_code == 302
    cert_url = response.headers["Location"]

    cert1 = db.session.scalars(db.select(Certificate)).one()
    form = dict(_form_for(cert1, {"A.01": "600", "B.01": "100"}),
                **_form_for(cert1, {"A.02": "0"}))
    response = client.post(cert_url + "/quantities", data=form)
    assert response.status_code == 302

    page = client.get(cert_url)
    assert b"72,675.00" in page.data       # live draft valuation
    assert b"65,407.50" in page.data

    # Issue it.
    assert client.post(cert_url + "/issue").status_code == 302
    page = client.get(cert_url)
    assert b"Issued" in page.data
    db.session.expire_all()
    assert db.session.get(Certificate, cert1.id).net_payable == D("65407.50")

    # February: the overrun certificate.
    response = client.post(
        f"/projects/{pid}/certificates", data={"period_ending": "2026-02-28"}
    )
    cert2_url = response.headers["Location"]
    db.session.expire_all()
    cert2 = db.session.scalars(
        db.select(Certificate).where(Certificate.number == 2)
    ).one()

    page = client.get(cert2_url)
    assert b'value="600"' in page.data     # prefilled with previous cumulative

    form = _form_for(cert2, {"A.01": "1250", "A.02": "450.5", "B.01": "500.250"})
    client.post(cert2_url + "/quantities", data=form)
    page = client.get(cert2_url)
    assert b"345,569.94" in page.data
    assert b"245,605.45" in page.data      # golden net payable
    assert b"over" in page.data            # the overrun badge on A.01

    client.post(cert2_url + "/issue")

    # The project page now reads like a payment history.
    detail = client.get(f"/projects/{pid}")
    assert b"65,407.50" in detail.data
    assert b"245,605.45" in detail.data
    assert detail.data.count(b"badge-issued") >= 2


def test_invalid_quantity_rerenders_with_row_error(client, project_with_bill):
    client.post(f"/projects/{project_with_bill.id}/certificates",
                data={"period_ending": "2026-01-31"})
    cert = db.session.scalars(db.select(Certificate)).one()

    form = _form_for(cert, {"A.01": "abc", "A.02": "0", "B.01": "0"})
    response = client.post(f"/certificates/{cert.id}/quantities", data=form)
    assert response.status_code == 400
    assert b"Enter a number" in response.data

    db.session.expire_all()
    assert all(line.cumulative_qty == 0 for line in cert.lines)  # unchanged


def test_issued_certificate_rejects_edits_over_http(client, project_with_bill):
    cert1 = create_draft(project_with_bill, JAN)
    _set_quantities(cert1, {"A.01": "600"})
    issue(cert1)

    form = _form_for(cert1, {"A.01": "999", "A.02": "0", "B.01": "0"})
    response = client.post(f"/certificates/{cert1.id}/quantities", data=form)
    assert response.status_code == 302
    db.session.expire_all()
    lines = {l.boq_item.item_code: l.cumulative_qty for l in cert1.lines}
    assert lines["A.01"] == D("600")       # untouched

    follow = client.get(response.headers["Location"])
    assert b"cannot be changed" in follow.data


def test_create_blocked_while_draft_open_over_http(client, project_with_bill):
    pid = project_with_bill.id
    client.post(f"/projects/{pid}/certificates",
                data={"period_ending": "2026-01-31"})
    response = client.post(f"/projects/{pid}/certificates",
                           data={"period_ending": "2026-02-28"})
    follow = client.get(response.headers["Location"])
    assert b"still a draft" in follow.data
    assert db.session.scalars(db.select(Certificate)).all().__len__() == 1


def test_bad_date_is_caught(client, project_with_bill):
    response = client.post(f"/projects/{project_with_bill.id}/certificates",
                           data={"period_ending": "not-a-date"})
    follow = client.get(response.headers["Location"])
    assert b"valid period-ending date" in follow.data


# ---- the cap and the dashboard over HTTP --------------------------------------


def test_http_capped_retention_shows_on_the_certificate(client, project_with_bill):
    # Contract value 100,000; cap 5% -> 5,000. Quantities below give work
    # done 98,191.00 -> uncapped retention 9,819.10 -> held at 5,000.
    project_with_bill.retention_cap_pct = D("5")
    db.session.commit()

    cert = create_draft(project_with_bill, JAN)
    _set_quantities(cert, {"A.01": "1200", "A.02": "450.5", "B.01": "100"})

    page = client.get(f"/certificates/{cert.id}")
    assert b"98,191.00" in page.data
    assert b"(5,000.00)" in page.data
    assert b"at the limit of retention" in page.data
    assert b"93,191.00" in page.data            # cumulative due

    issue(cert)
    db.session.expire_all()
    assert db.session.get(Certificate, cert.id).retention_held == D("5000.00")


def test_dashboard_stats_come_from_the_issued_snapshot(client, project_with_bill):
    cert = create_draft(project_with_bill, JAN)
    _set_quantities(cert, {"A.01": "600", "B.01": "100"})
    issue(cert)
    # work done 72,675.00 on a 100,000 contract -> 72.7% complete

    detail = client.get(f"/projects/{project_with_bill.id}")
    assert b"Certified to date" in detail.data
    assert b"65,407.50" in detail.data          # cumulative due
    assert b"7,267.50" in detail.data           # retention held
    assert b"72.7%" in detail.data
    assert b"through IPC 1" in detail.data
