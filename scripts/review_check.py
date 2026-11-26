# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The messages an independent reviewer wrote against the product (evals/review/), run again.

    python scripts/review_check.py --show blind       # what is accepted, asked and reported, message by message
    python scripts/review_check.py --write            # store what is accepted now in evals/results/review-accepted.json
    python scripts/review_check.py                    # must match that file (CI)

There is no machine-readable truth for these messages: the reviewer judged his run by hand (evals/results/review-1.json,
before anything was fixed), the author judged the stored acceptances. They are development data now.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quotedesk import evals
from quotedesk.catalogue import default_catalogue
from quotedesk.db import run

FOLDER, OUT = ROOT / "evals" / "review", ROOT / "evals" / "results" / "review-accepted.json"


async def go(name: str, show: bool) -> dict[str, Any]:
    cat = default_catalogue()
    r = evals.Runner(cat)
    raw = json.loads((FOLDER / f"{name}.json").read_text(encoding="utf-8"))
    mails = (
        [(x["id"], x["raw"]) for x in raw]
        if name != "traps"
        else [(t, f"Preventivo per:\n{'100 m' if any(k in t for k in ('cav', 'cordin', 'tub')) else '50 pz'} {t}") for t in raw]
    )
    accepted, asked, unread = {}, 0, 0
    for i, (ident, text) in enumerate(mails):
        out, _ = await r.run({"raw": text, "sent": "2026-11-23", "customer_id": "C001"}, i)
        reading, matches = out["reading"], out.get("matches") or {}
        ready = [f"{m['qty']} {m['sku']}" for m in matches.values() if m["ready"]]
        if ready:
            accepted[ident] = ready
        asked += len(matches) - len(ready)
        unread += len(reading.get("unread", []))
        if show:
            print(f"== {ident} [{reading['kind']}]" + (f" {out['error']}" if out.get("error") else ""))
            print("   | " + text[:900].replace("\n", "\n   | "))
            for m in matches.values():
                print(
                    f"   {'READY' if m['ready'] else 'ask  '} {m['qty']} {m['sku'] or '-'} <- {m['full']} {m['flags']} {'' if m['ready'] else m['status'] + ': ' + m['reason'][:60] + ' ' + m['qty_why']}"
                )
            for u in reading.get("unread", []):
                print(f"   unread: {u['text'][:80]} ({u['why']})")
    return {
        "messages": len(mails),
        "accepted_lines": sum(len(v) for v in accepted.values()),
        "asked_lines": asked,
        "reported_parts": unread,
        "accepted": accepted,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", choices=["blind", "targeted", "traps"])
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    if args.show:
        run(go(args.show, True))
        return
    now = {name: run(go(name, False)) for name in ("blind", "targeted", "traps")}
    if args.write:
        OUT.write_text(json.dumps(now, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    same = json.loads(OUT.read_text(encoding="utf-8")) == json.loads(json.dumps(now))
    for k, v in now.items():
        print(k, {a: b for a, b in v.items() if a != "accepted"})
    print("matches the stored acceptances" if same else "DIFFERS from the stored acceptances")
    raise SystemExit(0 if same else 1)


if __name__ == "__main__":
    main()
