# Herbicide Product Explorer

A searchable catalog of EPA-registered herbicide products with HRAC mode-of-action groups, plus printable **reference labels** and **reports**. Modeled on [whats-on-your-seed-v2](https://github.com/bzbradford/whats-on-your-seed-v2): a Python data pipeline writes static JSON, a static site reads it, and a weekly GitHub Action keeps it fresh. No server, no database.

> **Live data.** `public/data/` is rebuilt from the real EPA PPIS files and the HRAC master list by the GitHub Action (weekly, on demand, and after each push to the pipeline). The app shows a *SAMPLE DATA* banner only when `meta.sample` is true (fixtures).

## Quick start

```bash
pip install openpyxl pytest
python pipeline/build_data.py --source live      # EPA PPIS + HRAC -> public/data/*.json
python -m http.server -d public 8000             # open http://localhost:8000
python pipeline/build_data.py --source fixtures  # (re)build the sample data instead
python -m pytest pipeline/tests                  # pipeline tests
python tests/e2e.py                              # browser tests (needs playwright + Chrome, app served on :8765)
```

## Data sources

| Source | Used for |
|---|---|
| [EPA PPIS](https://www.epa.gov/pesticides/PPISdata) FIFRA Section 3 tables (12 zips, listed in `scope.json`) | products, **brand/alternate names** (`alt_prod_nm`), registrants, active ingredients and %, CAS, status, RUP, formulation, signal word, use sites, pests |
| [HRAC Global MoA master list](https://hracglobal.com/tools/classification-lookup) | mode-of-action group for each active ingredient |
| [EPA PPLS](https://ordspub.epa.gov/ords/pesticides/f?p=PPLS:1) | each product links to its official label record; labels are never copied |

Products are filtered to the "Herbicide" pesticide type. Active ingredients are matched to HRAC by normalized name: exact first, then enantiomer-agnostic (fluazifop-P-butyl = fluazifop-butyl), a few hand-checked aliases in `scope.json` (for EPA names that are chemical names or corrupted), then whole-word containment. Everything except an exact match is flagged *approximate*, and unmatched ingredients are listed on the *Sources & about* page. Many are legitimately not herbicide-MoA actives (copper salts, soaps, methyl bromide, plant growth regulators).

### The EPA files are fixed-width and headerless
PPIS Section 3 files have no delimiters or header row. Column positions in `LAYOUTS` (in `build_data.py`) come from EPA's data dictionary. `PC_PCT` carries an implied decimal point; the pipeline infers it from the data (max raw value 1,000,000 means 4 decimals) and verified against known labels (e.g. Liberty 280 SL = 24.5% glufosinate-ammonium). Wrapped or malformed lines are skipped and counted, and the build fails if more than 2% are bad. Every live run prints each file's first lines (`--inventory`) so a format change is diagnosable from the Actions log.

### Data files
`products.json` stores use sites and pests as integer ids into `vocab.json` (about 70% smaller); the app expands them on load. The label-record link is derived from `meta.pplsRecordUrl`.

### If hracglobal.com blocks the download
The workflow keeps the last good HRAC workbook in `pipeline/cache/` and uses it, with a warning in the log, when the site returns a bot-check page.

## What users can do

- **Start page:** big search box, live stats, popular ingredients and a tile for every HRAC group (with product counts). Searching or picking a tile switches to results; *Start over* returns here.
- **Products:** results sorted by best match when searching (exact and brand-name hits first), removable filter chips, "More filters" for company and restricted-use, and "Show more" paging. Search by name, EPA Reg. No., ingredient, CAS, company or pest; filter by status, HRAC group, company, use site, RUP; CSV export; shareable URLs.
- **Labels:** 4×6 or letter-width printable reference labels (name, reg. no., ingredients, HRAC group, RUP/signal word, optional CAS numbers, plus your own lot, size, storage notes).
- **Reports:** product comparison (up to 4), MoA rotation report (flags repeated groups, lets you add timing notes), and product summary. Print/save as PDF, or CSV/JSON.
- **Choose what goes in a report:** Minimal / Standard / Extended presets, or tick individual fields (company, registration and cancellation dates, RUP, signal word, formulation, ingredients with %, CAS, HRAC group and description, WSSA group, brand names, registered sites and pests, label link). An optional *Resistance resources* block points to the International Herbicide-Resistant Weed Database and HRAC. The choice is stored in the URL so it can be shared.
- **Search by brand name:** EPA registers many products under a code name (Enlist One is registered as "GF-3335"); brand names come from `alt_prod_nm`.

Reference labels and reports are marked as **not EPA-accepted labeling**. Do not remove that wording.

## Pipeline safeguards

`pipeline/build_data.py` exits non-zero, and so publishes nothing, if a required column is missing, a table is empty, no herbicide type is found, or the result is implausibly small (`min_products`, `min_hrac_actives` in `pipeline/scope.json`). The workflow only commits when the catalog actually changes.

## Known limits and next steps

- **Rates, REI, PHI and crop-specific directions are not in the data.** They exist only inside label PDFs, so they are deliberately not reported; reports link to the official PPLS record.
- **Resistance data:** weedscience.org's terms restrict automated bulk extraction, so only links and a citation are included, not its records.
- Some active ingredients (about 1,800 of 13,541 products, mostly non-herbicide-MoA actives) have no HRAC group.
- PPIS files are updated weekly; the workflow runs Tuesdays.
- Label links go to the PPLS record rather than straight to a PDF.
- State registration is **not** covered. Federal registration does not mean a product is legal in your state.
- Possible additions: EPA Endangered Species Act mitigation info (Bulletins Live! Two), state registration lookups.

## Layout

```
pipeline/   build_data.py, scope.json, fixtures/, cache/ (last good HRAC file), tests/
public/     index.html, app.js, styles.css, data/*.json   (deployed to GitHub Pages)
tests/      e2e.py (Playwright)
.github/workflows/data-update.yml
```
