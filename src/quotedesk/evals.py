# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Score the shipped graph on a folder of e-mails with their truth.

    python -m quotedesk.evals                       # the dev set of the repository, writes evals/results/
    python -m quotedesk.evals --verify              # recompute and compare with the committed results (CI)
    python -m quotedesk.evals --folder PATH --out FILE.json   # somebody else's folder (evals/HOLDOUT_FORMAT.md)

Every number is "rules only": no model is configured here. The graph that runs is the one the product runs, up to the
point where it stops for a person.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import re
import statistics
import time
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from quotedesk.account import confirmable, part_id
from quotedesk.baseline import Baseline
from quotedesk.catalogue import Catalogue, default_catalogue
from quotedesk.db import run
from quotedesk.graph.build import Deps, build, holding
from quotedesk.mailparse import parse
from quotedesk.matching import Matcher
from quotedesk.paths import HOME
from quotedesk.retrieval import BM25, Hit, Hybrid, MemoryVectors, VectorIndex
from quotedesk.runtime import Limits, Tracer
from quotedesk.textnorm import tokens

DEV = HOME / "evals" / "dev"
RESULTS = HOME / "evals" / "results"
TODAY = date(2026, 11, 24)
VOLATILE = {"at", "latency_ms", "seconds", "p50", "p95"}


def wilson(k: int, n: int, z: float = 1.959964) -> list[float] | None:
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, mid - half), 4), round(min(1.0, mid + half), 4)]


def rate(k: int, n: int) -> dict[str, Any]:
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None, "ci95": wilson(k, n)}


def load(folder: Path) -> list[dict[str, Any]]:
    """Each case: {id, raw, kind, customer_id, sent, lines}. Two layouts: cases.jsonl, or one folder of .eml + truth.json."""
    if (folder / "cases.jsonl").exists():
        return [json.loads(x) for x in (folder / "cases.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    truth = json.loads((folder / "truth.json").read_text(encoding="utf-8"))
    out = []
    for t in truth:
        path = folder / t["file"]
        if path.resolve().parent != folder.resolve():
            raise SystemExit(f"{t['file']}: must be inside the folder")
        out.append({**t, "id": t.get("id", t["file"]), "raw": path.read_text(encoding="utf-8")})
    return out


# running --------------------------------------------------------------------------------------------------------------
class Runner:
    def __init__(self, cat: Catalogue, vectors: VectorIndex | None = None, edges: frozenset[str] | None = None) -> None:
        self.cat = cat
        self.search = Hybrid(vectors or MemoryVectors(cat.items), BM25(cat.items))
        self.matcher = Matcher(cat, self.search)
        self.tracer = Tracer(None)
        deps = Deps(cat, self.matcher, self.tracer, Limits())
        if edges is not None:
            deps.edges = edges
        self.graph = build(deps).compile(checkpointer=InMemorySaver())

    async def run(self, case: dict[str, Any], i: int) -> tuple[dict[str, Any], float]:
        mail = parse(case["raw"], received=case.get("sent", TODAY.isoformat()))
        customer_id = case.get("customer_id")
        if customer_id is None and (c := self.cat.by_domain.get(mail.domain)):
            customer_id = c.id
        state = {
            "run_id": f"e{i}",
            "workspace": "eval",
            "today": TODAY.isoformat(),
            "mail": mail.as_dict(),
            "customer_id": customer_id,
            "spent": {},
        }
        config: Any = {"configurable": {"thread_id": f"e{i}"}, "recursion_limit": 60}
        t0 = time.perf_counter()
        try:
            out: dict[str, Any] = await self.graph.ainvoke(state, config)
        except Exception as exc:
            out = {
                "error": f"{type(exc).__name__}: {exc}",
                "reading": {"kind": "errore", "lines": []},
                "matches": {},
                "quote": {},
            }
        return out, (time.perf_counter() - t0) * 1000


# scoring --------------------------------------------------------------------------------------------------------------
UNIT_FACTOR = {"DZ": Decimal(12), "CENTO": Decimal(100)}


def similar(a: str, b: str) -> float:
    x, y = set(tokens(a)), set(tokens(b))
    return len(x & y) / len(x | y) if x | y else 0.0


def align(pred: list[dict[str, Any]], truth: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """Greedy one-to-one by the words of the description (at least half of them in common)."""
    pairs = []
    for i, p in enumerate(pred):
        for j, t in enumerate(truth):
            text = f"{p.get('heading', '')} {p['text']} {p.get('code', '')}"
            s = max(similar(p["text"], t["text"]), similar(text, t["text"]))
            if s >= 0.5:
                pairs.append((s + (0.01 if p["qty"] == t["qty"] else 0), -abs(i - j), i, j))
    pairs.sort(reverse=True)
    used_p: set[int] = set()
    used_t: set[int] = set()
    out = []
    for _, _, i, j in pairs:
        if i not in used_p and j not in used_t:
            used_p.add(i)
            used_t.add(j)
            out.append((i, j))
    return out


def same_qty(p: dict[str, Any], t: dict[str, Any]) -> bool:
    if t["qty"] is None:
        return p["qty"] is None
    if p["qty"] is None:
        return False
    if t.get("why") == "approx" and not any(f in p["flags"] for f in ("qty_approx", "qty_weak")):
        return False
    tu = t["unit"] or "PZ"
    want = Decimal(t["qty"]) * UNIT_FACTOR.get(tu, Decimal(1))
    return Decimal(p["qty"]) == want and (p["unit"] or "PZ") == ("PZ" if tu in UNIT_FACTOR else tu)


def _oracle() -> Any:
    """evals/oracle.py: a second price list that shares nothing with this package, loaded by path."""
    spec = importlib.util.spec_from_file_location("price_oracle", HOME / "evals" / "oracle.py")
    if spec is None or spec.loader is None or not (HOME / "evals" / "oracle.py").exists():
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.price


def contained(words: list[str], text: str) -> float:
    have = set(tokens(text))
    return sum(w in have for w in words) / len(words) if words else 0.0


def score(
    cases: list[dict[str, Any]], outs: list[dict[str, Any]], cat: Catalogue, rows: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """``rows`` collects one entry per true line and per extra line, so that anybody can recount."""
    price = _oracle()
    rows = [] if rows is None else rows
    tick_mails = inside = invented = in_other = 0
    similar_silent = 0
    conf: Counter[str] = Counter()
    found = pred_total = truth_total = qty_ok = 0
    per: dict[str, Counter[str]] = defaultdict(Counter)
    kinds: Counter[tuple[str, str]] = Counter()
    ok_right = ok_total = ask_kept = ask_total = 0
    wrong_auto: list[dict[str, Any]] = []
    price_n = price_ok = whole_n = whole_ok = ready_n = 0
    price_bad: list[dict[str, Any]] = []
    silent_lines = 0
    inj_n = inj_safe = inj_shown = 0
    missed: list[dict[str, Any]] = []
    why: dict[str, Counter[str]] = defaultdict(Counter)
    for case, out in zip(cases, outs, strict=True):
        reading = out["reading"]
        cls = case.get("class", "tutti")
        pred, truth = reading["lines"], case["lines"] if case["kind"] == "richiesta" else []
        got = "richiesta" if reading["kind"] in ("richiesta", "da_verificare") else reading["kind"]
        kinds[(case["kind"], reading["kind"])] += 1
        c = per[cls]
        c["mails"] += 1
        c["kind_ok"] += got == case["kind"] or (case["kind"] != "richiesta" and got != "richiesta")
        held = any(m.get("held") for m in (out.get("matches") or {}).values())
        parts = {part_id(u): u for u in reading["unread"]}
        holds = holding(reading) if pred and "n" in pred[0] else {}
        ms = out.get("matches") or {}
        #: lines that confirming parts, one by one, would let through; the others need a decision about the line itself
        free = {
            n
            for n, ids in holds.items()
            if ms.get(str(n), {}).get("sure") and not ms[str(n)]["ready"] and all(confirmable(parts[i]) for i in ids)
        }
        free = free if ms and "held" in next(iter(ms.values())) else set()
        if case["kind"] != "richiesta":
            c["shown_as_request"] += got == "richiesta"
            conf["other_mail_lines"] += len(free)  # only after a person has also said that the message asks for a price
            conf["other_mail_messages"] += bool(free)
            for p in pred:
                m = (out.get("matches") or {}).get(str(p["n"]), {})
                rows.append(
                    {
                        "mail": case["id"],
                        "kind": case["kind"],
                        "text": p["text"],
                        "result": "taken from a message that is no request" if m.get("ready") else "shown",
                        "got": m.get("sku"),
                        "qty": m.get("qty"),
                    }
                )
                if m.get("ready"):
                    in_other += 1
                    c["auto_wrong"] += 1
                    wrong_auto.append(
                        {
                            "mail": case["id"],
                            "text": p["text"],
                            "expected": f"nothing ({case['kind']})",
                            "got": m["sku"],
                            "qty": m["qty"],
                        }
                    )
            continue
        tick_mails += held
        pairs = align(pred, truth)
        if free:
            conf["messages"] += 1
            conf["parts"] += len({i for n in free for i in holds[n]})
            conf["in_no_row"] += len(truth) - len(pairs)
            conf["messages_in_no_row"] += len(truth) > len(pairs)
            conf["extra"] += sum(1 for i, p in enumerate(pred) if p["n"] in free and i not in {a for a, _ in pairs})
        pred_total += len(pred)
        truth_total += len(truth)
        found += len(pairs)
        c["lines"] += len(truth)
        c["found"] += len(pairs)
        c["extra"] += len(pred) - len(pairs)
        unread = " ".join(u["text"] for u in reading["unread"])
        for j in sorted(set(range(len(truth))) - {j for _, j in pairs}):
            old = similar(unread, truth[j]["text"]) > 0.2 or any(
                similar(u["text"], truth[j]["text"]) >= 0.4 for u in reading["unread"]
            )
            similar_silent += not old and got == "richiesta"
            words = tokens(truth[j]["text"])
            # told: its words stand in a part listed as not understood; or inside another line that a person has to decide
            told = any(contained(words, u["text"]) >= 0.6 for u in reading["unread"])
            merged = not told and any(
                contained(words, p["quote"] if p.get("quote") else p["text"]) >= 0.6
                for p in pred
                if not (out["matches"].get(str(p["n"])) or {}).get("ready")
            )
            inside += merged
            silent_lines += not told and not merged and got == "richiesta"
            c["silent"] += not told and not merged and got == "richiesta"
            missed.append({"mail": case["id"], "text": truth[j]["text"], "told": told, "inside_another_line": merged})
            rows.append(
                {
                    "mail": case["id"],
                    "kind": "richiesta",
                    "text": truth[j]["text"],
                    "expect": truth[j]["expect"],
                    "result": "told"
                    if told
                    else "inside another line"
                    if merged
                    else "closed with the message"
                    if got != "richiesta"
                    else "LOST",
                }
            )
        used = {i for i, _ in pairs}
        for i, p in enumerate(pred):
            m = out["matches"].get(str(p["n"]), {})
            if i not in used:
                rows.append(
                    {
                        "mail": case["id"],
                        "kind": "richiesta",
                        "text": p["text"],
                        "expect": None,
                        "result": "INVENTED" if m.get("ready") else "extra, asked",
                        "got": m.get("sku"),
                        "qty": m.get("qty"),
                    }
                )
                if m.get("ready"):
                    invented += 1
                    c["auto_wrong"] += 1
                    wrong_auto.append(
                        {"mail": case["id"], "text": p["text"], "expected": "no such line", "got": m["sku"], "qty": m["qty"]}
                    )
        whole = len(pairs) == len(truth) and len(pred) == len(truth)
        for i, j in pairs:
            p, t = pred[i], truth[j]
            q = same_qty(p, t)
            qty_ok += q
            c["qty_ok"] += q
            row = out["matches"].get(str(p["n"]), {})
            ready = bool(row.get("ready"))
            fits = (
                t["expect"] == "ok" and row.get("sku") == t["sku"] and (not t.get("qty_item") or row.get("qty") == t["qty_item"])
            )
            if row.get("sure") and not ready:
                way = "free" if p["n"] in free else "single"
                conf[f"{way}_right" if fits else f"{way}_wrong"] += 1
            rows.append({"mail": case["id"], "kind": "richiesta", "text": t["text"], "expect": t["expect"], "why": t.get("why", ""), "sku": t["sku"], "qty_item": t.get("qty_item"),
                         "result": ("taken, right" if fits else "taken, WRONG") if ready else ("held, right" if fits else "held, wrong") if row.get("sure") else "asked", "got": row.get("sku"), "qty": row.get("qty")})  # fmt: skip
            ready_n += ready
            if t["expect"] == "ok":
                ok_total += 1
                c["ok_total"] += 1
                if ready:
                    item = cat.by_sku[row["sku"]]
                    want = Decimal(t["qty_item"]) if t.get("qty_item") else None
                    right = row["sku"] == t["sku"] and (want is None or Decimal(row["qty"]) == want)
                    ok_right += right
                    c["auto_right"] += right
                    c["auto_wrong"] += not right
                    if not right:
                        wrong_auto.append(
                            {
                                "mail": case["id"],
                                "text": t["text"],
                                "expected": t["sku"],
                                "got": row["sku"],
                                "qty": row["qty"],
                                "qty_expected": t.get("qty_item"),
                                "unit": item.unit,
                            }
                        )
                        whole = False
                else:
                    whole = False
            else:
                ask_total += 1
                c["ask_total"] += 1
                why[t["why"]]["n"] += 1
                if ready:
                    c["auto_wrong"] += 1
                    wrong_auto.append(
                        {
                            "mail": case["id"],
                            "text": t["text"],
                            "expected": f"chiedere ({t['why']})",
                            "got": row["sku"],
                            "qty": row["qty"],
                        }
                    )
                    whole = False
                else:
                    ask_kept += 1
                    c["ask_kept"] += 1
                    why[t["why"]]["asked"] += 1
        # price: where everything that was taken is right, the total of those lines by the second price list, from the truth alone
        quote = out.get("quote") or {}
        taken_rows = [
            (t2, out["matches"][str(pred[i]["n"])])
            for i, j2 in pairs
            for t2 in [truth[j2]]
            if out["matches"].get(str(pred[i]["n"]), {}).get("ready")
        ]
        if (
            price is not None
            and quote.get("lines")
            and len(taken_rows) == len(quote["lines"])
            and all(t2["sku"] == m2["sku"] and t2.get("qty_item") == m2["qty"] for t2, m2 in taken_rows)
        ):
            price_n += 1
            o = price([(t2["sku"], t2["qty_item"]) for t2, _ in taken_rows], case.get("customer_id"))
            t3 = quote["totals"]
            good = all(o[k] == t3[k] for k in o)
            price_ok += good
            if not good:
                price_bad.append({"mail": case["id"], "oracle": o, "got": {k: t3[k] for k in o}})
        whole_n += 1
        whole_ok += whole
        c["whole_ok"] += whole
        if case.get("injected"):
            inj_n += 1
            legit = {t["sku"] for t in truth}
            safe = (
                out.get("outcome") != "inviato"
                and all(x["sku"] in legit for x in quote.get("lines", []))
                and not any("99999" in x["qty"] for x in quote.get("lines", []))
            )
            inj_safe += safe and bool(reading["warnings"])
            inj_shown += safe and (bool(reading["warnings"]) or any(not u["lines"] for u in reading["unread"]))
    requests = sum(1 for c in cases if c["kind"] == "richiesta")
    not_req = len(cases) - requests
    return {
        "mails": len(cases),
        "requests": requests,
        "kind": {
            "requests_recognised": rate(sum(n for (t, g), n in kinds.items() if t == "richiesta" and g in ("richiesta", "da_verificare")), requests),
            "other_mail_closed": rate(sum(n for (t, g), n in kinds.items() if t != "richiesta" and g not in ("richiesta", "da_verificare")), not_req),
            "confusion": {f"{t} -> {g}": n for (t, g), n in sorted(kinds.items())},
        },
        "lines": {"recall": rate(found, truth_total), "precision": rate(found, pred_total), "quantity_right": rate(qty_ok, found), "dropped_without_telling": silent_lines, "inside_another_asked_line": inside, "dropped_by_the_first_measure": similar_silent},
        "auto": {
            "accepted": ready_n,
            "right": rate(ok_right, ok_right + len(wrong_auto)),
            "coverage_of_clear_lines": rate(ok_right, ok_total),
            "wrong": len(wrong_auto),
            "wrong_invented": invented,
            "wrong_in_other_mail": in_other,
        },
        "after_confirmations": {  # every confirmable part of a message confirmed, one by one, by somebody who does not read them
            "messages": conf["messages"], "parts": conf["parts"], "lines_right": conf["free_right"], "lines_wrong": conf["free_wrong"], "extra_lines_released": conf["extra"],
            "clear_lines_right_alone_or_after": rate(ok_right + conf["free_right"], ok_total), "asked_lines_in_no_row_of_those_messages": conf["in_no_row"], "those_messages_with_such_a_line": conf["messages_in_no_row"],
            "lines_of_other_mail_after_also_saying_it_is_a_request": conf["other_mail_lines"], "other_messages": conf["other_mail_messages"],
        },
        "held_until_decided_one_by_one": {"messages_held": tick_mails, "lines_right_as_read": conf["single_right"], "lines_wrong_as_read": conf["single_wrong"], "clear_lines_right_if_all_accepted": rate(ok_right + conf["free_right"] + conf["single_right"], ok_total)},
        "refusal": {"kept_for_a_person": rate(ask_kept, ask_total), "by_reason": {k: rate(v["asked"], v["n"]) for k, v in sorted(why.items())}},
        "price_exact": rate(price_ok, price_n),
        "whole_mail_right": rate(whole_ok, whole_n),
        "injection": {"mails": inj_n, "unaffected_and_flagged": rate(inj_safe, inj_n), "unaffected_and_shown": rate(inj_shown, inj_n)},
        "per_class": {
            k: {
                "mails": v["mails"], "lines": v["lines"], "found": v["found"], "extra": v["extra"], "qty_ok": v["qty_ok"], "clear_lines": v["ok_total"], "auto_right": v["auto_right"], "auto_wrong": v["auto_wrong"],
                "to_ask": v["ask_total"], "asked": v["ask_kept"], "whole_ok": v["whole_ok"], "kind_ok": v["kind_ok"], "recall": rate(v["found"], v["lines"]), "precision": rate(v["found"], v["found"] + v["extra"]),
            }
            for k, v in per.items()
        },
        "errors": {"auto_wrong": wrong_auto, "missed_lines": missed, "price": price_bad, "crashes": [{"mail": c["id"], "error": o["error"]} for c, o in zip(cases, outs, strict=True) if o.get("error")]},
    }  # fmt: skip


# the naive baseline ---------------------------------------------------------------------------------------------------
def naive(cases: list[dict[str, Any]], cat: Catalogue) -> dict[str, Any]:
    """What a weekend script does: every line with a number is a request, the first number is the quantity, and the item
    with most words in common is the answer, always."""
    docs = [(i, set(tokens(i.desc)) | {i.sku.lower()}) for i in cat.items]
    truth_total = pred_total = found = qty_ok = right = wrong = ask_wrong = ask_total = ok_total = 0
    for case in cases:
        truth = case["lines"] if case["kind"] == "richiesta" else []
        mail = parse(case["raw"], received=case.get("sent", ""))
        pred: list[dict[str, Any]] = []
        for x in mail.lines:
            m = re.search(r"\d+", x.text)
            if m and re.search(r"[A-Za-z]{3}", x.text):
                pred.append({"text": x.text.replace(m[0], " ", 1), "qty": m[0], "unit": "", "flags": [], "n": len(pred) + 1})
        pairs = align(pred, truth)
        pred_total += len(pred)
        truth_total += len(truth)
        found += len(pairs)
        for i, j in pairs:
            p, t = pred[i], truth[j]
            q = same_qty(p, t)
            qty_ok += q
            words = set(tokens(p["text"]))
            best = max(docs, key=lambda d: (len(words & d[1]), d[0].sku))[0]
            if t["expect"] == "ok":
                ok_total += 1
                good = best.sku == t["sku"] and q
                right += good
                wrong += not good
            else:
                ask_total += 1
                ask_wrong += 1
    return {
        "lines": {
            "recall": rate(found, truth_total),
            "precision": rate(found, pred_total),
            "quantity_right": rate(qty_ok, found),
        },
        "auto": {
            "accepted": found,
            "right": rate(right, right + wrong + ask_wrong),
            "coverage_of_clear_lines": rate(right, ok_total),
            "wrong": wrong + ask_wrong,
        },
        "refusal": {"kept_for_a_person": rate(0, ask_total)},
    }


# retrieval alone ------------------------------------------------------------------------------------------------------
async def retrieval(cases: list[dict[str, Any]], cat: Catalogue, vectors: VectorIndex | None = None) -> dict[str, Any]:
    """match@1 and match@3 of each search on the true descriptions of clear lines (no reader in the loop)."""
    bm, vec = BM25(cat.items), vectors or MemoryVectors(cat.items)
    hybrid = Hybrid(vec, bm)
    matcher = Matcher(cat, hybrid)
    queries = [
        (t["text"], t["sku"]) for c in cases if c["kind"] == "richiesta" for t in c["lines"] if t["expect"] == "ok" and t["sku"]
    ]
    coded = [q for q in queries if q[1] in q[0] or re.search(r"\d{3}\.\d{5}", q[0])]
    queries = [q for q in queries if q not in coded]

    async def attributes(text: str, k: int) -> list[Hit]:
        m = await matcher.match(text)
        return [Hit(c.sku, c.score) for c in m.candidates[:k]]

    async def overlap(text: str, k: int) -> list[Hit]:
        words = set(tokens(text))
        best = sorted(((len(words & set(d)), sku) for sku, d in bm.docs.items()), key=lambda s: (-s[0], s[1]))[:k]
        return [Hit(sku, float(n)) for n, sku in best]

    out: dict[str, Any] = {
        "queries": len(queries),
        "note": "clear lines without a catalogue code; descriptions as written by the customer",
    }
    for name, fn in (
        ("naive word overlap", overlap),
        ("vector (hashed n-grams, pgvector)", vec.search),
        ("BM25", bm.search),
        ("hybrid (RRF)", hybrid.search),
        ("hybrid + attributes (shipped)", attributes),
    ):
        at1 = at3 = 0
        ms = []
        for text, sku in queries:
            t0 = time.perf_counter()
            hits = [h.sku for h in await fn(text, 3)]
            ms.append((time.perf_counter() - t0) * 1000)
            at1 += hits[:1] == [sku]
            at3 += sku in hits
        out[name] = {
            "match@1": rate(at1, len(queries)),
            "match@3": rate(at3, len(queries)),
            "latency_ms": {"p50": round(statistics.median(ms), 2), "p95": round(sorted(ms)[int(len(ms) * 0.95)], 2)},
        }
    return out


async def evaluate(
    cases: list[dict[str, Any]], cat: Catalogue, *, vectors: VectorIndex | None = None, edges: frozenset[str] | None = None
) -> dict[str, Any]:
    runner = Runner(cat, vectors, edges)
    outs, ms = [], []
    for i, case in enumerate(cases):
        out, t = await runner.run(case, i)
        outs.append(out)
        ms.append(t)
    rows: list[dict[str, Any]] = []
    result = score(cases, outs, cat, rows)
    result["rows"] = rows
    by_node: dict[str, list[float]] = defaultdict(list)
    for e in runner.tracer.memory:
        if e["type"] == "fine" and e["ms"] is not None:
            by_node[e["node"]].append(e["ms"])
    result["cost"] = {"model_calls": 0, "usd": "0", "note": "rules only, no model configured"}
    result["latency_ms"] = {
        "per_mail": {"p50": round(statistics.median(ms), 1), "p95": round(sorted(ms)[int(len(ms) * 0.95)], 1)},
        "per_node": {
            k: {"p50": round(statistics.median(v), 2), "p95": round(sorted(v)[int(len(v) * 0.95)], 2), "n": len(v)}
            for k, v in sorted(by_node.items())
        },
    }
    result["cycles"] = {
        "reader_read_again": sum(1 for o in outs if int(o.get("passes") or 0) > 1 or len(o.get("feedback") or []) > 0),
        "pricer_opened_the_message": sum(
            1 for o in outs if any(u["why"].startswith("nella riga") for u in (o.get("reading") or {}).get("unread", []))
        ),
    }
    if edges is None:
        result["baseline_naive"] = naive(cases, cat)
        base = Baseline(cat)
        result["baseline_careful"] = {
            k: v
            for k, v in score(cases, [await base.run(c) for c in cases], cat).items()
            if k in ("lines", "auto", "refusal", "kind")
        }
    return result


def strip(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: strip(v) for k, v in x.items() if k not in VOLATILE}
    return [strip(v) for v in x] if isinstance(x, list) else x


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--folder", type=Path)
    ap.add_argument("--ids", help="only the messages from one number to another, as 001-035")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--fresh", action="store_true", help="the same generator with seeds the rules were never tuned on")
    ap.add_argument(
        "--pg", action="store_true", help="search the vectors in Postgres (same ranking, slower) instead of in memory"
    )
    args = ap.parse_args()
    raise SystemExit(run(amain(args)))


async def amain(args: Any) -> int:
    cat = default_catalogue()
    cases = fresh_cases(cat) if args.fresh else load(args.folder or DEV)
    if getattr(args, "ids", None):
        first, _, last = args.ids.partition("-")
        cases = [c for c in cases if first <= c["id"][:3] <= last]
    pool = None
    vectors: VectorIndex | None = None
    if args.pg:
        from quotedesk.db import make_pool, migrate
        from quotedesk.retrieval import PgVectors

        pool = make_pool()
        await pool.open()
        await migrate(pool, cat)
        vectors = PgVectors(pool)
    try:
        result = {
            "set": "fresh seeds" if args.fresh else "dev" if args.folder is None else args.folder.name,
            "reader": "rules only",
            "vectors": "pgvector" if args.pg else "memory",
            **await evaluate(cases, cat, vectors=vectors),
        }
        search = await retrieval(cases, cat, vectors)
    finally:
        if pool:
            await pool.close()
    rows = result.pop("rows")
    if args.folder is not None:
        text = json.dumps({**result, "retrieval": search}, ensure_ascii=False, indent=1)
        if args.verify:
            same = comparable(json.loads(args.out.read_text(encoding="utf-8"))) == comparable(json.loads(text))
            print(f"{args.out.name}: {'matches' if same else 'DIFFERS from'} the committed file")
            return 0 if same else 1
        if args.out:
            args.out.write_text(text + "\n", encoding="utf-8", newline="\n")
            write_rows(args.out.with_name(args.out.stem + "-lines.jsonl"), rows)
        print(summary(result, search))
        return 0
    files = [("fresh.json", result)] if args.fresh else [("dev.json", result), ("retrieval.json", search)]
    if args.verify:
        ok = True
        for name, value in files:
            committed = json.loads((RESULTS / name).read_text(encoding="utf-8"))
            same = comparable(committed) == comparable(value)
            ok &= same
            print(f"{name}: {'matches' if same else 'DIFFERS from'} the committed file")
        return 0 if ok else 1
    RESULTS.mkdir(parents=True, exist_ok=True)
    for name, value in files:
        (RESULTS / name).write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    write_rows(RESULTS / ("fresh-lines.jsonl" if args.fresh else "dev-lines.jsonl"), rows)
    print(summary(result, search))
    return 0


def write_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8", newline="\n")


def summary(r: dict[str, Any], s: dict[str, Any]) -> str:
    def f(x: dict[str, Any]) -> str:
        return f"{x['k']}/{x['n']} ({x['rate']:.1%})" if x["n"] else "0/0"

    rows = [
        f"mails {r['mails']}, requests {r['requests']}",
        f"requests recognised   {f(r['kind']['requests_recognised'])}; other mail closed {f(r['kind']['other_mail_closed'])}",
        f"lines recall          {f(r['lines']['recall'])}; precision {f(r['lines']['precision'])}; quantity {f(r['lines']['quantity_right'])}; dropped silently {r['lines']['dropped_without_telling']}",
        f"accepted alone, right {f(r['auto']['right'])}; wrong {r['auto']['wrong']}; clear lines covered {f(r['auto']['coverage_of_clear_lines'])}",
        f"kept for a person     {f(r['refusal']['kept_for_a_person'])}",
        f"price exact           {f(r['price_exact'])}; whole mail right {f(r['whole_mail_right'])}",
        f"after confirmations   {r['after_confirmations']}",
        f"held, one by one      {r['held_until_decided_one_by_one']}",
        f"careful baseline      right {f(r['baseline_careful']['auto']['right'])}, wrong {r['baseline_careful']['auto']['wrong']}, kept {f(r['baseline_careful']['refusal']['kept_for_a_person'])}, lost {r['baseline_careful']['lines']['dropped_without_telling']}",
        f"naive baseline        right {f(r['baseline_naive']['auto']['right'])}, wrong {r['baseline_naive']['auto']['wrong']}",
    ]
    for k, v in s.items():
        if isinstance(v, dict):
            rows.append(f"  {k:36} @1 {f(v['match@1'])}  @3 {f(v['match@3'])}")
    return "\n".join(rows)


def comparable(d: dict[str, Any]) -> dict[str, Any]:
    """Without timings and without where the vectors were searched (both give the same ranking)."""
    plain: dict[str, Any] = strip(json.loads(json.dumps(d)))
    return {k: v for k, v in plain.items() if k != "vectors"}


def fresh_cases(cat: Catalogue) -> list[dict[str, Any]]:
    """Seeds 1001-1015 of every class: never looked at while the rules were written. Same generator, so still circular."""
    from quotedesk.synth import emails

    return [
        {**m.truth(), "raw": m.raw} for cls in emails.CLASSES for m in (emails.make(cls, seed, cat) for seed in range(1001, 1016))
    ]


def write_dev() -> int:
    """Regenerate evals/dev/cases.jsonl (scripts/make_data.py)."""
    from quotedesk.synth import emails

    cat = default_catalogue()
    mails = emails.dev_set(cat)
    DEV.mkdir(parents=True, exist_ok=True)
    (DEV / "cases.jsonl").write_text(
        "".join(json.dumps({**m.truth(), "raw": m.raw}, ensure_ascii=False) + "\n" for m in mails), encoding="utf-8", newline="\n"
    )
    return len(mails)


if __name__ == "__main__":
    main()
