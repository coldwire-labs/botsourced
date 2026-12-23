"""Project constants: names, limits, model IDs and field names. Never holds secrets."""

from decimal import Decimal

PROJECT_NAME = "Botsourced"

# SEC EDGAR. The SEC allows 10 requests per second; we stay at half of that.
SEC_ARCHIVES_URL = "https://www.sec.gov/Archives/"
SEC_USER_AGENT = f"{PROJECT_NAME} corrections@coldwirelabs.com"
SEC_MAX_REQUESTS_PER_SECOND = 5
SEC_TIMEOUT_SECONDS = 30
SEC_MAX_ATTEMPTS = 3
SEC_BACKOFF_SECONDS = 2.0

# State WARN notices.
WARN_USER_AGENT = SEC_USER_AGENT
WARN_MAX_BYTES = 25_000_000
WARN_MAX_ROWS = 50_000
WARN_TIMEOUT_SECONDS = 30
# A limit on the whole download, because the timeout above restarts with every read.
WARN_DOWNLOAD_SECONDS = 120
WARN_MAX_ATTEMPTS = 3
WARN_BACKOFF_SECONDS = 2.0

# GDELT DOC 2.0. Its docs give no rate limit, but its 429 response asks for one request every
# 5 seconds. It can still refuse requests spaced much further apart than that.
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
GDELT_USER_AGENT = SEC_USER_AGENT
GDELT_MAX_RECORDS = 250
GDELT_WINDOW_DAYS = 90
GDELT_SECONDS_BETWEEN_REQUESTS = 6.0
GDELT_MAX_REQUESTS_PER_RUN = 20
GDELT_MAX_BYTES = 5_000_000
GDELT_TIMEOUT_SECONDS = 30
GDELT_DOWNLOAD_SECONDS = 60
GDELT_MAX_ATTEMPTS = 3
GDELT_BACKOFF_SECONDS = 30.0

# Claude API. Prices are US dollars, from https://platform.claude.com/docs/en/about-claude/pricing
CLAUDE_MODEL = "claude-haiku-5-5"
CLAUDE_EFFORT = "medium"
# Applies to each model call. One request with searches makes several calls.
CLAUDE_MAX_TOKENS = 8_000
CLAUDE_TIMEOUT_SECONDS = 90
CLAUDE_SEARCH_PRICE = Decimal("0.01")
# Input and output prices per million tokens, for short prompts and for longer ones.
CLAUDE_LONG_PROMPT_TOKENS = 100_000
CLAUDE_PRICES = (Decimal("0.10"), Decimal("0.50"))
CLAUDE_LONG_PROMPT_PRICES = (Decimal("0.50"), Decimal("2.50"))

# Spending caps. Raising any of them needs maintainer approval and an update to docs/SETUP.md.
MATCH_MAX_SEARCHES_PER_COMPANY = 3
MATCH_MAX_COMPANIES_PER_RUN = 4
MATCH_MAX_DOLLARS_PER_RUN = Decimal("0.16")
# Set aside before each company. The run stops if this would pass the ceiling above.
MATCH_RESERVE_DOLLARS = Decimal("0.08")

# Statements. A quote must be under 15 words.
MATCH_MAX_QUOTE_WORDS = 14
MATCH_BLOCKED_DOMAINS = (
    "bsky.app",
    "facebook.com",
    "instagram.com",
    "linkedin.com",
    "reddit.com",
    "threads.net",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "youtube.com",
)

# Checking source pages. The whole check covers DNS, redirects and the retry.
VERIFY_USER_AGENT = SEC_USER_AGENT
VERIFY_MAX_BYTES = 3_000_000
VERIFY_TIMEOUT_SECONDS = 10.0
VERIFY_TOTAL_SECONDS = 30.0
VERIFY_MAX_REDIRECTS = 3
VERIFY_MAX_ATTEMPTS = 2
VERIFY_BACKOFF_SECONDS = 2.0

# Airtable. The Free plan allows 1,000 calls per workspace per month, 1,000 records per base
# and 5 requests per second. Raising a limit needs an update to the budget in docs/SETUP.md.
AIRTABLE_URL = "https://api.airtable.com/v0"
AIRTABLE_TABLE = "Entries"
AIRTABLE_MAX_REQUESTS_PER_SECOND = 4
# Airtable's own limits for one request.
AIRTABLE_BATCH_SIZE = 10
AIRTABLE_PAGE_SIZE = 100
# Hard caps for each job. Every attempt counts, including retries.
AIRTABLE_MAX_REQUESTS_CREATE = 6
AIRTABLE_MAX_REQUESTS_EXPORT = 12
AIRTABLE_MAX_REQUESTS_CLEANUP = 22
AIRTABLE_MAX_ATTEMPTS = 2
# Airtable refuses everything for 30 seconds after a 429.
AIRTABLE_RATE_LIMIT_SECONDS = 31.0
AIRTABLE_BACKOFF_SECONDS = 5.0
AIRTABLE_TIMEOUT_SECONDS = 30
AIRTABLE_DOWNLOAD_SECONDS = 60
AIRTABLE_MAX_BYTES = 5_000_000

# Weekly cleanup. Ages are counted from the day a record was created.
AIRTABLE_REJECTED_MIN_DAYS = 7
AIRTABLE_APPROVED_MIN_DAYS = 30
AIRTABLE_MAX_DELETES_PER_CLEANUP = 100
AIRTABLE_RECORD_LIMIT = 1_000
AIRTABLE_RECORD_WARNING = 800

# The pipeline. How many days back each source is read. States publish notices late.
EDGAR_LOOKBACK_DAYS = 7
WARN_LOOKBACK_DAYS = 45
GDELT_LOOKBACK_DAYS = 3
# Scope: a layoff counts if it reaches either of these.
MIN_EMPLOYEES = 50
MIN_WORKFORCE_FRACTION = 0.05
MAX_CANDIDATES_PER_RUN = 5
# The same company seen this many months either side may be the same layoff.
DUPLICATE_MONTHS = 3

# Files the pipeline commits, as paths from the top of the repo. They are public.
# The permanent public record:
ENTRIES_CSV = "data/entries.csv"
# The dedup list. It holds hashes, never company names:
SEEN_CSV = "data/seen.csv"
RUN_LOGS = "logs/runs"

# Airtable field names. They must match scripts/setup_airtable.py exactly.
FIELD_COMPANY = "Company"
FIELD_QUOTE = "Statement Quote"
FIELD_SPEAKER = "Speaker"
FIELD_STATEMENT_DATE = "Statement Date"
FIELD_STATEMENT_URL = "Statement URL"
FIELD_LAYOFF_DATE = "Layoff Date"
FIELD_EMPLOYEES = "Employees Cut"
FIELD_WORKFORCE = "% of Workforce"
FIELD_LAYOFF_URL = "Layoff URL"
FIELD_LAYOFF_SOURCE = "Layoff Source"
FIELD_AI_CONFIRMED = "Confirmed AI-Related"
FIELD_AI_URL = "AI Statement URL"
FIELD_STATUS = "Status"
FIELD_CANDIDATE_ID = "Candidate ID"
FIELD_CONFIDENCE = "Confidence"
FIELD_NOTES = "Reviewer Notes"
# A formula added by hand after setup. Never written.
FIELD_GAP = "Gap (weeks)"

LAYOFF_SOURCES = ("SEC 8-K", "WARN notice", "Company statement", "News")
