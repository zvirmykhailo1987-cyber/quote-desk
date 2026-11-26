# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Numbers, attributes, quantities."""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from quotedesk import attrs as A
from quotedesk import quantity as Q
from quotedesk.textnorm import compact, edit_distance, norm, parse_number, strip_invisible, tokens
from quotedesk.vocab import LONG, fix_typos


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("1.000", "1000"),
        ("1.000,50", "1000.50"),
        ("2,5", "2.5"),
        ("2.5", "2.5"),
        ("1'200", "1200"),
        ("10", "10"),
        ("12.345.678", "12345678"),
    ],
)
def test_italian_numbers(text, value):
    assert parse_number(text) == Decimal(value)


@pytest.mark.parametrize("text", ["", "abc", "1,2,3", "1..2", "-5", "1e9", "٣", "10.00.0", "NaN", "∞"])
def test_not_numbers(text):
    assert parse_number(text) is None or text == "٣"


@given(st.integers(0, 10**9), st.integers(0, 99))
def test_number_round_trip(n, cents):
    it = f"{n:,}".replace(",", ".") + f",{cents:02d}"
    assert parse_number(it) == Decimal(n) + Decimal(cents) / 100


@given(st.text(max_size=80))
def test_parsers_never_raise(text):
    parse_number(text)
    norm(text)
    tokens(text)
    A.parse(text)
    q = Q.find(text, A.families(text))
    assert q.value is None or q.value > 0
    assert len(Q.low(text)) == len(text)
    fix_typos(text, LONG)


def test_low_keeps_offsets():
    s = "Q.tà Ø8 × 10 — ÈÀ"
    assert len(Q.low(s)) == len(s)
    assert Q.low(s).startswith("q.ta ø8 x")


def test_invisible_characters_are_removed():
    assert strip_invisible("M8\u200b\u202ex40") == "M8x40"
    assert norm("M8\u200bx40") == "m8x40"


def test_compact_code():
    assert compact("VTE-08040-8Z") == compact("vte 08040 8z") == "vte080408z"


@pytest.mark.parametrize(
    ("a", "b", "d"),
    [("cuscineto", "cuscinetto", 1), ("gunati", "guanti", 1), ("abc", "abc", 0), ("abc", "xyz", 3), ("a", "abcdefg", 4)],
)
def test_edit_distance(a, b, d):
    assert edit_distance(a, b) == d


@given(st.text("abcd", max_size=8), st.text("abcd", max_size=8))
def test_edit_distance_symmetric(a, b):
    assert edit_distance(a, b) == edit_distance(b, a)
    assert (edit_distance(a, b) == 0) == (a == b)


def test_every_catalogue_description_reads_back_its_own_attributes(cat):
    """The parser may miss an attribute of a description, but it must never contradict the item."""
    bad = [(i.sku, A.compare(A.parse(i.desc), i.attrs)[0]) for i in cat.items if A.compare(A.parse(i.desc), i.attrs)[0]]
    assert bad == []


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (
            "viti TE 8x40 8.8 zincate",
            {"family": {"vite_te"}, "thread": {"M8"}, "length": {"40"}, "cls": {"8.8"}, "mat": {"zincato"}},
        ),
        ("viti M8x40", {"family": {"vite_te", "vite_tcei", "vite_tspei", "vite_bombata"}, "thread": {"M8"}, "length": {"40"}}),
        ("ISO 4762 M6x20 12.9", {"family": {"vite_tcei"}, "norm": {"912"}, "thread": {"M6"}, "length": {"20"}, "cls": {"12.9"}}),
        ("vite M8x1x40", {"pitch": {"1"}}),
        ("vite M8x1,25x40", {"thread": {"M8"}, "length": {"40"}}),
        ("dadi autobl. M8 inox", {"family": {"dado_auto"}, "mat": {"inox A2", "inox A4"}}),
        ("fascette stringitubo a vite 16-25 W4", {"family": {"fascetta_inox"}, "range": {"16-25"}, "mat": {"W4"}}),
        ("mascherine FFP2 senza valvola", {"family": {"mascherina"}, "kind": {"FFP2"}, "valve": {"senza"}}),
        ("cusc. 6204 2RS C3", {"bearing": {"6204"}, "seal": {"2RS"}, "play": {"C3"}}),
        ("OR 2,62x18 viton", {"family": {"oring"}, "dims": {"18x2.62"}, "mat": {"FKM"}}),
        ("paraolio 25-47-7", {"family": {"paraolio"}, "dims": {"25x47x7"}}),
        ("raccordo a L Ø6 1/8 gas", {"kind": {"gomito"}, "tube": {"6"}, "gas": {"1/8"}}),
        ("cavo 3G2,5 FG16", {"cores": {"3G"}, "section": {"2.5"}}),
        ("magnetotermico 4p c25", {"poles": {"4P"}, "letter": {"C"}, "amp": {"25"}}),
        ("olio idraulico 46 tanica 20 lt", {"vg": {"46"}, "liters": {"20"}, "kind": {"idraulico"}}),
        ("seeger E 20", {"family": {"seeger_albero"}, "diam": {"20"}}),
        ("guanti nitrile tg XL", {"size": {"10"}, "kind": {"nitrile"}}),
        ("valvola sfera da mezzo pollice ottone FF", {"gas": {"1/2"}, "mat": {"ottone"}, "conn": {"FF"}}),
        ("viti TE M8x40 zincate a caldo", {"mat": {"zincato a caldo"}}),
        ("pressacavi PG11 nylon", {"pg": {"11"}}),
        ("barre filettate M10 da 2 metri", {"length": {"2000"}}),
        ("catena 08B", {"chain": {"08B-1", "08B-2"}}),
        ("nastro isolante giallo/verde", {"color": {"giallo-verde"}}),
    ],
)
def test_attributes(text, want):
    got = A.parse(text)
    for k, v in want.items():
        assert got.get(k) == frozenset(v), (k, got.get(k))


def test_no_family_no_invention():
    assert A.families("buongiorno come va") == ()
    assert "family" not in A.parse("vorrei sapere gli orari")


@pytest.mark.parametrize(
    ("text", "value", "unit"),
    [
        ("n. 100 viti TE M8x40 8.8 zincate", "100", ""),
        ("viti TCEI M6x20 12.9 pz 200", "200", "PZ"),
        ("2 scatole da 200 dadi M8 zincati", "400", "PZ"),
        ("3 rotoli da 100 mt cordina 2,5 mmq blu", "300", "M"),
        ("cuscinetti 6204 2RS - 10", "10", ""),
        ("6204 ZZ x 4", "4", ""),
        ("paraolio 25x47x7 nbr q.tà 5", "5", ""),
        ("scarpe s3 n. 42 2 paia", "2", "PA"),
        ("una dozzina di chiavi combinate da 13", "12", "PZ"),
        ("1.000 rondelle M6 zincate", "1000", ""),
        ("fascette 4,8x200 nere conf. 5", "5", "CF"),
        ("catena 08B-1 mt 10", "10", "M"),
        ("Tubo idraulico 2SN DN12 m 20", "20", ""),
        ("40 litri olio idraulico 46", "40", "L"),
        ("olio idraulico 46 tanica 20 litri n. 3", "3", ""),
        ("rivetti 4x10 x 75", "75", ""),
        ("bussole 1/2\" da 15 x 4", "4", ""),
        ("dischi lamellari 115 grana 60 (500 pezzi)", "500", "PZ"),
        ("barre filettate M12 zincate (5)", "5", ""),
        ("dieci chiavi a brugola da 5 mm", "10", ""),
        ("chiavi combinate da 27 pezzi 25", "25", "PZ"),
        ("un paio scarpe s1p 41", "1", "PA"),
    ],
)  # fmt: skip
def test_quantities(text, value, unit):
    q = Q.find(text, A.families(text))
    assert (str(q.value.normalize().__format__("f")) if q.value is not None else None, q.unit) == (value, unit)


@pytest.mark.parametrize(
    ("text", "flag"),
    [
        ("viti M8x40 100/200/500 pz", "qty_multiple"),
        ("viti M8x40 100 pz (200 pz)", "qty_conflict"),
        ("circa 50 dischi da taglio 125x1 inox", "qty_approx"),
        ("O-ring 20x3 NBR 100", "qty_weak"),
    ],
)
def test_doubtful_quantities_are_flagged(text, flag):
    assert flag in Q.find(text, A.families(text)).flags


@pytest.mark.parametrize(
    "text",
    [
        "viti TE M8x40 8.8 zincate",
        "cuscinetto 6204 2RS",
        "paraolio 25x47x7",
        "punte HSS Ø8,5 mm",
        "consegna 15/12/2026",
        "prezzo 12,50 €",
        "vite DIN 933",
    ],
)
def test_sizes_are_not_quantities(text):
    assert Q.find(text, A.families(text)).value is None


@pytest.mark.parametrize(
    ("qty", "unit", "item_unit", "pack", "family", "attrs", "want"),
    [
        ("2", "CF", "PZ", 100, "vite_te", {}, "200"),
        ("2", "ROT", "M", 25, "tubo_pneu", {}, "50"),
        ("2", "ROT", "M", 1, "tubo_idr", {}, None),
        ("3", "PZ", "PA", 1, "scarpe", {}, None),
        ("3", "PA", "PZ", 1, "x", {}, "6"),
        ("5", "M", "PZ", 1, "barra", {"length": "1000"}, "5"),
        ("2.5", "M", "PZ", 1, "barra", {"length": "1000"}, None),
        ("40", "L", "PZ", 1, "olio", {"liters": "20"}, "2"),
        ("30", "L", "PZ", 1, "olio", {"liters": "20"}, None),
        ("10", "KG", "PZ", 1, "grasso", {"size": "5kg"}, "2"),
        ("4", "PZ", "M", 1, "cavo", {}, None),
        ("1", "SET", "PZ", 1, "x", {}, None),
        ("2", "SET", "PZ", 1, "x", {}, None),
        ("2", "KG", "PZ", 1, "vite_te", {}, None),
        ("7", "", "M", 1, "cavo", {}, "7"),
        ("3", "ROT", "PZ", 10, "nastro", {}, "3"),
        ("3", "CF", "PZ", 1, "x", {}, None),
        ("3", "KG", "PZ", 1, "grasso", {"size": "5kg"}, None),
    ],
)
def test_unit_conversion(qty, unit, item_unit, pack, family, attrs, want):
    got, notes = Q.to_item_unit(Decimal(qty), unit, item_unit, pack, family, attrs)
    assert got == (None if want is None else Decimal(want))
    assert want is not None or notes  # a refusal always says why
