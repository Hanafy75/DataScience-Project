"""Data gathering for the CS414 project: download both sources and join them.

Run it from the project folder:

    python fetch_data.py

or, in the notebook's first cell:

    %run fetch_data.py

What it produces:
    data/raw/        the files exactly as downloaded (never edit these)
    data/processed/  worldbank_indicators.parquet, postings_with_worldbank.parquet,
                     audit_postings_raw.csv

Each download is skipped when its file is already in data/raw/, so re-running the
script does not call the APIs again. Delete a raw file to download it fresh.

HOW THE SCRIPT IS ORGANISED (read top to bottom)
    1. Settings      - folder names, URLs, indicator codes, the year we join on.
    2. Downloading   - get the files from the internet and save them untouched.
    3. Reading       - turn the World Bank JSON into pandas tables.
    4. Joining       - attach each posting's country figures to the posting.
    5. Audit         - count types and missing values before any cleaning.
    6. main()        - runs steps 2 to 5 in order and prints a summary.
"""

# AI-assisted: written with Claude (Anthropic).

import json  # reads the World Bank responses, which are JSON text
from pathlib import Path  # builds file paths that work on Windows, Mac and Linux

import pandas as pd  # tables (DataFrames): reading, reshaping, joining, saving
import requests  # sends HTTP requests to download files and call the API

# =============================================================================
# 1. SETTINGS
# =============================================================================
# Relative paths only (guidelines, section 8): "data/raw" means "the data/raw
# folder next to where the script is run", never C:\Users\... . Path("data") /
# "raw" joins the two parts with the right slash for the operating system.
RAW_DIR = Path("data") / "raw"
PROCESSED_DIR = Path("data") / "processed"

# -----------------------------------------------------------------------------
# Source A: job postings with salaries (Hugging Face)
# -----------------------------------------------------------------------------
# A Hugging Face dataset is a git repository. Every upload creates a new
# "revision" with its own id (a commit hash). Putting that id in the URL pins
# the exact version: everyone, including the grader, gets the same file even if
# the owner uploads a new one later. Without it, "main" could change under us.
POSTINGS_DATASET = "minmaxxxer/job-postings-with-salaries-2026-10"
POSTINGS_REVISION = "f7e175a0e6137f0c7fb28cd9d6c33f0a94cad7ab"  # last modified 2026-10-18
POSTINGS_FILE_NAME = "job_postings_with_salaries_2026_10.parquet"

# The f"..." strings insert the variables above into the text. The parentheses
# let one long string continue over several lines.
POSTINGS_URL = (
    f"https://huggingface.co/datasets/{POSTINGS_DATASET}"
    f"/resolve/{POSTINGS_REVISION}/{POSTINGS_FILE_NAME}"
)
POSTINGS_RAW_FILE = RAW_DIR / POSTINGS_FILE_NAME

# Why Parquet and not the CSV the dataset also offers: Parquet is half the size
# (34 MB vs 64 MB) and stores each column's type, so numbers come back as
# numbers and missing values come back as missing, with no guessing by pandas.

# -----------------------------------------------------------------------------
# Source B: World Bank World Development Indicators (REST API, no key needed)
# -----------------------------------------------------------------------------
WORLD_BANK_API = "https://api.worldbank.org/v2"

# A dictionary: indicator code (what the API calls it) -> the column name we use.
# Short readable names make the later analysis code easier to follow.
WORLD_BANK_INDICATORS = {
    # GDP per capita adjusted for prices (current international $):
    # how rich a country is, comparable across countries.
    "NY.GDP.PCAP.PP.CD": "gdp_per_capita_ppp",
    # How many units of local currency buy what 1 international $ buys.
    # Salary in local currency / this factor = salary in international $,
    # which removes cost-of-living differences between countries.
    "PA.NUS.PPP": "ppp_conversion_factor",
    # How many units of local currency 1 US$ costs, averaged over the year.
    # Needed for postings paid in a currency other than the country's own.
    "PA.NUS.FCRF": "official_exchange_rate",
}

# "2023:2025" is the API's way of asking for the years 2023, 2024 and 2025.
# We keep three years so the cleaning stage can fall back to an earlier year if
# a country has no 2025 value.
WORLD_BANK_YEARS = "2023:2025"
WORLD_BANK_COUNTRIES_RAW_FILE = RAW_DIR / "worldbank_countries.json"

# The postings are from September-October 2026, but 2025 is the latest year the
# World Bank has published. This mismatch is a limitation to state in the report.
MERGE_YEAR = 2025

# Where the processed outputs go.
WORLD_BANK_TABLE_FILE = PROCESSED_DIR / "worldbank_indicators.parquet"
MERGED_FILE = PROCESSED_DIR / "postings_with_worldbank.parquet"
RAW_AUDIT_FILE = PROCESSED_DIR / "audit_postings_raw.csv"

# If a server does not answer within 120 seconds, stop with an error instead of
# waiting forever.
REQUEST_TIMEOUT_SECONDS = 120


# =============================================================================
# 2. DOWNLOADING
# =============================================================================
def download_file(url, destination):
    """Download url to destination, unless destination already exists.

    Skipping existing files is what makes the notebook re-runnable without
    calling the APIs again (guidelines, section 2: "save the responses locally
    so the notebook re-runs without repeated calls").
    """
    if destination.exists():
        print(f"skip   {destination} (already downloaded)")
        return  # nothing to do: leave the function here

    print(f"fetch  {url}")
    response = requests.get(url, timeout=REQUEST_TIMEOUT_SECONDS)

    # raise_for_status() turns an HTTP error (404 not found, 500 server error,
    # ...) into a Python error that stops the script. Without it, we could
    # silently save an error page as if it were the data.
    response.raise_for_status()

    # Write to a temporary name first (e.g. "file.parquet.part"), then rename
    # it. If the download or the write fails halfway, only the .part file is
    # left, so the next run does not mistake a broken file for a complete one
    # and skip it. response.content is the raw bytes exactly as the server sent
    # them, so data/raw/ really holds the data "exactly as fetched".
    temporary_file = destination.with_name(destination.name + ".part")
    temporary_file.write_bytes(response.content)
    temporary_file.replace(destination)

    # st_size is the file size in bytes; / 1_000_000 gives megabytes.
    print(f"saved  {destination} ({destination.stat().st_size / 1_000_000:.1f} MB)")


def world_bank_url(path):
    """Build a World Bank API URL that returns every row in one page.

    The API splits answers into pages of 50 rows by default. per_page=20000 asks
    for everything in one page; read_world_bank_rows() checks that this worked.
    format=json asks for JSON instead of the default XML.

    One request covers all countries at once: the guidelines ask for batch
    requests, never one request per row.
    """
    return f"{WORLD_BANK_API}/{path}?format=json&per_page=20000"


def indicator_raw_file(indicator_code):
    """The data/raw/ file that holds one indicator's API response,
    e.g. data/raw/worldbank_PA.NUS.PPP.json."""
    return RAW_DIR / f"worldbank_{indicator_code}.json"


def download_world_bank():
    """Save the country list and each indicator, for all countries, as raw JSON.

    In total that is 4 requests: 1 for the country list + 1 per indicator.
    """
    # The country list gives ISO codes, names, regions and income levels.
    download_file(world_bank_url("country"), WORLD_BANK_COUNTRIES_RAW_FILE)

    # Looping over a dictionary gives its keys, here the indicator codes.
    # "country/all" means every country (and every aggregate) in one answer.
    for indicator_code in WORLD_BANK_INDICATORS:
        url = world_bank_url(f"country/all/indicator/{indicator_code}") + f"&date={WORLD_BANK_YEARS}"
        download_file(url, indicator_raw_file(indicator_code))


# =============================================================================
# 3. READING THE WORLD BANK RESPONSES INTO TABLES
# =============================================================================
def read_world_bank_rows(raw_file):
    """Return the list of rows inside a saved World Bank response.

    A normal answer is a list of two parts:
        [ {"page": 1, "pages": 1, "total": 798, ...},   <- metadata
          [ {row}, {row}, ... ] ]                        <- the data rows
    When a request is wrong, the API answers [ {"message": ...} ] instead, so we
    check the shape before using it and stop with a clear error if it is wrong.
    """
    response = json.loads(raw_file.read_text(encoding="utf-8"))
    if len(response) != 2 or response[1] is None:
        raise ValueError(f"{raw_file} is not a normal World Bank response: {response}")

    metadata, rows = response  # unpack the two parts into two variables

    # If the answer had more than one page we would be missing rows, so stop.
    if int(metadata["pages"]) != 1:
        raise ValueError(f"{raw_file} has more than one page; raise per_page in world_bank_url()")
    return rows


def world_bank_countries():
    """One row per World Bank entry: ISO codes, name, region and income level.

    Each row in the JSON looks like this (shortened):
        {"id": "GBR", "iso2Code": "GB", "name": "United Kingdom",
         "region": {"id": "ECS", "value": "Europe & Central Asia"},
         "incomeLevel": {"value": "High income"}, ...}

    The list also holds aggregates such as "Euro area" or "High income". Their
    region id is "NA" (not applicable), so is_aggregate marks them and the join
    in step 4 leaves them out. (Do not confuse that with Namibia, whose country
    code is also "NA": we test the region id, not the country code.)

    Each [... for row in rows] is a list comprehension: it builds one list by
    taking one field from every row. .strip() removes stray spaces the API
    leaves at the end of some region names.
    """
    rows = read_world_bank_rows(WORLD_BANK_COUNTRIES_RAW_FILE)
    return pd.DataFrame(
        {
            "iso2": [row["iso2Code"] for row in rows],  # two-letter code, e.g. GB
            "iso3": [row["id"] for row in rows],  # three-letter code, e.g. GBR
            "country_name": [row["name"] for row in rows],
            "region": [row["region"]["value"].strip() for row in rows],
            "income_level": [row["incomeLevel"]["value"] for row in rows],
            "is_aggregate": [row["region"]["id"] == "NA" for row in rows],  # True / False
        }
    )


def world_bank_indicator_values(indicator_code):
    """Long table for one indicator: one row per country and year.

        iso3  year  value
        GBR   2023  60786.7
        GBR   2024  62839.5
        GBR   2025  64606.5

    value is None (missing) when the World Bank has no figure for that country
    and year; pandas stores it as NaN. We keep it missing: filling it in is a
    cleaning decision, not a gathering one.

    A few aggregate rows come back with an empty iso3 code ""; they belong to
    no country, so they are left out.
    """
    rows = read_world_bank_rows(indicator_raw_file(indicator_code))
    values = pd.DataFrame(
        {
            "iso3": [row["countryiso3code"] for row in rows],
            "year": [int(row["date"]) for row in rows],  # the API sends the year as text
            "value": [row["value"] for row in rows],
        }
    )
    # Boolean filtering: keep only the rows where the condition is True.
    return values[values["iso3"] != ""]


def build_world_bank_table():
    """One row per country and year, with one column per indicator.

        iso2 iso3 country_name ... year gdp_per_capita_ppp ppp_conversion_factor ...
        GB   GBR  United Kingdom    2025 64606.5            0.677

    This only reshapes the API responses; it does not clean anything. Missing
    indicator values stay missing.
    """
    table = world_bank_countries()

    # A cross join pairs every country with every year: 296 entries x 3 years =
    # 888 rows. This guarantees one row per country and year even when an
    # indicator has no value for it.
    # WORLD_BANK_YEARS[:4] is "2023" and [-4:] is "2025"; range() stops before
    # its end, hence the + 1.
    years = pd.DataFrame({"year": range(int(WORLD_BANK_YEARS[:4]), int(WORLD_BANK_YEARS[-4:]) + 1)})
    table = table.merge(years, how="cross")

    # Add one indicator at a time as a new column. how="left" keeps every
    # country-year row, even with no value for that indicator. validate=
    # "one_to_one" makes pandas stop with an error if a country-year appears
    # twice on either side, which would otherwise silently duplicate rows.
    for indicator_code, column_name in WORLD_BANK_INDICATORS.items():
        values = world_bank_indicator_values(indicator_code).rename(columns={"value": column_name})
        table = table.merge(values, on=["iso3", "year"], how="left", validate="one_to_one")

    return table


# =============================================================================
# 4. JOINING THE TWO SOURCES
# =============================================================================
def merge_with_worldbank(postings, world_bank_table, year=MERGE_YEAR):
    """Add the World Bank columns (prefixed wb_) to every posting, by country code.

    The key is the two-letter country code: country_code in the postings and
    iso2 in the World Bank table (e.g. "GB" on both sides).

    Why a LEFT join: it keeps every posting, matched or not. An inner join
    would silently drop the 1,549 postings without a usable country code, and
    the cleaning stage could never get them back. Unmatched postings simply get
    empty (NaN) wb_ columns. That covers a missing country_code, or one that is
    not a World Bank country (e.g. "WORLDWIDE", or "TW": Taiwan is not in World
    Bank data).

    Whoever cleans country_code (for example, filling it from the location
    text) can call this function again on the cleaned postings to match more of
    them.
    """
    # Keep only the chosen year, and only real countries, not aggregates.
    # "&" means "and"; "~" means "not". Each condition needs its own brackets.
    countries_for_year = world_bank_table[
        (world_bank_table["year"] == year) & ~world_bank_table["is_aggregate"]
    ].drop(columns=["is_aggregate"])

    # add_prefix renames every column, e.g. "region" -> "wb_region", so it is
    # always clear which columns came from the World Bank, and none clashes with
    # a posting column (both sources have a "region", for example).
    countries_for_year = countries_for_year.add_prefix("wb_")

    return postings.merge(
        countries_for_year,
        how="left",
        left_on="country_code",  # the key column in the postings
        right_on="wb_iso2",  # the matching key column in the World Bank table
        # Many postings can share one country, but each posting must match at
        # most one country. If a country appeared twice, pandas stops with an
        # error instead of silently duplicating postings.
        validate="many_to_one",
    )


# =============================================================================
# 5. DATA-AUDIT TABLE (the "before cleaning" half of the required audit)
# =============================================================================
def audit_table(table):
    """Type, filled count and missing count for every column of table.

    The guidelines require this table before AND after cleaning. This is the
    "before" one; the cleaning stage can call audit_table() on its result for
    the "after" one, so both are measured the same way.

    table.isna() marks every missing cell as True; .sum() counts the Trues in
    each column, because True counts as 1 and False as 0.
    """
    missing = table.isna().sum()
    return pd.DataFrame(
        {
            "column": table.columns,
            "type": table.dtypes.astype(str).values,
            "non_missing": (len(table) - missing).values,
            "missing": missing.values,
            "missing_percent": (missing / len(table) * 100).round(1).values,
        }
    )


# =============================================================================
# 6. RUN EVERYTHING
# =============================================================================
def main():
    # Create the folders if they do not exist yet. parents=True also creates
    # "data" itself; exist_ok=True means "no error if it is already there".
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

    # Step 2: download (skipped for files already in data/raw/).
    download_file(POSTINGS_URL, POSTINGS_RAW_FILE)
    download_world_bank()

    # Steps 3 and 4: read the raw files and join them.
    postings = pd.read_parquet(POSTINGS_RAW_FILE)
    world_bank_table = build_world_bank_table()
    merged = merge_with_worldbank(postings, world_bank_table)

    # Save the results. index=False leaves out pandas' row numbers, which carry
    # no information.
    world_bank_table.to_parquet(WORLD_BANK_TABLE_FILE, index=False)
    merged.to_parquet(MERGED_FILE, index=False)
    audit_table(postings).to_csv(RAW_AUDIT_FILE, index=False)

    # A posting matched a country if it received a World Bank code.
    # .notna() is True where a value exists; .sum() counts those rows.
    matched = merged["wb_iso2"].notna()
    print()
    print(f"postings:            {len(postings):,} rows x {postings.shape[1]} columns")
    print(f"World Bank table:    {len(world_bank_table):,} rows (country x year)")
    print(f"merged:              {len(merged):,} rows x {merged.shape[1]} columns")
    print(f"  matched a country: {matched.sum():,}")
    print(f"  no match:          {(~matched).sum():,}  (missing or non-World-Bank country_code)")
    print(f"saved {WORLD_BANK_TABLE_FILE}, {MERGED_FILE}, {RAW_AUDIT_FILE}")


# This line is True when the file is run directly (python fetch_data.py, or
# %run fetch_data.py in a notebook), so main() runs. It is False when another
# file does "import fetch_data" to reuse a function such as
# merge_with_worldbank(); then nothing is downloaded.
if __name__ == "__main__":
    main()
