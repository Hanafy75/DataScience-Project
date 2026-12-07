"""Data cleaning for the CS414 project (Track 6: tech job market & economy).

Used from the notebook like this:

    from cleaning import clean_postings, audit_table
    cleaned, report = clean_postings(raw_postings, world_bank_table)

Every function takes a DataFrame (or a value) and returns a NEW one: nothing is edited
in place and nothing in data/raw/ is touched. Each function does ONE job, so it can be
explained and tested on its own.

ORDER OF THE PIPELINE (see clean_postings at the bottom)
    1. standardize_types_and_categories  - dtypes, whitespace, case, categories
    2. clean_text_columns                - HTML entities, extra spaces
    3. parse_dates                       - timestamps -> timezone-aware datetimes
    4. remove_duplicates                 - same posting published twice
    5. extract_salary_bounds             - regex on salary_text, checked against salary_min/max
    6. validate_and_annualize_salary     - invalid values, hourly/monthly -> yearly
    7. flag_salary_outliers              - flag (never delete) extreme salaries
    8. fill_country_from_location        - recover missing country_code
    9. add_tech_flag                     - is this a tech job? (Track 6 scope)
   10. re-merge with the World Bank table (fetch_data.merge_with_worldbank)
"""

# AI-assisted: written with Claude (Anthropic).

import html  # html.unescape turns "&amp;" back into "&"
import re  # regular expressions, used for salaries, locations and titles
import unicodedata  # strips accents so "München" matches "munchen"
from functools import lru_cache  # load the gazetteer file once, not on every call
from pathlib import Path

import numpy as np
import pandas as pd

from fetch_data import audit_table, merge_with_worldbank  # reuse Wessam's functions

__all__ = [
    "audit_table",
    "clean_postings",
    "standardize_types_and_categories",
    "clean_text_columns",
    "parse_dates",
    "remove_duplicates",
    "parse_salary_text",
    "extract_salary_bounds",
    "validate_and_annualize_salary",
    "flag_salary_outliers",
    "infer_country_from_location",
    "infer_country_from_gazetteer",
    "infer_country",
    "load_gazetteer",
    "fill_country_from_location",
    "add_tech_flag",
]

# =============================================================================
# SETTINGS
# =============================================================================
# Publisher's rule: hour x 2080 (40 h x 52 weeks). Kept as a parameter so the notebook
# can test other assumptions.
HOURS_PER_YEAR = 2080
PERIODS_PER_YEAR = {"year": 1, "month": 12, "week": 52, "day": 260}

# Plausible pay range PER PERIOD, in the posting's own currency. Values outside are
# treated as invalid (e.g. an "hourly" pay of 1,000 is almost certainly a yearly figure
# typed into the wrong field). Chosen from the data: 99% of hourly pay is below 150.
PLAUSIBLE_PAY = {
    "hour": (5, 500),
    "day": (40, 5_000),
    "week": (200, 20_000),
    "month": (800, 100_000),
    "year": (8_000, 2_000_000),
}

# Columns whose values are a small fixed vocabulary: stored as lowercase "category".
CATEGORY_COLUMNS = [
    "ats", "workplace_type", "employment_type", "seniority",
    "salary_currency", "salary_period", "salary_source",
]
TEXT_COLUMNS = ["title", "company", "department", "location", "city", "region"]


# =============================================================================
# 1. TYPES AND CATEGORIES
# =============================================================================
def standardize_types_and_categories(postings):
    """Trim and lowercase categories, uppercase codes, set proper dtypes.

    - Categorical columns -> lowercase, no spaces, dtype "category".
    - country_code / salary_currency -> UPPERCASE (ISO style: "US", "USD").
    - language -> lowercase base language ("en-GB" -> "en") in a NEW column
      language_base; the original is kept.
    - salary_* -> float (numbers); empty strings become missing.
    """
    table = postings.copy()

    for column in CATEGORY_COLUMNS:
        table[column] = table[column].str.strip().str.lower().replace("", np.nan)
    table["salary_currency"] = table["salary_currency"].str.upper()
    table["country_code"] = table["country_code"].str.strip().str.upper().replace("", np.nan)
    table["language_base"] = table["language"].str.strip().str.lower().str.split("-").str[0]

    for column in ["salary_min", "salary_max", "salary_min_annual", "salary_max_annual"]:
        table[column] = pd.to_numeric(table[column], errors="coerce")

    for column in CATEGORY_COLUMNS + ["language_base"]:
        table[column] = table[column].astype("category")
    return table


# =============================================================================
# 2. TEXT
# =============================================================================
def _normalize_whitespace(value):
    """Unescape HTML, turn tabs/newlines/non-breaking spaces into one space, trim."""
    if not isinstance(value, str):
        return value
    value = html.unescape(value).replace("\u00a0", " ")
    return re.sub(r"\s+", " ", value).strip()


def clean_text_columns(postings):
    """Normalize whitespace and HTML entities in the free-text columns.

    description keeps its words but loses line breaks, so one posting = one line.
    Empty strings become missing so they are counted as missing in the audit.
    """
    table = postings.copy()
    for column in TEXT_COLUMNS + ["description", "salary_text"]:
        cleaned = table[column].map(_normalize_whitespace)
        table[column] = cleaned.replace("", np.nan)
    return table


# =============================================================================
# 3. DATES
# =============================================================================
def parse_dates(postings):
    """Convert posted_at / first_seen_at from text to UTC datetimes.

    errors="coerce" turns an unparseable value into NaT (missing) instead of crashing,
    and the audit then shows how many there were. Also adds posting_age_days, how many
    days before the collection date (2026-10-09) the job was posted.
    """
    table = postings.copy()
    for column in ["posted_at", "first_seen_at"]:
        table[column] = pd.to_datetime(table[column], utc=True, errors="coerce")
    collection_date = pd.Timestamp("2026-10-09", tz="UTC")
    table["posting_age_days"] = (collection_date - table["posted_at"]).dt.total_seconds() / 86400
    return table


# =============================================================================
# 4. DUPLICATES
# =============================================================================
def remove_duplicates(postings):
    """Drop postings identical in every column except the ones unique per row.

    job_id, url, apply_url and first_seen_at differ even when the same job was listed
    twice, so they are ignored when comparing. The FIRST occurrence is kept.
    """
    ignore = ["job_id", "url", "apply_url", "first_seen_at"]
    compare = [column for column in postings.columns if column not in ignore]
    is_duplicate = postings.duplicated(subset=compare, keep="first")
    return postings[~is_duplicate].reset_index(drop=True)


# =============================================================================
# 5. SALARY: regex on salary_text
# =============================================================================
# One number, in any of these shapes (US "1,234.50", EU "1.234,50", space "75 000", "45.00"):
#   - groups of 3 digits joined by , . or space, with optional decimals, OR
#   - plain digits with optional decimals.
_NUMBER = r"\d{1,3}(?:[,. \u202f]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
# A number followed by an optional "k"/"K" (thousands), e.g. "130k", "$70K".
_NUMBER_WITH_SUFFIX = re.compile(rf"({_NUMBER})\s*([kK])?(?![\d])")


def _to_float(token):
    """Convert a number token from any regional format to a float.

    Rules (decimal separator is the LAST . or , when there are both):
      "2.552,58" -> 2552.58     "1,234.50" -> 1234.5
      "50.000"   -> 50000       (one separator + exactly 3 digits = thousands)
      "45.00"    -> 45.0        (one separator + 1-2 digits = decimals)
      "75 000"   -> 75000       (spaces are always thousands)
    """
    token = token.replace(" ", "").replace("\u202f", "")
    has_dot, has_comma = "." in token, "," in token
    if has_dot and has_comma:
        decimal = "." if token.rfind(".") > token.rfind(",") else ","
        thousands = "," if decimal == "." else "."
        token = token.replace(thousands, "").replace(decimal, ".")
    elif has_dot or has_comma:
        separator = "." if has_dot else ","
        parts = token.split(separator)
        if len(parts) > 2 or len(parts[-1]) == 3:  # thousands separator(s)
            token = "".join(parts)
        else:  # decimal separator
            token = ".".join(parts)
    return float(token)


def parse_salary_text(text):
    """Extract (minimum, maximum) from a salary string, or (nan, nan).

    Examples:
        "$75-130k"                       -> (75000, 130000)  "k" on the last number applies to both
        "120,000 – 140,000 USD per year" -> (120000, 140000)
        "45.00 – 55.00 USD per hour"     -> (45, 55)
        "€ 2.552,58 a € 7.655,85"        -> (2552.58, 7655.85)
        "$95,000"                        -> (95000, 95000)   a single number is min = max

    Only the first two numbers are used. The currency and period are NOT read from
    the text: salary_currency and salary_period already hold them.
    """
    # Real pay strings are short. A long text is a benefits paragraph that happens to
    # contain a number (e.g. "401k"), so it is ignored.
    if not isinstance(text, str) or len(text) > 60:
        return np.nan, np.nan

    matches = _NUMBER_WITH_SUFFIX.findall(text)
    if not matches:
        return np.nan, np.nan

    values = []
    for number, suffix in matches[:2]:
        value = _to_float(number)
        values.append(value * 1000 if suffix else value)

    # "$75-130k": only the second number has the k, the first is clearly thousands too.
    if len(matches) >= 2 and matches[1][1] and not matches[0][1] and values[0] < 1000 <= values[1]:
        values[0] *= 1000
    # "$90k-120": only the first number has the k, the second is thousands too.
    if len(matches) >= 2 and matches[0][1] and not matches[1][1] and values[1] < 1000:
        values[1] *= 1000

    low, high = values[0], values[-1]
    return (min(low, high), max(low, high))  # swap if written in reverse order


def extract_salary_bounds(postings):
    """Add salary_min_regex / salary_max_regex parsed from salary_text.

    Then compare with the publisher's salary_min / salary_max. Where the text has no
    usable number, fall back to the publisher's value. Columns added:
        salary_min_clean, salary_max_clean   the values used from here on
        salary_bounds_source                 "regex", "publisher" or "none"
        salary_regex_agrees                  True when regex == publisher (within 1%)
    """
    table = postings.copy()
    parsed = table["salary_text"].map(parse_salary_text)
    table["salary_min_regex"] = parsed.str[0]
    table["salary_max_regex"] = parsed.str[1]

    def close(a, b):
        return np.isclose(a, b, rtol=0.01, equal_nan=False)

    agrees = close(table["salary_min_regex"], table["salary_min"]) & close(
        table["salary_max_regex"], table["salary_max"]
    )
    table["salary_regex_agrees"] = agrees

    # When the regex and the publisher disagree, trust the publisher's structured value
    # (it comes from the ATS pay fields or a parser the publisher tested) but keep the
    # regex result for comparison. The notebook shows how often this happens.
    use_regex = table["salary_min_regex"].notna() & table["salary_max_regex"].notna()
    use_publisher = table["salary_min"].notna() & table["salary_max"].notna()

    table["salary_min_clean"] = np.where(agrees | (use_regex & ~use_publisher),
                                         table["salary_min_regex"], table["salary_min"])
    table["salary_max_clean"] = np.where(agrees | (use_regex & ~use_publisher),
                                         table["salary_max_regex"], table["salary_max"])
    table["salary_bounds_source"] = np.select(
        [agrees | (use_regex & ~use_publisher), use_publisher],
        ["regex", "publisher"],
        default="none",
    )

    # One-sided pay (only a minimum or only a maximum, e.g. "$100,000"): use the one
    # value for both bounds, so the posting keeps a usable salary.
    only_max = table["salary_min_clean"].isna() & table["salary_max_clean"].notna()
    only_min = table["salary_max_clean"].isna() & table["salary_min_clean"].notna()
    table.loc[only_max, "salary_min_clean"] = table.loc[only_max, "salary_max_clean"]
    table.loc[only_min, "salary_max_clean"] = table.loc[only_min, "salary_min_clean"]
    return table


# =============================================================================
# 6. SALARY: invalid values and yearly amounts
# =============================================================================
def validate_and_annualize_salary(postings, hours_per_year=HOURS_PER_YEAR):
    """Mark implausible pay as invalid, then convert to a yearly amount.

    - salary_valid is False when min > max after cleaning, or the pay is outside
      PLAUSIBLE_PAY for its period. Invalid pay becomes missing (NaN) in
      salary_min_annual_clean / salary_max_annual_clean, so imputation can handle it.
    - hours_per_year is the assumption for hourly pay (2080 = full-time).
      part_time_hourly marks hourly postings where that assumption is doubtful.
    - salary_mid_annual_clean is the midpoint of the range: the single value later
      stages use for comparisons.
    """
    table = postings.copy()
    period = table["salary_period"].astype("string")
    low, high = table["salary_min_clean"], table["salary_max_clean"]

    lower_limit = period.map({p: bounds[0] for p, bounds in PLAUSIBLE_PAY.items()})
    upper_limit = period.map({p: bounds[1] for p, bounds in PLAUSIBLE_PAY.items()})
    within_limits = (low >= lower_limit) & (high <= upper_limit)
    table["salary_valid"] = (within_limits & (low <= high) & low.notna() & high.notna()).astype(bool)

    multiplier = period.map({**PERIODS_PER_YEAR, "hour": hours_per_year}).astype(float)
    table["salary_min_annual_clean"] = (low * multiplier).where(table["salary_valid"])
    table["salary_max_annual_clean"] = (high * multiplier).where(table["salary_valid"])
    table["salary_mid_annual_clean"] = (
        table["salary_min_annual_clean"] + table["salary_max_annual_clean"]
    ) / 2

    is_hourly = period == "hour"
    part_time_like = table["employment_type"].isin(["part-time", "temporary", "internship", "contract"])
    table["part_time_hourly"] = (is_hourly & part_time_like).astype(bool)
    return table


# =============================================================================
# 7. OUTLIERS
# =============================================================================
def flag_salary_outliers(postings, iqr_multiplier=3.0, minimum_group_size=30):
    """Flag (do not delete) extreme yearly salaries within each currency.

    Salaries are right-skewed, so the IQR rule is applied to log(salary). A value is an
    outlier when it is more than iqr_multiplier x IQR beyond the quartiles. 3.0 (not
    the usual 1.5) flags only EXTREME values: real senior/executive pay should stay.
    Currencies with fewer than minimum_group_size valid salaries are not tested.
    Flagged rows stay in the data: removing high earners would bias the pay comparison.
    """
    table = postings.copy()
    table["salary_outlier"] = False
    log_salary = np.log(table["salary_mid_annual_clean"])

    for currency, group in log_salary.groupby(table["salary_currency"], observed=True):
        valid = group.dropna()
        if len(valid) < minimum_group_size:
            continue
        q1, q3 = valid.quantile([0.25, 0.75])
        spread = q3 - q1
        is_outlier = (group < q1 - iqr_multiplier * spread) | (group > q3 + iqr_multiplier * spread)
        table.loc[group.index[is_outlier.fillna(False)], "salary_outlier"] = True
    return table


# =============================================================================
# 8. COUNTRY FROM LOCATION
# =============================================================================
# Ordered rules: the first match wins. Word boundaries (\b) stop "us" matching "Austin".
_COUNTRY_RULES = [
    ("US", r"(?<![a-z])(united states|usa|u\.s\.?a?\.?|us|america)(?![a-z])"),
    ("CA", r"\b(canada|toronto|vancouver|montreal|montr[eé]al|ottawa|calgary|edmonton|waterloo|quebec|british columbia|alberta)\b|,\s*(on|bc|qc|ab)\b"),
    ("GB", r"\b(united kingdom|uk|england|scotland|wales|london|manchester|edinburgh|bristol|cambridge, uk|belfast)\b"),
    ("DE", r"\b(germany|deutschland|berlin|munich|m[uü]nchen|hamburg|frankfurt|cologne)\b"),
    ("FR", r"\b(france|paris|lyon)\b"),
    ("NL", r"\b(netherlands|amsterdam|rotterdam|utrecht|eindhoven)\b"),
    ("IE", r"\b(ireland|dublin)\b"),
    ("AU", r"\b(australia|sydney|melbourne|brisbane|perth|canberra)\b"),
    ("NZ", r"\b(new zealand|auckland|wellington)\b"),
    ("PL", r"\b(poland|warsaw|krak[oó]w|wroclaw|gda[nń]sk)\b"),
    ("LT", r"\b(lithuania|vilnius|kaunas)\b"),
    ("ES", r"\b(spain|madrid|barcelona)\b"),
    ("IT", r"\b(italy|milan|rome|milano|roma)\b"),
    ("SE", r"\b(sweden|stockholm)\b"),
    ("CH", r"\b(switzerland|zurich|z[uü]rich|geneva)\b"),
    ("IN", r"\b(india|bangalore|bengaluru|mumbai|hyderabad|pune|delhi)\b"),
    ("SG", r"\b(singapore)\b"),
]
# US cities (no "US" in the text) and state codes: a second US rule, used after the
# rules above, so "Cambridge, MA" is US but "Cambridge, UK" stays GB.
_US_PLACE_RULE = re.compile(
    r"\b(new york( city)?|nyc|san francisco|bay area|los angeles|chicago|boston|seattle|austin|"
    r"denver|atlanta|washington,? d\.?c\.?|dallas|houston|miami|san diego|san jose|portland|"
    r"philadelphia|phoenix|minneapolis|pittsburgh|raleigh|boulder|palo alto|mountain view|"
    r"sunnyvale|menlo park|redwood city|brooklyn|salt lake city|las vegas|nashville|detroit)\b"
    r"|,\s*(al|ak|az|ar|ca|co|ct|de|fl|ga|hi|id|il|in|ia|ks|ky|la|me|md|ma|mi|mn|ms|mo|mt|ne|nv|nh|nj|nm|ny|nc|nd|oh|ok|or|pa|ri|sc|sd|tn|tx|ut|vt|va|wa|wv|wi|wy|dc)\b",
    flags=re.IGNORECASE,
)
# State codes that are NOT also a country code or common word (CA, DE, IN, ... left out).
_US_STATE_SUFFIX = re.compile(
    r",?\s+(al|ak|az|ct|fl|ga|hi|il|ia|ks|ky|md|mi|mn|ms|mo|mt|ne|nv|nh|nj|nm|ny|nc|nd|oh|ok|or|ri|sc|sd|tn|tx|ut|vt|va|wa|wv|wi|wy)\b(\s+\d{5})?\s*(-.*)?$"
    r"|,\s*(alabama|alaska|arizona|california|colorado|connecticut|florida|illinois|massachusetts|michigan|"
    r"minnesota|new jersey|new york|north carolina|ohio|oregon|pennsylvania|texas|virginia|washington)\b",
    flags=re.IGNORECASE,
)
_COMPILED_RULES = [(code, re.compile(pattern, flags=re.IGNORECASE)) for code, pattern in _COUNTRY_RULES]


def infer_country_from_location(location):
    """Guess a two-letter country code from the location text, or None.

    "Remote" alone, "Hybrid", "Worldwide" etc. carry no country: they return None and
    stay missing (guessing "US" there would add bias: see the ethics section).
    """
    if not isinstance(location, str):
        return None
    # "City, STATE" with a US state beats city-name rules: "Vancouver, WA" and
    # "Brisbane, California" are US towns, not Canada or Australia.
    if _US_STATE_SUFFIX.search(location):
        return "US"
    if re.search(r"[,\s]CA\b", location) and not re.search(r"canada", location, flags=re.IGNORECASE):
        return "US"  # ", CA" / "Hayward CA" is California unless Canada is named
    for code, pattern in _COMPILED_RULES:
        if pattern.search(location):
            return code
    if _US_PLACE_RULE.search(location):
        return "US"
    return None


# -----------------------------------------------------------------------------
# Second layer: a gazetteer (a file listing places and their countries).
# GeoNames cities15000 = every city with 15,000+ inhabitants, ~26,000 rows, licence
# CC BY 4.0 (https://www.geonames.org). Saved untouched in data/raw/.
# -----------------------------------------------------------------------------
GEONAMES_CITIES_FILE = Path("data") / "raw" / "cities15000.zip"
GEONAMES_COUNTRY_FILE = Path("data") / "raw" / "geonames_countryInfo.txt"

_US_STATE_NAMES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut",
    "delaware", "florida", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas",
    "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota",
    "mississippi", "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey",
    "new mexico", "new york", "north carolina", "north dakota", "ohio", "oklahoma", "oregon",
    "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas",
    "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming",
    "district of columbia", "georgia",  # "Georgia" = the US state here: 2 of 2 labelled cases
}
_US_STATE_WORD = re.compile(r"\b(" + "|".join(sorted(_US_STATE_NAMES)) + r")\b")
# Words that say HOW to work, not WHERE: ignored when splitting a location into places.
_NOT_A_PLACE = {"remote", "hybrid", "onsite", "on-site", "on site", "worldwide", "anywhere",
                "nationwide", "multiple locations", "various", "flexible", "home office", "",
                "apac", "emea", "latam", "europe", "asia", "americas", "north america", "hq", "office"}
# Names the GeoNames country list does not contain: ISO3 codes, local spellings, and
# provinces/nations inside a country. Short, written by hand, easy to extend.
_PLACE_ALIASES = {
    "can": "CA", "usa": "US", "gbr": "GB", "deu": "DE", "nederland": "NL", "deutschland": "DE",
    "osterreich": "AT", "schweiz": "CH", "espana": "ES", "italia": "IT", "polska": "PL",
    "ontario": "CA", "quebec": "CA", "british columbia": "CA", "alberta": "CA", "manitoba": "CA",
    "nova scotia": "CA", "saskatchewan": "CA", "new brunswick": "CA",
    "england": "GB", "scotland": "GB", "wales": "GB", "northern ireland": "GB",
    "new south wales": "AU", "queensland": "AU", "victoria": "AU",
}


def _plain(text):
    """Lowercase and strip accents ("M\u00fcnchen" -> "munchen") so spellings match the file."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char)).strip()


def load_gazetteer(cities_file=GEONAMES_CITIES_FILE, country_file=GEONAMES_COUNTRY_FILE):
    """Read the GeoNames files into two dictionaries.

    Returns (city_to_countries, country_name_to_code):
      city_to_countries   "cambridge" -> ["GB", "US"]: EVERY country with a city of that
                          name, biggest city first (the caller picks the best one)
      country_name_to_code  "germany" -> "DE"
    """
    columns = {1: "name", 2: "ascii_name", 3: "alternates", 8: "country", 14: "population"}
    cities = pd.read_csv(
        cities_file, sep="\t", header=None, usecols=list(columns),
        dtype=str, keep_default_na=False, quoting=3, compression="zip",
    ).rename(columns=columns)
    cities["population"] = pd.to_numeric(cities["population"], errors="coerce").fillna(0)
    cities = cities.sort_values("population", ascending=False)  # biggest first

    city_to_countries = {}
    for name, ascii_name, country in zip(cities["name"], cities["ascii_name"], cities["country"]):
        for key in {_plain(name), _plain(ascii_name)}:
            countries = city_to_countries.setdefault(key, [])
            if country not in countries:
                countries.append(country)

    country_to_code = dict(_PLACE_ALIASES)
    for line in Path(country_file).read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        fields = line.split("\t")
        country_to_code[_plain(fields[4])] = fields[0]  # fields[4]=name, fields[0]=ISO2
    return city_to_countries, country_to_code


def infer_country_from_gazetteer(location, gazetteer, country_counts=None):
    """Find a country by looking each place in the location up in the GeoNames file.

    The text is split into places ("Cambridge, Massachusetts" -> two places; words like
    Remote/Hybrid are dropped). Then, in this order:
      1. a US state name            -> US   ("Rhode Island")
      2. a country name or alias    -> that country ("Lithuania", "Ontario")
      3. a city in the file         -> that city's country ("Orlando" -> US)
    Many cities share a name (San Mateo exists in the US and the Philippines). Among
    the countries having that city, the one with the MOST POSTINGS in this dataset
    (country_counts) wins; without counts, the biggest city wins. Returns None when
    nothing matches.
    """
    if not isinstance(location, str):
        return None
    city_to_countries, country_to_code = gazetteer

    parts = re.split(r"[,;/|()\u2013\u2022]|\s-\s|\bor\b|\band\b", _plain(location))
    places = [re.sub(r"\d+|\bremote\b|\bhybrid\b|\bbased\b", "", part).strip() for part in parts]
    places = [place for place in places if place not in _NOT_A_PLACE]

    if any(_US_STATE_WORD.search(place) for place in places):
        return "US"
    for place in places:
        if place in country_to_code:
            return country_to_code[place]
    for place in places:
        candidates = city_to_countries.get(place)
        if candidates:
            if country_counts:
                return max(candidates, key=lambda code: country_counts.get(code, 0))
            return candidates[0]
    return None


@lru_cache(maxsize=1)
def _default_gazetteer():
    """Load the GeoNames files once and reuse them."""
    return load_gazetteer()


def infer_country(location, country_counts=None, gazetteer=None):
    """Rules first (very precise), then the gazetteer for what the rules missed.

    Returns (country_code, method) with method "rules", "gazetteer" or None.
    """
    code = infer_country_from_location(location)
    if code is not None:
        return code, "rules"
    code = infer_country_from_gazetteer(location, gazetteer or _default_gazetteer(), country_counts)
    if code is not None:
        return code, "gazetteer"
    return None, None


def fill_country_from_location(postings):
    """Fill missing country_code from location text; record how it was filled.

    country_code_source is "original", "inferred_by_rules", "inferred_by_gazetteer" or
    "unknown", so each group can be excluded in a sensitivity check. Existing codes
    are never overwritten. WORLDWIDE is not a country: it becomes missing.
    A location such as plain "Remote" names no place, so it stays "unknown".
    """
    table = postings.copy()
    table.loc[table["country_code"] == "WORLDWIDE", "country_code"] = np.nan

    had_code = table["country_code"].notna()
    # How many postings each country has (from the rows that already have a code):
    # the tie-breaker when a city name exists in several countries.
    country_counts = table.loc[had_code, "country_code"].value_counts().to_dict()
    results = table["location"].map(lambda place: infer_country(place, country_counts))
    inferred = results.str[0]
    method = results.str[1]
    fill_here = ~had_code & inferred.notna()

    table.loc[fill_here, "country_code"] = inferred[fill_here]
    table["country_code_source"] = np.select(
        [had_code, fill_here & (method == "rules"), fill_here & (method == "gazetteer")],
        ["original", "inferred_by_rules", "inferred_by_gazetteer"],
        default="unknown",
    )
    return table


# =============================================================================
# 9. TECH FLAG
# =============================================================================
_TECH_TITLE = re.compile(
    r"\b(software|developer|devops|devsecops|sre|site reliability|"
    r"data (scientist|analyst|engineer|architect)|analytics engineer|bi engineer|"
    r"machine learning|ml engineer|ai (product |agent |research )?engineer|llm|nlp|computer vision|"
    r"backend|back-end|frontend|front-end|full[- ]?stack|programmer|cloud|cybersecurity|"
    r"ui/?ux|ux/?ui|ui|ux|product design(er)?|"
    r"react|angular|vue|node\.?js|typescript|javascript|python|golang|rust|c\+\+|c#|\.net|"
    r"ios|android|flutter|kotlin|swift|kubernetes|terraform|"
    r"(platform|infrastructure|security|network|systems|test|qa|quality|automation|data|"
    r"mobile|web|firmware|embedded|product|release|support|forward deployed|ai) engineer|"
    r"(solutions?|cloud|software|security|enterprise|data) architect|"
    r"sdet|technical lead|tech lead|technical (program|project) manager|scrum master|"
    r"engineering manager|vp of engineering|cto|ciso|"
    r"it (support|specialist|technician|manager|director|administrator)|"
    r"help ?desk|desktop support|sysadmin|system(s)? (administrator|analyst)|"
    r"network administrator|database|dba)\b",
    flags=re.IGNORECASE,
)
_NON_TECH_ENGINEER = re.compile(
    r"\b(mechanical|civil|electrical|chemical|manufacturing|field|sales|customer success|"
    r"solutions? consultant|process|facilities|plant|maintenance|structural|hvac|safety|mining|"
    r"recruiter|talent acquisition)\b",
    flags=re.IGNORECASE,
)


def add_tech_flag(postings):
    """Add is_tech_title: True when the title looks like a software/data/IT job.

    Keyword rule on the title only (transparent, but imperfect: e.g. "Sales Engineer"
    is excluded on purpose). State this as a limitation in the report.
    """
    table = postings.copy()
    titles = table["title"].fillna("")
    looks_tech = titles.map(lambda title: bool(_TECH_TITLE.search(title)))
    not_tech = titles.map(lambda title: bool(_NON_TECH_ENGINEER.search(title)))
    table["is_tech_title"] = looks_tech & ~not_tech
    return table


# =============================================================================
# 10. FULL PIPELINE
# =============================================================================
def clean_postings(raw_postings, world_bank_table):
    """Run every cleaning step in order. Returns (cleaned_table, report).

    report is a dict of counts per step (rows removed, values fixed...), ready to print
    or paste into the cleaning log in the report.
    """
    report = {"rows_in": len(raw_postings)}

    # Start from the postings' own columns: the old wb_ columns are rebuilt at the end,
    # because country_code changes in step 8.
    table = raw_postings.drop(columns=[c for c in raw_postings.columns if c.startswith("wb_")])

    table = standardize_types_and_categories(table)
    table = clean_text_columns(table)
    table = parse_dates(table)

    before = len(table)
    table = remove_duplicates(table)
    report["duplicates_removed"] = before - len(table)

    table = extract_salary_bounds(table)
    report["salary_regex_agrees_with_publisher"] = int(table["salary_regex_agrees"].sum())
    report["salary_regex_disagrees"] = int((~table["salary_regex_agrees"] & table["salary_min_regex"].notna()).sum())
    report["salary_text_unparsed"] = int(table["salary_min_regex"].isna().sum())

    table = validate_and_annualize_salary(table)
    report["salary_invalid"] = int((~table["salary_valid"]).sum())
    report["hourly_postings"] = int((table["salary_period"] == "hour").sum())
    report["hourly_part_time_like"] = int(table["part_time_hourly"].sum())

    table = flag_salary_outliers(table)
    report["salary_outliers_flagged"] = int(table["salary_outlier"].sum())

    missing_before = int(table["country_code"].isna().sum())
    table = fill_country_from_location(table)
    report["country_missing_before"] = missing_before
    report["country_filled_by_rules"] = int((table["country_code_source"] == "inferred_by_rules").sum())
    report["country_filled_by_gazetteer"] = int((table["country_code_source"] == "inferred_by_gazetteer").sum())
    report["country_still_unknown"] = int((table["country_code_source"] == "unknown").sum())

    table = add_tech_flag(table)
    report["tech_title_postings"] = int(table["is_tech_title"].sum())

    table = merge_with_worldbank(table, world_bank_table)
    report["matched_world_bank"] = int(table["wb_iso2"].notna().sum())
    report["rows_out"] = len(table)
    return table, report
