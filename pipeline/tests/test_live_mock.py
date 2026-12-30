"""Exercise the live-download path (link discovery, per-table zips, xlsx header detection and the
HRAC getdoc.php link shape) against a local mock server. This validates our logic with files in
EPA's real fixed-width format; the live workflow is what validates EPA's actual files."""
import csv
import io
import sys
import threading
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build_data as bd  # noqa: E402


def one_zip(stem):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(bd.FIXTURES / f"{stem.upper()}.TXT", f"{stem}.txt")  # real archives hold e.g. product.txt
    return buf.getvalue()


def make_xlsx():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["2026 HRAC Global Herbicide MoA Classification"])  # title row above the header
    ws.append([])
    ws.append(["Active ingredient", "HRAC Global MoA", "Legacy WSSA group", "Mode of action"])
    for r in list(csv.reader(open(bd.FIXTURES / "hrac_master.csv")))[1:]:
        ws.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def serve(files):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = files.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            if body is not None:
                self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))  # bypass proxy for localhost
    return srv, f"http://127.0.0.1:{srv.server_port}"


@pytest.fixture(autouse=True)
def _isolated_cache(monkeypatch, tmp_path_factory):
    monkeypatch.setattr(bd, "CACHE", tmp_path_factory.mktemp("cache"))
    monkeypatch.setattr(bd, "RETRY_DELAY", 0)


@pytest.fixture
def mock(monkeypatch):
    stems = bd.SCOPE["ppis_zips"]
    files = {f"/f/{s}.zip": one_zip(s) for s in stems}
    files["/ppis"] = ("".join(f'<a href="/f/{s}.zip">{s}</a>' for s in stems if s != "pestname") + '<a href="/f/site24c.zip">x</a>').encode()
    # pestname.zip is deliberately NOT linked on the page: the configured base URL must be the fallback.
    files["/base/pestname.zip"] = files["/f/pestname.zip"]
    files["/hrac"] = (b'<a href="/getdoc.php?file=2026-POSTER.pdf">poster</a>'
                      b'<a href="/getdoc.php?file=Master-List-WITH-Molecular-Structures_07-08-2026">2026 Master List with Molecular Structures.xlsx</a>'
                      b'<a href="/getdoc.php?file=Master-List-WITHOUT-molecular-structures-_-07-08-2026">2026 Master List without Molecular Structures.xlsx</a>')
    files["/getdoc.php?file=Master-List-WITHOUT-molecular-structures-_-07-08-2026"] = make_xlsx()
    files["/getdoc.php?file=Master-List-WITH-Molecular-Structures_07-08-2026"] = b"WRONG"
    srv, base = serve(files)
    monkeypatch.setitem(bd.SCOPE, "ppis_page", base + "/ppis")
    monkeypatch.setitem(bd.SCOPE, "ppis_base", base + "/base/{stem}.zip")
    monkeypatch.setitem(bd.SCOPE, "hrac_page", base + "/hrac")
    monkeypatch.setitem(bd.SCOPE, "hrac_fallback_urls", [])
    monkeypatch.setitem(bd.SCOPE, "allow_small", True)
    yield base
    srv.shutdown()


def test_live_path_end_to_end(mock, tmp_path):
    folder, hrac, srcs = bd.fetch_live(tmp_path)
    data = bd.build(folder, hrac, False, srcs)
    assert data["meta"]["sample"] is False and len(data["products"]) == 6
    triple = next(p for p in data["products"] if "Triple" in p["name"])
    assert triple["moa"] == ["5", "15", "27"] and [data["vocab"]["pests"][i] for i in triple["pests"]] == ["Annual broadleaf weeds", "Annual grasses"]
    assert triple["alts"] == ["Corn Triple Shot"]
    assert "WITHOUT" in srcs[1]["url"]  # prefers the lighter list, found despite having no .xlsx extension


def test_main_live_writes_files_and_prints_inventory(mock, tmp_path, capsys):
    assert bd.main(["--source", "live", "--out", str(tmp_path), "--inventory"]) == 0
    out = capsys.readouterr().out
    assert "Extracted EPA files" in out and "product.txt" in out
    assert (tmp_path / "products.json").exists()


def test_missing_zip_fails_clearly(mock, monkeypatch, tmp_path):
    monkeypatch.setitem(bd.SCOPE, "ppis_base", mock + "/nowhere/{stem}.zip")
    with pytest.raises(bd.ScopeError, match=r"Could not fetch/extract pestname\.zip"):
        bd.fetch_live(tmp_path)


def test_no_zip_links_fails_clearly(mock, monkeypatch, tmp_path):
    monkeypatch.setitem(bd.SCOPE, "ppis_page", mock + "/hrac")  # page with no zips
    with pytest.raises(bd.ScopeError, match="No .zip links"):
        bd.fetch_live(tmp_path)


def test_hrac_falls_back_when_page_has_no_links(monkeypatch, tmp_path):
    srv, base = serve({"/hrac": b"<html>blocked</html>", "/fallback.xlsx": make_xlsx()})
    monkeypatch.setitem(bd.SCOPE, "hrac_page", base + "/hrac")
    monkeypatch.setitem(bd.SCOPE, "hrac_fallback_urls", [base + "/fallback.xlsx"])
    _, url = bd.fetch_hrac(tmp_path)
    assert url.endswith("/fallback.xlsx")
    srv.shutdown()


def test_hrac_uses_cached_copy_when_site_blocks(monkeypatch, tmp_path, capsys):
    cache = tmp_path / "cache"
    monkeypatch.setattr(bd, "CACHE", cache)
    srv, base = serve({"/hrac": b"<html>bot check</html>", "/ok.xlsx": make_xlsx()})
    monkeypatch.setattr(bd, "http_get", lambda u, attempts=1, _g=bd.http_get: _g(u, 1))  # no sleeping between retries
    monkeypatch.setitem(bd.SCOPE, "hrac_page", base + "/hrac")
    # 1) a good download is saved as the last good copy
    monkeypatch.setitem(bd.SCOPE, "hrac_fallback_urls", [base + "/ok.xlsx"])
    bd.fetch_hrac(tmp_path)
    assert (cache / "hrac-master-list.xlsx").read_bytes()[:2] == b"PK"
    # 2) later the site only serves an HTML page: the cached copy is used, with a warning
    monkeypatch.setitem(bd.SCOPE, "hrac_fallback_urls", [])
    path, desc = bd.fetch_hrac(tmp_path / "second") if (tmp_path / "second").mkdir() is None else (None, None)
    assert path.read_bytes()[:2] == b"PK" and "cached copy" in desc
    assert "WARNING" in capsys.readouterr().err
    srv.shutdown()


def test_hrac_failure_message_is_diagnostic(monkeypatch, tmp_path):
    srv, base = serve({"/hrac": b'<a href="/x.html">Home</a>', "/bad": b"<html>not excel</html>"})
    monkeypatch.setitem(bd.SCOPE, "hrac_page", base + "/hrac")
    monkeypatch.setitem(bd.SCOPE, "hrac_fallback_urls", [base + "/bad"])
    with pytest.raises(bd.ScopeError) as e:
        bd.fetch_hrac(tmp_path)
    assert "not an .xlsx" in str(e.value) and "Links seen on page" in str(e.value)
    srv.shutdown()


def test_inventory_lists_files_and_first_lines(tmp_path):
    (tmp_path / "A.TXT").write_text("000001071739001976010119760622  X\nsecond\n")
    inv = bd.inventory(tmp_path)
    assert "A.TXT" in inv and "000001071739" in inv and "second" in inv
