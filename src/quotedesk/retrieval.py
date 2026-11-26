# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Catalogue search: a local deterministic embedding in pgvector, BM25, and their fusion.

The embedding is NOT a language model. It hashes word tokens and character n-grams into 512 signed buckets with
sub-linear weights, so it captures spelling (typos, abbreviations that share letters), not meaning: "bullone" and
"vite" are unrelated to it. It costs nothing, runs offline and gives the same vector on every machine, which is what
this product needs; `evals/results/retrieval.json` shows what that buys and what it does not.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Protocol

import psycopg
from psycopg_pool import PoolTimeout

from quotedesk.textnorm import norm, tokens

if TYPE_CHECKING:
    from quotedesk.catalogue import Item
    from quotedesk.db import Pool

DIM = 512
EMBED_VERSION = "hash-ngram-v1"


@dataclass(frozen=True)
class Hit:
    sku: str
    score: float


def _bucket(feature: str) -> tuple[int, float]:
    h = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=8).digest(), "big")
    return h % DIM, 1.0 if (h >> 32) & 1 else -1.0


_bucket = lru_cache(maxsize=200_000)(_bucket)


def features(text: str) -> Counter[str]:
    """Word tokens (weight 3 through repetition) and character 3- and 4-grams of each alphabetic word."""
    out: Counter[str] = Counter()
    for tok in tokens(text):
        out["w:" + tok] += 3
        if tok[0].isalpha() and len(tok) > 3:
            padded = f"^{tok}$"
            for n in (3, 4):
                for i in range(len(padded) - n + 1):
                    out["g:" + padded[i : i + n]] += 1
    return out


@lru_cache(maxsize=50_000)
def embed(text: str) -> tuple[float, ...]:
    vec = [0.0] * DIM
    for feat, count in features(norm(text)).items():
        idx, sign = _bucket(feat)
        vec[idx] += sign * (1.0 + math.log(count))
    length = math.sqrt(sum(v * v for v in vec)) or 1.0
    return tuple(round(v / length, 6) for v in vec)


def item_text(item: Item) -> str:
    return item.desc


class VectorIndex(Protocol):
    async def search(self, text: str, k: int) -> list[Hit]: ...


class MemoryVectors:
    """Exact cosine search in memory: the same ranking pgvector gives, used by tests, the CLI and offline evals."""

    def __init__(self, items: list[Item]) -> None:
        self.rows = [(i.sku, embed(item_text(i))) for i in items]

    async def search(self, text: str, k: int) -> list[Hit]:
        q = [(i, v) for i, v in enumerate(embed(text)) if v]
        if not q:
            return []
        scored = [(round(sum(v * vec[i] for i, v in q), 6), sku) for sku, vec in self.rows]
        scored.sort(key=lambda s: (-s[0], s[1]))
        return [Hit(sku, s) for s, sku in scored[:k] if s > 0]


class PgVectors:
    """The same search in Postgres: exact scan over ~1,500 rows, no approximate index, so the result is deterministic."""

    def __init__(self, pool: Pool) -> None:
        self.pool = pool

    async def search(self, text: str, k: int) -> list[Hit]:
        vec = embed(text)
        if not any(vec):
            return []
        literal = "[" + ",".join(f"{v:g}" for v in vec) + "]"
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT sku, 1 - (embedding <=> %s::vector) AS score FROM catalogue_vector "
                "ORDER BY round((1 - (embedding <=> %s::vector))::numeric, 6) DESC, sku LIMIT %s",
                (literal, literal, k),
            )
            rows = await cur.fetchall()
        return [Hit(str(r["sku"]), round(float(r["score"]), 6)) for r in rows if r["score"] > 0]


class BM25:
    """Okapi BM25 over the same tokens (k1 1.2, b 0.5), in memory."""

    K1, B = 1.2, 0.5

    def __init__(self, items: list[Item]) -> None:
        self.docs = {i.sku: Counter(tokens(item_text(i))) for i in items}
        self.length = {sku: sum(d.values()) for sku, d in self.docs.items()}
        self.avg = sum(self.length.values()) / max(1, len(self.length))
        self.postings: dict[str, list[str]] = {}
        for sku, d in self.docs.items():
            for tok in d:
                self.postings.setdefault(tok, []).append(sku)
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - len(p) + 0.5) / (len(p) + 0.5)) for t, p in self.postings.items()}

    async def search(self, text: str, k: int) -> list[Hit]:
        scores: dict[str, float] = {}
        for tok in set(tokens(text)):
            idf = self.idf.get(tok, 0.0)
            for sku in self.postings.get(tok, ()):
                tf = self.docs[sku][tok]
                scores[sku] = scores.get(sku, 0.0) + idf * tf * (self.K1 + 1) / (
                    tf + self.K1 * (1 - self.B + self.B * self.length[sku] / self.avg)
                )
        best = sorted(scores.items(), key=lambda s: (-round(s[1], 9), s[0]))[:k]
        return [Hit(sku, round(s, 6)) for sku, s in best]


def fuse(rankings: list[list[Hit]], k: int, c: int = 20) -> list[Hit]:
    """Reciprocal rank fusion: a place in either ranking counts, the raw scores (which are not comparable) do not."""
    total: dict[str, float] = {}
    for hits in rankings:
        for rank, hit in enumerate(hits, 1):
            total[hit.sku] = total.get(hit.sku, 0.0) + 1 / (c + rank)
    best = sorted(total.items(), key=lambda s: (-round(s[1], 12), s[0]))[:k]
    return [Hit(sku, round(s, 6)) for sku, s in best]


class Hybrid:
    """Both searches fused. If the vector side fails or is slow, BM25 alone answers and ``degraded`` says so."""

    def __init__(self, vectors: VectorIndex, bm25: BM25, depth: int = 60, timeout: float = 4.0) -> None:
        self.vectors, self.bm25, self.depth, self.timeout = vectors, bm25, depth, timeout
        self.degraded = ""

    async def search(self, text: str, k: int) -> list[Hit]:
        words = await self.bm25.search(text, self.depth)
        try:
            async with asyncio.timeout(self.timeout):
                near = await self.vectors.search(text, self.depth)
        except (TimeoutError, psycopg.Error, PoolTimeout, OSError) as exc:
            self.degraded = f"ricerca vettoriale non disponibile ({type(exc).__name__}): solo BM25"
            return fuse([words], k)
        self.degraded = ""
        return fuse([near, words], k)
