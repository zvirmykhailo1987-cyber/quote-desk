# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The model reader against fakes only. No test here, or anywhere, calls a model."""

from __future__ import annotations

import sys
import time
import types
from decimal import Decimal

import pytest

from quotedesk import llm
from quotedesk.llm import LLMUnavailable, ModelReader, SpendCap, merge, verify
from quotedesk.mailparse import parse
from quotedesk.reader import Reading, RequestLine

MAIL = parse(
    "Da: a <a@b.example>\nOggetto: x\n\nvorrei i soliti, 30 pz del paraolio grande 40x62x8 NBR\ne basta\nCordiali saluti\nMario Rossi",
    received="2026-11-23",
)


@pytest.fixture(autouse=True)
def _fake_clients_may_answer(monkeypatch):
    # every client in this file is a fake one; CI sets QUOTEDESK_REPLAY_ONLY=1 so that no real model is ever called
    monkeypatch.delenv("QUOTEDESK_REPLAY_ONLY", raising=False)


GOOD = {
    "text": "paraolio grande 40x62x8 NBR",
    "qty": "30",
    "unit": "pz",
    "source": [1],
    "quote": "30 pz del paraolio grande 40x62x8 NBR",
}


def test_verified_line_is_kept():
    lines, rejected = verify(MAIL, {"lines": [GOOD]})
    assert rejected == []
    assert (lines[0].qty, lines[0].unit, lines[0].by, lines[0].source) == ("30", "PZ", "model", [1])


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"quote": "40 pz del paraolio"}, "citazione assente"),
        ({"quote": "3"}, "citazione assente"),
        ({"qty": "31"}, "quantità non nella citazione"),
        ({"qty": "62"}, "la quantità è una misura"),
        ({"qty": "tanti"}, "quantità non numerica"),
        ({"qty": "0"}, "quantità non numerica"),
        ({"source": [99]}, "righe inesistenti"),
        ({"source": []}, "formato"),
        ({"text": "paraolio 40x62x8 FKM"}, "parole aggiunte"),
        ({"text": ""}, "parole aggiunte"),
        ({"unit": "scatole"}, "unità non nella citazione"),
        ({"text": 5}, "formato"),
    ],
)
def test_unverified_lines_are_dropped(change, why):
    lines, rejected = verify(MAIL, {"lines": [{**GOOD, **change}]})
    assert lines == [] and why in rejected[0]["why"]


@pytest.mark.parametrize("answer", [None, [], {"lines": "x"}, {"lines": [None, 3, "a", {}]}, {}])
def test_malformed_answers(answer):
    lines, _ = verify(MAIL, answer)
    assert lines == []


def rl(n, text, source, **kw):
    return RequestLine(n, text, kw.pop("qty", "1"), "", source, text, **kw)


def test_the_model_adds_candidates_and_removes_nothing():
    rules = Reading(
        "da_verificare",
        [rl(1, "dadi M8", [1]), rl(2, "boh", [3], flags=["qty_weak"])],
        [{"n": 5, "text": "viti", "why": "y", "lines": []}],
    )
    model = Reading(
        "richiesta",
        [
            rl(1, "altro", [1], by="model"),
            rl(2, "paraolio", [3], by="model"),
            *[rl(k, "viti", [5], by="model") for k in (3, 4, 5)],
        ],
    )
    m = merge(rules, model)
    assert [(x.n, x.text, x.by) for x in m.lines] == [(1, "dadi M8", "rules"), (2, "boh", "rules"), (3, "viti", "model")]
    assert m.lines[1].flags == ["qty_weak"] and m.lines[2].flags == ["model"]  # a doubt stays, and what the model adds is one
    assert m.unread == rules.unread and m.kind == "da_verificare"


def fake(answer, calls):
    def call(system, text, schema, model):
        calls.append(text)
        return answer, {"tokens_in": 1000, "tokens_out": 100}

    return call


async def test_cassette_cost_and_privacy_of_the_prompt(tmp_path):
    calls: list[str] = []
    r = ModelReader(fake({"lines": [GOOD]}, calls), model="claude-haiku-5-5", cassette=tmp_path)
    reading = await r.read(MAIL, [{"code": "unsure", "text": "riga 1"}])
    assert len(reading.lines) == 1 and r.usage["cost_usd"] == "0.000150"
    assert "Mario Rossi" not in calls[0] and "a@b.example" not in calls[0]  # signature and address stay out
    again = ModelReader(fake(None, calls), model="claude-haiku-5-5", cassette=tmp_path, replay_only=True)
    assert len((await again.read(MAIL, [{"code": "unsure", "text": "riga 1"}])).lines) == 1
    assert len(calls) == 1 and again.usage["cost_usd"] == "0"
    with pytest.raises(LLMUnavailable):
        await again.ask("something new")


async def test_spend_cap(tmp_path):
    r = ModelReader(fake({"lines": []}, []), model="claude-opus-5-5", cassette=tmp_path, cap=SpendCap(Decimal("0.005")))
    await r.ask("one")
    with pytest.raises(LLMUnavailable, match="spesa"):
        await r.ask("two")


async def test_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "TIMEOUT_S", -1.9)
    r = ModelReader(lambda *a: (time.sleep(0.5), None)[1], cassette=tmp_path)
    with pytest.raises(LLMUnavailable, match="tempo"):
        await r.ask("x")


async def test_unwritable_cassette_does_not_lose_the_answer(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("x")
    r = ModelReader(fake({"lines": []}, []), cassette=blocked / "sub")
    assert await r.ask("x") == {"lines": []}
    assert r.usage["cassette"] == "not written"


class _Block:
    type = "text"

    def __init__(self, text):
        self.text = text


def _sdk(monkeypatch, text="{}", stop="end_turn", exc=None):
    mod = types.ModuleType("anthropic")

    class AnthropicError(Exception):
        pass

    class Messages:
        def create(self, **kw):
            if exc:
                raise AnthropicError("down")
            return types.SimpleNamespace(
                stop_reason=stop, content=[_Block(text)], usage=types.SimpleNamespace(input_tokens=10, output_tokens=5)
            )

    mod.AnthropicError = AnthropicError
    mod.Anthropic = lambda **kw: types.SimpleNamespace(messages=Messages())
    monkeypatch.setitem(sys.modules, "anthropic", mod)


def test_sdk_call_shapes(monkeypatch):
    _sdk(monkeypatch, '{"lines": []}')
    assert llm.call_anthropic("s", "t", {}, "m") == ({"lines": []}, {"tokens_in": 10, "tokens_out": 5})
    for kw in ({"exc": True}, {"stop": "refusal"}, {"stop": "max_tokens"}, {"text": "not json"}):
        _sdk(monkeypatch, **kw)
        with pytest.raises(LLMUnavailable):
            llm.call_anthropic("s", "t", {}, "m")


def test_unknown_model_is_costed_high():
    assert llm.cost_usd("unknown", 1_000_000, 0) == Decimal("4.000000")
