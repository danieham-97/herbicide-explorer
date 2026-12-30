#!/usr/bin/env python3
"""Build public/data/*.json for the herbicide tool.

Sources
  * EPA Pesticide Product Information System (PPIS) Section 3 tables
    https://www.epa.gov/pesticides/PPISdata  (documented layout: REG_NR hub,
    PC_CODE -> CHEMNAME/CHEMCAS, code vocabularies)
  * HRAC Global Herbicide MoA Classification master list
    https://hracglobal.com/tools/2024-hrac-global-herbicide-moa-classification

Usage
  python pipeline/build_data.py --source fixtures   # offline test data (SAMPLE)
  python pipeline/build_data.py --source live       # download from EPA + HRAC

Standard library only, plus openpyxl when the HRAC list is an .xlsx.
The build fails loudly (non-zero exit) when expected columns are missing or the
result looks implausible, so a changed EPA/HRAC format never publishes bad data.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import re
import sys
import tempfile
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCOPE = json.loads((Path(__file__).resolve().parent / "scope.json").read_text())

PPLS_RECORD = "https://ordspub.epa.gov/ords/pesticides/f?p=PPLS:102:::NO::P102_REG_NUM:{reg}"
PPLS_SEARCH = "https://ordspub.epa.gov/ords/pesticides/f?p=PPLS:1"
CHEM_SEARCH = "https://ordspub.epa.gov/ords/pesticides/f?p=CHEMICALSEARCH:1"

# Words that describe the salt / ester form of an active ingredient. Stripped so
# "Glyphosate isopropylamine salt" matches HRAC's "Glyphosate".
FORM_WORDS = (
    r"isopropylamine|isopropyl amine|diglycolamine|dimethylamine|potassium|sodium|ammonium salt|"
    r"choline|triethylamine|trolamine|monoethanolamine|diethanolamine|"
    r"2-ethylhexyl ester|butoxyethyl ester|isooctyl ester|methyl ester|ethyl ester|ester|"
    r"salt|acid|n,n-bis\(3-aminopropyl\)methylamine|bapma|dga|ipa|dma"
)


class ScopeError(RuntimeError):
    pass


# --------------------------------------------------------------------------- IO
def read_table(path: Path) -> list[dict]:
    """Read a delimited text table with a header row. Keys upper-cased.

    The delimiter is the most frequent of , | tab ; in the header line (more reliable than
    sniffing a sample). Rows with extra or missing fields never crash: extras are folded into
    the last column and short rows are padded, so one malformed line can't sink the build.
    """
    raw = path.read_bytes().decode("utf-8-sig", errors="replace")
    lines = raw.splitlines()
    header_line = next((ln for ln in lines if ln.strip()), "")
    delim = max(",|\t;", key=header_line.count)
    if header_line.count(delim) == 0:
        raise ScopeError(f"{path.name}: no delimiter found in header line {header_line[:120]!r}")
    rdr = csv.reader(io.StringIO(raw), delimiter=delim)
    header = [h.strip().upper() for h in next(rdr, [])]
    rows = []
    for rec in rdr:
        if not any(c.strip() for c in rec):
            continue
        if len(rec) > len(header):
            rec = rec[: len(header) - 1] + [delim.join(rec[len(header) - 1:])]
        rec = rec + [""] * (len(header) - len(rec))
        rows.append({h: v.strip() for h, v in zip(header, rec)})
    return rows


def find_table(folder: Path, stem: str, required: tuple[str, ...]) -> list[dict]:
    hits = [p for p in folder.rglob("*") if p.is_file() and p.stem.upper() == stem]
    if not hits:
        raise ScopeError(f"Missing table {stem} in {folder}")
    rows = read_table(hits[0])
    if not rows:
        raise ScopeError(f"Table {stem} is empty")
    missing = [c for c in required if c not in rows[0]]
    if missing:
        raise ScopeError(
            f"Table {stem} is missing column(s) {missing}; found {sorted(rows[0])}. "
            "EPA may have changed the file layout - update pipeline/build_data.py."
        )
    return rows


# ------------------------------------------------------------------ HRAC / names
def norm_ai(name: str) -> str:
    s = name.lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(rf"\b({FORM_WORDS})\b", " ", s)
    s = re.sub(r"[^a-z0-9,\- ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -,")
    return s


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
    c_moa = col("moa") or col("global") or col("group")
    c_wssa = col("wssa") or col("legacy")
    c_desc = col("mode of action") if col("mode of action") != c_moa else None
    if not c_ai or not c_moa:
        raise ScopeError(f"HRAC columns not recognised: {header}")

    out: dict[str, dict] = {}
    for r in body:
        ai = str(r.get(c_ai) or "").strip()
        moa = str(r.get(c_moa) or "").strip()
        if not ai or not moa:
            continue
        codes = [m.strip() for m in re.split(r"[,/;&]| and ", moa) if m.strip()]
        out[norm_ai(ai)] = {
            "moa": codes,
            "wssa": str(r.get(c_wssa) or "").strip() if c_wssa else "",
            "desc": str(r.get(c_desc) or "").strip() if c_desc else "",
        }
    if len(out) < SCOPE["min_hrac_actives"] and not SCOPE.get("allow_small"):
        raise ScopeError(f"Only {len(out)} HRAC actives parsed - expected >= {SCOPE['min_hrac_actives']}")
    return out


def match_moa(name: str, hrac: dict[str, dict]) -> dict | None:
    n = norm_ai(name)
    if n in hrac:
        return hrac[n]
    # Whole-word containment either way ("dicamba" in "dicamba, sodium salt")
    for key, val in hrac.items():
        if re.search(rf"\b{re.escape(key)}\b", n) or re.search(rf"\b{re.escape(n)}\b", key):
            return val
    return None


# ------------------------------------------------------------------------ build
KEEP_UPPER = {"DF", "EC", "SL", "SC", "WG", "WDG", "WP", "EW", "ME", "ULV", "LV", "ODF", "XP", "GR", "DG", "SG",
              "FL", "AS", "CS", "II", "III", "IV", "EZ", "HC", "RTU", "RTS", "OD", "SE", "ZC", "EG"}


def smart_title(name: str) -> str:
    """Title-case an ALL-CAPS product name without mangling codes like 4SL, 2,4-D or DF."""
    if not name.isupper():
        return name

    def fix(m: re.Match) -> str:
        w = m.group(0)
        if any(c.isdigit() for c in w) or w in KEEP_UPPER or "." in w:
            return w
        if len(w) == 1:
            return w
        return w[0] + w[1:].lower()

    return re.sub(r"[A-Z0-9][A-Z0-9.,'&/-]*", fix, name)


def fmt_reg(reg: str) -> str:
    """Normalise to 'company-product' (leading zeros trimmed) for display."""
    parts = reg.strip().split("-")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return "-".join([str(int(parts[0])), str(int(parts[1])), *parts[2:]])
    return reg.strip()


def parse_date(s: str) -> str | None:
    s = s.strip()
    for f in ("%Y%m%d", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(s, f).date().isoformat()
        except ValueError:
            continue
    return None


def build(folder: Path, hrac_path: Path, sample: bool, sources: list[dict]) -> dict:
    product = find_table(folder, "PRODUCT", ("REG_NR", "PROD_NAME"))
    formula = find_table(folder, "FORMULA", ("REG_NR", "PC_CODE"))
    prodtype = find_table(folder, "PRODTYPE", ("REG_NR", "TYPE_CODE"))
    typename = find_table(folder, "TYPENAME", ("TYPE_CODE", "TYPE_DESC"))
    chemname = find_table(folder, "CHEMNAME", ("PC_CODE", "PC_NAME"))
    chemcas = find_table(folder, "CHEMCAS", ("PC_CODE", "CAS_NR"))
    company = find_table(folder, "COMPANY", ("CO_NR", "CO_NAME"))
    formname = find_table(folder, "FORMNAME", ("FORM_CODE", "FORM_DESC"))
    toxname = find_table(folder, "TOXNAME", ("TOX_CODE", "TOX_DESC"))
    sitename = find_table(folder, "SITENAME", ("SITE_CODE", "SITE_DESC"))
    prodsite = find_table(folder, "PRODSITE", ("REG_NR", "SITE_CODE"))
    pestname = find_table(folder, "PESTNAME", ("PEST_CODE", "PEST_DESC"))
    prodpest = find_table(folder, "PRODPEST", ("REG_NR", "PEST_CODE"))
    hrac = load_hrac(hrac_path)

    herb_types = {r["TYPE_CODE"] for r in typename if re.search(SCOPE["type_pattern"], r["TYPE_DESC"], re.I)}
    if not herb_types:
        raise ScopeError("No herbicide pesticide-type code found in TYPENAME")
    herb_regs = {r["REG_NR"] for r in prodtype if r["TYPE_CODE"] in herb_types}

    names = {}
    for r in chemname:  # prefer the first (primary) name per PC_CODE
        names.setdefault(r["PC_CODE"], r["PC_NAME"])
    cas = {}
    for r in chemcas:
        cas.setdefault(r["PC_CODE"], r["CAS_NR"])
    companies = {r["CO_NR"].lstrip("0") or "0": r["CO_NAME"] for r in company}
    forms = {r["FORM_CODE"]: r["FORM_DESC"] for r in formname}
    tox = {r["TOX_CODE"]: r["TOX_DESC"] for r in toxname}
    sites = {r["SITE_CODE"]: r["SITE_DESC"] for r in sitename}
    pests = {r["PEST_CODE"]: r["PEST_DESC"] for r in pestname}

    by_reg_ai: dict[str, list] = {}
    for r in formula:
        by_reg_ai.setdefault(r["REG_NR"], []).append(r)
    by_reg_site: dict[str, set] = {}
    for r in prodsite:
        by_reg_site.setdefault(r["REG_NR"], set()).add(sites.get(r["SITE_CODE"], r["SITE_CODE"]))
    by_reg_pest: dict[str, set] = {}
    for r in prodpest:
        by_reg_pest.setdefault(r["REG_NR"], set()).add(pests.get(r["PEST_CODE"], r["PEST_CODE"]))

    products, unmatched = [], set()
    for r in product:
        reg = r["REG_NR"]
        if reg not in herb_regs:
            continue
        co_nr = reg.split("-")[0].lstrip("0") or "0"
        ais = []
        for f in by_reg_ai.get(reg, []):
            nm = names.get(f["PC_CODE"], f["PC_CODE"])
            m = match_moa(nm, hrac)
            if not m:
                unmatched.add(nm)
            try:
                pct = float(f.get("PC_PCT", ""))
            except ValueError:
                pct = None
            ais.append({
                "pc": f["PC_CODE"], "name": nm, "cas": cas.get(f["PC_CODE"], ""),
                "pct": pct, "moa": (m or {}).get("moa", []),
            })
        can = parse_date(r.get("CAN_DATE", ""))
        status = "Cancelled" if can or r.get("CT_CODE") else "Active"
        disp = fmt_reg(reg)
        products.append({
            "reg": disp,
            "name": smart_title(r["PROD_NAME"]),
            "company": companies.get(co_nr, f"Company {co_nr}"),
            "companyNo": co_nr,
            "status": status,
            "regDate": parse_date(r.get("APPR_DATE", "")),
            "canDate": can,
            "rup": r.get("RUP_FLAG", "").upper() == "Y",
            "tox": tox.get(r.get("TOX_CODE", ""), ""),
            "form": forms.get(r.get("FORM_CODE", ""), ""),
            "ais": ais,
            "moa": sorted({c for a in ais for c in a["moa"]}, key=lambda x: (len(x), x)),
            "sites": sorted(by_reg_site.get(reg, [])),
            "pests": sorted(by_reg_pest.get(reg, [])),
            "pplsUrl": PPLS_RECORD.format(reg=disp),
        })

    if len(products) < SCOPE["min_products"] and not SCOPE.get("allow_small"):
        raise ScopeError(f"Only {len(products)} herbicide products found - expected >= {SCOPE['min_products']}")
    products.sort(key=lambda p: p["name"].lower())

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
        for code in v["moa"]:
            g = moa_groups.setdefault(code, {"code": code, "wssa": v["wssa"], "desc": v["desc"]})
            g["wssa"] = g["wssa"] or v["wssa"]
            g["desc"] = g["desc"] or v["desc"]
    moa = sorted(moa_groups.values(), key=lambda g: (len(g["code"]), g["code"]))

    meta = {
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "sample": sample,
        "counts": {"products": len(products), "active": sum(p["status"] == "Active" for p in products),
                   "ingredients": len(ingredients), "moaGroups": len(moa)},
        "unmatchedMoa": sorted(unmatched),
        "sources": sources,
        "pplsSearchUrl": PPLS_SEARCH,
    }
    return {"products": products, "ingredients": ingredients, "moa": moa, "meta": meta}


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


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 - fixed https sources
        return r.read()


def page_links(page_url: str) -> list[tuple[str, str]]:
    p = _Links()
    p.feed(http_get(page_url).decode("utf-8", errors="replace"))
    return [(urljoin(page_url, h), t) for h, t in p.links if h]


def discover(page_url: str, pattern: str) -> list[str]:
    return [u for u, _ in page_links(page_url) if re.search(pattern, u, re.I)]


def fetch_hrac(work: Path) -> tuple[Path, str]:
    """Download the HRAC master list.

    HRAC serves downloads through getdoc.php?file=... links that often have NO .xlsx
    extension, so candidates are chosen by 'master list' in the href or link text,
    preferring the lighter 'without molecular structures' file. Each candidate is
    verified to be a real .xlsx (zip magic) before use; configured fallback URLs follow.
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
        return path, u
    seen = "\n  ".join(f"{t!r} {u}" for u, t in links[:30]) or "(none)"
    raise ScopeError("Could not download the HRAC master list.\n  Tried:\n  " + "\n  ".join(tried or ["(no candidates)"]) + f"\n  Links seen on page:\n  {seen}")


def fetch_live(work: Path) -> tuple[Path, Path, list[dict]]:
    now = dt.date.today().isoformat()
    ppis_dir = work / "ppis"
    ppis_dir.mkdir()
    zips = discover(SCOPE["ppis_page"], r"\.zip$")
    if not zips:
        raise ScopeError(f"No .zip links found on {SCOPE['ppis_page']}; EPA may have restructured the page.")
    got = 0
    for z in zips:
        if not re.search(SCOPE["ppis_zip_pattern"], z, re.I):
            continue
        with zipfile.ZipFile(io.BytesIO(http_get(z))) as zf:
            zf.extractall(ppis_dir / Path(z).stem)
        got += 1
    if not got:
        raise ScopeError("No PPIS zip matched ppis_zip_pattern. Links found:\n  " + "\n  ".join(zips))
    hrac_path, hrac_url = fetch_hrac(work)
    srcs = [
        {"name": "EPA Pesticide Product Information System (PPIS), FIFRA Section 3", "url": SCOPE["ppis_page"], "retrieved": now},
        {"name": "HRAC Global Herbicide MoA Classification master list", "url": hrac_url, "retrieved": now},
        {"name": "EPA Pesticide Product Label System (record links)", "url": PPLS_SEARCH, "retrieved": now},
    ]
    return ppis_dir, hrac_path, srcs


def inventory(folder: Path) -> str:
    """List extracted files with their first line, so a layout mismatch is diagnosable from the log."""
    lines = []
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            head = p.read_bytes()[:900].decode("utf-8", "replace").splitlines()[:3]
            lines.append(f"  {p.relative_to(folder)}  {p.stat().st_size:,} B")
            lines.extend(f"      | {h[:180]}" for h in head)
    return "\n".join(lines[:200]) or "  (no files extracted)"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", choices=("fixtures", "live"), default="live")
    ap.add_argument("--out", type=Path, default=ROOT / "public" / "data")
    a = ap.parse_args(argv)
    try:
        if a.source == "fixtures":
            SCOPE["allow_small"] = True
            data = build(FIXTURES, FIXTURES / "hrac_master.csv", True,
                         [{"name": "SAMPLE FIXTURE - fictional products, not EPA data", "url": "", "retrieved": dt.date.today().isoformat()}])
        else:
            with tempfile.TemporaryDirectory() as td:
                try:
                    folder, hrac, srcs = fetch_live(Path(td))
                    data = build(folder, hrac, False, srcs)
                except Exception:  # noqa: BLE001 - print diagnostics for any live failure, then re-raise
                    if (Path(td) / "ppis").exists():
                        print("Extracted EPA files:\n" + inventory(Path(td) / "ppis"), file=sys.stderr)
                    raise
    except ScopeError as e:
        print(f"BUILD FAILED: {e}", file=sys.stderr)
        return 2
    write_out(data, a.out)
    c = data["meta"]["counts"]
    print(f"Wrote {c['products']} products ({c['active']} active), {c['ingredients']} ingredients, {c['moaGroups']} MoA groups -> {a.out}")
    if data["meta"]["unmatchedMoa"]:
        print(f"Note: {len(data['meta']['unmatchedMoa'])} active ingredient(s) have no HRAC match: {data['meta']['unmatchedMoa'][:8]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
