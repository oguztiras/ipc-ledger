"""Stage 4: the valuation engine.

These are the most important tests in the repository -- if they pass, the
certificates can be trusted; if they fail, nothing else matters. They run
without Flask or a database because the engine is a pure module.

The golden scenario at the bottom follows one contract through three
certificates -- including an overrun and a downward correction -- with
every figure hand-checkable from the comments.
"""
from decimal import Decimal

import pytest

from app.valuation import LineInput, value_certificate

D = Decimal


def L(code, contract_qty, rate, cum, prev="0", desc="-", unit="m3"):
    """Terse LineInput builder so the tests read like measurement sheets."""
    return LineInput(
        item_code=code, description=desc, unit=unit,
        contract_qty=D(contract_qty), unit_rate=D(rate),
        cumulative_qty=D(cum), previous_cumulative_qty=D(prev),
    )


# ---- the three rules --------------------------------------------------------


def test_certificate_one_simple_numbers():
    result = value_certificate(
        [L("A.01", "1200", "18.50", cum="600"),
         L("B.01", "890.250", "615.75", cum="100")],
        retention_pct=D("10"),
    )
    assert result.cumulative_work_done == D("72675.00")   # 11,100 + 61,575
    assert result.retention_held == D("7267.50")
    assert result.cumulative_due == D("65407.50")
    assert result.previous_certified == D("0")
    assert result.net_payable == D("65407.50")


def test_casts_down_total_is_sum_of_quantized_lines():
    # Rates chosen so line values need rounding before summing.
    lines = [
        L("X.1", "100", "0.335", cum="10"),   # 3.35
        L("X.2", "100", "0.335", cum="30"),   # 10.05
        L("X.3", "100", "0.335", cum="50"),   # 16.75
    ]
    result = value_certificate(lines, retention_pct=D("0"))
    assert result.cumulative_work_done == sum(
        (line.cumulative_value for line in result.lines), D("0")
    )
    assert result.cumulative_work_done == D("30.15")


def test_casts_across_period_is_difference_of_quantized_values():
    line = value_certificate(
        [L("X", "200", "0.33", cum="100.5", prev="50.25")],
        retention_pct=D("0"),
    ).lines[0]
    assert line.previous_value == D("16.58")     # 16.5825 -> 16.58
    assert line.cumulative_value == D("33.17")   # 33.165  -> 33.17 (half-up)
    assert line.this_period_value == D("16.59")  # the DIFFERENCE: 33.17-16.58
    # Independent rounding of (period qty x rate) = 50.25 x 0.33 = 16.5825
    # would print 16.58, and the row would not cast: 16.58+16.58 != 33.17.
    assert line.previous_value + line.this_period_value == line.cumulative_value


def test_telescoping_sum_of_nets_equals_final_cumulative_due():
    bill = [("A", "1000", "7.77"), ("B", "500", "13.13")]
    cumulatives = [("100", "50"), ("400", "260"), ("950", "500")]

    previous_due = D("0")
    previous_qtys = {"A": D("0"), "B": D("0")}
    nets = []
    for qty_a, qty_b in cumulatives:
        result = value_certificate(
            [L("A", bill[0][1], bill[0][2], cum=qty_a, prev=previous_qtys["A"]),
             L("B", bill[1][1], bill[1][2], cum=qty_b, prev=previous_qtys["B"])],
            retention_pct=D("10"),
            previous_certified=previous_due,
        )
        nets.append(result.net_payable)
        previous_due = result.cumulative_due
        previous_qtys = {"A": D(qty_a), "B": D(qty_b)}

    assert sum(nets, D("0")) == previous_due  # nothing lost, nothing doubled


# ---- retention --------------------------------------------------------------


def test_retention_rounds_half_up_on_the_boundary():
    result = value_certificate(
        [L("X", "10", "100.05", cum="1")],  # work done exactly 100.05
        retention_pct=D("10"),
    )
    assert result.retention_held == D("10.01")   # 10.005 rounds UP
    assert result.cumulative_due == D("90.04")


def test_retention_zero_and_full():
    lines = [L("X", "10", "50.00", cum="10")]
    no_retention = value_certificate(lines, retention_pct=D("0"))
    assert no_retention.cumulative_due == no_retention.cumulative_work_done

    full = value_certificate(lines, retention_pct=D("100"))
    assert full.cumulative_due == D("0.00")


def test_retention_pct_out_of_range_is_a_programming_error():
    lines = [L("X", "10", "50.00", cum="1")]
    with pytest.raises(ValueError):
        value_certificate(lines, retention_pct=D("-1"))
    with pytest.raises(ValueError):
        value_certificate(lines, retention_pct=D("100.01"))


# ---- corrections, overruns, edges -------------------------------------------


def test_downward_correction_gives_negative_this_period():
    line = value_certificate(
        [L("A", "1200", "18.50", cum="1180", prev="1250")],
        retention_pct=D("0"),
    ).lines[0]
    assert line.this_period_qty == D("-70")
    assert line.this_period_value == D("-1295.00")
    assert line.previous_value + line.this_period_value == line.cumulative_value


def test_net_payable_may_be_negative_and_is_reported_not_hidden():
    result = value_certificate(
        [L("A", "100", "10.00", cum="10")],          # due now: 90.00
        retention_pct=D("10"),
        previous_certified=D("500.00"),              # certified before: 500
    )
    assert result.net_payable == D("-410.00")


def test_overrun_flagged_beyond_contract_qty_not_at_it():
    result = value_certificate(
        [L("A", "1200", "18.50", cum="1250"),
         L("B", "450.5", "32.00", cum="450.5")],
        retention_pct=D("0"),
    )
    assert result.lines[0].overrun is True
    assert result.lines[1].overrun is False
    assert result.any_overrun is True


def test_zero_rate_items_value_zero_and_have_no_pct_complete():
    line = value_certificate(
        [L("NOTE", "1", "0.00", cum="1")], retention_pct=D("0")
    ).lines[0]
    assert line.cumulative_value == D("0.00")
    assert line.pct_complete is None


def test_pct_complete():
    line = value_certificate(
        [L("A", "200", "2.00", cum="50")], retention_pct=D("0")
    ).lines[0]
    assert line.pct_complete == D("25.0")


def test_negative_cumulative_is_a_programming_error():
    with pytest.raises(ValueError):
        value_certificate(
            [L("A", "10", "5.00", cum="-1")], retention_pct=D("10")
        )


def test_empty_certificate_is_refused():
    with pytest.raises(ValueError):
        value_certificate([], retention_pct=D("10"))


# ---- the golden scenario -----------------------------------------------------
# One contract, three certificates, every figure hand-checkable.
#
# Bill:  A.01 Excavation      1200    m3 @  18.50  =  22,200.00
#        A.02 Blinding         450.5  m2 @  32.00  =  14,416.00
#        B.01 RC C40           890.250 m3 @ 615.75 = 548,171.44
# Retention 10%.


def _bill(cum_a1, cum_a2, cum_b1, prev_a1="0", prev_a2="0", prev_b1="0"):
    return [
        L("A.01", "1200", "18.50", cum=cum_a1, prev=prev_a1),
        L("A.02", "450.5", "32.00", cum=cum_a2, prev=prev_a2),
        L("B.01", "890.250", "615.75", cum=cum_b1, prev=prev_b1),
    ]


def test_golden_three_certificate_scenario():
    # -- Certificate 1: A.01 600, A.02 0, B.01 100
    #    values 11,100.00 + 0.00 + 61,575.00 = 72,675.00 work done
    #    retention 7,267.50 -> due 65,407.50 -> net 65,407.50
    cert1 = value_certificate(
        _bill("600", "0", "100"), retention_pct=D("10")
    )
    assert cert1.cumulative_work_done == D("72675.00")
    assert cert1.net_payable == D("65407.50")

    # -- Certificate 2: A.01 1250 (OVERRUN), A.02 450.5 (done), B.01 500.250
    #    values 23,125.00 + 14,416.00 + 308,028.94 = 345,569.94
    #    (500.250 x 615.75 = 308,028.9375 -> .94)
    #    retention 34,556.994 -> 34,556.99 -> due 311,012.95
    #    net = 311,012.95 - 65,407.50 = 245,605.45
    cert2 = value_certificate(
        _bill("1250", "450.5", "500.250", prev_a1="600", prev_b1="100"),
        retention_pct=D("10"),
        previous_certified=cert1.cumulative_due,
    )
    assert cert2.cumulative_work_done == D("345569.94")
    assert cert2.retention_held == D("34556.99")
    assert cert2.cumulative_due == D("311012.95")
    assert cert2.net_payable == D("245605.45")
    assert cert2.any_overrun is True
    b01 = cert2.lines[2]
    assert b01.this_period_value == D("246453.94")  # 308,028.94 - 61,575.00

    # -- Certificate 3: A.01 corrected DOWN to 1180, A.02 450.5, B.01 done
    #    values 21,830.00 + 14,416.00 + 548,171.44 = 584,417.44
    #    retention 58,441.744 -> 58,441.74 -> due 525,975.70
    #    net = 525,975.70 - 311,012.95 = 214,962.75
    cert3 = value_certificate(
        _bill("1180", "450.5", "890.250",
              prev_a1="1250", prev_a2="450.5", prev_b1="500.250"),
        retention_pct=D("10"),
        previous_certified=cert2.cumulative_due,
    )
    assert cert3.cumulative_work_done == D("584417.44")
    assert cert3.cumulative_due == D("525975.70")
    assert cert3.net_payable == D("214962.75")

    a01 = cert3.lines[0]
    assert a01.this_period_qty == D("-70")           # the correction
    assert a01.this_period_value == D("-1295.00")
    assert a01.overrun is False                      # back inside contract qty

    # The telescoping identity over the whole job:
    total_paid = cert1.net_payable + cert2.net_payable + cert3.net_payable
    assert total_paid == cert3.cumulative_due == D("525975.70")


# ---- the retention cap (limit of retention) ----------------------------------


def test_retention_cap_binds_above_the_limit():
    # work done 60,000 -> uncapped retention 6,000 -> held at the 4,000 cap
    result = value_certificate(
        [L("X", "1000", "100.00", cum="600")],
        retention_pct=D("10"), retention_cap=D("4000.00"),
    )
    assert result.retention_held == D("4000.00")
    assert result.retention_capped is True
    assert result.cumulative_due == D("56000.00")


def test_retention_cap_inactive_below_and_exactly_at_the_limit():
    below = value_certificate(
        [L("X", "1000", "100.00", cum="300")],          # uncapped 3,000
        retention_pct=D("10"), retention_cap=D("4000.00"),
    )
    assert below.retention_held == D("3000.00")
    assert below.retention_capped is False

    exact = value_certificate(
        [L("X", "1000", "100.00", cum="400")],          # uncapped 4,000
        retention_pct=D("10"), retention_cap=D("4000.00"),
    )
    assert exact.retention_held == D("4000.00")
    assert exact.retention_capped is False              # the % set it, not the cap


def test_negative_cap_is_a_programming_error():
    with pytest.raises(ValueError):
        value_certificate(
            [L("X", "10", "5.00", cum="1")],
            retention_pct=D("10"), retention_cap=D("-1"),
        )


def test_capped_retention_telescopes_and_frees_net_payable():
    """Work done 30k -> 60k -> 90k, 10% retention, cap 4,000.

    Cert 1: retention 3,000 (uncapped)      due 27,000   net 27,000
    Cert 2: retention 4,000 (CAP binds)     due 56,000   net 29,000
    Cert 3: retention 4,000 (frozen at cap) due 86,000   net 30,000
    Once the cap binds, retention stops moving -- so cert 3's net equals
    the FULL growth in work done (30,000), nothing held back.
    """
    previous_due, previous_qty = D("0"), "0"
    nets = []
    for cum in ("300", "600", "900"):
        result = value_certificate(
            [L("X", "1000", "100.00", cum=cum, prev=previous_qty)],
            retention_pct=D("10"),
            previous_certified=previous_due,
            retention_cap=D("4000.00"),
        )
        nets.append(result.net_payable)
        previous_due, previous_qty = result.cumulative_due, cum

    assert nets == [D("27000.00"), D("29000.00"), D("30000.00")]
    assert sum(nets, D("0")) == previous_due == D("86000.00")
