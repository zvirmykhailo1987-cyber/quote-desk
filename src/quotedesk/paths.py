# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
import os
from pathlib import Path

#: where data/ and evals/ live: the repository in development, /app in the container
HOME = Path(os.environ.get("QUOTEDESK_HOME", Path(__file__).resolve().parents[2]))
DATA = HOME / "data"
