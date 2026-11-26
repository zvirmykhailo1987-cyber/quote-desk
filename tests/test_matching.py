# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Search and decision: what is taken, what is asked, what is never guessed."""

from __future__ import annotations

import asyncio

import psycopg
import pytest

from quotedesk import matching as M
from quotedesk import memory as mem
from quotedesk.memory import Rule
from quotedesk.retrieval import BM25, Hit, Hybrid, MemoryVectors, PgVectors, embed, fuse


@pytest.mark.parametrize(
    ("text", "sku"),
    [
        ("viti TE M8x35 8.8 zincate", "VTE-08035-8Z"), ("cuscineto 6204 2rs", "CUS-6204-2RS"), ("dado autoblocante M8 zincato", "DAU-08-Z"), ("racc. diritto 8-1/4", "RAC-D08-14"),
        ("OR 2,62x18 viton", "ORI-018262-F"), ("tubo rilsan Ø8 blu", "TUB-A08-B"), ("VTE-08040-8Z", "VTE-08040-8Z"), ("vte 08040 8z vite M8x40 zincata", "VTE-08040-8Z"), ("VTC050108Z", "VTC-05010-8Z"),
        ("guanti antitaglio tg L", "GUA-T09"), ("magnetotermico 4P C25", "INT-4PC25"), ("fascette stringitubo 16-25 inox", "FAI-1625-W4"),
    ],
)  # fmt: skip
async def test_clear_lines_are_taken(matcher, text, sku):
    m = await matcher.match(text)
    assert (m.status, m.sku) == (M.OK, sku), m.reason


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("viti M8x35 zincate", M.OK), ("viti M8x40 zincate", M.AMBIGUOUS), ("rondelle M8", M.AMBIGUOUS), ("viti TE M8x40 zincate a caldo", M.NOT_FOUND), ("vite M8x1x40", M.NOT_FOUND),
        ("pressacavi PG11 nylon", M.NOT_FOUND), ("cuscinetti 6205 ZZ C3", M.NOT_FOUND), ("flangia quadra", M.NOT_FOUND), ("VTE-08040-8Z vite M10x40", M.CONFLICT), ("guanti pelle fiore tg 9", M.REPLACED),
        ("CUS-6201-OP", M.REPLACED), ("VTE-08O40-8Z", M.CONFIRM), ("magnetotermico differenziale 2P C16", M.CONFIRM), ("viti TE M8x35 inox A2 sinistre", M.CONFIRM), ("cuscinetto 6204 2RS 20x47x14", M.CONFIRM),
        ("cuscinetti 6204 2RS o ZZ", M.CONFIRM), ("cuscinetti 6204 2RS oppure equivalenti", M.CONFIRM), ("dadi M8 non zincati", M.CONFIRM), ("bussole 1/2 da 19 e grassi", M.CONFIRM),
        ("VTE-08040-8Z e CUS-6204-2RS", M.AMBIGUOUS), ("nastro isolante nero e rosso", M.AMBIGUOUS), ("", M.NOT_FOUND), ("olio idraulico 32 tanica 5 litri", M.REPLACED),
    ],
)  # fmt: skip
async def test_doubtful_lines_are_not_taken(matcher, text, status):
    m = await matcher.match(text)
    if text == "viti M8x35 zincate":  # two families have that size in zinc: never assume which
        assert m.status == M.AMBIGUOUS
        return
    assert m.status == status, (m.reason, m.sku)
    assert m.sku is None


async def test_ambiguity_names_the_attribute_that_settles_it(matcher):
    m = await matcher.match("paraoli 30x47x7")
    assert m.missing == ["mat"]
    assert {c.sku for c in m.candidates} == {"PAR-304707-N", "PAR-304707-F"}
    assert "materiale" in m.reason


async def test_convention_is_shown_as_an_assumption(matcher):
    m = await matcher.match("cuscinetti 6204 2RS")
    assert m.assumptions and "gioco" in m.assumptions[0]


async def test_code_that_is_not_ours_is_confirmed(matcher):
    m = await matcher.match("cuscinetti 6204 2RS", code="ABC-777")
    assert m.status == M.CONFIRM


async def test_heading_is_part_of_the_line(matcher):
    assert (await matcher.match("M6x20", heading="Viti TCEI 12.9 brunite")).sku == "VTC-06020-12B"


# memory --------------------------------------------------------------------------------------------------------------
def rule(kind, key, value, family="", id_=1):
    return Rule(id_, "C006", kind, key, value, family)


async def test_alias_rule(matcher):
    r = [rule("alias", "VT-88", "VTE-08035-8Z")]
    m = await matcher.match("nostro codice VT-88", rules=r)
    assert (m.status, m.sku, m.how, m.rule_ids) == (M.OK, "VTE-08035-8Z", "memory", [1])
    assert (await matcher.match("VT-889", rules=r)).status != M.OK  # only the whole code
    assert (await matcher.match("VT-88 vite M10x40", rules=r)).status != M.OK  # the text wins over the rule
    assert (await matcher.match("pezzo", code="VT-88", rules=r)).sku == "VTE-08035-8Z"
    assert (await matcher.match("VT-88", rules=[rule("alias", "VT-88", "CUS-6201-OP")])).status != M.OK  # out of range


async def test_default_rule(matcher):
    r = [rule("default", "mat", "zincato", "rondella")]
    m = await matcher.match("rondelle piane M8", rules=r)
    assert (m.status, m.sku, m.how) == (M.OK, "RON-08-Z", "memory")
    assert any("regola" in a for a in m.assumptions)
    assert (await matcher.match("rondelle piane M8 inox A2", rules=r)).sku == "RON-08-A2"  # said wins over habit
    assert (await matcher.match("dadi M8", rules=r)).status == M.AMBIGUOUS  # another family


def test_proposals(cat):
    assert mem.propose("nostro codice VT-88", "VT-88", "VTE-08035-8Z", [], cat) == [("alias", "VT-88", "VTE-08035-8Z", "vite_te")]
    assert mem.propose("rondelle piane M8", "", "RON-08-Z", ["RON-08-Z", "RON-08-A2"], cat) == [
        ("default", "mat", "zincato", "rondella")
    ]
    assert mem.propose("chiavi combinate", "", "CHC-13", ["CHC-13", "CHC-14"], cat) == []  # a size is not a habit
    assert (
        mem.propose("coperchi RAL9005", "", "VTE-08035-8Z", [], cat) == []
    )  # a word that looks like a code is not the customer's code
    assert mem.propose("VT-88", "", "VTE-08035-8Z", [], cat) == [("alias", "VT-88", "VTE-08035-8Z", "vite_te")]
    assert mem.propose("rondelle M8", "", "NO-SKU", [], cat) == []
    assert mem.propose("rondelle piane M8", "", "RON-08-Z", ["RON-08-Z"], cat) == []
    assert mem.propose("viti M8x40 DIN 933", "", "VTE-08040-8Z", [], cat) == []  # sizes and norms are not customer codes
    assert mem.propose("rondelle M8 zincate", "", "RON-08-Z", ["RON-08-Z", "ROL-08-Z"], cat) == []


def test_conflicting_rules():
    a, b = rule("alias", "VT-88", "VTE-08035-8Z"), rule("alias", "vt88", "VTE-08040-8Z", id_=2)
    assert mem.conflicts(b, [a]) == [a]
    assert mem.conflicts(a, [a]) == []
    d1, d2 = rule("default", "mat", "zincato", "dado"), rule("default", "mat", "inox A2", "dado", 2)
    assert mem.conflicts(d2, [d1, a]) == [d1]
    assert mem.conflicts(rule("default", "mat", "inox A2", "rondella", 3), [d1]) == []
    assert "quando non è indicato" in d1.says() and "significa" in a.says()


# search --------------------------------------------------------------------------------------------------------------
def test_embedding_is_deterministic_and_normalised():
    v = embed("cuscinetto 6204-2RS")
    assert v == embed("CUSCINETTO 6204-2RS")
    assert abs(sum(x * x for x in v) - 1) < 1e-3
    assert not any(embed(""))


async def test_typo_is_closer_to_its_word_than_to_others(cat):
    hits = await MemoryVectors(cat.items).search("paraoglio 25x47x7 NBR", 3)
    assert hits[0].sku == "PAR-254707-N"


async def test_bm25_ignores_unknown_words(cat):
    bm = BM25(cat.items)
    assert await bm.search("zzzz qqqq", 5) == []
    assert (await bm.search("cinghia SPA 1250", 1))[0].sku == "CIN-SPA1250"


def test_fusion_rewards_agreement():
    a, b = [Hit("x", 9), Hit("y", 8)], [Hit("y", 1), Hit("z", 0.5)]
    assert next(h.sku for h in fuse([a, b], 3)) == "y"


async def test_pgvector_ranks_like_memory(pool, cat):
    pg, memory = PgVectors(pool), MemoryVectors(cat.items)
    for q in ("viti TE M8x40 zincate", "cuscineto 6204 2rs", "tubo rilsan blu", "guanti nitrile tg 9", "valvola sfera 1/2"):
        a, b = await pg.search(q, 10), await memory.search(q, 10)
        assert [h.sku for h in a] == [h.sku for h in b], q
    assert await pg.search("", 3) == [] == await memory.search("", 3)


class Broken:
    def __init__(self, exc):
        self.exc = exc

    async def search(self, text, k):
        if self.exc is None:
            await asyncio.sleep(5)
        raise self.exc


@pytest.mark.parametrize("exc", [psycopg.OperationalError("down"), OSError("net"), None])
async def test_vector_failure_falls_back_to_bm25_and_says_so(cat, exc):
    h = Hybrid(Broken(exc), BM25(cat.items), timeout=0.05)
    hits = await h.search("cinghia SPA 1250", 3)
    assert hits[0].sku == "CIN-SPA1250"
    assert "solo BM25" in h.degraded
    m = await M.Matcher(cat, h).match("cinghia SPA 1250")
    assert m.sku == "CIN-SPA1250"


async def test_degraded_clears_when_vectors_come_back(cat):
    class Back:  # no clock and no work: the time limit must not decide this test
        async def search(self, text, k):
            return []

    h = Hybrid(Broken(OSError("x")), BM25(cat.items), timeout=60)
    await h.search("cinghia", 1)
    assert h.degraded
    h.vectors = Back()
    await h.search("cinghia", 1)
    assert h.degraded == ""
