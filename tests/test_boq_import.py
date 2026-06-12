"""Stage 3: BoQ import.

Two layers under test, deliberately separated. The PARSER tests call
parse_boq_file() with raw bytes -- no Flask, no database -- because parsing
is a pure function. The ROUTE tests then check the web behaviour: upload,
all-or-nothing writes, the lock rule, and what the user sees.
"""
import io
from datetime import date
from decimal import Decimal

from openpyxl import Workbook

from app.boq_import import parse_boq_file
from app.extensions import db
from app.models import BoQItem, Certificate

GOOD_CSV = (
    b"item_code,description,unit,contract_qty,unit_rate\n"
    b"A.01,Excavation in all soils,m3,1200,18.50\n"
    b"A.02,Blinding concrete 75mm,m2,450.5,32.00\n"
    b"B.01,Reinforced concrete C40,m3,890.250,615.75\n"
)
# Amounts: 22,200.00 + 14,416.00 + 548,171.44 (890.250 x 615.75, half-up)
# Bill total: 584,787.44


# ---- parser ----------------------------------------------------------------


def test_parses_good_csv():
    result = parse_boq_file(GOOD_CSV, "bill.csv")
    assert result.ok
    assert len(result.rows) == 3
    first = result.rows[0]
    assert first.item_code == "A.01"
    assert first.contract_qty == Decimal("1200")
    assert first.unit_rate == Decimal("18.50")
    assert [r.sort_order for r in result.rows] == [0, 1, 2]


def test_semicolon_csv_from_locale_exports():
    result = parse_boq_file(GOOD_CSV.replace(b",", b";"), "bill.csv")
    assert result.ok
    assert len(result.rows) == 3


def test_header_aliases_are_matched():
    data = (b"Code,Description,UOM,Qty,Rate\n"
            b"A.01,Excavation,m3,100,5.00\n")
    result = parse_boq_file(data, "bill.csv")
    assert result.ok
    assert result.rows[0].unit == "m3"


def test_missing_column_is_a_file_level_problem():
    data = (b"item_code,description,unit,contract_qty\n"
            b"A.01,Excavation,m3,100\n")
    result = parse_boq_file(data, "bill.csv")
    assert not result.ok
    assert any("unit_rate" in p.message for p in result.problems)
    assert result.rows == []


def test_duplicate_item_codes_name_both_rows():
    data = (b"item_code,description,unit,contract_qty,unit_rate\n"
            b"A.01,Excavation,m3,100,5.00\n"
            b"A.01,Excavation again,m3,50,5.00\n")
    result = parse_boq_file(data, "bill.csv")
    assert not result.ok
    [problem] = result.problems
    assert problem.row == 3
    assert "first used at row 2" in problem.message


def test_ambiguous_decimal_comma_is_rejected_not_guessed():
    data = (b"item_code,description,unit,contract_qty,unit_rate\n"
            b'A.01,Excavation,m3,"12,5",5.00\n')
    result = parse_boq_file(data, "bill.csv")
    assert not result.ok
    assert any("ambiguous" in p.message for p in result.problems)


def test_negative_rate_rejected():
    data = (b"item_code,description,unit,contract_qty,unit_rate\n"
            b"A.01,Excavation,m3,100,-5.00\n")
    result = parse_boq_file(data, "bill.csv")
    assert not result.ok


def test_four_decimal_places_on_qty_rejected():
    data = (b"item_code,description,unit,contract_qty,unit_rate\n"
            b"A.01,Excavation,m3,1.2345,5.00\n")
    result = parse_boq_file(data, "bill.csv")
    assert not result.ok
    assert any("3 decimal places" in p.message for p in result.problems)


def test_all_problems_reported_in_one_pass():
    data = (b"item_code,description,unit,contract_qty,unit_rate\n"
            b",Excavation,m3,abc,5.00\n"          # 2 problems on row 2
            b"A.02,,m3,100,-1\n")                 # 2 problems on row 3
    result = parse_boq_file(data, "bill.csv")
    assert not result.ok
    assert len(result.problems) == 4
    assert {p.row for p in result.problems} == {2, 3}


def test_blank_rows_are_skipped_not_errors():
    result = parse_boq_file(GOOD_CSV + b",,,,\n\n", "bill.csv")
    assert result.ok
    assert len(result.rows) == 3
    assert result.blank_rows >= 1


def test_xlsx_with_float_cells():
    wb = Workbook()
    ws = wb.active
    ws.append(["item_code", "description", "unit", "contract_qty", "unit_rate"])
    ws.append(["A.01", "Excavation", "m3", 1200.0, 18.5])   # floats, as Excel sends
    ws.append(["B.01", "Concrete", "m3", 890.25, 615.75])
    buffer = io.BytesIO()
    wb.save(buffer)

    result = parse_boq_file(buffer.getvalue(), "bill.xlsx")
    assert result.ok
    assert result.rows[0].contract_qty == Decimal("1200")
    assert result.rows[0].unit_rate == Decimal("18.5")
    assert result.rows[1].unit_rate == Decimal("615.75")


def test_legacy_xls_gets_a_helpful_message():
    result = parse_boq_file(b"whatever", "bill.xls")
    assert not result.ok
    assert ".xlsx" in result.problems[0].message


# ---- routes -----------------------------------------------------------------


def _upload(client, project_id, data: bytes, filename="bill.csv"):
    return client.post(
        f"/projects/{project_id}/boq/import",
        data={"boq_file": (io.BytesIO(data), filename)},
        content_type="multipart/form-data",
    )


def test_upload_happy_path(client, project):
    response = _upload(client, project.id, GOOD_CSV)
    assert response.status_code == 302

    items = db.session.scalars(db.select(BoQItem)).all()
    assert len(items) == 3

    detail = client.get(f"/projects/{project.id}")
    assert b"Excavation in all soils" in detail.data
    assert b"584,787.44" in detail.data       # the bill casts
    assert b"difference" in detail.data       # bill total != contract value


def test_upload_with_any_error_imports_nothing(client, project):
    bad = (b"item_code,description,unit,contract_qty,unit_rate\n"
           b"A.01,Excavation,m3,100,5.00\n"
           b"A.02,Concrete,m3,abc,5.00\n")
    response = _upload(client, project.id, bad)
    assert response.status_code == 400
    assert b"Nothing was imported" in response.data
    assert db.session.scalars(db.select(BoQItem)).first() is None


def test_reimport_replaces_the_bill(client, project):
    _upload(client, project.id, GOOD_CSV)
    smaller = (b"item_code,description,unit,contract_qty,unit_rate\n"
               b"Z.01,Final item,nr,1,100.00\n")
    response = _upload(client, project.id, smaller)
    assert response.status_code == 302

    items = db.session.scalars(db.select(BoQItem)).all()
    assert [item.item_code for item in items] == ["Z.01"]


def test_locked_project_rejects_import(client, project):
    _upload(client, project.id, GOOD_CSV)
    db.session.add(Certificate(
        project_id=project.id, number=1, period_ending=date(2026, 1, 31)))
    db.session.commit()

    response = _upload(client, project.id, GOOD_CSV)
    assert response.status_code == 302    # bounced back to the detail page
    follow = client.get(response.headers["Location"])
    assert b"locked" in follow.data
    # the form page refuses too
    assert client.get(f"/projects/{project.id}/boq/import").status_code == 302


def test_missing_file_is_reported(client, project):
    response = client.post(
        f"/projects/{project.id}/boq/import",
        data={},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert b"Choose a file" in response.data


def test_template_download(client):
    response = client.get("/boq-template.csv")
    assert response.status_code == 200
    assert response.mimetype == "text/csv"
    assert b"item_code" in response.data
