# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Synthetic catalogue and customers of a fictional Italian industrial supplier. Deterministic: same seed, same file.

Standards (DIN, ISO, UNI) and dimensions are the public ones a real catalogue uses; codes, prices, stock, weights
and customers are invented. No manufacturer name appears anywhere.
"""
# fmt: off

from __future__ import annotations

import json
import math
import random
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

SEED = 20261124
GROUPS = {
    "viteria": ("vite_te", "vite_tcei", "vite_tspei", "vite_bombata", "dado", "dado_auto", "rondella", "rondella_larga", "grower",
                "barra", "tassello", "golfare", "autoperforante", "rivetto", "seeger_albero", "seeger_foro", "spina", "linguetta"),
    "trasmissioni": ("cuscinetto", "supporto", "paraolio", "oring", "cinghia", "catena", "giunto_catena"),
    "fluidi": ("raccordo", "raccordo_ott", "tubo_pneu", "tubo_idr", "valvola_sfera", "fascetta_inox"),
    "utensili": ("punta", "punta_muro", "maschio", "disco_taglio", "disco_lamellare", "carta", "chiave_brugola", "chiave_comb", "bussola"),
    "dpi": ("guanti", "scarpe", "occhiali", "mascherina", "cuffia", "casco"),
    "elettrico": ("cavo", "cordina", "interruttore", "pressacavo", "fascetta", "nastro"),
    "chimica": ("grasso", "olio", "spray", "frenafiletti"),
}
GROUP_OF = {f: g for g, fs in GROUPS.items() for f in fs}


def _n(x: float) -> str:
    """Italian decimal comma, no trailing zeros: 2.5 -> '2,5'."""
    return f"{x:g}".replace(".", ",")


def eval_inch(text: str) -> float:
    num, _, den = text.partition("/")
    return int(num) / int(den or 1)


class _Builder:
    def __init__(self) -> None:
        self.rng = random.Random(SEED)
        self.items: list[dict[str, Any]] = []
        self.seq: dict[str, int] = {}

    def add(self, family: str, sku: str, desc: str, attrs: dict[str, Any], price: float, *, unit: str = "PZ", pack: int = 1,
            per: int = 1, kg: float = 0.0, min_qty: int = 0, volatile: bool = False) -> None:
        rng = self.rng
        self.seq[family] = self.seq.get(family, 0) + 1
        list_price = max(Decimal(str(price)).quantize(Decimal("0.01"), ROUND_HALF_UP), Decimal("0.01"))
        cost = (list_price * Decimal(str(round(rng.uniform(0.36, 0.5), 3)))).quantize(Decimal("0.0001"), ROUND_HALF_UP)
        tiers: list[list[Any]] = []
        if unit == "PZ" and pack >= 50:
            tiers = [[pack * 5, "5"], [pack * 10, "8"], [pack * 25, "12"]]
        elif unit == "PZ" and price < 25:
            tiers = [[10, "3"], [50, "6"]]
        elif unit == "M":
            tiers = [[200, "4"], [500, "7"]]
        stock = 0 if rng.random() < 0.12 else rng.randint(1, 40) * max(pack, 5 if price < 50 else 1)
        self.items.append({
            "sku": sku,
            "mfr_code": f"{rng.randint(100, 999)}.{rng.randint(10, 99)}{self.seq[family]:03d}",
            "family": family,
            "group": GROUP_OF[family],
            "desc": desc,
            "attrs": attrs,
            "unit": unit,
            "pack": pack,
            "min_qty": min_qty or pack,
            "price": str(list_price),
            "price_per": per,
            "cost": str(cost),
            "tiers": tiers,
            "weight_kg": str(Decimal(str(kg)).quantize(Decimal("0.0001"), ROUND_HALF_UP)),
            "stock": stock,
            "lead_days": rng.choice([5, 7, 10, 15]),
            "volatile": volatile,
            "status": "attivo",
            "replaced_by": None,
        })


FINISH = {
    "8Z": ("8.8", "zincato", "cl. 8.8 zincata", 1.0),
    "10B": ("10.9", "brunito", "cl. 10.9 brunita", 1.45),
    "12B": ("12.9", "brunito", "cl. 12.9 brunita", 1.5),
    "A2": ("", "inox A2", "inox A2", 2.6),
    "A4": ("", "inox A4", "inox A4", 3.7),
}


def _screws(b: _Builder) -> None:
    spec: list[tuple[str, str, str, str, dict[int, list[int]], list[str]]] = [
        ("vite_te", "VTE", "Vite testa esagonale interamente filettata", "933",
         {6: [12, 16, 20, 25, 30, 40, 50, 60], 8: [16, 20, 25, 30, 35, 40, 50, 60, 80], 10: [20, 25, 30, 40, 50, 60, 80, 100],
          12: [25, 30, 40, 50, 60, 80, 100], 16: [40, 50, 60, 80, 100, 120], 20: [50, 60, 80, 100]}, ["8Z", "A2", "10B"]),
        ("vite_tcei", "VTC", "Vite testa cilindrica esagono incassato", "912",
         {4: [10, 12, 16, 20, 25, 30], 5: [10, 16, 20, 25, 30, 40], 6: [12, 16, 20, 25, 30, 40, 50, 60],
          8: [16, 20, 25, 30, 35, 40, 50, 60], 10: [20, 25, 30, 40, 50, 60, 80], 12: [30, 40, 50, 60, 80]}, ["8Z", "12B", "A2"]),
        ("vite_tspei", "VTS", "Vite testa svasata piana esagono incassato", "7991",
         {5: [10, 16, 20, 25, 30], 6: [12, 16, 20, 25, 30, 40], 8: [16, 20, 25, 30, 40], 10: [20, 25, 30, 40, 50]}, ["10B", "A2"]),
        ("vite_bombata", "VTB", "Vite testa bombata esagono incassato", "7380",
         {4: [8, 10, 12, 16, 20], 5: [10, 12, 16, 20, 25], 6: [10, 12, 16, 20, 25, 30], 8: [16, 20, 25, 30]}, ["10B", "A2"]),
    ]
    for family, pre, name, din, sizes, finishes in spec:
        for d, lengths in sizes.items():
            for length in lengths:
                for fin in finishes:
                    cls, mat, label, k = FINISH[fin]
                    mass = math.pi / 4 * (d / 10) ** 2 * (length / 10 + 1.6 * d / 10) * 7.85 / 1000
                    price = (2.2 + mass * 1000 * 0.62) * k * 1.6
                    pack = 200 if d <= 6 else 100 if d <= 10 else 50 if d <= 12 else 25
                    norm = "ISO 7380" if din == "7380" else f"DIN {din}"
                    attrs: dict[str, Any] = {"thread": f"M{d}", "length": length, "norm": din, "mat": mat}
                    if cls:
                        attrs["cls"] = cls
                    b.add(family, f"{pre}-{d:02d}{length:03d}-{fin}", f"{name} {norm} M{d}x{length} {label}", attrs, price, pack=pack, per=100, kg=mass)
    for d, lengths in {8: [40, 50, 60, 80], 10: [50, 60, 80, 100], 12: [60, 80, 100], 16: [60, 80, 100, 120], 20: [80, 100]}.items():
        for length in lengths:
            for fin in ("8Z", "A2"):
                cls, mat, label, k = FINISH[fin]
                mass = math.pi / 4 * (d / 10) ** 2 * (length / 10 + 1.6 * d / 10) * 7.85 / 1000
                attrs = {"thread": f"M{d}", "length": length, "norm": "931", "mat": mat}
                if cls:
                    attrs["cls"] = cls
                b.add("vite_te", f"VTP-{d:02d}{length:03d}-{fin}", f"Vite testa esagonale parzialmente filettata DIN 931 M{d}x{length} {label}", attrs,
                      (2.4 + mass * 1000 * 0.6) * k * 1.6, pack=100 if d <= 10 else 50 if d <= 12 else 25, per=100, kg=mass)
    for dd, lengths in ((4.2, [13, 16, 19, 25]), (4.8, [16, 19, 25]), (5.5, [25, 32, 38])):
        for length in lengths:
            for fin in ("8Z", "A2"):
                mat = FINISH[fin][1]
                b.add("autoperforante", f"AUT-{int(dd * 10)}{length:03d}-{'Z' if fin == '8Z' else fin}",
                      f"Vite autoperforante testa esagonale flangiata DIN 7504 K {_n(dd)}x{length} {'zincata' if fin == '8Z' else mat}",
                      {"dims": f"{dd:g}x{length}", "norm": "7504", "mat": mat}, (1.8 + dd * length * 0.02) * FINISH[fin][3], pack=200, per=100, kg=0.00002 * dd * length)
    for dr, length in ((3.2, 8), (3.2, 10), (4, 8), (4, 10), (4, 12), (4.8, 10), (4.8, 12), (4.8, 16)):
        b.add("rivetto", f"RIV-{int(dr * 10)}{length:03d}", f"Rivetto a strappo alluminio/acciaio {_n(dr)}x{length}", {"dims": f"{dr:g}x{length}", "mat": "alluminio"},
              0.9 + dr * length * 0.05, pack=500, per=100, kg=0.00003 * dr * length)
    nuts: list[tuple[str, str, str, str, list[int], list[str], float]] = [
        ("dado", "DAD", "Dado esagonale", "934", [4, 5, 6, 8, 10, 12, 16, 20], ["8Z", "A2", "A4"], 0.8),
        ("dado_auto", "DAU", "Dado autobloccante", "985", [4, 5, 6, 8, 10, 12, 16], ["8Z", "A2"], 1.2),
        ("rondella", "RON", "Rondella piana", "125", [4, 5, 6, 8, 10, 12, 16, 20], ["8Z", "A2"], 0.35),
        ("rondella_larga", "ROL", "Rondella piana fascia larga", "9021", [5, 6, 8, 10, 12, 16], ["8Z", "A2"], 0.6),
        ("grower", "GRW", "Rondella elastica spaccata grower", "127", [5, 6, 8, 10, 12, 16], ["8Z", "A2"], 0.4),
    ]
    for family, pre, name, din, ds, finishes, f in nuts:
        is_nut = family in ("dado", "dado_auto")
        for d in ds:
            for fin in finishes:
                _, mat, _, k = FINISH[fin]
                label = mat if mat != "zincato" else ("zincato" if is_nut else "zincata")
                cls = "8" if is_nut and mat == "zincato" else ""
                attrs = {"thread": f"M{d}", "norm": din, "mat": mat}
                if cls:
                    attrs["cls"] = cls
                b.add(family, f"{pre}-{d:02d}-{fin.replace('8Z', 'Z')}", f"{name} DIN {din} M{d} {'cl. 8 ' if cls else ''}{label}", attrs,
                      (0.9 + d**2 * 0.055 * f) * k, pack=200 if d <= 10 else 100, per=100, kg=f * 0.0000135 * d**3)
    for d in (5, 6, 8, 10, 12, 16, 20):
        for fin in ("8Z", "A2"):
            _, mat, _, k = FINISH[fin]
            b.add("barra", f"BAR-{d:02d}1-{fin.replace('8Z', 'Z')}", f"Barra filettata DIN 975 M{d} da 1 metro {'zincata' if mat == 'zincato' else mat}",
                  {"thread": f"M{d}", "length": 1000, "norm": "975", "mat": mat}, (0.5 + d**2 * 0.022) * k, kg=0.005 * d**2)
    for d, length in ((5, 25), (6, 30), (8, 40), (10, 50), (12, 60)):
        b.add("tassello", f"TAS-{d:02d}{length:03d}", f"Tassello in nylon {d}x{length}", {"diam": d, "length": length, "mat": "nylon"},
              0.02 * d + 0.05, pack=100, kg=0.0002 * d)
    for d in (8, 10, 12, 16, 20):
        for kind, din, tag in (("maschio", "580", "M"), ("femmina", "582", "F")):
            b.add("golfare", f"GOL-{tag}{d:02d}", f"Golfare {kind} DIN {din} M{d} zincato", {"thread": f"M{d}", "norm": din, "kind": kind, "mat": "zincato"},
                  0.4 + 0.016 * d**2, kg=0.0006 * d**2)
    for d in (10, 12, 15, 16, 17, 18, 20, 22, 25, 28, 30, 32, 35, 40, 45, 50, 55, 60):
        for family, din, pre, where in (("seeger_albero", "471", "SEA", "albero"), ("seeger_foro", "472", "SEF", "foro")):
            b.add(family, f"{pre}-{d:03d}", f"Anello elastico seeger per {where} DIN {din} Ø{d}", {"diam": d, "norm": din}, 2 + d * 0.28, pack=50, per=100, kg=0.00004 * d)
    for d in (4, 5, 6, 8, 10):
        for length in (16, 20, 24, 30, 40):
            b.add("spina", f"SPI-{d:02d}{length:03d}", f"Spina cilindrica temprata DIN 6325 {d}x{length}", {"diam": d, "length": length, "norm": "6325"},
                  8 + d * length * 0.11, pack=50, per=100, kg=0.0000062 * d * d * length)
    for w, h, length in ((4, 4, 16), (5, 5, 20), (5, 5, 25), (6, 6, 20), (6, 6, 30), (8, 7, 30), (8, 7, 40), (10, 8, 40), (10, 8, 50),
                         (12, 8, 50), (14, 9, 60), (16, 10, 70)):
        b.add("linguetta", f"LIN-{w:02d}{h:02d}{length:03d}", f"Linguetta DIN 6885 A {w}x{h}x{length}", {"dims": f"{w}x{h}x{length}", "norm": "6885"},
              0.15 + w * h * length * 0.00028, pack=10, kg=w * h * length * 7.85e-6)


def _drives(b: _Builder) -> None:
    for series, rng in (("60", range(11)), ("62", range(13)), ("63", range(11))):
        for i in rng:
            code = f"{series}{i:02d}"
            base = 2.4 + (i + 1) * {"60": 0.5, "62": 0.72, "63": 1.1}[series]
            for seal, label, k in (("2RS", "2RS schermi in gomma", 1.15), ("ZZ", "ZZ schermi in lamiera", 1.05), ("", "aperto", 1.0)):
                b.add("cuscinetto", f"CUS-{code}-{seal or 'OP'}", f"Cuscinetto radiale a sfere {code}{'-' + seal if seal else ''} {label.removeprefix(seal).strip()}",
                      {"bearing": code, "seal": seal or "aperto", "play": "CN"}, base * k, kg=0.02 + 0.03 * i)
            if series != "60" or i < 6:
                b.add("cuscinetto", f"CUS-{code}-2RSC3", f"Cuscinetto radiale a sfere {code}-2RS C3 gioco maggiorato",
                      {"bearing": code, "seal": "2RS", "play": "C3"}, base * 1.28, kg=0.02 + 0.03 * i)
    for i, d in enumerate((20, 25, 30, 35, 40, 45, 50)):
        for kind, label in (("UCP", "ritto"), ("UCF", "flangiato quadro")):
            b.add("supporto", f"SUP-{kind}{204 + i}", f"Supporto {label} in ghisa {kind} {204 + i} albero Ø{d}", {"bearing": f"{kind}{204 + i}", "diam": d},
                  7.5 + i * 2.6, kg=0.6 + i * 0.4)
    seals = [(12, 22, 7), (15, 26, 7), (15, 30, 7), (17, 30, 7), (20, 30, 7), (20, 35, 7), (20, 40, 7), (22, 35, 7), (25, 35, 7), (25, 40, 7), (25, 47, 7),
             (25, 52, 7), (28, 40, 7), (30, 40, 7), (30, 47, 7), (30, 52, 7), (30, 62, 7), (32, 47, 8), (35, 47, 7), (35, 50, 8), (35, 52, 8), (35, 62, 8),
             (40, 52, 7), (40, 55, 8), (40, 62, 8), (40, 80, 10), (45, 62, 8), (45, 65, 8), (50, 65, 8), (50, 72, 8), (55, 72, 8), (60, 80, 8)]
    for s in seals:
        for mat, k in (("NBR", 1.0), ("FKM", 3.4)):
            dims = "x".join(map(str, s))
            b.add("paraolio", f"PAR-{''.join(f'{x:02d}' for x in s)}-{mat[0]}", f"Paraolio {dims} {mat} doppio labbro", {"dims": dims, "mat": mat},
                  (0.7 + s[1] * 0.032) * k, kg=0.0006 * s[1])
    for cord in (1.78, 2.0, 2.62, 3.0, 3.53):
        for inner in (6, 8, 10, 12, 15, 18, 20, 25, 30, 40):
            for mat, k in (("NBR", 1.0), ("FKM", 4.2)):
                b.add("oring", f"ORI-{inner:03d}{int(cord * 100):03d}-{mat[0]}", f"O-ring {inner}x{_n(cord)} {mat} {'70' if mat == 'NBR' else '75'} Sh",
                      {"dims": f"{inner}x{cord:g}", "mat": mat}, (0.05 + inner * cord * 0.0024) * k, pack=10, kg=0.00001 * inner)
    for prof, lengths in (("A", (25, 28, 30, 32, 35, 38, 40, 42, 45, 48, 50, 55, 60, 68)), ("B", (32, 38, 42, 46, 50, 55, 60, 68, 75, 85, 95)),
                          ("SPZ", (637, 737, 787, 850, 900, 1000, 1120, 1250, 1400)), ("SPA", (800, 900, 1000, 1120, 1250, 1400, 1600, 1800))):
        for length in lengths:
            b.add("cinghia", f"CIN-{prof}{length}", f"Cinghia trapezoidale {prof} {length}" + (" pollici" if prof in "AB" else " mm"),
                  {"profile": prof, "length": length}, 2.2 + length * (0.11 if prof in "AB" else 0.0062), kg=0.1)
    for code, pitch in (("06B", "3/8"), ("08B", "1/2"), ("10B", "5/8"), ("12B", "3/4"), ("16B", "1")):
        for rows, label in ((1, "semplice"), (2, "doppia")):
            k = int(code[:2]) * 1.6 * (1.9 if rows == 2 else 1)
            b.add("catena", f"CAT-{code}{rows}", f'Catena a rulli {code}-{rows} {label} passo {pitch}"', {"chain": f"{code}-{rows}"}, k, unit="M", kg=0.06 * int(code[:2]))
            b.add("giunto_catena", f"GIU-{code}{rows}", f"Giunto di catena {code}-{rows} {label}", {"chain": f"{code}-{rows}"}, k * 0.06 + 0.4, kg=0.02)


def _fluids(b: _Builder) -> None:
    for kind, tag, label in (("diritto", "D", "diritto maschio"), ("gomito", "G", "a gomito maschio orientabile")):
        for t, gs in ((4, ("M5", "1/8")), (6, ("M5", "1/8", "1/4")), (8, ("1/8", "1/4", "3/8")), (10, ("1/4", "3/8", "1/2")), (12, ("3/8", "1/2"))):
            for g in gs:
                th = g if g.startswith("M") else f'G{g}"'
                b.add("raccordo", f"RAC-{tag}{t:02d}-{g.replace('/', '')}", f"Raccordo rapido {label} tubo Ø{t} filetto {th}", {"kind": kind, "tube": t, "gas": g},
                      0.7 + t * 0.11 + (0.5 if kind == "gomito" else 0), pack=10, kg=0.01 + t * 0.001)
    for inch in ("1/8", "1/4", "3/8", "1/2", "3/4", "1"):
        for kind, tag, label in (("nipplo", "N", "Nipplo cilindrico ottone MM"), ("manicotto", "M", "Manicotto ottone FF"),
                                 ("gomito", "G", "Gomito ottone MF"), ("tappo", "T", "Tappo maschio ottone")):
            b.add("raccordo_ott", f"ROT-{tag}{inch.replace('/', '')}", f'{label} {inch}"', {"kind": kind, "gas": inch, "mat": "ottone"},
                  0.6 + eval_inch(inch) * 3.1, pack=10, kg=0.02 + eval_inch(inch) * 0.1)
    for t in (4, 6, 8, 10, 12):
        for kind, tag, label in (("intermedio", "I", "intermedio diritto"), ("t", "T", "intermedio a T"), ("y", "Y", "intermedio a Y")):
            b.add("raccordo", f"RAC-{tag}{t:02d}", f"Raccordo rapido {label} tubo Ø{t}", {"kind": kind, "tube": t}, 0.8 + t * 0.13, pack=10, kg=0.01 + t * 0.001)
    for mat, tag, label, k in (("PU", "U", "poliuretano", 1.0), ("PA12", "A", "poliammide PA12", 1.25)):
        for de, di in ((4, 2.5), (6, 4), (8, 5.5), (10, 7), (12, 8)):
            for col in ("nero", "blu", "trasparente", "rosso"):
                b.add("tubo_pneu", f"TUB-{tag}{de:02d}-{col[0].upper()}", f"Tubo in {label} Ø{de}x{_n(di)} {col}", {"tube": de, "mat": mat, "color": col},
                      (0.22 + de * 0.055) * k, unit="M", pack=25, kg=0.004 * de)
    for typ, k in (("1SN", 1.0), ("2SN", 1.5)):
        for dn, inch in ((6, "1/4"), (8, "5/16"), (10, "3/8"), (12, "1/2"), (16, "5/8"), (19, "3/4"), (25, "1")):
            b.add("tubo_idr", f"TID-{typ[0]}{dn:02d}", f'Tubo idraulico {typ} DN{dn} {inch}"', {"hose": typ, "dn": dn}, (1.9 + dn * 0.17) * k, unit="M", kg=0.02 * dn)
    for inch, dn in (("1/4", 8), ("3/8", 10), ("1/2", 15), ("3/4", 20), ("1", 25), ("1 1/4", 32), ("1 1/2", 40), ("2", 50)):
        for mat, tag, k in (("ottone", "O", 1.0), ("inox 316", "X", 2.9)):
            for conn in ("FF", "MF"):
                b.add("valvola_sfera", f"VAL-{tag}{dn:02d}-{conn}", f'Valvola a sfera {mat} {inch}" {conn} passaggio totale DN{dn}',
                      {"gas": inch, "mat": mat, "conn": conn, "dn": dn}, (3.2 + dn * 0.42) * k, kg=0.02 * dn)
    for lo, hi in ((8, 12), (10, 16), (12, 20), (16, 25), (20, 32), (25, 40), (32, 50), (40, 60), (50, 70), (60, 80)):
        for mat in ("W2", "W4"):
            b.add("fascetta_inox", f"FAI-{lo:02d}{hi:02d}-{mat}", f"Fascetta stringitubo a vite {lo}-{hi} mm {mat}", {"range": f"{lo}-{hi}", "mat": mat},
                  (0.25 + hi * 0.008) * (1.7 if mat == "W4" else 1), pack=10, kg=0.02)


def _tools(b: _Builder) -> None:
    for mat, tag, label, k in (("HSS", "H", "HSS rettificata", 1.0), ("HSS-Co", "C", "HSS-Co 5% cobalto", 2.1)):
        for half in range(2, 27):
            d = half / 2
            b.add("punta", f"PUN-{tag}{int(d * 10):03d}", f"Punta elicoidale DIN 338 Ø{_n(d)} {label}", {"diam": d, "mat": mat, "norm": "338"},
                  (0.5 + d**1.5 * 0.085) * k, pack=10 if d <= 5 else 5, kg=0.0009 * d * d)
    for dm in (5, 6, 8, 10, 12, 14):
        b.add("punta_muro", f"PUM-{dm:02d}", f"Punta per muro attacco SDS-plus Ø{dm}x160 widia", {"diam": dm, "mat": "widia"}, 1.6 + dm * 0.22, kg=0.06)
    for d, p in ((3, 0.5), (4, 0.7), (5, 0.8), (6, 1.0), (8, 1.25), (10, 1.5), (12, 1.75), (14, 2.0), (16, 2.0)):
        for kind, label in (("passante", "imbocco corretto fori passanti"), ("cieco", "elica 35° fori ciechi")):
            b.add("maschio", f"MAS-{d:02d}{kind[0].upper()}", f"Maschio a macchina HSS-E M{d}x{_n(p)} {label}", {"thread": f"M{d}", "kind": kind}, 5.4 + d * 0.95, kg=0.03)
    for d in (115, 125, 180, 230):
        for th in (1.0, 1.6, 2.5):
            if d >= 180 and th == 1.0:
                continue
            for use in ("acciaio", "inox"):
                b.add("disco_taglio", f"DIT-{d}{int(th * 10):02d}-{use[0].upper()}", f"Disco da taglio Ø{d}x{_n(th)} per {use}", {"disc": d, "thick": th, "use": use},
                      (0.7 + d * 0.006) * (1.15 if use == "inox" else 1), pack=25, kg=0.0009 * d)
    for d in (115, 125):
        for g in (40, 60, 80, 120):
            for use in ("acciaio", "inox"):
                b.add("disco_lamellare", f"DIL-{d}{g:03d}-{use[0].upper()}", f"Disco lamellare Ø{d} grana {g} per {use}", {"disc": d, "grit": g, "use": use},
                      1.9 + d * 0.006 + (0.5 if use == "inox" else 0), pack=10, kg=0.09)
    for g in (60, 80, 100, 120, 150, 180, 240, 320, 400):
        b.add("carta", f"CAR-{g:03d}", f"Foglio carta abrasiva 230x280 grana {g}", {"grit": g}, 0.42, pack=50, kg=0.02)
    for size in (1.5, 2, 2.5, 3, 4, 5, 6, 8, 10, 12, 14):
        b.add("chiave_brugola", f"CHB-{int(size * 10):03d}", f"Chiave a brugola esagonale mm {_n(size)}", {"diam": size}, 0.35 + size * 0.16, kg=0.004 * size)
    for s in (6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 24, 27, 30, 32):
        b.add("chiave_comb", f"CHC-{s:02d}", f"Chiave combinata poligonale forchetta mm {s}", {"diam": s}, 2.1 + s * 0.31, kg=0.012 * s)
    for s in (10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 24, 27, 30, 32):
        b.add("bussola", f"BUS-{s:02d}", f'Bussola esagonale attacco 1/2" mm {s}', {"diam": s}, 2.4 + s * 0.12, kg=0.009 * s)


def _ppe(b: _Builder) -> None:
    for kind, tag, label, p in (("nitrile", "N", "Guanti rivestiti in nitrile", 1.35), ("antitaglio", "T", "Guanti antitaglio livello C", 5.4),
                                ("fiore", "F", "Guanti in pelle fiore bovino", 3.1)):
        for s in (7, 8, 9, 10, 11):
            b.add("guanti", f"GUA-{tag}{s:02d}", f"{label} taglia {s}", {"kind": kind, "size": s}, p, unit="PA", pack=12, kg=0.06)
    for cl in ("S3", "S1P"):
        for s in range(38, 48):
            b.add("scarpe", f"SCA-{cl}{s}", f"Scarpa antinfortunistica bassa {cl} taglia {s}", {"kind": cl, "size": s}, 38 if cl == "S3" else 31, unit="PA", kg=1.2)
    for kind, tag, p in (("trasparenti", "T", 2.6), ("fumé", "F", 3.0), ("a mascherina", "M", 5.8)):
        b.add("occhiali", f"OCC-{tag}", f"Occhiali di protezione {kind}", {"kind": kind}, p, pack=10, kg=0.05)
    for cl in ("FFP2", "FFP3"):
        for valve in (True, False):
            b.add("mascherina", f"MSK-{cl[-1]}{'V' if valve else 'N'}", f"Mascherina {cl} {'con valvola' if valve else 'senza valvola'}",
                  {"kind": cl, "valve": "con" if valve else "senza"}, 0.8 + (0.9 if cl == "FFP3" else 0) + (0.3 if valve else 0), pack=20, kg=0.015)
    for kind, p in (("SNR 27", 7.2), ("SNR 33", 13.5)):
        b.add("cuffia", f"CUF-{kind[-2:]}", f"Cuffia antirumore {kind} dB", {"kind": kind}, p, kg=0.25)
    for col in ("bianco", "giallo", "blu", "rosso"):
        b.add("casco", f"CAS-{col[:2].upper()}", f"Casco di protezione con cremagliera {col}", {"color": col}, 8.4, kg=0.36)


def _electric(b: _Builder) -> None:
    for cores in ("2x", "3G", "4G", "5G"):
        for s in (1.5, 2.5, 4.0, 6.0, 10.0):
            n = int(cores[0])
            b.add("cavo", f"CAV-{cores[0]}{'G' if 'G' in cores else 'X'}{int(s * 10):03d}", f"Cavo FG16OR16 0,6/1 kV {cores}{_n(s)} mm²",
                  {"cores": cores, "section": s, "kind": "FG16OR16"}, 0.35 + n * s * 0.235, unit="M", kg=0.02 * n * s, min_qty=10, volatile=True)
    for s in (1.5, 2.5, 4.0, 6.0, 10.0, 16.0):
        for col in ("nero", "blu", "marrone", "grigio", "giallo-verde"):
            b.add("cordina", f"COR-{int(s * 10):03d}-{'GV' if '-' in col else col[:2].upper()}", f"Cordina unipolare FS17 450/750 V {_n(s)} mm² {col}",
                  {"section": s, "color": col, "kind": "FS17"}, 0.12 + s * 0.2, unit="M", pack=100, kg=0.011 * s, volatile=True)
    for poles in ("1P+N", "2P", "3P", "4P"):
        for amp in (6, 10, 16, 20, 25, 32):
            for curve in ("C", "D"):
                if curve == "D" and poles in ("1P+N", "2P"):
                    continue
                b.add("interruttore", f"INT-{poles.replace('+', '')}{curve}{amp:02d}", f"Interruttore magnetotermico {poles} {curve}{amp} 6 kA",
                      {"poles": poles, "curve": f"{curve}{amp}"}, {"1P+N": 9.2, "2P": 12.0, "3P": 24.5, "4P": 31.0}[poles] + amp * 0.12 + (6 if curve == "D" else 0), kg=0.2)
    for d in (12, 16, 20, 25, 32, 40):
        for mat, k in (("nylon", 1.0), ("ottone", 3.2)):
            b.add("pressacavo", f"PRE-{d:02d}-{mat[0].upper()}", f"Pressacavo M{d} IP68 in {mat}", {"thread": f"M{d}", "mat": mat}, (0.2 + d * 0.028) * k, pack=10, kg=0.002 * d)
    for w, length in ((2.5, 100), (2.5, 200), (3.6, 150), (3.6, 200), (3.6, 300), (4.8, 200), (4.8, 300), (4.8, 370), (7.8, 370)):
        for col in ("nero", "naturale"):
            b.add("fascetta", f"FAS-{int(w * 10)}{length:03d}-{'B' if col == 'nero' else 'N'}", f"Fascetta in nylon {_n(w)}x{length} {col}",
                  {"dims": f"{w:g}x{length}", "color": col, "mat": "nylon"}, 0.4 + w * length * 0.0042, pack=100, per=100, kg=0.0000015 * w * length)
    for col in ("nero", "blu", "rosso", "bianco", "grigio", "giallo-verde"):
        b.add("nastro", f"NAS-{'GV' if '-' in col else col[:2].upper()}", f"Nastro isolante PVC 19 mm x 25 m {col}", {"color": col, "kind": "isolante"}, 0.85, pack=10, kg=0.08)
    b.add("nastro", "NAS-PTFE", "Nastro PTFE per filetti 12 mm x 12 m", {"kind": "ptfe"}, 0.38, pack=10, kg=0.01)
    b.add("nastro", "NAS-TEL", "Nastro telato 50 mm x 25 m argento", {"kind": "telato"}, 4.6, kg=0.4)


def _chem(b: _Builder) -> None:
    for size, label, kg, p in (("400g", "cartuccia 400 g", 0.4, 4.1), ("1kg", "barattolo 1 kg", 1.0, 8.6), ("5kg", "secchiello 5 kg", 5.0, 36.0),
                               ("18kg", "secchio 18 kg", 18.0, 112.0)):
        b.add("grasso", f"GRA-{size.upper()}", f"Grasso al litio EP2 {label}", {"size": size}, p, kg=kg)
    for vg in (32, 46, 68):
        for lt, p in ((5, 24.0), (20, 78.0), (200, 640.0)):
            b.add("olio", f"OLI-H{vg}-{lt:03d}", f"Olio idraulico ISO VG {vg} {'fusto' if lt == 200 else 'tanica'} {lt} litri",
                  {"vg": vg, "liters": lt, "kind": "idraulico"}, p + vg * 0.02 * lt**0.5, kg=lt * 0.88)
    for vg in (150, 220):
        for lt, p in ((5, 33.0), (20, 112.0)):
            b.add("olio", f"OLI-R{vg}-{lt:03d}", f"Olio per riduttori ISO VG {vg} tanica {lt} litri", {"vg": vg, "liters": lt, "kind": "riduttori"}, p, kg=lt * 0.89)
    for kind, label, p in (("sbloccante", "Spray sbloccante lubrificante 400 ml", 3.9), ("zinco", "Spray zinco chiaro 400 ml", 5.6),
                           ("contatti", "Spray puliscicontatti 400 ml", 5.1), ("silicone", "Spray siliconico distaccante 400 ml", 3.7),
                           ("freni", "Spray detergente sgrassante freni 500 ml", 2.9), ("cercafughe", "Spray cercafughe 400 ml", 4.4)):
        b.add("spray", f"SPR-{kind[:3].upper()}", label, {"kind": kind}, p, pack=12, kg=0.45)
    for kind, label in (("medio", "media resistenza"), ("forte", "alta resistenza"), ("debole", "bassa resistenza")):
        for ml, p in ((10, 5.2), (50, 16.5)):
            b.add("frenafiletti", f"FRE-{kind[0].upper()}{ml}", f"Frenafiletti {label} flacone {ml} ml", {"kind": kind, "ml": ml}, p, kg=ml / 1000 + 0.02)


DISCONTINUED = (
    ("CUS-6000-OP", "CUS-6000-ZZ"), ("CUS-6201-OP", "CUS-6201-ZZ"), ("GUA-F09", "GUA-N09"), ("DIT-12510-A", "DIT-12510-I"), ("CAR-100", "CAR-120"),
    ("VTE-08035-10B", "VTE-08035-8Z"), ("OLI-H32-005", "OLI-H46-005"), ("FAS-25100-N", "FAS-25200-N"), ("INT-2PC06", "INT-2PC10"), ("TUB-A04-R", "TUB-A04-N"),
)


def build_catalogue() -> list[dict[str, Any]]:
    b = _Builder()
    for part in (_screws, _drives, _fluids, _tools, _ppe, _electric, _chem):
        part(b)
    by_sku = {i["sku"]: i for i in b.items}
    if len(by_sku) != len(b.items):
        seen: set[str] = set()
        raise ValueError(f"duplicate SKU: {[i['sku'] for i in b.items if i['sku'] in seen or seen.add(i['sku'])][:5]}")  # type: ignore[func-returns-value]
    for old, new in DISCONTINUED:  # left the range; each has a successor a person must accept
        by_sku[old].update(status="fuori_produzione", replaced_by=new, stock=0)
        if new not in by_sku:
            raise ValueError(f"unknown successor {new}")
    return b.items


DISCOUNTS = {
    "A": {"viteria": "40+10", "trasmissioni": "30+5", "utensili": "25", "dpi": "20", "fluidi": "30", "elettrico": "22", "chimica": "15"},
    "B": {"viteria": "35", "trasmissioni": "25", "utensili": "20", "dpi": "15", "fluidi": "22", "elettrico": "15", "chimica": "10"},
    "C": {"viteria": "20", "trasmissioni": "12", "utensili": "10", "dpi": "8", "fluidi": "10", "elettrico": "8", "chimica": "5"},
}


def build_customers() -> list[dict[str, Any]]:
    rng = random.Random(SEED + 1)
    names = [
        ("Officine Brenta", "officine-brenta", "PD"), ("Carpenterie Adige", "carpenterie-adige", "VR"), ("Meccanica Sile", "meccanica-sile", "TV"),
        ("Impianti Valsugana", "impianti-valsugana", "TN"), ("Molini Piave", "molini-piave", "TV"), ("Stampi Bacchiglione", "stampi-bacchiglione", "VI"),
        ("Cantiere Laguna", "cantiere-laguna", "VE"), ("Torneria Monte Grappa", "torneria-mg", "VI"), ("Imballaggi Delta", "imballaggi-delta", "RO"),
        ("Essiccatoi Friuli", "essiccatoi-friuli", "UD"), ("Cartiera Alto Garda", "cartiera-ag", "TN"), ("Automazioni Emilia", "automazioni-emilia", "MO"),
        ("Pompe Reno", "pompe-reno", "BO"), ("Frantoi Murgia", "frantoi-murgia", "BA"), ("Serre Ionio", "serre-ionio", "TA"),
        ("Marmi Versilia", "marmi-versilia", "LU"), ("Ascensori Tevere", "ascensori-tevere", "RM"), ("Caseificio Gennargentu", "caseificio-ge", "NU"),
        ("Agrumi Simeto", "agrumi-simeto", "CT"), ("Fonderia Serio", "fonderia-serio", "BG"), ("Tessitura Lambro", "tessitura-lambro", "MB"),
        ("Manutenzioni Isonzo", "manutenzioni-isonzo", "GO"), ("Nautica Conero", "nautica-conero", "AN"), ("Strojna Tovarna Soča", "strojna-soca", "EE"),
    ]
    people = ["Giulia Rossetto", "Marco Furlan", "Elena Zanin", "Paolo Bortolon", "Sara Trevisan", "Davide Moro", "Chiara Fabris", "Luca Pavan",
              "Marta Giacomin", "Andrea Basso", "Silvia Longo", "Nicola Ferro"]
    out: list[dict[str, Any]] = []
    for i, (name, slug, prov) in enumerate(names):
        cls = ("A", "B", "C")[i % 3]
        person = people[i % len(people)] if prov != "EE" else "Ana Kovač"
        first, last = person.lower().replace("č", "c").split()
        out.append({
            "id": f"C{i + 1:03d}",
            "name": name + (" d.o.o." if prov == "EE" else " S.r.l."),
            "domain": f"{slug}.example",
            "contact": person,
            "email": f"{first}.{last}@{slug}.example",
            "province": prov,
            "class": cls,
            "discounts": DISCOUNTS[cls],
            "vat": {"nautica-conero": "dichiarazione_intento", "strojna-soca": "intra_ue"}.get(slug, "ordinario"),
            "payment": rng.choice(["RB 60 gg f.m.", "RB 30 gg f.m.", "Bonifico 30 gg d.f.", "Bonifico anticipato"]),
        })
    return out


def write(data_dir: Path) -> tuple[int, int]:
    items, customers = build_catalogue(), build_customers()
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "catalogue.jsonl").write_text("".join(json.dumps(i, ensure_ascii=False, sort_keys=True) + "\n" for i in items), encoding="utf-8", newline="\n")
    (data_dir / "customers.json").write_text(json.dumps(customers, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return len(items), len(customers)
