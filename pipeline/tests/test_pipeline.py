import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import build_data as bd  # noqa: E402


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    out = tmp_path_factory.mktemp("out")
    assert bd.main(["--source", "fixtures", "--out", str(out)]) == 0
    return {p.stem: json.loads(p.read_text()) for p in out.glob("*.json")}


# ---------------------------------------------------------------- build results
def test_only_herbicides(data):
    names = [p["name"] for p in data["products"]]
    assert not any("Fungicide" in n for n in names)
    assert len(names) == 6


def test_display_name_prefers_ansi_over_trade_and_matches_moa(data):
    p = next(p for p in data["products"] if "Glyphosate" in p["name"])
    assert p["ais"][0]["name"] == "Glyphosate-isopropylammonium"  # not the Trade or IUPAC name
    assert p["moa"] == ["9"]
    atrazine = next(a for q in data["products"] for a in q["ais"] if a["pc"] == "900002")
    assert atrazine["name"] == "Atrazine"  # fixture lists the Trade name first; ANSI must win


def test_premix_collects_all_groups(data):
    p = next(p for p in data["products"] if "Triple" in p["name"])
    assert p["moa"] == ["5", "15", "27"]
    assert p["rup"] is True and p["tox"] == "Warning" and p["form"] == "Flowable concentrate"
    assert sum(a["pct"] for a in p["ais"]) == pytest.approx(42.9)


def test_cancelled_status_and_dates(data):
    p = next(p for p in data["products"] if "Cancelled" in p["name"])
    assert p["status"] == "Cancelled" and p["canDate"] == "2023-12-15"
    assert data["meta"]["counts"]["active"] == 5
    active = next(p for p in data["products"] if "Glyphosate" in p["name"])
    assert active["canDate"] is None and active["regDate"] == "2012-03-05"


def test_reg_number_company_cas_sites_pests(data):
    p = next(p for p in data["products"] if "Auxin" in p["name"])
    assert p["reg"] == "99999-3" and p["companyNo"] == "99999" and p["company"] == "Sample Agro Company A"
    assert "pplsUrl" not in p  # derived in the app from meta.pplsRecordUrl, to keep the file small
    assert data["meta"]["pplsRecordUrl"].format(reg=p["reg"]).endswith("P102_REG_NUM:99999-3")
    assert p["ais"][0]["cas"] == "104040-79-1"
    v = data["vocab"]
    assert all(isinstance(i, int) for i in p["sites"] + p["pests"])
    assert [v["sites"][i] for i in p["sites"]] == ["Corn (field)", "Fallow cropland"] and [v["pests"][i] for i in p["pests"]] == ["Annual broadleaf weeds"]


def test_alternate_brand_names(data):
    gly = next(p for p in data["products"] if "Glyphosate" in p["name"])
    assert gly["alts"] == ["Sample Brand Glyphosate Pro"]  # Inactive name excluded, caps title-cased
    assert next(p for p in data["products"] if "Triple" in p["name"])["alts"] == ["Corn Triple Shot"]
    assert not any("Fungicide Brand" in a for p in data["products"] for a in p["alts"])  # non-herbicide's alt names not loaded
    assert next(p for p in data["products"] if "Auxin" in p["name"])["alts"] == []
    assert all(a.lower() != p["name"].lower() for p in data["products"] for a in p["alts"])  # registered name not repeated


def test_hrac_blank_group_is_filled_from_block_above(tmp_path):
    """Merged cells in the workbook leave the group blank on later rows of a block."""
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Molecular Structure", "Active", "Mode of Action", "Chemical Class", "HRAC"])
    ws.append([None, "clethodim", "Inhibition of ACCase", "Cyclohexanedione", 1])
    ws.append([None, "fluazifop-P-butyl", None, "Aryloxyphenoxypropionate", None])
    ws.append([None, "quizalofop-P-ethyl", None, "Aryloxyphenoxypropionate", None])
    ws.append([None, "glyphosate", "Inhibition of EPSP synthase", "Glycine", 9])
    path = tmp_path / "h.xlsx"
    wb.save(path)
    h = bd.load_hrac(path)
    assert h["fluazifop-p-butyl"]["moa"] == ["1"] and h["fluazifop-p-butyl"]["desc"] == "Inhibition of ACCase"
    assert h["quizalofop-p-ethyl"]["moa"] == ["1"] and h["glyphosate"]["moa"] == ["9"]
    assert bd.HRAC_STATS["filled"] == 2


def test_sample_flag_and_no_unmatched(data):
    assert data["meta"]["sample"] is True
    assert data["meta"]["unmatchedMoa"] == []
    assert data["meta"]["quality"]["ingredientsWithPercent"] == "9/9"


def test_ingredient_counts(data):
    atrazine = next(i for i in data["ingredients"] if i["name"] == "Atrazine")
    assert atrazine["products"] == 1 and atrazine["moa"] == ["5"]


# ------------------------------------------------------------ real EPA record shapes
# Lines below are verbatim from EPA's live PPIS files, as seen in the first real workflow log.
REAL_PRODUCT = [
    "000001071739001976010119760622  SOUTHERN'S SOLUBLE OIL".ljust(102) + "F  N",
    "000001085129001976010119760622  SQUIRREL TEN-EIGHTY POISON".ljust(102) + "F  N",
]


def test_real_product_lines_parse(tmp_path):
    (tmp_path / "product.txt").write_text("\r\n".join(REAL_PRODUCT) + "\r\n")  # CRLF like a Windows-made file
    rows = list(bd.iter_table(tmp_path, "PRODUCT"))
    r = rows[0]
    assert r["REG_NR"] == "00000107173" and r["PROD_NAME"] == "SOUTHERN'S SOLUBLE OIL"
    assert r["APPR_DATE"] == "19760101" and r["CAN_DATE"] == "19760622"
    assert r["RUP_FLAG"] == "F" and r["COND_FLAG"] == "N"
    assert bd.parse_date(r["CAN_DATE"]) == "1976-06-22" and bd.parse_date("00000000") is None
    assert bd.fmt_reg(r["REG_NR"]) == "1-7173"


def test_real_prodsite_and_sitename_lines(tmp_path):
    (tmp_path / "prodsite.txt").write_text("00000300001540002705\n00000300001560202701\n")
    (tmp_path / "sitename.txt").write_text("010000000SMALL FRUITS (ALL OR UNSPECIFIED)\n010000001BERRY FARMS\n")
    ps = list(bd.iter_table(tmp_path, "PRODSITE"))
    assert ps[0]["REG_NR"] == "00000300001" and ps[0]["SITE_CODE"] == "540002705"
    assert bd.fmt_reg(ps[0]["REG_NR"]) == "3-1"
    sn = list(bd.iter_table(tmp_path, "SITENAME"))
    assert sn[0]["SITE_CODE"] == "010000000" and sn[0]["SITE_DESC"] == "SMALL FRUITS (ALL OR UNSPECIFIED)"
    assert bd.code(sn[0]["SITE_CODE"]) == "10000000"


# ---------------------------------------------------------------- guards and helpers
def test_layout_mismatch_fails_loudly(tmp_path):
    (tmp_path / "PRODUCT.TXT").write_text("\n".join("THIS IS NOT FIXED WIDTH DATA %d" % i for i in range(30)) + "\n")
    with pytest.raises(bd.ScopeError, match="layout mismatch"):
        list(bd.iter_table(tmp_path, "PRODUCT"))


def test_missing_table_and_empty_table(tmp_path):
    with pytest.raises(bd.ScopeError, match="Missing table"):
        list(bd.iter_table(tmp_path, "FORMULA"))
    (tmp_path / "FORMULA.TXT").write_text("\n\n")
    with pytest.raises(bd.ScopeError, match="empty"):
        list(bd.iter_table(tmp_path, "FORMULA"))


def test_live_thresholds_reject_tiny_result(monkeypatch):
    monkeypatch.delitem(bd.SCOPE, "allow_small", raising=False)
    with pytest.raises(bd.ScopeError, match="expected >="):
        bd.build(bd.FIXTURES, bd.FIXTURES / "hrac_master.csv", False, [])


def test_formatters():
    assert bd.fmt_cas("0038641940") == "38641-94-0"
    assert bd.fmt_cas("0001912249") == "1912-24-9"
    assert bd.fmt_cas("38641-94-0") == "38641-94-0" and bd.fmt_cas("") == ""
    assert bd.fmt_reg("00010701739") == "107-1739" and bd.fmt_reg("weird") == "weird"
    assert bd.parse_pct("41.0000") == 41.0
    assert bd.parse_pct("0400000", 4) == 40.0 and bd.parse_pct("0005000", 4) == 0.5  # real values from formula.txt
    assert bd.parse_pct("0400000") is None  # implied decimal unknown: refuse to guess a concentration
    assert bd.code("07") == "7" and bd.code("000") == "0" and bd.code("A1") == "A1"


def test_norm_ai():
    assert bd.norm_ai("Dicamba, diglycolamine salt") == "dicamba"
    assert bd.norm_ai("Glyphosate-isopropylammonium") == "glyphosate"
    assert bd.norm_ai("Glufosinate-ammonium") == "glufosinate"
    assert bd.norm_ai("2,4-D, 2-ethylhexyl ester") == "2,4-d"


def test_exact_match_beats_containment():
    hrac = {"mcpa": {"moa": ["4"]}, "mcpa-thioethyl": {"moa": ["4x"]}}
    entry, exact = bd.match_moa(["MCPA-thioethyl"], hrac)
    assert exact and entry["moa"] == ["4x"]
    entry, exact = bd.match_moa(["MCPA-butotyl"], hrac)
    assert not exact and entry["moa"] == ["4"]


def test_smart_title_keeps_codes():
    assert bd.smart_title("SAMPLE AUXIN 4SL HERBICIDE") == "Sample Auxin 4SL Herbicide"
    assert bd.smart_title("SAMPLE 2,4-D AMINE DF") == "Sample 2,4-D Amine DF"
    assert bd.smart_title("Already Mixed Case") == "Already Mixed Case"


def test_real_hrac_workbook_header_and_float_groups(tmp_path):
    """Header copied from the real 2026 workbook log: group column is just 'HRAC'; Excel stores 9 as 9.0."""
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["2026 HRAC Herbicide Master List"])
    ws.append(["Molecular Structure", "Active", "Mode of Action", "Chemical Class", "HRAC", "IUPAC", "Formula"])
    ws.append([None, "glyphosate", "Inhibition of EPSP synthase", "Glycine", 9.0, "N-(phosphonomethyl)glycine", "C3H8NO5P"])
    ws.append([None, "Atrazine", "Inhibition of photosynthesis at PS II", "Triazine", "5", "x", "y"])
    ws.append([None, "Pyroxasulfone", "VLCFA inhibitor", "Isoxazoline", "15 (K3)", "x", "y"])
    path = tmp_path / "h.xlsx"
    wb.save(path)
    h = bd.load_hrac(path)
    assert h["glyphosate"]["moa"] == ["9"] and h["glyphosate"]["desc"] == "Inhibition of EPSP synthase"
    assert h["atrazine"]["moa"] == ["5"] and h["pyroxasulfone"]["moa"] == ["15"]


def test_infer_pct_decimals_only_when_unambiguous():
    assert bd.infer_pct_decimals(1_000_000, 0) == 4
    assert bd.infer_pct_decimals(999_999, 0) is None      # no 100% product seen: can't tell
    assert bd.infer_pct_decimals(1_000_000, 3) is None    # values above 100%: wrong guess
    assert bd.infer_pct_decimals(9_999_999, 5) is None


def test_malformed_rows_skipped_and_counted_but_wholesale_garbage_fails(tmp_path):
    ok = "{:06d}{}".format(1, "PRATT LABORATORIES")
    lines = [ok, "HEZE C WRAPPED NAME LINE", "{:06d}OTHER CO".format(2)] + ["{:06d}CO".format(i) for i in range(3, 400)]
    (tmp_path / "COMPANY.TXT").write_text("\n".join(lines) + "\n")
    rows = list(bd.iter_table(tmp_path, "COMPANY"))
    assert len(rows) == 399 and bd.SKIPPED["COMPANY"] == 1 and rows[0]["CO_NAME"] == "PRATT LABORATORIES"
    (tmp_path / "COMPANY.TXT").write_text("\n".join(["garbage line %d" % i for i in range(50)]) + "\n")
    with pytest.raises(bd.ScopeError, match="layout mismatch"):
        list(bd.iter_table(tmp_path, "COMPANY"))


def test_hrac_enantiomer_and_alias_matching():
    h = {"fluazifop-butyl": {"moa": ["1"]}, "quizalofop-ethyl": {"moa": ["1"]}, "dichlorprop-p": {"moa": ["4"]}}
    assert bd.match_moa(["Fluazifop-P-butyl"], h) == ({"moa": ["1"]}, False)  # flagged approximate
    q = "Propanoic acid, 2-?4-?(6-chloro-2-quinoxalinyl)oxyphenoxyU-, ethylester, (R)-"  # corrupted name as published by EPA
    assert bd.match_moa([q], h)[0] == {"moa": ["1"]}
    assert bd.match_moa(["2-Ethylhexyl (R)-2-(2,4-dichlorophenoxy)propionate"], h)[0] == {"moa": ["4"]}
    assert bd.match_moa(["Chloropicrin"], h)[0] is None  # genuinely not a herbicide MoA: stays unclassified


def test_company_names_are_tidied():
    assert bd.smart_company("SCOTTS COMPANY, THE") == "Scotts Company, The"
    assert bd.smart_company("PBI/GORDON CORPORATION") == "PBI/Gordon Corporation"
    assert bd.smart_company("CORTEVA AGRISCIENCE, LLC") == "Corteva Agriscience, LLC"
    assert bd.smart_company("J. R. SIMPLOT COMPANY") == "J. R. Simplot Company"
    assert bd.smart_company("BASF CORPORATION") == "BASF Corporation"
    assert bd.smart_company("Already Mixed Case Inc") == "Already Mixed Case Inc"
    assert bd.smart_company("EAU CLAIRE CO-OP OIL COMPANY") == "Eau Claire Co-Op Oil Company"
