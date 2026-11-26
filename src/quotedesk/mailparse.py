# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""An e-mail as numbered lines, each with its role: what the sender wrote now, a forwarded or quoted older message,
the signature, the legal footer. The reader starts from what was written now; a person always sees everything.

Everything here is untrusted text. It is parsed, never executed, and only ever rendered escaped.
"""

from __future__ import annotations

import csv
import email
import email.policy
import hashlib
import io
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any

from quotedesk import attrs as A
from quotedesk.textnorm import norm, strip_invisible

MAX_CHARS = 60_000
MAX_LINES = 800
MAX_LINE = 4000
BODY, QUOTED, FORWARDED, SIGNATURE, LEGAL, ATTACHMENT = "body", "quoted", "forwarded", "signature", "legal", "attachment"


@dataclass
class Line:
    n: int
    text: str
    role: str = BODY


@dataclass
class Mail:
    sender: str = ""
    sender_name: str = ""
    subject: str = ""
    message_id: str = ""
    in_reply_to: str = ""
    date: str = ""  # ISO
    lines: list[Line] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)  # attachments nobody read: a person must know
    truncated: bool = False
    fingerprint: str = ""  # of the content, attachments included: two different mails never count as one
    notes: list[str] = field(default_factory=list)  # other things a person must check before anything is taken

    @property
    def domain(self) -> str:
        return self.sender.rpartition("@")[2].lower()

    def text(self, roles: tuple[str, ...] = (BODY,)) -> str:
        return "\n".join(x.text for x in self.lines if x.role in roles)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Mail:
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**{**known, "lines": [Line(**x) for x in d["lines"]]})


#: style properties that cannot hide text; anything else makes the text of the element uncertain
_HARMLESS = re.compile(
    r"^(?:margin|padding|border|font-family|font-weight|font-style|font-variant|font$|text-align|text-transform|letter-spacing|word-spacing|word-wrap|word-break|overflow-wrap|vertical-align|white-space|list-style|border-collapse|border-spacing|table-layout|"
    r"background|mso-(?!hide)|-webkit-|-ms-|color-scheme|orphans|widows|page|tab-|cursor|direction|unicode-bidi|caret|text-decoration|box-sizing|min-width|min-height|max-width|outline|float|clear)"
)
_CSS_COLORS = {
    "white": 1.0,
    "#fff": 1.0,
    "transparent": 1.0,
    "snow": 0.99,
    "ivory": 0.98,
    "whitesmoke": 0.96,
    "gainsboro": 0.86,
    "lightgray": 0.83,
    "lightgrey": 0.83,
    "lightyellow": 0.97,
    "silver": 0.75,
    "black": 0.0,
    "navy": 0.05,
    "red": 0.3,
    "blue": 0.11,
    "green": 0.3,
    "gray": 0.5,
    "grey": 0.5,
}


def _lightness(value: str) -> float | None:
    v = value.strip().lower().replace("!important", "").strip()
    if v in _CSS_COLORS:
        return _CSS_COLORS[v]
    if m := re.fullmatch(r"#([0-9a-f]{3})", v):
        v = "#" + "".join(c * 2 for c in m[1])
    rgb: list[float] = []
    if m := re.fullmatch(r"#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})(?:[0-9a-f]{2})?", v):
        rgb = [int(x, 16) for x in m.groups()]
    elif m := re.fullmatch(r"rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)(?:[,/\s]+([\d.]+%?))?\s*\)", v):
        rgb = [min(255, int(x)) for x in m.groups()[:3]]
        if m[4] and float(m[4].rstrip("%")) < (30 if m[4].endswith("%") else 0.3):
            return 1.0
    if not rgb:
        return None
    return (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255


def _size(value: str) -> float | None:
    """In pixels, roughly. None when it is not a plain length."""
    m = re.fullmatch(r"(-?[\d.]+)(px|pt|em|rem|%|)", value.strip().replace("!important", "").strip())
    if not m or not re.fullmatch(r"-?(?:\d+\.?\d*|\.\d+)", m[1]):
        return None
    return float(m[1]) * {"px": 1.0, "pt": 1.33, "em": 14.0, "rem": 14.0, "%": 0.14, "": 1.0}[m[2]]


MAX_PARTS = 300
_PLAIN_TAGS = frozenset(["html", "head", "meta", "title", "body", "div", "p", "br", "span", "b", "strong", "i", "em", "u", "font", "table", "tbody", "thead", "tfoot", "tr", "td", "th", "ul", "ol", "li", "a", "img", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "center", "style", "colgroup", "col", "o:p", "s", "del", "strike", "small"])  # fmt: skip
_LENGTH = r"(?:0|\d{1,3}(?:\.\d+)?(?:px|pt|em|rem|%|in|cm)?)"
#: a declaration that can hide nothing, value included; whatever is not here is told
_PLAIN_STYLE = re.compile(
    rf"(?:margin|padding)(?:-(?:top|right|bottom|left))?: ?{_LENGTH}(?: {_LENGTH}){{0,3}}|font-family:[^;()]{{1,200}}|font-weight: ?(?:normal|bold|bolder|\d00)|font-style: ?(?:normal|italic)|text-align: ?\w+|vertical-align: ?[\w-]+|"
    rf"font-size: ?(?:(?:[7-9]|[1-3]\d)(?:\.\d+)?(?:px|pt)|(?:0\.[89]|1|1\.\d+|2)r?em|(?:[89]\d|1\d\d)%|small|medium|large)|line-height: ?(?:normal|1(?:\.\d+)?|2|1[0-9]\d%|(?:1[2-9]|[2-4]\d)(?:\.\d+)?(?:px|pt))|border(?:-[a-z]+)*: ?[\w#.,%() -]{{1,60}}|"
    rf"text-decoration: ?(?:none|underline)|width: ?(?:\d{{2,4}}(?:\.\d+)?(?:px|pt)|(?:[5-9]|\d\d|100)%|auto)|white-space: ?(?:normal|nowrap|pre-wrap|pre-line)|display: ?(?:block|inline|inline-block|table|table-row|table-cell)|word-(?:wrap|break): ?[\w-]+|"
    rf"(?:mso-(?!hide)[\w-]+|-ms-[\w-]+-adjust|-webkit-text-size-adjust|table-layout|color-scheme|list-style-type|direction): ?[\w%.,\" -]{{1,60}}|background(?:-color)?: ?(?:white|#fff|#ffffff|none|transparent)|color: ?(?:black|windowtext|#[0-6][0-9a-f]{{0,1}}[0-6]?[0-9a-f]?[0-6]?[0-9a-f]?)",
    re.I,
)  # fmt: skip


def _odd_format(html: str) -> list[str]:
    """Formatting that could hide text from the person who reads the mail, or text from this program: anything beyond a short list."""
    odd: list[str] = []
    for tag in dict.fromkeys(re.findall(r"<([a-z][\w:]{0,20})", html.lower())):
        if tag not in _PLAIN_TAGS:
            odd.append(f"<{tag}>")
    sheets = " ".join(re.findall(r"<style\b[^>]{0,200}>(.{0,40000}?)</style", html, re.I | re.S)[:5])
    sheets = re.sub(r"/\*.*?\*/|<!--|-->", " ", sheets, flags=re.S)
    if "@" in sheets:
        odd.append("@" + re.sub(r".*?@([\w-]{1,20}).*", r"\1", sheets, count=1, flags=re.S)[:20])
    blocks = re.findall(r"\{([^{}]{0,4000})\}", sheets)[:400] + [
        a or b for a, b in re.findall(r"""\bstyle\s*=\s*(?:"([^"]{0,4000})"|'([^']{0,4000})')""", html, re.I)[:4000]
    ]
    for block in dict.fromkeys(blocks):
        for decl in block.split(";"):
            d = re.sub(r"\s+", " ", decl.replace("!important", "").replace("&quot;", "'")).strip().lower()
            d = re.sub(r"\s*:\s*", ":", d, count=1)
            if d and not _PLAIN_STYLE.fullmatch(d):
                odd.append(d[:60])
    for name, value in re.findall(
        r"""\b(color|bgcolor|size|width|height|hidden|background)\s*=\s*["']?([^"'\s>]{0,30})""",
        re.sub(r"""style\s*=\s*(?:"[^"]*"|'[^']*')""", " ", html, flags=re.I),
        re.I,
    )[:4000]:
        n, v = name.lower(), value.lower()
        light = _lightness(v)
        if (
            (n == "color" and (light is None or light > 0.6))
            or (n == "bgcolor" and (light is None or light < 0.85))
            or (n == "size" and not re.fullmatch(r"[+-]?[1-7]", v))
            or (n in ("width", "height") and re.fullmatch(r"[0-3](?:px|%)?", v) and n == "height")
            or n in ("hidden", "background")
        ):
            odd.append(f"{n}={v}")
    return list(dict.fromkeys(odd))


class _Text(HTMLParser):
    """HTML to lines: table rows become 'a | b | c', blocks become line breaks. Text that a reader of the mail would not see, sees
    crossed out, or may not see (a style that is not known to be harmless) is set aside and reported."""

    BLOCK = frozenset({"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "table", "ul", "ol", "blockquote", "hr"})
    SKIP = frozenset({"script", "style", "head", "title", "template", "noscript"})
    VOID = frozenset({"br", "hr", "img", "meta", "link", "input", "col", "wbr", "area", "base", "source"})
    STRUCK = frozenset({"s", "del", "strike"})
    MAX_DEPTH = 200

    def __init__(self, css: dict[str, str] | None = None) -> None:
        super().__init__(convert_charrefs=True)
        self.css = css or {}
        self.out: list[str] = []
        self.dropped: list[str] = []
        self.stack: list[tuple[str, bool]] = []
        self.hidden = 0
        self.skip = 0
        self.cells = 0
        self.quote = 0

    def _is_hidden(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        a = {k: (v or "") for k, v in attrs}
        rules = [self.css.get(tag, "")]
        rules += [self.css.get(f".{c}", "") for c in a.get("class", "").lower().split()]
        rules += [self.css.get(f"#{a['id'].lower()}", "")] if a.get("id") else []
        style = ";".join([*rules, a.get("style", "")]).lower()
        if tag in self.STRUCK or "hidden" in a or a.get("aria-hidden") == "true":
            return True
        light, dark_ground = None, False
        if a.get("color"):
            light = _lightness(a["color"])
        if a.get("bgcolor") and (_lightness(a["bgcolor"]) or 1) < 0.5:
            dark_ground = True
        for part in style.split(";"):
            name, _, value = part.partition(":")
            name, value = name.strip(), value.strip()
            if not name or not value:
                continue
            plain = value.replace("!important", "").strip()
            if name.startswith("background"):
                ground = next((g for w in plain.split() if (g := _lightness(w)) is not None), None)
                dark_ground = dark_ground or (ground is not None and ground < 0.5)
            if name == "text-decoration" and "line-through" in value:
                return True
            if name == "color":
                light = _lightness(plain)
                if (
                    light is None
                    and plain not in ("inherit", "initial", "windowtext", "currentcolor", "unset", "auto")
                    and not re.fullmatch(r"[a-z]+", plain)
                ):
                    return True
            elif name == "font-size":
                px = _size(plain)
                if px is None and plain not in (
                    "small",
                    "medium",
                    "large",
                    "larger",
                    "smaller",
                    "x-small",
                    "x-large",
                    "inherit",
                    "initial",
                ):
                    return True
                if px is not None and px < 6:
                    return True
            elif name in ("width", "height", "max-height", "line-height"):
                px = _size(plain)
                if (
                    px is not None
                    and px < 4
                    and not (name == "line-height" and re.fullmatch(r"[\d.]+", plain) and float(plain) >= 0.8)
                ):
                    return True
            elif name == "display":
                if plain not in (
                    "block",
                    "inline",
                    "inline-block",
                    "table",
                    "table-row",
                    "table-cell",
                    "list-item",
                    "flex",
                    "inherit",
                    "initial",
                ):
                    return True
            elif name == "visibility":
                if plain not in ("visible", "inherit"):
                    return True
            elif name == "opacity":
                if not re.fullmatch(r"1(?:\.0+)?|0\.[5-9]\d*", plain):
                    return True
            elif name == "overflow":
                continue  # a problem only with a size, checked above
            elif name == "position":
                if plain not in ("static", "relative"):
                    return True
            elif name in ("left", "right", "top", "bottom", "text-indent"):
                if plain.startswith("-"):
                    return True
            elif not _HARMLESS.match(name):
                return True
        return light is not None and light > 0.8 and not dark_ground

    def _pop(self) -> None:
        _, hidden = self.stack.pop()
        self.hidden -= hidden

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.BLOCK and self.stack and self.stack[-1][0] == "p":
            self._pop()  # a paragraph that was never closed ends where the next block begins
        if tag not in self.VOID and len(self.stack) < self.MAX_DEPTH:
            hidden = self._is_hidden(tag, attrs)
            self.stack.append((tag, hidden))
            self.hidden += hidden
        if tag in self.SKIP:
            self.skip += 1
        if tag == "tr":
            self.cells = 0
        if tag in ("td", "th"):
            if self.cells:
                self.out.append(" | ")
            self.cells += 1
        if tag in self.BLOCK:
            self.out.append(" " if tag in ("p", "div", "br") and self.cells else "\n")
        if tag == "blockquote":
            self.quote += 1

    def handle_endtag(self, tag: str) -> None:
        if any(t == tag for t, _ in self.stack):
            while self.stack:
                top = self.stack[-1][0]
                self._pop()
                if top == tag:
                    break
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag in ("tr", "table"):
            self.cells = 0
        if tag in self.BLOCK:
            self.out.append(" " if tag in ("p", "div") and self.cells else "\n")
        if tag == "blockquote" and self.quote:
            self.quote -= 1

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        text = re.sub(r"\s+", " ", data)
        if self.hidden:
            if text.strip():
                self.dropped.append(text.strip())
            return
        if self.quote and (not self.out or self.out[-1].endswith("\n")) and text.strip():
            text = "> " + text.lstrip()
        self.out.append(text)


def _stylesheet(html: str) -> dict[str, str]:
    """Simple selectors of the embedded style sheets: tag, .class, #id. A more complex selector counts for its last part."""
    rules: dict[str, str] = {}
    for block in re.findall(r"<style\b[^>]{0,200}>(.{0,40000}?)</style", html, re.I | re.S)[:5]:
        block = re.sub(r"/\*.*?\*/|<!--|-->", " ", block, flags=re.S)
        for sel, body in re.findall(r"([^{}@]{1,300})\{([^{}]{0,2000})\}", block)[:400]:
            for one in sel.split(","):
                last = one.strip().lower().split()[-1:] or [""]
                key = re.sub(r":.*$", "", last[0])
                if m := re.fullmatch(r"[a-z0-9]*([.#][\w-]+)", key):
                    rules[m[1]] = f"{rules.get(m[1], '')};{body}"
                elif re.fullmatch(r"[a-z][a-z0-9]*", key) and key not in ("body", "html", "a", "img"):
                    rules[key] = f"{rules.get(key, '')};{body}"
    return rules


def html_to_text(html: str, dropped: list[str] | None = None) -> str:
    """Never raises. What is hidden, uncertain or struck out goes to ``dropped``."""
    css = _stylesheet(html[:400_000])
    html = re.sub(
        r"<style\b[^>]{0,200}>.*?</style\s*>|<script\b[^>]{0,400}>.*?</script\s*>|<!--.*?-->", " ", html, flags=re.I | re.S
    )
    p = _Text(css)
    try:
        if html.count("<") > min(20_000, 3 * html.count(">") + 100) or re.search(
            r"<[^<>]{5000}", html
        ):  # the parser is quadratic on broken markup
            raise ValueError("markup")
        p.feed(html)
        p.close()
        text = "".join(p.out)
    except (AssertionError, ValueError, RecursionError):
        text = re.sub(r"<[^<>]{0,500}>", "\n", html)
        p.dropped.append("codice HTML non leggibile")
    if dropped is not None:
        dropped += p.dropped
    lines = [re.sub(r"[ \t]+", " ", x).strip() for x in text.split("\n")]
    out: list[str] = []
    for x in lines:
        if x or (out and out[-1]):
            out.append(x)
    return "\n".join(out).strip()


_FWD = re.compile(
    r"^[ >*_-]*(?:-{2,} ?)?(?:messaggio (?:inoltrato|originale)|forwarded message|original message|inizio messaggio inoltrato|begin forwarded message)",
    re.I,
)
_FWD_HEAD = re.compile(r"^[ >*_]*(?:da|from)\s*:\s*\S.*", re.I)
_FWD_NEXT = re.compile(r"^[ >*_]*(?:inviato|sent|data|date|a|to|oggetto|subject|cc)\s*:\s*", re.I)
_REPLY = re.compile(
    r"^(?:il (?:giorno )?.{4,90}(?:ha scritto|scrive)\s*:?|on .{4,90} wrote\s*:?|in data .{4,90}(?:ha scritto|scrive)\s*:?)\s*$",
    re.I,
)
_SIGN = re.compile(
    r"^(?:--\s*$|__+\s*$|(?:ringraziando|ringraziandovi|nell'attesa|in attesa|rimanendo|resto|restiamo|colgo)?.{0,40}"
    r"(?:cordiali saluti|distinti saluti|cordialmente|cordialità|cordialita|un saluto|saluti\b|buona giornata|buon lavoro|buona serata)|inviato da(?:l mio)? |sent from my )",
    re.I,
)
_LEGAL = re.compile(
    r"(?:ai sensi (?:del|e per gli effetti)|regolamento (?:ue|\(ue\))|gdpr|d\.?\s?lgs\.?|questo messaggio (?:è|e'|e) (?:riservato|confidenziale)|le informazioni contenute"
    r"|this (?:e-?mail|message) (?:is|and)|rispetta l'ambiente|prima di stampare|non stampare)",
    re.I,
)


def names_product(text: str) -> bool:
    return any(c.isdigit() for c in text) and bool(A.families(text[:600]))


def classify(texts: list[str]) -> list[Line]:
    """What was written now, until a forwarded or quoted message starts. A closing or a legal sentence ends the message only
    if no later line of the new text asks for a product: "PS: anche 5 caschi" after the greetings is part of the request."""
    end = len(texts)
    for i, raw in enumerate(texts):
        following = next((t for t in texts[i + 1 :] if t.strip()), "")
        if (
            _FWD.match(raw.strip())
            or (_FWD_HEAD.match(raw.strip()) and _FWD_NEXT.match(following.strip()) and i > 1)
            or _REPLY.match(raw.strip())
        ):
            end = i
            break
    last_product = max((i for i, t in enumerate(texts[:end]) if names_product(t) and not t.strip().startswith(">")), default=-1)
    out: list[Line] = []
    role, n_body = BODY, 0
    for i, raw in enumerate(texts):
        text = raw.rstrip()
        stripped = text.strip()
        following = next((t for t in texts[i + 1 :] if t.strip()), "") if i >= end else ""
        if _FWD.match(stripped) or (_FWD_HEAD.match(stripped) and _FWD_NEXT.match(following.strip()) and i > 1):
            role = FORWARDED
        elif _REPLY.match(stripped):
            role = QUOTED
        line_role = role
        if role in (BODY, SIGNATURE, LEGAL) and not names_product(stripped):
            mark = (
                LEGAL
                if _LEGAL.search(stripped)
                else SIGNATURE
                if role == BODY and n_body and len(stripped) < 90 and _SIGN.match(stripped)
                else ""
            )
            if mark:
                line_role = mark
                if i > last_product:
                    role = mark
        if stripped.startswith(">") and role in (BODY, SIGNATURE, LEGAL):
            line_role = QUOTED
        out.append(Line(i + 1, text[:MAX_LINE], line_role))
        if line_role == BODY and stripped:
            n_body += 1
    return out


def _csv_lines(data: str) -> list[str]:
    data = data.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    delim = max((";", ",", "\t"), key=data[:2000].count)
    try:
        return [
            " | ".join(c.strip() for c in row)
            for row in csv.reader(io.StringIO(data), delimiter=delim)
            if any(c.strip() for c in row)
        ]
    except csv.Error:
        return data.splitlines()


_HEADER = re.compile(r"([A-Za-z][A-Za-z0-9-]{0,60}):")


def _looks_like_eml(head: str) -> bool:
    """Header lines at the very start, however many a mail server added, one of them technical; linear in the text."""
    names: list[str] = []
    for line in head.split("\n"):
        if not line.strip():
            break
        if names and line[:1] in (" ", "\t"):
            continue  # a folded header
        m = _HEADER.match(line)
        if not m:
            if names:
                break
            return False
        names.append(m[1].lower())
        if len(names) > 400:
            break
    if not names or names[0] in ("da", "oggetto"):  # copied by hand from a mail program
        return False
    return len(names) >= 2 and bool(
        {"from", "message-id", "mime-version", "content-type", "received", "return-path"} & set(names)
    )


def _clean_text(text: str) -> str:
    """No NUL, no half characters: neither the database nor a page can hold them."""
    return text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def _tame(raw: str, mail: Mail) -> str:
    """The standard parser is quadratic in the parameters of a header and recurses into nested parts. Neither may be unbounded."""
    out, folded = [], 0
    for line in raw.split("\n"):
        if line[:1] in (" ", "\t") and folded:
            folded += len(line)
            if folded > 6000 and (";" in line or "=" in line):
                mail.truncated = True
                continue
        else:
            folded = len(line) if _HEADER.match(line) else 0
            if folded > 4000:
                line, mail.truncated = line[:4000], True
        out.append(line)
    return "\n".join(out)


def parse(raw: str | bytes, *, received: str | None = None) -> Mail:
    """An .eml, or pasted text with or without 'Da:/Oggetto:' lines on top. Never raises on hostile input."""
    mail = Mail()
    attachments: list[tuple[str, list[str], str]] = []
    if isinstance(raw, bytes):
        raw = raw[3:] if raw.startswith(b"\xef\xbb\xbf") else raw
        latin = raw.decode("latin-1")  # byte for byte, for the mail parser
    else:
        raw = raw.lstrip("\ufeff")
        latin = raw.encode("utf-8", "replace").decode("latin-1")
    latin = latin.replace("\r\n", "\n").lstrip("\n\r ")
    if re.match(r"From \S+ .{10,60}\n", latin):  # the separator of an mbox file
        latin = latin.partition("\n")[2]
    if _looks_like_eml(latin[:200_000]):
        msg: Any = None
        try:
            if latin.count("boundary=") > 60:
                raise RecursionError
            msg = email.message_from_bytes(_tame(latin, mail).encode("latin-1", "replace"), policy=email.policy.default)
        except (ValueError, LookupError, TypeError, RecursionError):
            mail.notes.append("struttura del messaggio non leggibile")
        if isinstance(msg, EmailMessage):
            try:
                body = _read_message(msg, mail, attachments)
            except (RecursionError, ValueError, LookupError, TypeError, AttributeError):
                body = latin[:4000]
                mail.notes.append("struttura del messaggio non leggibile")
        else:
            body = latin[:4000]
    else:
        body = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        body, top = _pasted_headers(body)
        mail.sender, mail.sender_name = _address(top.get("da", ""))
        mail.subject = top.get("oggetto", "")[:300]
        mail.message_id = top.get("message-id", "")
        mail.in_reply_to = top.get("in-reply-to", "")
        mail.date = _date(top.get("data", ""))
        if re.match(r"\s*<(?:!doctype html|html|head|body|div|p|table|span)\b[^<>]{0,2000}>", body[:4000], re.I):
            body = _visible(body, mail)  # the source of an HTML message pasted as it is
    mail.date = mail.date or received or datetime.now(UTC).date().isoformat()
    body = strip_invisible(_clean_text(body)).replace("\r\n", "\n").replace("\r", "\n")
    if len(body) > MAX_CHARS:
        body, mail.truncated = body[:MAX_CHARS], True
    texts = body.split("\n")
    if len(texts) > MAX_LINES:
        texts, mail.truncated = texts[:MAX_LINES], True
    if any(len(t) > MAX_LINE for t in texts):
        mail.truncated = True
    mail.lines = classify(texts)
    for name, rows, role in attachments:
        if len(rows) > 300 or any(len(r) > MAX_LINE for r in rows[:300]):
            mail.truncated = True
        mail.lines.append(Line(len(mail.lines) + 1, _clean_text(f"[allegato: {name}]"), role))
        for r in rows[:300]:
            mail.lines.append(Line(len(mail.lines) + 1, strip_invisible(_clean_text(r))[:MAX_LINE], role))
    for f in ("sender", "sender_name", "subject", "message_id", "in_reply_to"):
        setattr(mail, f, _clean_text(getattr(mail, f)))
    mail.unread = [_clean_text(x) for x in mail.unread]
    mail.notes = [_clean_text(x) for x in mail.notes]
    if not mail.fingerprint:
        mail.fingerprint = hashlib.sha256("\n".join(texts).encode()).hexdigest()
    return mail


def _pasted_headers(body: str) -> tuple[str, dict[str, str]]:
    names = {"da": "da", "from": "da", "oggetto": "oggetto", "subject": "oggetto", "data": "data", "date": "data", "inviato": "data", "a": "a", "to": "a",
             "cc": "cc", "message-id": "message-id", "in-reply-to": "in-reply-to"}  # fmt: skip
    top: dict[str, str] = {}
    lines = body.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines) and (m := re.match(r"^([A-Za-z-]{1,12})\s*:\s*(.*)$", lines[i])) and m[1].lower() in names:
        top[names[m[1].lower()]] = m[2].strip()
        i += 1
    if "da" not in top and "oggetto" not in top:
        return body, {}
    while i < len(lines) and not lines[i].strip():
        i += 1
    return "\n".join(lines[i:]), top


def _address(text: str) -> tuple[str, str]:
    pairs = getaddresses([text[:300]])
    for name, addr in pairs:
        if re.fullmatch(r"[^@\s<>]{1,64}@[A-Za-z0-9.-]{1,190}", addr):
            return addr.lower(), re.sub(r"[\r\n<>]", "", name)[:80]
    return "", ""


def _date(text: str) -> str:
    try:
        return parsedate_to_datetime(text).date().isoformat()
    except (ValueError, TypeError, IndexError, OverflowError):
        pass
    if m := re.match(r"^(\d{4})-(\d\d)-(\d\d)", text):
        try:
            return datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=UTC).date().isoformat()
        except ValueError:
            return ""
    if m := re.match(r"^(\d{1,2})[/.](\d{1,2})[/.](\d{4})", text):
        try:
            return datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=UTC).date().isoformat()
        except ValueError:
            return ""
    return ""


def _bytes(part: EmailMessage) -> bytes:
    try:
        payload = part.get_payload(decode=True)
    except (LookupError, ValueError, KeyError, AssertionError, TypeError):
        payload = None
    return payload if isinstance(payload, bytes) else str(part.get_payload() or "").encode("utf-8", "replace")


def _decode(data: bytes, charset: str) -> str:
    """What the part declares if it fits, else what Italian programs write: UTF-8, UTF-16 with its mark, Windows-1252."""
    for mark, name in ((b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"), (b"\xef\xbb\xbf", "utf-8-sig")):
        if data.startswith(mark):
            return data.decode(name, "replace")
    for name in dict.fromkeys([charset or "utf-8", "utf-8", "cp1252"]):
        try:
            return data.decode(name)
        except (LookupError, UnicodeDecodeError, ValueError):
            continue
    return data.decode("latin-1")


def _part_text(part: EmailMessage) -> str:
    return _decode(_bytes(part), str(part.get_content_charset() or ""))


def _visible(html: str, mail: Mail) -> str:
    dropped: list[str] = []
    bare = re.sub(
        r"<style\b[^>]{0,200}>.*?</style\s*>|<!--.*?-->", lambda m: m[0] if len(m[0]) < 40_000 else " ", html, flags=re.I | re.S
    )
    if len(bare) > MAX_CHARS * 6:
        bare, mail.truncated = bare[: MAX_CHARS * 6], True
    text = html_to_text(bare, dropped)
    shown = " / ".join(d for d in dropped if re.search(r"\w", d))
    if shown:
        mail.notes.append(f"testo nascosto, barrato o di visibilità incerta: {shown}")
    if odd := _odd_format(html[: MAX_CHARS * 6]):
        mail.notes.append(
            f"formattazione che può nascondere testo, confrontare con il messaggio originale: {', '.join(odd[:20])}"
        )
    return text


def _parts(msg: EmailMessage, depth: int = 0) -> list[EmailMessage]:
    """Leaves of the message; an attached message is one leaf, not a part of today's text."""
    if msg.get_content_maintype() == "message" or not msg.is_multipart() or depth > 40:
        return [msg]
    return [leaf for p in msg.iter_parts() if isinstance(p, EmailMessage) for leaf in _parts(p, depth + 1)]


def _read_message(msg: EmailMessage, mail: Mail, attachments: list[tuple[str, list[str], str]]) -> str:
    def header(m: EmailMessage, name: str) -> str:
        try:
            return str(m.get(name, "") or "")
        except (ValueError, IndexError, TypeError, AttributeError):  # a hostile header must not stop the reading
            return ""

    mail.sender, mail.sender_name = _address(header(msg, "From"))
    mail.subject = re.sub(r"\s+", " ", header(msg, "Subject"))[:300]
    mail.message_id = header(msg, "Message-ID").strip()[:200]
    mail.in_reply_to = header(msg, "In-Reply-To").strip()[:200]
    mail.date = _date(header(msg, "Date"))
    plain, html = [], []
    seen = hashlib.sha256()
    leaves = _parts(msg)
    if len(leaves) > MAX_PARTS:
        mail.truncated = True
    for part in leaves[:MAX_PARTS]:
        ctype, name = part.get_content_type(), re.sub(r"[\r\n]", "", part.get_filename() or "")[:80]
        if ctype.startswith("message/"):
            inner = part.get_payload()
            inner = inner[0] if isinstance(inner, list) and inner else None
            if isinstance(inner, EmailMessage):
                old = Mail()
                text = _read_message(inner, old, [])
                seen.update(text.encode("utf-8", "replace"))
                if len(text) > MAX_CHARS:
                    text, mail.truncated = text[:MAX_CHARS], True
                attachments.append((name or f"messaggio: {old.subject[:60]}", text.splitlines(), FORWARDED))
                mail.unread += old.unread
                mail.notes += old.notes
            else:
                mail.unread.append(name or ctype)
            continue
        seen.update(f"{ctype}|{name}|".encode("utf-8", "replace") + _bytes(part))
        if part.get_content_disposition() == "attachment" or name or not ctype.startswith("text/"):
            if ctype in ("text/csv", "text/plain") or name.lower().endswith((".csv", ".txt")):
                text = _part_text(part)
                if len(text) > MAX_CHARS:
                    text, mail.truncated = text[:MAX_CHARS], True
                rows = _csv_lines(text) if name.lower().endswith(".csv") or ctype == "text/csv" else text.splitlines()
                attachments.append((name or "testo", rows, ATTACHMENT))
            elif not (ctype.startswith("image/") and part.get("Content-ID") and len(_bytes(part)) < 60_000):
                mail.unread.append(name or ctype)  # a small inline image is a logo; anything else is told
        elif ctype == "text/plain":
            plain.append(_part_text(part))
        elif ctype == "text/html":
            html.append(_part_text(part))
        else:
            mail.unread.append(ctype)
    mail.fingerprint = seen.hexdigest()
    plain_text = "\n".join(plain)
    html_text = _visible("\n".join(html), mail) if html else ""

    def products(text: str) -> int:
        return sum(1 for x in text.split("\n")[:MAX_LINES] if names_product(x))

    in_plain, in_html = products(plain_text), products(html_text)
    if plain and html and norm(plain_text[:2000]):
        a, b = (
            Counter(re.findall(r"[a-z0-9]+(?:[.,/]\d+)*", re.sub(r"https?://\S+", " ", norm(t[: MAX_CHARS * 6]))))
            for t in (plain_text, html_text)
        )
        if a != b and (in_plain or in_html):
            only = [f"solo testo: {' '.join((a - b).elements())}"] if a - b else []
            only += [f"solo HTML: {' '.join((b - a).elements())}"] if b - a else []
            mail.notes.append(f"la versione HTML e quella di solo testo non dicono la stessa cosa ({'; '.join(only)})")
        elif re.findall(r"[a-z0-9]+", norm(plain_text[: MAX_CHARS * 6])) != re.findall(
            r"[a-z0-9]+", norm(html_text[: MAX_CHARS * 6])
        ) and (in_plain or in_html):
            mail.notes.append("la versione HTML e quella di solo testo hanno le stesse parole in un altro ordine")
    # a stub ("il messaggio contiene testo in formato HTML") must not win over the table it announces
    use_plain = bool(norm(plain_text[:2000])) and (not html_text or in_plain >= in_html)
    return plain_text if use_plain else html_text
