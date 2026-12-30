#!/usr/bin/env python3
"""Regenerate pipeline/fixtures/*.TXT in EPA PPIS fixed-width, headerless format.

Layouts follow the EPA PPIS Data Dictionary (Jan 12, 2021). Everything here is FICTIONAL
(company 99999 / 99998, invented products) except real active-ingredient names, CAS numbers and
HRAC groups, so the app can be exercised offline. Run: python pipeline/tools/make_fixtures.py
"""
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "fixtures"


def row(*cols):
    """cols = (value, width, kind) where kind 'n' zero-pads numbers, 'c' left-justifies text."""
    s = ""
    for v, w, k in cols:
        v = str(v)
        s += (v.zfill(w) if k == "n" else v.ljust(w))[:w]
    return s


def reg(company, product):
    return f"{company:06d}{product:05d}"


def write(name, lines):
    (OUT / f"{name}.TXT").write_text("\n".join(lines) + "\n", encoding="latin-1")


def product(r, form, tox, appr, can, ct, name, rup, pm, cond="F"):
    return row((r, 11, "n"), (form, 2, "n"), (tox, 1, "n"), (appr, 8, "n"), (can, 8, "n"), (ct, 2, "c"),
               (name, 70, "c"), (rup, 1, "c"), (pm, 2, "c"), (cond, 1, "c"))


P = {
    "gly": reg(99999, 1), "mix": reg(99999, 2), "aux": reg(99999, 3), "canc": reg(99999, 4),
    "pre": reg(99998, 1), "gra": reg(99998, 2), "fun": reg(99998, 3),
}
write("PRODUCT", [
    product(P["gly"], 10, 3, 20120305, 0, "", "SAMPLE GLYPHOSATE 4L HERBICIDE", "F", "25"),
    product(P["mix"], 20, 2, 20150611, 0, "", "SAMPLE TRIPLE-MIX CORN HERBICIDE", "T", "25"),
    product(P["aux"], 10, 3, 20180122, 0, "", "SAMPLE AUXIN 4SL HERBICIDE", "F", "25"),
    product(P["canc"], 30, 0, 20100908, 20231215, "01", "SAMPLE CANCELLED GRASS KILLER", "F", "25"),
    product(P["pre"], 10, 3, 20190430, 0, "", "SAMPLE SOYBEAN PRE-EMERGE HERBICIDE", "F", "25"),
    product(P["gra"], 10, 2, 20210218, 0, "", "SAMPLE FOLIAGE GRASS HERBICIDE", "F", "25"),
    product(P["fun"], 10, 3, 20200101, 0, "", "SAMPLE FUNGICIDE NOT A HERBICIDE", "F", "25"),
])
formula = [(P["gly"], 900001, 41.0), (P["mix"], 900002, 22.0), (P["mix"], 900003, 18.5),
           (P["mix"], 900004, 2.4), (P["aux"], 900005, 38.0), (P["canc"], 900006, 12.0),
           (P["pre"], 900007, 32.0), (P["pre"], 900008, 6.0), (P["gra"], 900009, 12.0),
           (P["fun"], 900010, 25.0)]
write("FORMULA", [row((r, 11, "n"), (pc, 6, "n"), (round(pct * 10000), 7, "n")) for r, pc, pct in formula])  # PC_PCT has 4 implied decimals, as in the real files
write("PRODTYPE", [row((r, 11, "n"), (7 if k != "fun" else 8, 2, "n")) for k, r in P.items()])
write("TYPENAME", [row((7, 2, "n"), ("Herbicide", 78, "c")), row((8, 2, "n"), ("Fungicide", 78, "c"))])
names = {
    900001: [("ANSI", "Glyphosate-isopropylammonium"), ("Trade", "Fictional Trade Brand"), ("IUPAC", "N-(phosphonomethyl)glycine")],
    900002: [("Trade", "Atranex"), ("ANSI", "Atrazine")], 900003: [("ANSI", "S-Metolachlor")], 900004: [("ANSI", "Mesotrione")],
    900005: [("ANSI", "Dicamba-diglycolamine")], 900006: [("ANSI", "Clethodim")], 900007: [("ANSI", "Saflufenacil")],
    900008: [("ANSI", "Imazethapyr")], 900009: [("ANSI", "Glufosinate-ammonium")], 900010: [("ANSI", "Azoxystrobin")],
}
write("CHEMNAME", [row((pc, 6, "n"), (t, 20, "c"), (n, 270, "c"), ("Y", 1, "c")) for pc, lst in names.items() for t, n in lst])
cas = {900001: "38641-94-0", 900002: "1912-24-9", 900003: "87392-12-9", 900004: "104206-82-8", 900005: "104040-79-1",
       900006: "99129-21-2", 900007: "372137-35-4", 900008: "81335-77-5", 900009: "77182-82-2", 900010: "131860-33-8"}


def casdigits(c):
    a, b, d = c.split("-")
    return f"{int(a):07d}{b}{d}"


write("CHEMCAS", [row((pc, 6, "n"), (casdigits(c), 10, "n")) for pc, c in cas.items()])
write("COMPANY", [row((99999, 6, "n"), ("SAMPLE AGRO COMPANY A", 60, "c")), row((99998, 6, "n"), ("SAMPLE AGRO COMPANY B", 60, "c"))])
write("FORMNAME", [row((10, 2, "n"), ("Liquid", 78, "c")), row((20, 2, "n"), ("Flowable concentrate", 78, "c")), row((30, 2, "n"), ("Granular", 78, "c"))])
write("SITENAME", [row((s, 9, "n"), (d, 100, "c")) for s, d in [(10000001, "Corn (field)"), (10000002, "Soybeans"), (10000003, "Fallow cropland")]])
write("PRODSITE", [row((P[k], 11, "n"), (s, 9, "n")) for k, s in [("gly", 10000003), ("mix", 10000001), ("aux", 10000001), ("aux", 10000003), ("pre", 10000002), ("gra", 10000002)]])
write("PESTNAME", [row((s, 9, "c"), (d, 100, "c")) for s, d in [("050000001", "Annual broadleaf weeds"), ("050000002", "Annual grasses"), ("050000003", "Perennial weeds")]])
write("PRODPEST", [row((P[k], 11, "n"), (s, 9, "c")) for k, s in [("gly", "050000001"), ("gly", "050000002"), ("gly", "050000003"), ("mix", "050000001"), ("mix", "050000002"), ("aux", "050000001"), ("pre", "050000001"), ("gra", "050000002")]])
write("ALT_PROD_NM", [
    row((P["gly"], 11, "n"), ("SAMPLE BRAND GLYPHOSATE PRO", 70, "c"), ("Active", 10, "c")),
    row((P["gly"], 11, "n"), ("OLD DISCONTINUED NAME", 70, "c"), ("Inactive", 10, "c")),
    row((P["mix"], 11, "n"), ("CORN TRIPLE SHOT", 70, "c"), ("Active", 10, "c")),
    row((P["fun"], 11, "n"), ("SOME FUNGICIDE BRAND", 70, "c"), ("Active", 10, "c")),
])
print("fixtures written to", OUT)
