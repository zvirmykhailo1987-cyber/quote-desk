# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Regenerate the synthetic data from its seeds. ``--check`` only compares with the committed files.

python scripts/make_data.py [--check]
"""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quotedesk import evals
from quotedesk.synth import catalogue


def main() -> None:
    if "--check" not in sys.argv:
        print("items, customers:", catalogue.write(ROOT / "data"))
        print("dev e-mails:", evals.write_dev())
        return
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        catalogue.write(Path(tmp))
        evals.DEV = Path(tmp) / "dev"
        evals.write_dev()
        for new, old in ((Path(tmp) / "catalogue.jsonl", ROOT / "data/catalogue.jsonl"), (Path(tmp) / "customers.json", ROOT / "data/customers.json"),
                         (Path(tmp) / "dev/cases.jsonl", ROOT / "evals/dev/cases.jsonl")):  # fmt: skip
            same = new.read_bytes() == old.read_bytes()
            ok &= same
            print(f"{old.name}: {'same bytes' if same else 'DIFFERS'}")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
