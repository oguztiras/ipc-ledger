# IPC Ledger — open-source interim payment certificates

![tests](https://github.com/oguztiras/ipc-ledger/actions/workflows/tests.yml/badge.svg)

A lightweight, transparent web application that runs the monthly
interim-payment cycle on construction contracts: import the Bill of
Quantities, record cumulative quantities each period, value the work, and
issue the Interim Payment Certificate (IPC) — retention (with an optional
limit-of-retention cap) and previous-payment carryover handled exactly,
with a stored history of every certificate.

**Why it exists.** Enterprise systems for this exist — CCS Candy, RIB,
Procore, Oracle Contract Management — but they are priced and scoped for
tier-1 contractors who commit a whole project into their ecosystem. The
small and mid-sized contractors and subcontractors who actually need help
run interim valuations in fragile Excel files instead: no audit trail,
retention logic buried in someone's formulas, no trustworthy history, and
it all breaks when the person who built the spreadsheet leaves. This tool
does one job, does it transparently, and is free.

**Scope, honestly stated.** It automates the valuation-and-certificate
workflow for straightforward contracts. It is not a tier-1 contractor's
commercial suite: no complex claims, no multi-currency, no disputes, no
variations or re-rating of certified work.

## Screenshots

![Projects index](docs/screenshots/01-projects.png)
![Project dashboard and bill](docs/screenshots/02-project-dashboard.png)
![Draft certificate entry](docs/screenshots/03-draft-entry.png)
![Issued certificate](docs/screenshots/04-issued-certificate.png)
![Print preview](docs/screenshots/05-print-preview.png)

## What it does

Set up the contract once: parties, currency, contract value, retention %,
optional retention cap. Import the priced bill from CSV or Excel — headers
are matched flexibly ("Qty", "Rate", "UOM" all work), every row is
validated, all problems are reported with row numbers in one pass, and
import is all-or-nothing: a half-loaded bill cannot exist. Ambiguous input
(a locale decimal comma like `12,5`) is refused with an explanation, never
guessed at.

Then run the monthly cycle: open a draft certificate — it prefills every
item with the previous certificate's cumulative quantity, so untouched
work carries forward — enter this period's cumulatives, and the valuation
recomputes: this-period and cumulative values per line, overruns flagged,
downward corrections shown as negative period values. Issue when ready:
the five summary figures freeze onto the record permanently, and the
certificate page prints as the document itself (browser print / save as
PDF), with signature blocks and a DRAFT watermark until issued. Drafts can
be discarded; issued certificates are payment history and cannot be
edited or deleted.

## Calculation rules

The engine (`app/valuation.py`) guarantees three properties a checking QS
will test the printed certificate against:

- **Casts down.** Line values are quantized to 2 d.p. first; totals are
  the sum of the quantized lines, so the printed column adds up exactly.
- **Casts across.** A line's this-period value is the difference of its
  quantized cumulative and previous values, so previous + this period =
  cumulative on every row — never an independently rounded qty x rate.
- **Telescopes.** Net payable = this certificate's cumulative amount due
  (cumulative work done less retention) minus the previous certificate's
  cumulative due. Summing net payables over the job equals the final
  cumulative due: nothing double-counted, nothing lost.
- **Limit of retention (optional).** Retention accrues at the stated %
  of cumulative work done until it reaches the cap (a % of contract
  value), then freezes there — after which net payable receives the full
  growth in work done. The engine takes the cap as a plain amount; the
  service computes it from project fields.

Retention is computed on cumulative work done (one line on the summary),
rounding is half-up everywhere (what Excel does; Python's default
banker's rounding would quietly disagree), and a large enough downward
re-measure produces a negative certificate — reported, not hidden.

## Quickstart

    python3.12 -m venv .venv
    source .venv/bin/activate        # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    flask --app app init-db
    python run.py                    # http://127.0.0.1:5000

Run the tests:

    python -m pytest

Sample bills to try are in `examples/`: `sample_boq.csv` and
`sample_boq.xlsx` import cleanly (19 items, casting to 1,782,336.44);
`sample_boq_with_errors.csv` demonstrates the row-numbered validation
report (nothing imports from it -- by design). The running app also
serves a minimal template at `/boq-template.csv`.

## Repository tour

    app/valuation.py          The engine: pure calculation, no Flask, no db.
    app/certificates.py       Workflow rules (service layer): one open draft,
                              periods advance, issue freezes, discard rules.
    app/boq_import.py         CSV/XLSX parser: loud failures, row-numbered
                              error reports, never imports the Amount column.
    app/models.py             The schema: projects, boq_items, certificates,
                              certificate_lines. Cumulative qty is the only
                              measured fact; everything else derives.
    app/db_types.py           Decimal-exact storage: scaled integers, half-up.
    app/forms.py              Manual validation; user input never touches float.
    app/routes.py             Projects + bill import routes.
    app/certificate_routes.py Certificate routes (deliberately thin).
    tests/                    72 tests, including the golden three-certificate
                              scenario asserted against the engine AND over HTTP.

## Design decisions

Money is never a float: SQLite has no true DECIMAL (SQLAlchemy's Numeric
silently stores REAL), so all figures are `decimal.Decimal` in Python and
exact scaled integers on disk — 2.68 is stored as 268. Issued certificates
snapshot their five summary figures onto the row: the audit trail made
literal, with a test asserting snapshot equals recompute so any drift
sounds an alarm. One calculation path serves the draft preview, the issue
snapshot and the rendered document. The importer ignores the
spreadsheet's own Amount column (amounts are recomputed from qty x rate —
single source of truth) and prefers refusing ambiguity to guessing. No
CSRF tokens and no user accounts by design: a local single-user tool with
no session of value to forge (Flask-WTF is the documented upgrade path).
PDF export is the browser's own print-to-PDF: the print stylesheet —
DRAFT watermark included — is the document definition, with no second
rendering path to drift. openpyxl over pandas: cell values are needed,
not dataframes, and the dependency footprint matters for a lightweight
tool.

## Ideas beyond v1 (deliberately not built)

Advance-payment recovery, VAT, materials-on-site, and price adjustment —
the natural Layer 3 for contracts that need them. Each slots into the
certificate summary the same way retention does: as a clearly labelled,
auditable line computed by the engine.

## Development note: schema changes

There are deliberately no migrations (single-user local tool, schema
stable at v1; Alembic is the documented upgrade path if that changes).
After pulling a schema change, delete `instance/ipc.sqlite` and run
`flask --app app init-db` again.

## License

MIT — see `LICENSE`
