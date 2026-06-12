"""Form parsing and validation.

Why manual validation instead of Flask-WTF/WTForms: this is a local,
single-user tool with no authentication, so CSRF tokens would protect
nothing of value, and writing the rules by hand keeps the dependency list
short and every rule explicit and unit-testable. If the app ever grows
accounts or gets deployed multi-user, swapping in Flask-WTF (which brings
CSRF protection and field plumbing) is the documented upgrade path.

The golden rule in here: user input NEVER touches float. Every number is
parsed straight from string to Decimal, with thousands separators stripped,
so "48,500,000.00" arrives as Decimal('48500000.00') exactly.
"""
from decimal import Decimal, InvalidOperation


def parse_decimal(raw, *, places, minimum=None, maximum=None):
    """Parse one form string into a Decimal.

    Returns (value, error) -- exactly one of them is None. Accepts
    thousands separators (commas or spaces). Rejects more than `places`
    decimal places instead of silently rounding: a contract value is the
    user's number, not ours to adjust.
    """
    cleaned = (raw or "").strip().replace(",", "").replace(" ", "")
    if cleaned == "":
        return None, "This field is required."
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None, "Enter a number, e.g. 1500000.00"
    # Decimal happily parses "NaN" and "Infinity" without raising -- a
    # sneaky input that would corrupt every calculation downstream.
    if not value.is_finite():
        return None, "Enter a number, e.g. 1500000.00"
    if value.as_tuple().exponent < -places:
        return None, f"Use at most {places} decimal places."
    if minimum is not None and value < minimum:
        return None, f"Must be at least {minimum}."
    if maximum is not None and value > maximum:
        return None, f"Must be at most {maximum}."
    return value, None


def parse_project_form(form):
    """Validate the new-project form.

    Returns (data, errors): `data` holds cleaned values ready for the
    Project constructor, `errors` maps field name -> message. An empty
    errors dict means the form is good. Note that BOTH are always built in
    full -- the user gets every problem reported at once, not one per
    submit.
    """
    data, errors = {}, {}

    for field, label, maxlen in (
        ("name", "Project name", 200),
        ("employer", "Employer", 200),
        ("contractor", "Contractor", 200),
    ):
        value = (form.get(field) or "").strip()
        if not value:
            errors[field] = f"{label} is required."
        elif len(value) > maxlen:
            errors[field] = f"{label} must be {maxlen} characters or fewer."
        else:
            data[field] = value

    contract_ref = (form.get("contract_ref") or "").strip()
    if len(contract_ref) > 100:
        errors["contract_ref"] = "Contract reference must be 100 characters or fewer."
    else:
        data["contract_ref"] = contract_ref or None

    currency = (form.get("currency") or "").strip().upper()
    if len(currency) == 3 and currency.isalpha():
        data["currency"] = currency
    else:
        errors["currency"] = "Use a 3-letter currency code, e.g. QAR, SAR, TRY."

    value, err = parse_decimal(
        form.get("contract_value"), places=2, minimum=Decimal("0.01")
    )
    if err:
        errors["contract_value"] = err
    else:
        data["contract_value"] = value

    value, err = parse_decimal(
        form.get("retention_pct"),
        places=2,
        minimum=Decimal("0"),
        maximum=Decimal("100"),
    )
    if err:
        errors["retention_pct"] = err
    else:
        data["retention_pct"] = value

    # The cap is optional: blank means "no limit of retention".
    raw_cap = (form.get("retention_cap_pct") or "").strip()
    if raw_cap == "":
        data["retention_cap_pct"] = None
    else:
        value, err = parse_decimal(
            raw_cap, places=2, minimum=Decimal("0"), maximum=Decimal("100")
        )
        if err:
            errors["retention_cap_pct"] = err
        else:
            data["retention_cap_pct"] = value

    return data, errors
