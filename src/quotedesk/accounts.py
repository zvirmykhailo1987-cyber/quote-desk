# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Accounts of the real workspace: scrypt, a random session token kept only as a hash. The demo has none."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Any

from psycopg import AsyncConnection

ROLES = ("operatore", "responsabile")
MIN_PASSWORD = 12


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


async def add(conn: AsyncConnection[Any], name: str, role: str, password: str) -> None:
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password: at least {MIN_PASSWORD} characters")
    if not name.strip() or len(name) > 80:
        raise ValueError("name: 1 to 80 characters")
    salt = secrets.token_bytes(16)
    await conn.execute(
        "INSERT INTO app_user (name, role, salt, hash) VALUES (%s, %s, %s, %s) ON CONFLICT (name) DO UPDATE SET role = EXCLUDED.role, salt = EXCLUDED.salt, hash = EXCLUDED.hash",
        (name.strip(), role, salt, _hash(password, salt)),
    )
    await conn.execute("DELETE FROM login WHERE name = %s", (name.strip(),))


async def login(conn: AsyncConnection[Any], name: str, password: str) -> str:
    """A session token, or ''. An unknown name costs the same time as a wrong password."""
    cur = await conn.execute("SELECT salt, hash FROM app_user WHERE name = %s", (name,))
    row = await cur.fetchone()
    salt, want = (bytes(row["salt"]), bytes(row["hash"])) if row else (b"\0" * 16, b"\0" * 32)
    good = hmac.compare_digest(_hash(password, salt), want)
    if not row or not good:
        return ""
    token = secrets.token_urlsafe(32)
    await conn.execute("DELETE FROM login WHERE expires < now()")
    await conn.execute("INSERT INTO login VALUES (%s, %s, now() + interval '12 hours')", (_digest(token), name))
    return token


async def by_token(conn: AsyncConnection[Any], token: str) -> dict[str, Any] | None:
    cur = await conn.execute(
        "SELECT u.name, u.role FROM login l JOIN app_user u ON u.name = l.name WHERE l.token_hash = %s AND l.expires > now()",
        (_digest(token),),
    )
    return await cur.fetchone()


async def logout(conn: AsyncConnection[Any], token: str) -> None:
    await conn.execute("DELETE FROM login WHERE token_hash = %s", (_digest(token),))


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
