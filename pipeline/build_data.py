#!/usr/bin/env python3
"""Build public/data/*.json for the herbicide tool.

Sources
  * EPA Pesticide Product Information System (PPIS), FIFRA Section 3 ASCII files
    https://www.epa.gov/pesticides/PPISdata
    FIXED-WIDTH, HEADERLESS text; record layouts from the PPIS Data Dictionary (Jan 12, 2021).
    REG_NR (11 chars) = 6-digit company number + 5-digit product number and joins most tables.
  * HRAC Global Herbicide MoA Classification master list (.xlsx)
    https://hracglobal.com/tools/2024-hrac-global-herbicide-moa-classification

Usage
  python pipeline/build_data.py --source fixtures   # offline test data (SAMPLE)
  python pipeline/build_data.py --source live       # download from EPA + HRAC

Standard library only, plus openpyxl for the HRAC workbook.
The build fails loudly (non-zero exit) when a layout no longer looks right, a table is missing,
or the result looks implausible, so a changed EPA/HRAC format never publishes bad data.
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import difflib
import io
import json
import re
import sys
import time
import tempfile
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterator
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCOPE = json.loads((Path(__file__).resolve().parent / "scope.json").read_text())

PPLS_RECORD = "https://ordspub.epa.gov/ords/pesticides/f?p=PPLS:102:::NO::P102_REG_NUM:{reg}"
PPLS_SEARCH = "https://ordspub.epa.gov/ords/pesticides/f?p=PPLS:1"
CHEM_SEARCH = "https://ordspub.epa.gov/ords/pesticides/f?p=CHEMICALSEARCH:1"

# --------------------------------------------------------------------------- layouts
# (field, start, end) are 1-based inclusive character positions from the PPIS Data Dictionary.
LAYOUTS: dict[str, list[tuple[str, int, int]]] = {
    "PRODUCT": [("REG_NR", 1, 11), ("FORM_CODE", 12, 13), ("TOX_CODE", 14, 14), ("APPR_DATE", 15, 22), ("CAN_DATE", 23, 30),
                ("CT_CODE", 31, 32), ("PROD_NAME", 33, 102), ("RUP_FLAG", 103, 103), ("PM_CODE", 104, 105), ("COND_FLAG", 106, 106)],
    "FORMULA": [("REG_NR", 1, 11), ("PC_CODE", 12, 17), ("PC_PCT", 18, 24)],
    "PRODTYPE": [("REG_NR", 1, 11), ("TYPE_CODE", 12, 13)],
    "TYPENAME": [("TYPE_CODE", 1, 2), ("TYPE_DESC", 3, 80)],
    "CHEMNAME": [("PC_CODE", 1, 6), ("CNAME_TYPE", 7, 26), ("PC_NAME", 27, 296), ("DISPLAY_IND", 297, 297)],
    "CHEMCAS": [("PC_CODE", 1, 6), ("CAS_NR", 7, 16)],
    "COMPANY": [("CO_NR", 1, 6), ("CO_NAME", 7, 66)],
    "FORMNAME": [("FORM_CODE", 1, 2), ("FORM_DESC", 3, 80)],
    "SITENAME": [("SITE_CODE", 1, 9), ("SITE_DESC", 10, 109)],
    "PRODSITE": [("REG_NR", 1, 11), ("SITE_CODE", 12, 20)],
    "PESTNAME": [("PEST_CODE", 1, 9), ("PEST_DESC", 10, 109)],
    "PRODPEST": [("REG_NR", 1, 11), ("PEST_CODE", 12, 20)],
    "ALT_PROD_NM": [("REG_NR", 1, 11), ("ALT_NAME", 12, 81), ("ALT_TYPE", 82, 91)],
}
# One numeric key per table, checked on the first rows to catch a changed layout early.
NUMERIC_KEY = {"PRODUCT": "REG_NR", "FORMULA": "REG_NR", "PRODTYPE": "REG_NR", "TYPENAME": "TYPE_CODE", "CHEMNAME": "PC_CODE",
               "CHEMCAS": "PC_CODE", "COMPANY": "CO_NR", "FORMNAME": "FORM_CODE", "SITENAME": "SITE_CODE",
               "PRODSITE": "REG_NR", "PRODPEST": "REG_NR", "ALT_PROD_NM": "REG_NR"}
TOX = {"0": "None", "1": "Danger", "2": "Warning", "3": "Caution"}  # TOX_CODE vocabulary from the dictionary
# CNAME_TYPE preference for the display name (best first); "Trade" names are never used for display or matching.
NAME_PREF = ["ANSI", "ISO", "BSI", "Other Common", "WASSA", "WSSA", "ESA", "CSA", "ICPC", "JMAF", "MAFJ", "ESJ", "FCH",
             "CAS 9CI", "Other Systematic", "IUPAC", "CAS 8CI", "CAS 7CI", "CAS 6CI"]

# Words naming the salt / ester form of an active ingredient; stripped so "Glyphosate-isopropylammonium"
# matches HRAC's "Glyphosate". Applied to BOTH sides of the comparison.
FORM_WORDS = (
    r"isopropylamine|isopropyl amine|isopropylammonium|diglycolamine|diglycolammonium|dimethylamine|dimethylammonium|"
    r"potassium|sodium|ammonium|choline|triethylamine|trolamine|monoethanolamine|diethanolamine|"
    r"2-ethylhexyl ester|butoxyethyl ester|isooctyl ester|methyl ester|ethyl ester|ester|salt|acid|bapma|dga|ipa|dma"
)


class ScopeError(RuntimeError):
    pass


# ------------------------------------------------------------------ fixed-width IO
def find_file(folder: Path, stem: str) -> Path:
    hits = sorted(p for p in folder.rglob("*") if p.is_file() and p.stem.upper() == stem)
    if not hits:
        raise ScopeError(f"Missing table {stem} under {folder}")
    return hits[0]


SKIPPED: dict[str, int] = {}


def iter_table(folder: Path, stem: str) -> Iterator[dict]:
    """Yield one dict per record of a fixed-width table, values stripped.

    Rows whose numeric key column is not numeric (e.g. a wrapped line from a name containing a
    line break) are skipped and counted; if more than 2% of a table is malformed the layout has
    probably changed and the build fails instead of publishing garbage.
    """
    layout = LAYOUTS[stem]
    path = find_file(folder, stem)
    key = NUMERIC_KEY.get(stem)
    rows = bad = 0
    first_bad = ""
    with path.open("r", encoding="latin-1", newline="") as fh:
        for line in fh:
            line = line.rstrip("\r\n")
            if not line.strip():
                continue
            rows += 1
            rec = {name: line[s - 1:e].strip() for name, s, e in layout}
            if key and not rec[key].isdigit():
                bad += 1
                first_bad = first_bad or line[:100]
                if rows == 500 and bad / rows > 0.05:
                    raise ScopeError(f"{stem}: layout mismatch - {bad}/{rows} early rows have a non-numeric {key}. Sample: {first_bad!r}")
                continue
            yield rec
    SKIPPED[stem] = bad
    if rows == 0:
        raise ScopeError(f"Table {stem} ({path.name}) is empty")
    if key and bad / rows > 0.02:
        raise ScopeError(f"{stem}: layout mismatch - {bad}/{rows} rows have a non-numeric {key}. Sample: {first_bad!r}")


def code(s: str) -> str:
    """Normalise a numeric code ('07' == '7')."""
    s = s.strip()
    return (s.lstrip("0") or "0") if s.isdigit() else s


def fmt_reg(reg: str) -> str:
    """'00010701739' -> '107-1739' (6-digit company + 5-digit product)."""
    reg = reg.strip()
    if len(reg) == 11 and reg.isdigit():
        return f"{int(reg[:6])}-{int(reg[6:])}"
    return reg


def fmt_cas(raw: str) -> str:
    """CAS_NR is stored as 10 digits displayed ZZZZZZ9-99-9 (e.g. 0038641940 -> 38641-94-0)."""
    raw = raw.strip()
    if "-" in raw:
        return raw
    if not raw.isdigit():
        return ""
    d = raw.zfill(10)
    return f"{int(d[:7])}-{d[7:9]}-{d[9]}"


def parse_pct(raw: str, decimals: int | None = None) -> float | None:
    """PC_PCT. EPA stores it as digits with an implied decimal point (e.g. '0400000'). The number of
    implied decimals is inferred from the data (see infer_pct_decimals); with no explicit '.' and no
    inferred value we return None rather than risk showing a wrong concentration."""
    raw = raw.strip()
    if "." in raw:
        try:
            return round(float(raw), 4)
        except ValueError:
            return None
    if decimals is not None and raw.isdigit():
        return round(int(raw) / 10 ** decimals, 4)
    return None


def infer_pct_decimals(max_raw: int, over_100: int) -> int | None:
    """If the largest PC_PCT in the WHOLE file is exactly 1000000 (100% with 4 implied decimals)
    and nothing exceeds it, 4 decimals is the only consistent reading. Anything else: unknown."""
    return 4 if max_raw == 1_000_000 and over_100 == 0 else None


def parse_date(s: str) -> str | None:
    s = s.strip()
    if not s or set(s) == {"0"}:
        return None
    for f in ("%Y%m%d", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(s, f).date().isoformat()
        except ValueError:
            continue
    return None


KEEP_UPPER = {"DF", "EC", "SL", "SC", "WG", "WDG", "WP", "EW", "ME", "ULV", "LV", "ODF", "XP", "GR", "DG", "SG",
              "FL", "AS", "CS", "II", "III", "IV", "EZ", "HC", "RTU", "RTS", "OD", "SE", "ZC", "EG"}


def smart_title(name: str) -> str:
    """Title-case an ALL-CAPS product name without mangling codes like 4SL, 2,4-D or DF."""
    if not name.isupper():
        return name

    def fix(m: re.Match) -> str:
        w = m.group(0)
        if any(c.isdigit() for c in w) or w in KEEP_UPPER or "." in w or len(w) == 1:
            return w
        return w[0] + w[1:].lower()

    return re.sub(r"[A-Z0-9][A-Z0-9.,'&/-]*", fix, name)


COMPANY_UPPER = {"LLC", "LP", "LLP", "LLLP", "USA", "US", "UK", "BASF", "FMC", "UPL", "PBI", "AMVAC", "UAP", "DBA", "II", "III", "IV", "CPS", "KM", "RSR"}
COMPANY_LOWER = {"OF", "AND", "DE", "DEL", "FOR", "OR"}


def smart_company(name: str) -> str:
    """'SCOTTS COMPANY, THE' -> 'Scotts Company, The'. Only touches all-caps names; keeps acronyms like LLC and BASF."""
    name = name.strip()
    if not name.isupper():
        return name
    out, first = [], True

    def fix(m: re.Match) -> str:
        nonlocal first
        w = m.group(0)
        if w in COMPANY_UPPER or len(w) == 1:
            r = w
        elif w in COMPANY_LOWER and not first:
            r = w.lower()
        elif w.startswith("MC") and len(w) > 3:
            r = "Mc" + w[2:].capitalize()
        else:
            r = w.capitalize()
        first = False
        return r

    return re.sub(r"[A-Z][A-Z']*", fix, name)


# ------------------------------------------------------------------ HRAC / names
def norm_ai(name: str) -> str:
    s = name.lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(rf"\b({FORM_WORDS})\b", " ", s)
    s = re.sub(r"[^a-z0-9,\- ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -,")
    return s


HRAC_STATS: dict[str, int] = {}


def load_hrac(path: Path) -> dict[str, dict]:
    """Return {normalized active name: {moa:[...], wssa:..., desc:...}}."""
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        import openpyxl  # noqa: WPS433

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        table: list[list] = []
        for ws in wb.worksheets:
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            for i, r in enumerate(rows[:30]):
                cells = [str(c or "").lower() for c in r]
                if any("active" in c for c in cells) and any("moa" in c or "mode" in c or "group" in c for c in cells):
                    table = rows[i:]
                    break
            if table:
                break
        if not table:
            raise ScopeError("Could not find a header row in the HRAC workbook")
        header = [str(c or "").strip() for c in table[0]]
        body = [dict(zip(header, r)) for r in table[1:]]
    else:
        body = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))))
        header = list(body[0]) if body else []

    def col(*needles: str) -> str | None:
        for h in header:
            hl = h.lower()
            if all(n in hl for n in needles):
                return h
        return None

    c_ai = col("active")
    # The real workbook's group column is simply "HRAC"; older/other layouts use "HRAC Global MoA" / "Group".
    c_moa = col("hrac") or col("moa") or col("global") or col("group")
    c_wssa = col("wssa") or col("legacy")
    c_desc = col("mode of action") if col("mode of action") not in (None, c_moa) else None
    if not c_ai or not c_moa:
        raise ScopeError(f"HRAC columns not recognised: {header}")

    def cell(v) -> str:
        if isinstance(v, float) and v.is_integer():  # Excel stores group 9 as 9.0
            v = int(v)
        return re.sub(r"\s+", " ", str(v if v is not None else "")).strip()

    out: dict[str, dict] = {}
    last = {"moa": "", "wssa": "", "desc": ""}
    HRAC_STATS.update(rows=0, filled=0, skipped_blank=0)
    for r in body:
        ai = cell(r.get(c_ai))
        moa_raw = cell(r.get(c_moa))
        wssa = cell(r.get(c_wssa)) if c_wssa else ""
        desc = cell(r.get(c_desc)) if c_desc else ""
        if moa_raw:  # a row that states its group starts/continues a block
            last = {"moa": moa_raw, "wssa": wssa, "desc": desc}
        elif ai and last["moa"]:  # merged cells: later rows in a block leave the group blank, so carry it down
            moa_raw, wssa, desc = last["moa"], wssa or last["wssa"], desc or last["desc"]
            HRAC_STATS["filled"] += 1
        if not ai:
            continue
        HRAC_STATS["rows"] += 1
        moa = re.sub(r"\(.*?\)", " ", moa_raw)
        if not moa.strip():
            HRAC_STATS["skipped_blank"] += 1
            continue
        codes = [m.strip() for m in re.split(r"[,/;&]| and ", moa) if m.strip()]
        out[norm_ai(ai)] = {"moa": codes, "wssa": wssa, "desc": desc}
    if len(out) < SCOPE["min_hrac_actives"] and not SCOPE.get("allow_small"):
        raise ScopeError(f"Only {len(out)} HRAC actives parsed - expected >= {SCOPE['min_hrac_actives']}")
    return out


def match_moa(names: list[str], hrac: dict[str, dict]) -> tuple[dict | None, bool]:
    """Match any of an ingredient's names to HRAC. Returns (entry, exact). Exact name match wins;
    whole-word containment is a fallback and flagged as approximate."""
    norms = [norm_ai(n) for n in names if n]
    for n in norms:
        if n in hrac:
            return hrac[n], True
    # Enantiomer-specific ISO names (fluazifop-P-butyl) vs the racemic/parent name HRAC lists (fluazifop-butyl)
    # share the same mode of action, and vice versa.
    def plain(x: str) -> str:
        return re.sub(r"(?<=[a-z])-[pm]-(?=[a-z])", "-", x)
    hplain = {plain(k): v for k, v in hrac.items()}
    for n in norms:
        if plain(n) in hplain:
            return hplain[plain(n)], False
    # Hand-checked aliases for EPA names that are chemical names or corrupted in the source file
    for needle, target in SCOPE.get("aliases", {}).items():
        t = norm_ai(target)
        if t in hrac and any(needle.lower() in (n or "").lower() for n in names):
            return hrac[t], False
    for n in norms:
        for key, val in hrac.items():
            if re.search(rf"\b{re.escape(key)}\b", n) or re.search(rf"\b{re.escape(n)}\b", key):
                return val, False
    return None, False


# ------------------------------------------------------------------------ build
def build(folder: Path, hrac_path: Path, sample: bool, sources: list[dict]) -> dict:
    types = {code(r["TYPE_CODE"]): r["TYPE_DESC"] for r in iter_table(folder, "TYPENAME")}
    herb_types = {c for c, d in types.items() if re.search(SCOPE["type_pattern"], d, re.I)}
    if not herb_types:
        raise ScopeError(f"No herbicide pesticide-type code found in TYPENAME (types: {sorted(types.values())[:15]})")
    herb_regs = {r["REG_NR"] for r in iter_table(folder, "PRODTYPE") if code(r["TYPE_CODE"]) in herb_types}
    if not herb_regs:
        raise ScopeError("PRODTYPE has no herbicide products")

    products_raw = [r for r in iter_table(folder, "PRODUCT") if r["REG_NR"] in herb_regs]
    present = {r["REG_NR"] for r in products_raw}
    ai_rows: dict[str, list] = {}
    max_raw = over_100 = 0
    for r in iter_table(folder, "FORMULA"):
        v = r["PC_PCT"]
        if v.isdigit():
            max_raw = max(max_raw, int(v))
            over_100 += int(v) > 1_000_000
        if r["REG_NR"] in present:
            ai_rows.setdefault(r["REG_NR"], []).append(r)
    decimals = SCOPE.get("pct_decimals", infer_pct_decimals(max_raw, over_100))
    print(f"PC_PCT: max raw value {max_raw:,}, {over_100:,} above 1,000,000 -> implied decimals: {decimals if decimals is not None else 'UNKNOWN (concentrations left blank)'}")
    pcs = {r["PC_CODE"] for rows in ai_rows.values() for r in rows}

    names: dict[str, list[tuple[str, str]]] = {}
    for r in iter_table(folder, "CHEMNAME"):
        if r["PC_CODE"] in pcs:
            names.setdefault(r["PC_CODE"], []).append((r["CNAME_TYPE"], r["PC_NAME"]))
    cas = {}
    for r in iter_table(folder, "CHEMCAS"):
        if r["PC_CODE"] in pcs:
            cas.setdefault(r["PC_CODE"], fmt_cas(r["CAS_NR"]))
    companies = {int(r["CO_NR"]): smart_company(r["CO_NAME"]) for r in iter_table(folder, "COMPANY")}
    forms = {code(r["FORM_CODE"]): r["FORM_DESC"] for r in iter_table(folder, "FORMNAME")}
    sites = {code(r["SITE_CODE"]): smart_title(r["SITE_DESC"]) for r in iter_table(folder, "SITENAME")}
    pests = {r["PEST_CODE"]: smart_title(r["PEST_DESC"]) for r in iter_table(folder, "PESTNAME")}
    by_site: dict[str, set] = {}
    for r in iter_table(folder, "PRODSITE"):
        if r["REG_NR"] in present:
            by_site.setdefault(r["REG_NR"], set()).add(sites.get(code(r["SITE_CODE"]), r["SITE_CODE"]))
    by_pest: dict[str, set] = {}
    for r in iter_table(folder, "PRODPEST"):
        if r["REG_NR"] in present:
            by_pest.setdefault(r["REG_NR"], set()).add(pests.get(r["PEST_CODE"], r["PEST_CODE"]))

    alts: dict[str, list[str]] = {}
    alt_types: collections.Counter = collections.Counter()
    for r in iter_table(folder, "ALT_PROD_NM"):
        if r["REG_NR"] not in present:
            continue
        alt_types[r["ALT_TYPE"]] += 1
        if not r["ALT_NAME"] or "inactive" in r["ALT_TYPE"].lower():
            continue
        nm = smart_title(r["ALT_NAME"])
        lst = alts.setdefault(r["REG_NR"], [])
        if nm not in lst:
            lst.append(nm)
    print(f"ALT_PROD_NM: {sum(alt_types.values()):,} rows for herbicides; types {dict(alt_types.most_common(6))}; {len(alts):,} products have brand/alternate names")
    print(f"EPA parsed: {len(herb_regs):,} herbicide registrations, {len(products_raw):,} product rows, {len(ai_rows):,} with ingredients, "
          f"{len(pcs):,} distinct ingredients, {len(sites):,} site codes, {len(pests):,} pest codes, {len(companies):,} companies")
    hrac = load_hrac(hrac_path)  # loaded after the EPA tables so one run reveals problems on both sides
    print(f"HRAC parsed: {len(hrac):,} actives; groups: {sorted({c for v in hrac.values() for c in v['moa']}, key=lambda x: (len(x), x))}")
    print(f"HRAC rows: {HRAC_STATS.get('rows', 0)} with an active name, {HRAC_STATS.get('filled', 0)} had a blank group filled from the row above, {HRAC_STATS.get('skipped_blank', 0)} left without a group")

    def pick_name(pc: str) -> str:
        lst = [(t, n) for t, n in names.get(pc, []) if n]
        for pref in NAME_PREF:
            for t, n in lst:
                if t == pref:
                    return n
        return next((n for t, n in lst if t.lower() != "trade"), lst[0][1] if lst else pc)

    ai_cache: dict[str, dict] = {}
    unmatched: set[str] = set()
    approx: set[str] = set()

    def ai_info(pc: str) -> dict:
        if pc not in ai_cache:
            disp = pick_name(pc)
            cand = [disp] + [n for t, n in names.get(pc, []) if t.lower() != "trade"]
            m, exact = match_moa(cand, hrac)
            if not m:
                unmatched.add(disp)
            elif not exact:
                approx.add(disp)
            ai_cache[pc] = {"name": disp, "cas": cas.get(pc, ""), "moa": (m or {}).get("moa", [])}
        return ai_cache[pc]

    products = []
    for r in products_raw:
        reg = r["REG_NR"]
        ais = []
        for f in ai_rows.get(reg, []):
            info = ai_info(f["PC_CODE"])
            ais.append({"pc": f["PC_CODE"], "name": info["name"], "cas": info["cas"], "pct": parse_pct(f["PC_PCT"], decimals), "moa": info["moa"]})
        can = parse_date(r["CAN_DATE"])
        disp = fmt_reg(reg)
        products.append({
            "reg": disp,
            "name": smart_title(r["PROD_NAME"]),
            "company": companies.get(int(reg[:6]), f"Company {int(reg[:6])}"),
            "companyNo": str(int(reg[:6])),
            "status": "Cancelled" if can else "Active",
            "regDate": parse_date(r["APPR_DATE"]),
            "canDate": can,
            "rup": r["RUP_FLAG"].upper() == "T",
            "tox": TOX.get(code(r["TOX_CODE"]), ""),
            "form": forms.get(code(r["FORM_CODE"]), ""),
            "ais": ais,
            "moa": sorted({c for a in ais for c in a["moa"]}, key=lambda x: (len(x), x)),
            "alts": [a for a in alts.get(reg, []) if a.lower() != smart_title(r["PROD_NAME"]).lower()][:15],  # EPA repeats the registered name as an "Active" alt row
            "sites": sorted(by_site.get(reg, [])),   # names for now; encoded to vocab ids below
            "pests": sorted(by_pest.get(reg, [])),
        })

    if len(products) < SCOPE["min_products"] and not SCOPE.get("allow_small"):
        raise ScopeError(f"Only {len(products)} herbicide products found - expected >= {SCOPE['min_products']}")
    products.sort(key=lambda p: (p["name"].lower(), p["reg"]))

    # Dictionary-encode sites and pests: they are long strings repeated across thousands of products
    # and were ~80% of the file. The app expands them from vocab.json on load.
    vocab = {"sites": sorted({x for p in products for x in p["sites"]}), "pests": sorted({x for p in products for x in p["pests"]})}
    for k in ("sites", "pests"):
        idx = {name: i for i, name in enumerate(vocab[k])}
        for p in products:
            p[k] = sorted(idx[name] for name in p[k])

    ing: dict[str, dict] = {}
    for p in products:
        for a in p["ais"]:
            e = ing.setdefault(a["pc"], {"pc": a["pc"], "name": a["name"], "cas": a["cas"], "moa": a["moa"],
                                          "products": 0, "active": 0, "chemSearchUrl": CHEM_SEARCH})
            e["products"] += 1
            e["active"] += p["status"] == "Active"
    ingredients = sorted(ing.values(), key=lambda x: x["name"].lower())

    moa_groups: dict[str, dict] = {}
    for v in hrac.values():
        for c in v["moa"]:
            g = moa_groups.setdefault(c, {"code": c, "wssa": v["wssa"], "desc": v["desc"]})
            g["wssa"] = g["wssa"] or v["wssa"]
            g["desc"] = g["desc"] or v["desc"]
    moa = sorted(moa_groups.values(), key=lambda g: (len(g["code"]), g["code"]))

    n_pct = sum(a["pct"] is not None for p in products for a in p["ais"])
    n_ai = sum(len(p["ais"]) for p in products)
    meta = {
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "sample": sample,
        "counts": {"products": len(products), "active": sum(p["status"] == "Active" for p in products),
                   "ingredients": len(ingredients), "moaGroups": len(moa)},
        "quality": {"ingredientsWithPercent": f"{n_pct}/{n_ai}", "productsWithoutMoa": sum(not p["moa"] for p in products)},
        "unmatchedMoa": sorted(unmatched),
        "approximateMoa": sorted(approx),
        "sources": sources,
        "pplsSearchUrl": PPLS_SEARCH,
        "pplsRecordUrl": PPLS_RECORD,
    }
    # Diagnostics: what failed to match HRAC among ACTIVE products, with the closest HRAC names
    miss = collections.Counter(a["name"] for p in products if p["status"] == "Active" for a in p["ais"] if not a["moa"])
    keys = list(hrac)
    print("Top unmatched active ingredients -> closest HRAC names:")
    for name, k in miss.most_common(30):
        print(f"  {k:4} {name[:70]!r} -> {difflib.get_close_matches(norm_ai(name), keys, n=3, cutoff=0.6)}")
    return {"products": products, "ingredients": ingredients, "moa": moa, "vocab": vocab, "meta": meta}


def write_out(data: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for k, v in data.items():
        (out / f"{k}.json").write_text(json.dumps(v, ensure_ascii=False, separators=(",", ":")) + "\n")


# ------------------------------------------------------------------------ fetch
class _Links(HTMLParser):
    """Collect (href, visible text) for every anchor."""

    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._text).split())))
            self._href = None


UA = "Mozilla/5.0 (compatible; herbicide-tool-pipeline/1.0; +https://github.com/danieham-97/herbicide-explorer)"


RETRY_DELAY = 5
HEADERS = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/xml,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,*/*;q=0.8", "Accept-Language": "en-US,en;q=0.9"}


def http_get(url: str, attempts: int = 3) -> bytes:
    """GET with a few retries; sites occasionally return transient errors or bot-check pages."""
    last: Exception | None = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=300) as r:  # noqa: S310 - fixed https sources
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            if i + 1 < attempts:
                time.sleep(RETRY_DELAY * (i + 1))
    assert last is not None
    raise last


def page_links(page_url: str) -> list[tuple[str, str]]:
    p = _Links()
    p.feed(http_get(page_url).decode("utf-8", errors="replace"))
    return [(urljoin(page_url, h), t) for h, t in p.links if h]


CACHE = Path(__file__).resolve().parent / "cache"


def fetch_hrac(work: Path) -> tuple[Path, str]:
    """Download the HRAC master list.

    HRAC serves downloads through getdoc.php?file=... links that often have NO .xlsx extension,
    so candidates are chosen by 'master list' in the href or link text, preferring the lighter
    'without molecular structures' file. Each candidate is verified to be a real .xlsx (zip magic)
    before use; configured fallback URLs follow.
    """
    try:
        links = page_links(SCOPE["hrac_page"])
    except Exception as e:  # noqa: BLE001 - fall through to fallbacks
        print(f"warning: could not read {SCOPE['hrac_page']}: {e}", file=sys.stderr)
        links = []
    picks = [(u, t) for u, t in links if re.search(r"master.?list", u + " " + t, re.I) and not re.search(r"\.pdf(\b|$)", u, re.I)]
    picks.sort(key=lambda ut: "without" not in (ut[0] + " " + ut[1]).lower())  # stable: 'without' first
    cands = list(dict.fromkeys([u for u, _ in picks] + SCOPE.get("hrac_fallback_urls", [])))
    tried = []
    for u in cands:
        try:
            data = http_get(u)
        except Exception as e:  # noqa: BLE001
            tried.append(f"{u} -> {e}")
            continue
        if data[:2] != b"PK":
            tried.append(f"{u} -> not an .xlsx (starts with {data[:40]!r})")
            continue
        path = work / "hrac.xlsx"
        path.write_bytes(data)
        CACHE.mkdir(parents=True, exist_ok=True)  # keep the last good copy, committed by the workflow
        (CACHE / "hrac-master-list.xlsx").write_bytes(data)
        (CACHE / "hrac-master-list.url").write_text(f"{u}\n{dt.date.today().isoformat()}\n")
        return path, u
    cached = CACHE / "hrac-master-list.xlsx"
    if cached.exists() and cached.read_bytes()[:2] == b"PK":
        url_file = CACHE / "hrac-master-list.url"
        src, when = (url_file.read_text().split() + ["", ""])[:2] if url_file.exists() else ("", "")
        print("WARNING: HRAC site could not be downloaded; using the last good copy kept in the repo"
              f" (downloaded {when or 'earlier'}). Tried:\n  " + "\n  ".join(tried), file=sys.stderr)
        path = work / "hrac.xlsx"
        path.write_bytes(cached.read_bytes())
        return path, (src or SCOPE["hrac_page"]) + f" (cached copy from {when or 'an earlier run'})"
    seen = "\n  ".join(f"{t!r} {u}" for u, t in links[:30]) or "(none)"
    raise ScopeError("Could not download the HRAC master list.\n  Tried:\n  " + "\n  ".join(tried or ["(no candidates)"]) + f"\n  Links seen on page:\n  {seen}")


def fetch_live(work: Path) -> tuple[Path, Path, list[dict]]:
    now = dt.date.today().isoformat()
    ppis_dir = work / "ppis"
    ppis_dir.mkdir()
    links = {Path(u.split("?")[0]).stem.lower(): u for u, _ in page_links(SCOPE["ppis_page"]) if u.split("?")[0].lower().endswith(".zip")}
    if not links:
        raise ScopeError(f"No .zip links found on {SCOPE['ppis_page']}; EPA may have restructured the page.")
    for stem in SCOPE["ppis_zips"]:
        url = links.get(stem) or SCOPE["ppis_base"].format(stem=stem)
        try:
            blob = http_get(url)
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                zf.extractall(ppis_dir / stem)
        except Exception as e:  # noqa: BLE001
            raise ScopeError(f"Could not fetch/extract {stem}.zip from {url}: {e}\n  Zip links seen on page: {sorted(links)}") from e
    hrac_path, hrac_url = fetch_hrac(work)
    srcs = [
        {"name": "EPA Pesticide Product Information System (PPIS), FIFRA Section 3", "url": SCOPE["ppis_page"], "retrieved": now},
        {"name": "HRAC Global Herbicide MoA Classification master list", "url": hrac_url, "retrieved": now},
        {"name": "EPA Pesticide Product Label System (record links)", "url": PPLS_SEARCH, "retrieved": now},
    ]
    return ppis_dir, hrac_path, srcs


def inventory(folder: Path) -> str:
    """List extracted files with their first lines, so a layout mismatch is diagnosable from the log."""
    lines = []
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            head = p.read_bytes()[:900].decode("latin-1").splitlines()[:3]
            lines.append(f"  {p.relative_to(folder)}  {p.stat().st_size:,} B")
            lines.extend(f"      | {h[:180]}" for h in head)
    return "\n".join(lines[:200]) or "  (no files extracted)"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", choices=("fixtures", "live"), default="live")
    ap.add_argument("--out", type=Path, default=ROOT / "public" / "data")
    ap.add_argument("--inventory", action="store_true", help="live mode: print each EPA file's first lines even on success")
    a = ap.parse_args(argv)
    try:
        if a.source == "fixtures":
            SCOPE["allow_small"] = True
            SCOPE["pct_decimals"] = 4  # fixtures are written in the real implied-decimal format
            data = build(FIXTURES, FIXTURES / "hrac_master.csv", True,
                         [{"name": "SAMPLE FIXTURE - fictional products, not EPA data", "url": "", "retrieved": dt.date.today().isoformat()}])
        else:
            with tempfile.TemporaryDirectory() as td:
                try:
                    folder, hrac, srcs = fetch_live(Path(td))
                    data = build(folder, hrac, False, srcs)
                    if a.inventory:
                        print("Extracted EPA files:\n" + inventory(folder))
                except Exception:  # noqa: BLE001 - print diagnostics for any live failure, then re-raise
                    if (Path(td) / "ppis").exists():
                        print("Extracted EPA files:\n" + inventory(Path(td) / "ppis"), file=sys.stderr)
                    raise
    except ScopeError as e:
        print(f"BUILD FAILED: {e}", file=sys.stderr)
        return 2
    write_out(data, a.out)
    c, q = data["meta"]["counts"], data["meta"]["quality"]
    print(f"Wrote {c['products']} products ({c['active']} active), {c['ingredients']} ingredients, {c['moaGroups']} MoA groups -> {a.out}")
    skipped = {k: v for k, v in SKIPPED.items() if v}
    if skipped:
        print(f"Skipped malformed rows: {skipped}")
    print(f"Quality: percent present for {q['ingredientsWithPercent']} ingredient rows; {q['productsWithoutMoa']} products without an HRAC group")
    if data["meta"]["unmatchedMoa"]:
        print(f"Note: {len(data['meta']['unmatchedMoa'])} active ingredient(s) have no HRAC match: {data['meta']['unmatchedMoa'][:15]}")
    if data["meta"]["approximateMoa"]:
        print(f"Note: {len(data['meta']['approximateMoa'])} matched approximately (name contained): {data['meta']['approximateMoa'][:15]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
