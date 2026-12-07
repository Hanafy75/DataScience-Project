# CS414 Track 6 — Project Handoff & Context Guide

> **For teammates and AI assistants:** Read this file first before scanning the codebase. It summarizes the exact file map, schema, completed work (Stages 1–2), and what remains (Stages 3–5).

## 1. Hard Rules (from CS414 Guidelines)
- **Relative paths only** (no `C:\...`, no Google Drive `/content/drive/...`). Run everything from `cs414-job-market/`.
- **Never edit `data/raw/`**. All changes must be programmatic.
- **Fixed random seeds** (`SEED = 42` in `notebook.ipynb`) for any sampling, splitting, or stochastic imputation.
- **Reproducible `notebook.ipynb`**: must pass **Restart Kernel and Run All Cells** with zero errors and no live API calls when `data/raw/` is present.
- **AI disclosure**: mark AI-assisted code with `# AI-assisted` and log tool/task/changes/verification in the report's **AI-Use Log** appendix. Every member must be able to explain every line orally.

---

## 2. Repository Map

| Path | Stage | Role | Status |
|---|---|---|---|
| `fetch_data.py` | 1 (Gather) | Downloads Source A + Source B, joins on 2025 World Bank data. Exports `audit_table`, `merge_with_worldbank`. | Complete |
| `cleaning.py` | 2 (Clean) | Pure functions for all cleaning steps. Main entry: `clean_postings(raw_postings, world_bank_table)`. | Complete |
| `notebook.ipynb` | 2+ (Runner) | Currently executes Stage 2 cleaning, verification checks, and before/after audits. **Append Stages 3–5 here.** | Stage 2 done |
| `requirements.txt` | All | Pinned Python 3.13 packages (`pandas==3.1.2`, `pyarrow==26.0.1`, `numpy==2.3.5`, `matplotlib==3.10.8`, etc.). Add new stage packages here. | Up to date |
| `README.md` | All | Sources, licences (incl. GeoNames CC BY 4.0), and run instructions. **Needs final research question at top.** | Stage 2 done |
| `data/raw/job_postings_with_salaries_2026_10.parquet` | 1 | 10,000 raw job postings from Hugging Face (pinned revision `f7e175a...`). | Untouched |
| `data/raw/worldbank_*.json` | 1 | World Bank API v2 responses (`NY.GDP.PCAP.PP.CD`, `PA.NUS.PPP`, `PA.NUS.FCRF`, country list). | Untouched |
| `data/raw/cities15000.zip`, `geonames_countryInfo.txt` | 2 | GeoNames gazetteer (cities ≥15k pop, CC BY 4.0) used by `cleaning.py` for country lookup. | Untouched |
| `data/processed/worldbank_indicators.parquet` | 1 | 296 countries × 3 years (2023–2025) = 888 rows. | Input to Stage 2 |
| `data/processed/postings_with_worldbank.parquet` | 1 | Raw merged table (10,000 × 36). Used only for `audit_before_cleaning.csv`. **Do not use for analysis.** | Superseded |
| `data/processed/postings_cleaned.parquet` | 2 | **Start Stages 3–5 here.** Cleaned table (**9,998 rows × 52 columns**). | **Current output** |
| `data/processed/audit_before_cleaning.csv` | 2 | Column types & missingness before cleaning (36 cols). | Ready for report |
| `data/processed/audit_after_cleaning.csv` | 2 | Column types & missingness after cleaning (52 cols). | Ready for report |
| `data/processed/cleaning_report.csv` | 2 | Exact row/action counts per cleaning step. | Ready for report |

---

## 3. What Stage 2 (`cleaning.py`) Already Did
Measured from `data/processed/cleaning_report.csv` (input: `10,000` rows → output: `9,998` rows):

1. **Types & categories** (`standardize_types_and_categories`): `ats`, `workplace_type`, `employment_type`, `seniority`, `salary_currency`, `salary_period`, `salary_source`, `language_base` cast to lowercase `category`; `country_code` and `salary_currency` uppercased; numeric salary cols cast via `pd.to_numeric`.
2. **Text** (`clean_text_columns`): HTML unescaped, whitespace collapsed, empty strings converted to `NaN`.
3. **Dates** (`parse_dates`): `posted_at` and `first_seen_at` converted to `datetime64[us, UTC]`; added `posting_age_days` relative to `2026-10-09`.
4. **Duplicates** (`remove_duplicates`): **2** exact duplicates (ignoring `job_id`, `url`, `apply_url`, `first_seen_at`) removed (`keep="first"`).
5. **Salary regex** (`extract_salary_bounds` / `parse_salary_text`): Re-extracted min/max from `salary_text` across US/EU/space/`k` formats. Agreed with publisher's `salary_min`/`salary_max` (within 1%) on **9,690** rows; **16** disagreed (publisher structured value kept); **292** had unparseable/missing text.
6. **Validation & annualization** (`validate_and_annualize_salary`): **4** implausible salaries set to `NaN` (`salary_valid == False`). Annualized using `HOURS_PER_YEAR = 2080` for hourly (**2,139** postings). Flagged **581** hourly postings that are `part-time`/`temporary`/`internship`/`contract` in `part_time_hourly` (sensitivity check in `notebook.ipynb` shows median drops from `52,000` to `48,084` if 1,040 h is used).
7. **Outliers** (`flag_salary_outliers`): Flagged **4** extreme salaries using `3.0 × IQR` on `log(salary_mid_annual_clean)` per currency. **Kept in dataset** to avoid downward bias on senior pay.
8. **Country recovery** (`fill_country_from_location`): `WORLDWIDE` set to `NaN`. Filled **1,165** of **1,545** missing `country_code` values in two layers: **1,062** by regex rules + **103** by GeoNames gazetteer (99.5% accuracy when tested on labelled rows). **382** remain `NaN` (mostly plain `Remote`, `Hybrid`, `EMEA`). World Bank 2025 join re-run → **9,614** postings matched (up from `8,451`).
9. **Tech scope flag** (`add_tech_flag`): Added `is_tech_title` (**1,364** rows = 13.6%), covering software, data, AI/ML, cloud, security, DevOps, QA, IT, UI/UX, React/frontend/mobile, architects, engineering managers, and Technical Program/Project Managers (excluding non-tech engineering like mechanical/civil/sales/safety/mining). **All 9,998 rows are retained** in `postings_cleaned.parquet` so the dataset satisfies the PDF's *"several thousand rows"* volume rule; filter `df[df["is_tech_title"]]` when scoping to tech-only analysis.

---

## 4. Columns Added in `postings_cleaned.parquet` (16 new columns)
Load with `pd.read_parquet("data/processed/postings_cleaned.parquet")` (**never CSV**, because Namibia's `country_code` `"NA"` becomes `NaN` in CSV):

- `language_base` (`category`): Base ISO language (e.g. `en-GB` → `en`).
- `posting_age_days` (`float64`): Days before `2026-10-09`.
- `salary_min_regex`, `salary_max_regex` (`float64`), `salary_regex_agrees` (`bool`): Regex extraction & comparison against publisher fields.
- `salary_min_clean`, `salary_max_clean` (`float64`), `salary_bounds_source` (`str`: `"regex"` | `"publisher"` | `"none"`): Final per-period bounds.
- `salary_valid` (`bool`): Whether pay passed `PLAUSIBLE_PAY` bounds for its `salary_period`.
- `salary_min_annual_clean`, `salary_max_annual_clean`, `salary_mid_annual_clean` (`float64`): Annualized pay **still in original `salary_currency`** (not yet USD/PPP converted!).
- `part_time_hourly` (`bool`): `True` for hourly postings with `part-time`/`temporary`/`internship`/`contract` `employment_type`.
- `salary_outlier` (`bool`): `True` for extreme log-IQR outliers (4 rows).
- `country_code_source` (`str`: `"original"` | `"inferred_by_rules"` | `"inferred_by_gazetteer"` | `"unknown"`): Provenance for sensitivity checks.
- `is_tech_title` (`bool`): `True` for tech roles (`1,364` rows).

---

## 5. What Still Needs to Be Done (Stages 3–5)

### Stage 3 — Currency/PPP Normalization, Feature Extraction & Missing-Value Imputation
- **Currency → Local → International $ (PPP):** `salary_mid_annual_clean` is still in `salary_currency`, which does not always match `country_code` (e.g. Canadian jobs paid in USD). Convert `salary_currency` → local currency using `wb_official_exchange_rate`, then divide by `wb_ppp_conversion_factor` to get comparable international $.
- **Years of experience (agreed imputation variable):** `seniority` is 93.6% missing. Extract years of experience via regex from `description` (~46% of postings mention it, per `README.md`), visualize missingness (e.g. `missingno`), and **compare at least two imputation methods** (e.g. `SimpleImputer` vs `KNNImputer` or group-based by `seniority`/role) with a **before-and-after distribution plot** and justification.
- **Skill extraction (Track 6 requirement):** Count/extract technical skills from `description`.

### Stage 4 — EDA, Statistics & Visualization
- Formulate a specific, testable research question (and add it to `README.md` + `notebook.ipynb`).
- Descriptive summaries + **at least one correlation (Pearson/Spearman) or hypothesis test (`scipy.stats`)** comparing salaries across countries / GDP per capita (PPP) / skills / seniority, interpreted in plain language.
- **At least 4 honest charts** (Matplotlib/Seaborn) with labelled axes and units.
- Run sensitivity checks using `part_time_hourly`, `salary_outlier`, and `country_code_source` (`inferred_by_*`).

### Stage 5 — Ethics, Report (8–10 pages PDF) & Presentation (12 min + 7 min Q&A)
- **Dataset-specific ethics** (must name exact **column**, **group**, and **decision**):
  - `country_code`: `Remote`/`Hybrid` rows (`382`) left as `unknown` instead of assuming `US`; GeoNames tie-breaking favors countries with more postings (mostly `US`), misclassifying a few non-US cities (`Cambridge`, `Vienna`).
  - `salary_mid_annual_clean` & `part_time_hourly`: 2,080 h assumption overstates yearly pay for `581` part-time/contract/internship hourly roles; `4` extreme outliers flagged rather than dropped to avoid understating senior pay.
  - `is_tech_title`: Title-only keyword rule (`1,364` rows) misses unusual titles and excludes non-software engineering.
  - `wb_year`: 2025 World Bank indicators joined to Oct 2026 postings (1-year lag); Taiwan (`TW`) not in World Bank data.
  - Source sampling bias: ~69% US, 10 ATS platforms only, only postings that advertise pay.
