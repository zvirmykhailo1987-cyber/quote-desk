# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Arithmetic: against hand-computed cases and, over random orders, against an oracle in exact fractions."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from quotedesk import pricing as P
from quotedesk.catalogue import default_catalogue
from quotedesk.evals import _oracle

CAT = default_catalogue()
DAY = date(2026, 11, 24)
A, B, C = CAT.customers["C001"], CAT.customers["C002"], CAT.customers["C003"]
SCREW, BEARING, CABLE = CAT.by_sku["VTE-08035-8Z"], CAT.by_sku["CUS-6204-2RS"], CAT.by_sku["CAV-3G025"]


@pytest.mark.parametrize(
    ("text", "factor"), [("40+10", "0.54"), ("0", "1"), ("35", "0.65"), ("30+5", "0.665"), ("12,5", "0.875")]
)
def test_cascade(text, factor):
    assert P.cascade(text) == Decimal(factor)


@pytest.mark.parametrize("text", ["100", "-5", "50+120"])
def test_cascade_rejects_nonsense(text):
    with pytest.raises(P.PricingError):
        P.cascade(text)


def test_pack_rounding_is_always_up():
    assert P.round_to_pack(SCREW, Decimal(1)) == 100
    assert P.round_to_pack(SCREW, Decimal(100)) == 100
    assert P.round_to_pack(SCREW, Decimal(101)) == 200


def test_line_by_hand():
    # 22.23 is the list price per 100; class A pays 40+10, and 500 pieces reach the 5% step
    x = P.price_line(1, SCREW, Decimal(500), A, DAY)
    net = (SCREW.price * Decimal("0.54") * Decimal("0.95")).quantize(Decimal("0.0001"))
    assert (x.net, x.total) == (f"{net}", f"{P.r2(net * 5)}")
    assert (x.discount, x.tier) == ("40+10", "5")


def test_tier_steps():
    assert [P.tier(SCREW, Decimal(q)) for q in (499, 500, 1000, 2500)] == [0, 5, 8, 12]


def test_half_up_not_bankers():
    assert P.r2(Decimal("0.125")) == Decimal("0.13")
    assert P.r2(Decimal("2.665")) == Decimal("2.67")


def test_quantity_notes_stock_and_dates():
    x = P.price_line(1, SCREW, Decimal(30), A, DAY)
    assert x.qty == "100" and any("portata da 30 a 100" in n for n in x.notes)
    none = replace(SCREW, stock=0)
    y = P.price_line(1, none, Decimal(100), A, DAY, wanted="2026-11-25")
    assert not y.stock and any("non a magazzino" in n for n in y.notes) and any("data richiesta" in n for n in y.notes)
    some = P.price_line(1, replace(SCREW, stock=50), Decimal(100), A, DAY)
    assert any("disponibili 50" in n for n in some.notes)
    assert P.price_line(1, replace(SCREW, stock=10_000), Decimal(100), A, DAY).ships == "2026-11-26"


@pytest.mark.parametrize("qty", ["0", "-1", "NaN", "Infinity", "1000001"])
def test_bad_quantities_are_refused(qty):
    with pytest.raises(P.PricingError):
        P.price_line(1, SCREW, Decimal(qty), A, DAY)


def test_discontinued_is_refused():
    with pytest.raises(P.PricingError):
        P.price_line(1, CAT.by_sku["CUS-6201-OP"], Decimal(1), A, DAY)


def test_margin_floor():
    x = P.price_line(1, replace(SCREW, cost=SCREW.price), Decimal(100), A, DAY)
    assert x.below_margin
    t = P.totals([x], {SCREW.sku: SCREW}, A, DAY)
    assert t.needs_manager


def line(total, weight="1", sku="CUS-6204-2RS"):
    return P.PricedLine(1, sku, "x", "1", "1", "PZ", "1", 1, "0", "0", "1", total, weight, "2026-11-26", True)


ITEMS = {i.sku: i for i in CAT.items}


def test_handling_and_transport_thresholds():
    low, mid, high = (P.totals([line(v)], ITEMS, A, DAY) for v in ("149.99", "150.00", "500.00"))
    assert (low.handling, mid.handling) == ("12.00", "0.00")
    assert (mid.transport, high.transport) == ("7.50", "0.00")
    assert (
        low.total
        == f"{P.r2(Decimal('149.99') + 12 + Decimal('7.50')) + P.r2((Decimal('149.99') + 12 + Decimal('7.50')) * 22 / 100)}"
    )


@pytest.mark.parametrize(
    ("kg", "zone", "price"),
    [("5", 1, "7.50"), ("5.01", 1, "10.00"), ("100", 6, "74.00"), ("100.1", 1, "22.18"), ("250", 5, "116.50")],
)
def test_transport_brackets(kg, zone, price):
    assert P.transport_cost(Decimal(kg), zone) == Decimal(price)


@pytest.mark.parametrize(("prov", "zone"), [("PD", 1), ("mi", 2), ("RM", 3), ("BA", 4), ("CT", 5), ("EE", 6), ("??", 6)])
def test_zones(prov, zone):
    assert P.zone_of(prov) == zone


def test_vat_regimes():
    intent = next(c for c in CAT.customers.values() if c.vat == "dichiarazione_intento")
    eu = next(c for c in CAT.customers.values() if c.vat == "intra_ue")
    for c, text in ((intent, "art. 8"), (eu, "art. 41")):
        t = P.totals([line("200.00")], ITEMS, c, DAY)
        assert t.vat == "0.00" and text in t.vat_text
    assert P.totals([line("600.00")], ITEMS, eu, DAY).transport != "0.00"  # abroad is never free


def test_unknown_customer_pays_list_and_needs_a_manager():
    x = P.price_line(1, BEARING, Decimal(1), None, DAY)
    assert Decimal(x.net) == BEARING.price
    assert P.totals([x], ITEMS, None, DAY).needs_manager


def test_validity_is_shorter_for_copper():
    assert P.totals([line("200", sku=CABLE.sku)], ITEMS, A, DAY).valid_until == "2026-12-01"
    assert P.totals([line("200")], ITEMS, A, DAY).valid_until == "2026-12-09"


def test_empty_order():
    t = P.totals([], ITEMS, A, DAY)
    assert (t.total, t.handling, t.transport) == ("0.00", "0.00", "0.00")


@settings(max_examples=120, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    st.lists(
        st.tuples(st.sampled_from([i for i in CAT.items if i.active]), st.integers(1, 3000)),
        min_size=1,
        max_size=8,
        unique_by=lambda t: t[0].sku,
    ),
    st.sampled_from([None, *CAT.customers.values()]),
)
def test_every_order_matches_the_oracle_to_the_cent(order, customer):
    lines = [P.price_line(n, i, Decimal(q), customer, DAY) for n, (i, q) in enumerate(order, 1)]
    t = P.totals(lines, ITEMS, customer, DAY)
    o = _oracle()([(i.sku, str(q)) for i, q in order], customer.id if customer else None)
    assert {k: getattr(t, k) for k in o} == o
    assert Decimal(t.taxable) == sum(Decimal(x.total) for x in lines) + Decimal(t.handling) + Decimal(t.transport)


@pytest.mark.parametrize(("x", "text"), [("1234.5", "1.234,50 €"), ("0", "0,00 €"), ("1000000", "1.000.000,00 €")])
def test_italian_money(x, text):
    assert P.fmt_eur(x) == text


def test_italian_quantities_and_unit_prices():
    assert (P.fmt_qty("1000"), P.fmt_qty("2.5"), P.fmt_unit_price("2.4000"), P.fmt_unit_price("19.8450")) == (
        "1.000",
        "2,5",
        "2,40",
        "19,8450",
    )
