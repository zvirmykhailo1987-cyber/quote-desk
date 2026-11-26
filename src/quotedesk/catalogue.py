# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The catalogue and the customers as the rest of the code sees them (read-only, loaded once per process)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Any

from quotedesk import attrs as attrs_mod
from quotedesk.paths import DATA
from quotedesk.textnorm import compact


@dataclass(frozen=True)
class Item:
    sku: str
    mfr_code: str
    family: str
    group: str
    desc: str
    unit: str
    pack: int
    min_qty: int
    price: Decimal
    price_per: int
    cost: Decimal
    tiers: tuple[tuple[int, Decimal], ...]
    weight_kg: Decimal
    stock: int
    lead_days: int
    volatile: bool
    status: str
    replaced_by: str | None
    attrs: dict[str, str] = field(hash=False)

    @property
    def active(self) -> bool:
        return self.status == "attivo"


@dataclass(frozen=True)
class Customer:
    id: str
    name: str
    domain: str
    contact: str
    email: str
    province: str
    cls: str
    discounts: dict[str, str] = field(hash=False)
    vat: str = "ordinario"
    payment: str = ""


def load_item(raw: dict[str, Any]) -> Item:
    return Item(
        sku=raw["sku"],
        mfr_code=raw["mfr_code"],
        family=raw["family"],
        group=raw["group"],
        desc=raw["desc"],
        unit=raw["unit"],
        pack=int(raw["pack"]),
        min_qty=int(raw["min_qty"]),
        price=Decimal(raw["price"]),
        price_per=int(raw["price_per"]),
        cost=Decimal(raw["cost"]),
        tiers=tuple((int(q), Decimal(p)) for q, p in raw["tiers"]),
        weight_kg=Decimal(raw["weight_kg"]),
        stock=int(raw["stock"]),
        lead_days=int(raw["lead_days"]),
        volatile=bool(raw["volatile"]),
        status=raw["status"],
        replaced_by=raw["replaced_by"],
        attrs=attrs_mod.item_attrs(raw),
    )


class Catalogue:
    def __init__(self, items: list[Item], customers: list[Customer]) -> None:
        self.items = items
        self.by_sku = {i.sku: i for i in items}
        self.customers = {c.id: c for c in customers}
        self.by_domain = {c.domain: c for c in customers}

    @classmethod
    def load(cls, folder: Path = DATA) -> Catalogue:
        lines = (folder / "catalogue.jsonl").read_text(encoding="utf-8").splitlines()
        customers = []
        for c in json.loads((folder / "customers.json").read_text(encoding="utf-8")):
            customers.append(Customer(**{("cls" if k == "class" else k): v for k, v in c.items()}))
        return cls([load_item(json.loads(x)) for x in lines if x.strip()], customers)

    @cached_property
    def codes(self) -> dict[str, list[Item]]:
        """Every code an item answers to, without separators: our SKU and the maker's code."""
        out: dict[str, list[Item]] = {}
        for i in self.items:
            for code in (i.sku, i.mfr_code):
                out.setdefault(compact(code), []).append(i)
        return out

    @cached_property
    def by_family(self) -> dict[str, list[Item]]:
        out: dict[str, list[Item]] = {}
        for i in self.items:
            out.setdefault(i.family, []).append(i)
        return out


@lru_cache(maxsize=1)
def default_catalogue() -> Catalogue:
    return Catalogue.load()
