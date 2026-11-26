# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""A customer's answer to our question, read with the same function as a new message (account.py).

Every line of the answer must be an entry of the closed list, the sender's signature, a line of our own question quoted back, or a
piece that settles one open line: nothing but the product's name, a value of what was asked, a quantity that was asked. Anything else,
the legal notice included, is left: it is shown to the person, and, since it may concern any line, it stops all of them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from quotedesk import attrs as A
from quotedesk import matching as M
from quotedesk import quantity as Q
from quotedesk.account import closed_line, odd, segments, unaccounted, who
from quotedesk.account import key_of as _key
from quotedesk.lexicon import GENERIC, JOIN, reads
from quotedesk.mailparse import ATTACHMENT, FORWARDED, QUOTED, Mail
from quotedesk.textnorm import doubtful_number, norm
from quotedesk.vocab import LONG, fix_typos

#: articles and verbs that may stand beside a value; nothing else may
EXTRA = frozenset(["sono", "il", "lo", "la", "i", "gli", "le", "quelle", "quelli", "quella", "quello"])
_LEADS = ("la quantita e ", "quantita ", "serve ", "servono ", "ne servono ")
_NUMBERED = re.compile(
    r"^\W*(?:(?:alla |la )?domanda )?(\d{1,2})\s*[).:–-]\s*(.+)$", re.I
)  # our numbers, not the customer's ("riga 2")
_UNITS = re.compile(rf"^(?:{'|'.join(rx for _, rx in Q.UNITS)})$")


_NOBODY = who(Mail())


@dataclass
class Answer:
    words: dict[int, str] = field(default_factory=dict)  # line -> what it adds to the description
    qty: dict[int, tuple[str, str]] = field(default_factory=dict)  # line -> (quantity, unit)
    left: list[str] = field(default_factory=list)  # pieces of the answer that settle nothing


def _pieces(text: str, asked: list[int], rows: dict[int, dict[str, Any]]) -> list[tuple[int | None, str]]:
    """Each piece of the answer with the open line it belongs to: by the number of the question, by the product's name, or the only one."""
    out: list[tuple[int | None, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = re.split(r"(?<=\S)\s+(?=\d{1,2}\)\s)", line)  # "1) zincate 2) inox"
        for p in parts:
            if (m := _NUMBERED.match(p)) and 1 <= int(m[1]) <= len(asked) and (len(asked) > 1 or p.lstrip()[:2] == "1)"):
                out.append((asked[int(m[1]) - 1], m[2].strip()))
                continue
            said = set(A.families(p))
            said |= {x for f in said for x in A.NARROWS.get(f, set())}
            named = [n for n in asked if set(A.families(rows[n]["full"])) & said]
            same_family = len({A.families(rows[n]["full"]) for n in named}) < len(named)
            if len(named) == 1 and not same_family:
                out.append((named[0], p))
            else:
                out.append((asked[0] if len(asked) == 1 else None, p))
    return out


def read_answer(
    mail: Mail,
    asked: list[int],
    rows: dict[int, dict[str, Any]],
    our_subject: str = "",
    our_text: str = "",
    options: dict[int, dict[str, str]] | None = None,
) -> Answer:
    """``options``: what our question offered for each line, and the words that say it in a request (drafting.options_of)."""
    ans = Answer()
    me = who(mail)
    subject = re.sub(r"^(?:(?:re|r|i|fw|fwd|aw)\s*:\s*)+", "", mail.subject.strip(), flags=re.I)
    if subject and (odd(subject) or norm(subject) not in (norm(our_subject), "chiarimento")):
        ans.left.append(f"oggetto: {subject}")
    ours = frozenset(_key(x) for x in our_text.splitlines() if x.strip())
    ans.left += [x.text.strip() for x in mail.lines if x.role == ATTACHMENT and x.text.strip()]
    ans.left += [x.text.strip() for x in mail.lines if x.role in (QUOTED, FORWARDED) and not _quoted_back(x.text, ours, me)]
    body = "\n".join(x.text for x in unaccounted(mail, ours))
    seen: dict[int, list[str]] = {}
    for n, piece in _pieces(body, [n for n in asked if n in rows], rows):
        if n is None:
            ans.left.append(piece)
            continue
        seen.setdefault(n, []).append(piece)
    for n, pieces in seen.items():
        if len(pieces) > 1 or not _settle(ans, n, pieces[0], rows[n], (options or {}).get(n) or {}):
            ans.left += pieces
    ans.left = [x for x in ans.left if x]
    if ans.left:  # something else was said: nothing is settled by half an understanding
        ans.words, ans.qty = {}, {}
    for name in [*mail.unread, *mail.notes]:
        ans.left.append(name)
    return ans


_HEADER = re.compile(r"^(?:il|on|in data)\b.*(?:ha scritto|wrote):?$")
_HEADER_WORDS = set(["il", "on", "in", "data", "giorno", "alle", "ore", "at", "ha", "scritto", "wrote", "gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic", "lun", "mer", "gio", "ven", "sab", "dom", "lunedi", "martedi", "mercoledi", "giovedi", "venerdi", "sabato", "domenica", "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre", "vendite"])  # fmt: skip


def _quoted_back(text: str, ours: frozenset[str], me: Any) -> bool:
    """A line of our own question, or the line a mail program puts above it."""
    t = re.sub(r"^[>\s]+", "", text).strip()
    key = _key(t)
    if not key or key in ours:
        return True
    bare = norm(re.sub(r"<?[\w.+-]+@[\w.-]+>?", " ", t))
    return bool(_HEADER.match(bare.strip())) and all(
        w in _HEADER_WORDS or w.isdigit() or w in me.names for w in re.findall(r"[a-z]+|\d+", bare)
    )


def _settle(ans: Answer, n: int, piece: str, row: dict[str, Any], options: dict[str, str]) -> bool:
    parts = segments(piece)
    while len(parts) > 1 and closed_line(parts[-1], _NOBODY):  # "zincate, grazie"
        parts.pop()
    while len(parts) > 1 and closed_line(parts[0], _NOBODY):  # "Buongiorno, zincate"
        parts.pop(0)
    keep = piece[piece.index(parts[0]) : piece.rindex(parts[-1]) + len(parts[-1])] if parts else piece
    if "?" in piece or odd(piece) or doubtful_number(keep):
        return False
    piece = keep
    plain = re.sub(r"^[\s,.;:!«»\"]+|[\s,.;:!«»\"]+$", "", norm(piece))
    plain = next((plain[len(x) :] for x in _LEADS if plain.startswith(x)), plain)
    plain = re.sub(r" grazie(?: mille)?$", "", plain)
    piece = plain
    if phrase := options.get(plain):
        ans.words[n] = phrase  # word for word one of the choices we offered
        return True
    fams = A.families(row["full"])
    said = fix_typos(plain, LONG)
    toks = re.findall(r"[a-z0-9ø]+(?:[./x*+-][a-z0-9ø]+)*|\S", norm(said))
    toks = [t for t in toks if not re.fullmatch(r"[.,;:!\"'()]", t)]
    qty: tuple[str, str] | None = None
    wants_qty = bool(row["qty_why"]) or row["qty_asked"] is None
    values: list[str] = []
    k = 0
    while k < len(toks):
        t = toks[k]
        window = next(
            (
                " ".join(toks[k:e])
                for e in range(min(len(toks), k + 3), k, -1)
                if any(_value(f, " ".join(toks[k:e]), row) for f in fams or [""])
            ),
            "",
        )
        if window and row["status"] != M.OK:
            values.append(window)
            k += len(window.split())
        elif wants_qty and qty is None and re.fullmatch(Q.NUM, t):
            value = Q.find(f"n. {t}", fams).value
            unit, step = "", 1
            if k + 1 < len(toks) and (name := next((u for u, rx in Q.UNITS if re.fullmatch(rx, toks[k + 1])), "")):
                unit, step = name, 2
            if value is None or unit in ("DZ", "CENTO", "COPPIA", "SET"):
                return False
            qty = (f"{value.normalize():f}", unit)
            k += step
        elif t in EXTRA or t in JOIN or (fams and set(A.families(t)) & set(fams)):
            k += 1
        else:
            return False
    if row["status"] != M.OK and not values and not (qty and row["status"] == M.OK):
        return False
    if row["status"] == M.OK and qty is None:
        return False
    if values:
        ans.words[n] = " ".join(values)
    if qty:
        ans.qty[n] = qty
    return True


def _value(family: str, text: str, row: dict[str, Any]) -> bool:
    """The words give a value to something the question left open, and to nothing the request had already said."""
    if not family:
        return False
    parts = text.split()
    if len(parts) > 1 and text not in ("con valvola", "senza valvola"):
        generic = GENERIC.get(family, frozenset())
        if not all(w in generic or w in JOIN or reads(family, w) for w in parts):
            return False  # "zincate ma", "non zincate": a value next to something else
    got = reads(family, text)
    before = A.parse(row["full"])
    missing = set(row["missing"]) | ({"mat", "cls"} if "mat" in row["missing"] or "cls" in row["missing"] else set())
    if "family" in row["missing"]:
        asked = A.families(text)
        return (bool(asked) and set(asked) != set(A.families(row["full"]))) or (bool(got) and not set(got) & set(before))
    return (
        bool(got)
        and not any(k in before and before[k] != v for k, v in got.items())
        and (not missing or bool(set(got) & missing))
    )
