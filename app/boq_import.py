"""BoQ file import: CSV / Excel in, validated rows out.

Design rules, in order of importance:

1. LOUD failure beats silent corruption. The whole pitch of this tool is
   numbers you can trust, so anything ambiguous is rejected with the row
   number and the reason -- never guessed at. The flagship case: "12,5" in
   a Turkish/European-locale export could mean 12.5 (decimal comma) or
   125 with a typo; we refuse it and say why, instead of importing a
   silently wrong quantity.

2. We never import the bill's own Amount column. Amounts are recomputed
   from qty x rate by this application -- single source of truth. If the
   spreadsheet's amounts disagreed, ours are the auditable ones.

3. Parsing is pure: bytes in, ParseResult out. No Flask, no database --
   which is why the tests for this module need no web client.

The route layer adds rule 4: all-or-nothing. If ANY row has a problem,
nothing is written.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal

from openpyxl import load_workbook

from .forms import parse_decimal

REQUIRED_COLUMNS = ("item_code", "description", "unit", "contract_qty", "unit_rate")

# Header matching is deliberately forgiving: real bills say "Qty", "UOM",
# "Rate"... Normalised header text (lower case, separators collapsed) is
# looked up here. Unknown extra columns (Amount, Remarks) are ignored.
COLUMN_ALIASES = {
    "item_code": {"item code", "item", "code", "ref", "item ref", "item no",
                  "item number", "bill ref"},
    "description": {"description", "desc", "item description"},
    "unit": {"unit", "uom", "unit of measure", "units"},
    "contract_qty": {"contract qty", "contract quantity", "qty", "quantity",
                     "boq qty"},
    "unit_rate": {"unit rate", "rate", "unit price", "price"},
}


@dataclass
class RowProblem:
    """One thing wrong: which row (None = whole-file problem) and why."""

    row: int | None
    message: str


@dataclass
class ParsedRow:
    item_code: str
    description: str
    unit: str
    contract_qty: Decimal
    unit_rate: Decimal
    sort_order: int


@dataclass
class ParseResult:
    rows: list[ParsedRow] = field(default_factory=list)
    problems: list[RowProblem] = field(default_factory=list)
    blank_rows: int = 0

    @property
    def ok(self) -> bool:
        return not self.problems


def parse_boq_file(data: bytes, filename: str) -> ParseResult:
    """Entry point: dispatch on extension, return a ParseResult either way."""
    name = (filename or "").lower()
    if name.endswith(".csv"):
        return _parse_csv(data)
    if name.endswith(".xlsx"):
        return _parse_xlsx(data)

    result = ParseResult()
    if name.endswith(".xls"):
        result.problems.append(RowProblem(
            None, "Legacy .xls is not supported -- open the file in Excel "
                  "and save it as .xlsx."))
    else:
        result.problems.append(RowProblem(
            None, "Unsupported file type -- upload .csv or .xlsx."))
    return result


def _parse_csv(data: bytes) -> ParseResult:
    result = ParseResult()
    try:
        # utf-8-sig strips the byte-order mark Excel prepends to "CSV UTF-8".
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        result.problems.append(RowProblem(
            None, "File is not UTF-8 text. Re-export as CSV UTF-8, or "
                  "upload the .xlsx instead."))
        return result

    # Turkish/European Excel exports CSV with semicolons. Decide from the
    # header line: semicolons present and commas absent means ';'.
    lines = text.splitlines()
    first_line = lines[0] if lines else ""
    delimiter = ";" if (";" in first_line and "," not in first_line) else ","

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    numbered = [(idx, cells) for idx, cells in enumerate(reader, start=1)]
    return _build(numbered, result)


def _parse_xlsx(data: bytes) -> ParseResult:
    result = ParseResult()
    try:
        # data_only=True reads the cached VALUE of formula cells, not the
        # formula text -- bills are usually full of =D7*E7 amounts.
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        result.problems.append(RowProblem(
            None, "Could not read this file as .xlsx."))
        return result

    sheet = workbook.worksheets[0]
    numbered = [
        (idx, ["" if cell is None else cell for cell in row])
        for idx, row in enumerate(sheet.iter_rows(values_only=True), start=1)
    ]
    workbook.close()
    return _build(numbered, result)


def _normalise_header(raw) -> str:
    return re.sub(r"[\s_\-./]+", " ", str(raw or "").strip().lower())


def _parse_number(raw, *, places, label, row, result):
    """String/Excel cell -> Decimal, or record a problem and return None.

    Excel hands us floats; str() on a float gives the shortest text that
    round-trips, so 18.5 arrives as "18.5" and converts exactly. Anything
    that fails the decimal-places rule gets reported, not rounded.
    """
    text = "" if raw is None else str(raw).strip()
    if "," in text and "." not in text:
        result.problems.append(RowProblem(
            row, f"{label}: '{text}' is ambiguous -- use a dot as the "
                 "decimal separator (12.5, not 12,5)."))
        return None
    value, error = parse_decimal(text, places=places, minimum=Decimal("0"))
    if error:
        result.problems.append(RowProblem(row, f"{label}: {error}"))
        return None
    return value


def _build(numbered_rows, result: ParseResult) -> ParseResult:
    # The header is the first non-blank row; everything above is ignored.
    header_idx, header_cells = None, []
    for idx, cells in numbered_rows:
        if any(str(c).strip() for c in cells):
            header_idx, header_cells = idx, cells
            break
    if header_idx is None:
        result.problems.append(RowProblem(None, "The file is empty."))
        return result

    mapping: dict[str, int] = {}
    for col, raw in enumerate(header_cells):
        key = _normalise_header(raw)
        for field_name, aliases in COLUMN_ALIASES.items():
            if key in aliases:
                mapping.setdefault(field_name, col)

    missing = [f for f in REQUIRED_COLUMNS if f not in mapping]
    if missing:
        found = ", ".join(str(c).strip() for c in header_cells if str(c).strip())
        result.problems.append(RowProblem(
            header_idx,
            "Missing required column(s): " + ", ".join(missing)
            + f". Header row found: {found or '(none)'}. "
              "Download the template for the expected layout."))
        return result

    seen_codes: dict[str, int] = {}
    for idx, cells in numbered_rows:
        if idx <= header_idx:
            continue
        if not any(str(c).strip() for c in cells):
            result.blank_rows += 1  # trailing junk rows are normal in Excel
            continue

        def cell(field_name):
            col = mapping[field_name]
            return cells[col] if col < len(cells) else ""

        before = len(result.problems)

        item_code = str(cell("item_code")).strip()
        if not item_code:
            result.problems.append(RowProblem(idx, "Item code is required."))
        elif len(item_code) > 50:
            result.problems.append(RowProblem(
                idx, "Item code must be 50 characters or fewer."))

        description = str(cell("description")).strip()
        if not description:
            result.problems.append(RowProblem(idx, "Description is required."))

        unit = str(cell("unit")).strip()
        if not unit:
            result.problems.append(RowProblem(idx, "Unit is required."))
        elif len(unit) > 20:
            result.problems.append(RowProblem(
                idx, "Unit must be 20 characters or fewer."))

        qty = _parse_number(cell("contract_qty"), places=3,
                            label="Contract qty", row=idx, result=result)
        rate = _parse_number(cell("unit_rate"), places=2,
                             label="Unit rate", row=idx, result=result)

        if item_code:
            if item_code in seen_codes:
                result.problems.append(RowProblem(
                    idx, f"Duplicate item code '{item_code}' -- first used "
                         f"at row {seen_codes[item_code]}."))
            else:
                seen_codes[item_code] = idx

        if len(result.problems) > before:
            continue  # row is bad; keep scanning so ALL problems get reported

        result.rows.append(ParsedRow(
            item_code=item_code, description=description, unit=unit,
            contract_qty=qty, unit_rate=rate, sort_order=len(result.rows)))

    if not result.rows and not result.problems:
        result.problems.append(RowProblem(
            None, "No data rows found below the header."))
    return result
