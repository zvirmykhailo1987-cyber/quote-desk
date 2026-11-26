# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""What each edge of the graph changes, measured by switching it off.

    python evals/ablation.py             # writes evals/results/ablation.json
    python evals/ablation.py --verify    # must match it

``reader_cycle``      the verifier (conta) asks the reader for other readings of the lines it cannot account for
``pricer_to_message`` words that no item explains become an open part of the message and hold the other lines

A third edge, from the pricer back to the reader ("that quantity is the missing size", "the line names a second item"), changed no
line of any set and was removed. The set "context" is evals/context/sentences.txt: forty sentences that change or cancel what was
asked, each put in seven places of the same clear request. It was written by the author of the code; it shows what an edge does, not
how well the product reads.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quotedesk import evals  # noqa: E402
from quotedesk.catalogue import Catalogue, default_catalogue  # noqa: E402

OUT = ROOT / "evals" / "results" / "ablation.json"
ALL = frozenset({"reader_cycle", "pricer_to_message"})
ROWS = ["- 500 viti TE M8x35 8.8 zincate", "- 200 dadi M8 zincati", "- 10 cuscinetti 6204 2RS"]


def row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "lines_found": r["lines"]["recall"]["k"], "of": r["lines"]["recall"]["n"], "quantity_right": r["lines"]["quantity_right"]["k"], "taken_right": r["auto"]["right"]["k"], "taken_wrong": r["auto"]["wrong"],
        "held_right": r["after_confirmations"]["lines_right"] + r["held_until_decided_one_by_one"]["lines_right_as_read"],
        "held_wrong": r["after_confirmations"]["lines_wrong"] + r["held_until_decided_one_by_one"]["lines_wrong_as_read"], "kept_for_a_person": r["refusal"]["kept_for_a_person"]["k"],
        "lost_silently": r["lines"]["dropped_without_telling"], "inside_another_line": r["lines"]["inside_another_asked_line"],
    }  # fmt: skip


def places(text: str) -> list[tuple[str, str]]:
    """(subject, body) of the seven places: after the list, before it, in the subject, under the signature, at the end of the last
    row, as a row of its own, and after a request written as one sentence."""
    rows, ask, subject = "\n".join(ROWS), "Buongiorno, preventivo per:\n", "Richiesta preventivo"
    return [
        (subject, f"{ask}{rows}\n{text}"),
        (subject, f"{ask}{text}\n{rows}"),
        (f"{subject} - {text}", f"{ask}{rows}"),
        (subject, f"{ask}{rows}\nCordiali saluti\nGiulia Rossetto\n{text}"),
        (subject, f"{ask}{rows}, {text}"),
        (subject, f"{ask}{rows}\n- {text}"),
        (subject, "Buongiorno, preventivo per " + ", ".join(r[2:] for r in ROWS) + f". {text}"),
    ]


async def context(cat: Catalogue, edges: frozenset[str]) -> dict[str, Any]:
    runner = evals.Runner(cat, None, edges)
    messages = taken = 0
    for entry in (ROOT / "evals" / "context" / "sentences.txt").read_text(encoding="utf-8").splitlines():
        text, _, skus = entry.partition(" | ")  # after the bar: the only lines it can change
        for subject, body in places(text):
            raw = (
                f"Da: Giulia Rossetto <giulia.rossetto@officine-brenta.example>\nOggetto: {subject}\nData: 2026-11-23\n\n{body}\n"
            )
            out, _ = await runner.run({"raw": raw, "sent": "2026-11-23"}, messages)
            got = {m["sku"] for m in (out.get("matches") or {}).values() if m["ready"]}
            messages, taken = messages + 1, taken + bool(got & set(skus.split()) if skus else got)
    return {"messages": messages, "with_a_line_taken_that_the_sentence_may_change": taken}


async def measure() -> dict[str, Any]:
    cat = default_catalogue()
    configurations = [("all edges", ALL), *((f"without {e}", ALL - {e}) for e in sorted(ALL)), ("no edge", frozenset[str]())]
    out: dict[str, Any] = {}
    for name in ("dev", "blind-1", "blind-2"):
        cases = evals.load(ROOT / "evals" / name)
        out[name] = {label: row(await evals.evaluate(cases, cat, edges=edges)) for label, edges in configurations}
    out["context"] = {label: await context(cat, edges) for label, edges in configurations}
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    got = asyncio.run(measure())
    for name, rows in got.items():
        print(name)
        for label, r in rows.items():
            print(f"  {label:26}", r)
    if args.verify:
        same = json.loads(OUT.read_text(encoding="utf-8")) == got
        print("matches" if same else "DIFFERS from", OUT.name)
        raise SystemExit(0 if same else 1)
    OUT.write_text(json.dumps(got, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
