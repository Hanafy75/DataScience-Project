<!-- AI-assisted draft (data-gathering sections). Review, reword in your own words, and record it in the AI-Use Log. -->

# CS414 Semester Project — Track 6: Tech job market & economy

> **Project description:** to be written by the team once the research question is final.

## How to run

```bash
pip install -r requirements.txt
python fetch_data.py          # or, in the notebook's first cell: %run fetch_data.py
```

Run it from this folder: every path is relative to it. The script downloads both sources into
`data/raw/`, then writes the joined tables to `data/processed/`. A file already in `data/raw/` is
not downloaded again, so re-running the notebook makes no API calls. Delete a raw file to fetch it
fresh. No API key is needed.

**Submission:** the ZIP includes `data/raw/` (about 35 MB) as well as the script, so "run all" works
on the grader's machine without depending on Hugging Face or the World Bank API being reachable.

## Data sources

| | Source A: job postings | Source B: World Bank indicators |
|---|---|---|
| What | 10,000 job postings with advertised salaries | GDP per capita (PPP), PPP conversion factor, official exchange rate, per country |
| Where | Hugging Face: [minmaxxxer/job-postings-with-salaries-2026-10](https://huggingface.co/datasets/minmaxxxer/job-postings-with-salaries-2026-10) | [World Bank API v2](https://datahelpdesk.worldbank.org/knowledgebase/articles/889392), World Development Indicators |
| Version | Revision `f7e175a0e6137f0c7fb28cd9d6c33f0a94cad7ab` (2026-10-18), pinned in `fetch_data.py` | Database last updated 2026-11-11; years 2023–2025 |
| Retrieved | 2026-12-07 | 2026-12-07 |
| Format | Parquet, 34.4 MB | JSON, one file per indicator plus the country list |
| How | One file download | One request per indicator covering all countries (never one request per row) |
| Licence | Research-use licence (quoted below) | [CC BY 4.0](https://datacatalog.worldbank.org/public-licenses?fragment=cc), as stated on the [WDI catalogue page](https://datacatalog.worldbank.org/search/dataset/0037712/World-Development-Indicators) |

### Licences

**Source A**, quoted in full from the dataset's `LICENSE` file:

> Job descriptions, titles and other posting text remain the property of the employers that
> published them on their public career sites. This compilation (the selection, normalized fields
> and annual pay equivalents) may be used for research, analysis, teaching and model development.
> Do not republish the postings as job listings of your own.

A university course project is research and teaching use. We do not republish the postings.

**Source B:** World Bank World Development Indicators, licensed Creative Commons Attribution 4.0
(CC BY 4.0). The licence asks users "to give appropriate credit (attribution) and indicate if they
have made any changes". Attribution: *The World Bank, World Development Indicators (accessed
2026-12-07)*. Change made: the JSON responses were reshaped into a table and joined to the
postings; no values were altered.

**Source C (cleaning stage only):** GeoNames, `cities15000.zip` (cities with 15,000+ inhabitants) and
`countryInfo.txt`, from https://download.geonames.org/export/dump/, licensed CC BY 4.0. Attribution:
*GeoNames, https://www.geonames.org (accessed 2026-12-07)*. Used only to find the country of a posting from
its location text; saved untouched in `data/raw/`.

### World Bank indicators used

| Code | Column in our tables | Meaning |
|---|---|---|
| `NY.GDP.PCAP.PP.CD` | `gdp_per_capita_ppp` | GDP per capita, PPP (current international $) |
| `PA.NUS.PPP` | `ppp_conversion_factor` | Local currency units per international $. Salary in local currency ÷ this = salary in international $ |
| `PA.NUS.FCRF` | `official_exchange_rate` | Local currency units per US$, yearly average |

The country list (`/v2/country`) adds each country's ISO codes, name, region and income level.

## Files

```
fetch_data.py                                 downloads both sources and joins them
data/raw/                                     exactly as downloaded — never edit
  job_postings_with_salaries_2026_10.parquet    Source A
  worldbank_countries.json                      country list (296 entries, 79 of them aggregates)
  worldbank_NY.GDP.PCAP.PP.CD.json              Source B, one file per indicator
  worldbank_PA.NUS.PPP.json
  worldbank_PA.NUS.FCRF.json
data/processed/                               produced by fetch_data.py
  worldbank_indicators.parquet                  one row per country and year (296 × 3 = 888 rows)
  postings_with_worldbank.parquet               the postings joined to the 2025 indicators (10,000 rows × 36 columns)
  audit_postings_raw.csv                        type and missing count per column, before any cleaning
```

Read the Parquet files with `pd.read_parquet(path)`. Parquet keeps the column types and stores
Namibia's code `NA` as text; a CSV read by pandas would turn it into a missing value.

## The main dataset (Source A)

**How it was collected (from the dataset card).** Postings were read from employers' own public
career sites through 10 applicant-tracking systems (Greenhouse 3,589, Workday 2,630, Ashby 2,051,
Breezy HR 723, SmartRecruiters 510, Recruitee 218, Teamtailor 124, Lever 109, Workable 32,
Personio 14), not from job boards. The file is a random draw, at most 3 jobs per company, of jobs
that were open on 9 October 2026, posted in the previous 30 days, **and stated their pay** in one of
8 currencies. It covers 5,597 companies, with posting dates from 2026-09-09 to 2026-10-09.

**Sampling.** We use all 10,000 rows and do no sampling of our own. The publisher's sample is
described above.

**Coverage.** Postings come from 48 countries (49 codes, counting `WORLDWIDE`). The US has 6,872 rows, Canada 538, the UK 271
and the Netherlands 142; no other country has more than 110. 1,545 rows have no country code.
Salaries are in USD (8,473), EUR (632), CAD (480), GBP (298), AUD (58), PLN (43), NZD (15) and CHF
(1), and are stated per year (7,487), hour (2,141), month (352), week (19) or day (1).

### Columns

Missing % is measured on the raw file (`data/processed/audit_postings_raw.csv`).

| Column | Type | Missing % | Description |
|---|---|---|---|
| `job_id` | text | 0 | Posting identifier |
| `title` | text | 0 | Job title as posted |
| `company` | text | 0 | Employer name |
| `company_id` | text | 0 | Applicant-tracking system and company, e.g. `greenhouse:jetbrains` |
| `ats` | text | 0 | Applicant-tracking system the posting was read from (10 values) |
| `department` | text | 31.8 | Department, when the employer gives one |
| `location` | text | 0.1 | Location text as posted, e.g. `Remote, United States`, `London` |
| `city` | text | 69.8 | City, when identified |
| `region` | text | 72.6 | State or region, when identified |
| `country_code` | text | 15.4 | Two-letter ISO country code; also contains the non-country value `WORLDWIDE` |
| `workplace_type` | text | 53.5 | `remote`, `hybrid` or `onsite` |
| `employment_type` | text | 32.4 | `full-time`, `part-time`, `contract`, `temporary`, `internship`, `apprenticeship`, `other` |
| `seniority` | text | 93.6 | `entry`, `mid`, `senior`, `executive`, `internship` — only when the posting states it |
| `salary_min` | number | 0.2 | Lower pay bound, in `salary_currency` per `salary_period` |
| `salary_max` | number | 0.2 | Upper pay bound, same units |
| `salary_currency` | text | 0 | One of 8 currency codes |
| `salary_period` | text | 0 | `year`, `month`, `week`, `day`, `hour` |
| `salary_text` | text | 2.5 | The pay as the posting wrote it, e.g. `$198,050 - $233,000`, `75 000-95 000 CAD` |
| `salary_source` | text | 0 | `ats` (the system's pay fields) or `description` (parsed from the posting text) |
| `salary_min_annual` | number | 0.2 | `salary_min` turned into a yearly amount by the publisher (hour × 2080, day × 260, week × 52, month × 12) |
| `salary_max_annual` | number | 0.2 | `salary_max`, same rule |
| `posted_at` | text (timestamp) | 0 | When the employer posted the job, e.g. `2026-10-09T08:16:00Z` |
| `first_seen_at` | text (timestamp) | 0 | When the publisher first saw it |
| `language` | text | 58.7 | Language of the posting, e.g. `en`, `fr`, `en-GB` |
| `url` | text | 0 | Link to the posting |
| `apply_url` | text | 0 | Link to apply |
| `description` | text | 0 | Full posting text (the publisher removed emails and phone numbers) |

## The join (Source A + Source B)

`postings_with_worldbank.parquet` is the postings left-joined to the **2025** World Bank values on
`country_code` = World Bank two-letter code. The World Bank columns carry a `wb_` prefix:
`wb_iso2`, `wb_iso3`, `wb_country_name`, `wb_region`, `wb_income_level`, `wb_year`,
`wb_gdp_per_capita_ppp`, `wb_ppp_conversion_factor`, `wb_official_exchange_rate`.

- **8,451 postings matched a country.**
- **1,549 did not:** 1,545 have no `country_code`, 2 have `WORLDWIDE`, and 2 have `TW` (Taiwan is not
  in World Bank data). Many of the 1,545 can be filled from `location` during cleaning. Then call
  `merge_with_worldbank(cleaned_postings, world_bank_table)` from `fetch_data.py` again.
- **One matched posting (Mozambique)** has no 2025 exchange rate.
- **Year mismatch.** The postings are from 2026, but 2025 is the latest World Bank year. To be stated
  as a limitation.

## Notes for the cleaning stage

Nothing in `data/processed/` has been cleaned yet. Things the gathering step noticed:

- **Salaries already come as numbers.** Re-extract the bounds from `salary_text` with your own regex,
  and use `salary_min`/`salary_max` only to check the result.
- **Hourly-to-yearly conversion.** The publisher assumes 2,080 hours a year for the 2,141 hourly
  postings; check whether that assumption holds.
- **Currency does not always match country.** For example, 81 Canadian postings are paid in USD.
  Convert to local currency with `official_exchange_rate` before dividing by
  `ppp_conversion_factor`.
- **`seniority` is 93.6% missing,** and much less in some countries than others (Netherlands 27%,
  US 96%).
- **Years of experience appears in the `description` of about 46% of postings.** This is the agreed
  imputation variable.

## Cleaning (stage 2)

`cleaning.py` holds one small function per cleaning step; `notebook.ipynb` calls them, checks the
results and writes the before/after audit. Run from this folder:

```bash
pip install -r requirements.txt
python -m nbconvert --to notebook --execute --inplace notebook.ipynb
```

Outputs in `data/processed/`: `postings_cleaned.parquet` (9,998 rows x 52 columns),
`audit_before_cleaning.csv`, `audit_after_cleaning.csv`, `cleaning_report.csv`.

What the cleaning does (details and checks in the notebook):

- Types and categories standardized; timestamps parsed to UTC; whitespace and HTML entities cleaned.
- 2 duplicate postings removed (identical except id/URL).
- Salary bounds re-extracted from `salary_text` with a regex (99.8% agree with the publisher's numbers);
  implausible pay set to missing; yearly pay in `salary_mid_annual_clean`; hourly uses 2,080 h, with a
  `part_time_hourly` flag for the doubtful rows.
- Extreme salary outliers flagged in `salary_outlier`, not removed.
- Missing `country_code` filled from `location` in two layers: hand-written rules (1,062 rows) and a
  lookup in the GeoNames city file (103 more). Tested on labelled rows: about 99.5% correct.
  `country_code_source` records which rows were inferred. About 4% stay missing, mostly plain "Remote".
- `is_tech_title` marks software/data/IT/UI-UX/technical PM titles (1,364 rows; keyword rule, a stated limitation).
- World Bank join redone on the cleaned country codes.

## AI use

Parts of this project were written with AI assistance. Those code blocks are marked
`# AI-assisted`, and each use is recorded in the AI-Use Log appendix of the report.
