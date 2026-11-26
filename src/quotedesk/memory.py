# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Long memory: what a person corrected becomes a proposed rule; only a person with the right role makes it a rule.

Two kinds, both narrow on purpose and both scoped to one customer:

* ``alias``   - the customer's own code or name for an item ("VT88" -> VTE-08040-8Z);
* ``default`` - what this customer means when an attribute is not said ("vite_te without finish -> zincato").

A rule never overrides what an e-mail says: matching still compares every stated attribute with the item.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from quotedesk import attrs as A
from quotedesk.catalogue import Catalogue
from quotedesk.textnorm import compact, norm

PROPOSED, APPROVED, REJECTED, REVOKED = "proposta", "approvata", "respinta", "revocata"


@dataclass(frozen=True)
class Rule:
    id: int
    customer_id: str
    kind: str  # alias | default
    key: str  # alias text, or attribute name
    value: str  # SKU, or attribute value
    family: str = ""
    status: str = APPROVED
    evidence: str = ""
    run_id: str = ""

    def says(self) -> str:
        if self.kind == "alias":
            return f"«{self.key}» significa {self.value}"
        fam = A.FAMILY_IT.get(self.family, self.family)
        return f"{fam}: {A.ATTR_IT.get(self.key, self.key)} = {self.value} quando non è indicato"


_ALIAS = re.compile(r"\b(?=[A-Za-z0-9/_-]*[A-Za-z])(?=[A-Za-z0-9/_-]*\d)[A-Za-z0-9][A-Za-z0-9/_-]{3,20}\b")
_NOT_ALIAS = re.compile(
    r"^(?:m\d+(?:x[\d,.]+)*|\d+x[\d.,x]+|dn\d+|ø.*|6[0-3]\d\d-?\w*|\d+g[\d,.]+|fg16\w*|ffp\d|din\d+|iso\d+|uni\d+|ucp\d+|ucf\d+|\d+(?:pz|mt|kg|mm|lt|cf)|h0?7v\w*|fs17|\d*hss\w*|[cd]\d+|\d[ps]n?)$"
)


def alias_in(text: str, code: str, catalogue: Catalogue) -> str:
    """The customer's own code: what stands in a code column or after "codice", or a line that is nothing but a code. A code-like word
    inside a description ("RAL9005", "impianto LN450") says something about the product, not which product it is."""
    alone = _ALIAS.fullmatch(text.strip())
    for tok in [*([code] if code else []), *([text.strip()] if alone else [])]:
        if (
            any(c.isdigit() for c in tok)
            and compact(tok)
            and compact(tok) not in catalogue.codes
            and not _NOT_ALIAS.match(norm(tok))
        ):
            return tok
    return ""


def propose(
    text: str, code: str, chosen_sku: str, candidates: list[str], catalogue: Catalogue
) -> list[tuple[str, str, str, str]]:
    """(kind, key, value, family) rules a person's choice suggests. Empty when the choice teaches nothing narrow."""
    item = catalogue.by_sku.get(chosen_sku)
    if item is None:
        return []
    alias = alias_in(text, code, catalogue)
    if alias:
        return [("alias", alias, item.sku, item.family)]
    wanted = A.parse(text)
    others = [catalogue.by_sku[s] for s in candidates if s in catalogue.by_sku and s != chosen_sku]
    others = [o for o in others if o.family == item.family and not A.compare(wanted, o.attrs)[0]]
    if not others:
        return []
    varying = [
        k
        for k in item.attrs
        if k not in wanted and k not in ("family", "curve") and any(o.attrs.get(k) != item.attrs[k] for o in others)
    ]
    # a size is a need of the moment, not a habit: only choices of kind, finish and the like can become a default
    habits = [
        k
        for k in varying
        if k in ("mat", "cls", "norm", "seal", "play", "kind", "use", "color", "conn", "valve", "letter", "poles")
    ]
    if not habits or len(habits) != len(varying):
        return []
    if "mat" in habits:
        habits = ["mat"]  # the class follows from the finish
    return [("default", habits[0], item.attrs[habits[0]], item.family)] if len(habits) == 1 else []


def conflicts(new: Rule, approved: list[Rule]) -> list[Rule]:
    """Approved rules that say something else for the same customer and trigger."""
    out = []
    for r in approved:
        if r.customer_id != new.customer_id or r.kind != new.kind or r.id == new.id:
            continue
        same = compact(r.key) == compact(new.key) if new.kind == "alias" else (r.key == new.key and r.family == new.family)
        if same and r.value != new.value:
            out.append(r)
    return out
