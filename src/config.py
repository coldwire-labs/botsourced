"""Project constants: names, limits, model IDs and field names. Never holds secrets."""

from datetime import UTC, date, datetime
from decimal import Decimal

PROJECT_NAME = "Botsourced"

# SEC EDGAR. The SEC allows 10 requests per second; we stay at half of that.
SEC_DOMAIN = "sec.gov"
SEC_ARCHIVES_URL = "https://www.sec.gov/Archives/"
# The only two other addresses that are read: the list of companies, and one company's filings.
SEC_COMPANIES_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:0>10}.json"
SEC_USER_AGENT = f"{PROJECT_NAME} corrections@coldwirelabs.com"
SEC_MAX_REQUESTS_PER_SECOND = 5
SEC_TIMEOUT_SECONDS = 30
SEC_MAX_ATTEMPTS = 3
SEC_BACKOFF_SECONDS = 2.0

# Which filings are read. A 6-K comes from a foreign company and has no items.
SEC_ITEMS = ("2.02", "2.05", "7.01", "8.01")
SEC_MAX_FILING_BYTES = 60_000_000
# A layoff dated earlier than this before the filing is an old one.
EDGAR_NEW_DAYS = 30
# A filing can confirm a layoff if it was filed from this many days before the announcement to
# this many after. A company has four business days to file an 8-K.
SEC_CONFIRM_DAYS = (1, 6)
SEC_CONFIRM_MAX_FILINGS = 5

# State WARN notices.
WARN_USER_AGENT = SEC_USER_AGENT
WARN_MAX_BYTES = 25_000_000
WARN_MAX_ROWS = 50_000
WARN_TIMEOUT_SECONDS = 30
# A limit on the whole download, because the timeout above restarts with every read.
WARN_DOWNLOAD_SECONDS = 120
WARN_MAX_ATTEMPTS = 3
WARN_BACKOFF_SECONDS = 2.0
# States known to refuse us. Their HTTP 403 is a warning. We keep asking, never disguised.
WARN_KNOWN_BLOCKS = ("CA",)
# The Crawl-delay in the robots.txt of the site that hosts New York's file.
WARN_NY_PAUSE_SECONDS = 10.0

# Claude API. Prices are US dollars, from https://platform.claude.com/docs/en/about-claude/pricing
CLAUDE_MODEL = "claude-haiku-5-5"
CLAUDE_EFFORT = "medium"
# The second, independent check. It reads the page and can only lower or reject a label.
SECOND_CHECK_MODEL = "claude-sonnet-5-6"
SECOND_CHECK_EFFORT = "medium"
# Its thinking counts toward this limit too.
SECOND_CHECK_MAX_TOKENS = 3_000
SECOND_CHECK_PRICES = (Decimal("2"), Decimal("10"))
# Applies to each model call. One request with searches makes several calls.
CLAUDE_MAX_TOKENS = 8_000
CLAUDE_TIMEOUT_SECONDS = 90
CLAUDE_SEARCH_PRICE = Decimal("0.01")
# Input and output prices per million tokens, for short prompts and for longer ones.
CLAUDE_LONG_PROMPT_TOKENS = 100_000
CLAUDE_PRICES = (Decimal("0.10"), Decimal("0.50"))
CLAUDE_LONG_PROMPT_PRICES = (Decimal("0.50"), Decimal("2.50"))

# Spending caps. Raising any of them needs maintainer approval and an update to docs/SETUP.md.
# The AI evidence search goes first for each layoff, then the people-first search.
EVIDENCE_MAX_SEARCHES = 2
MATCH_MAX_SEARCHES_PER_COMPANY = 2
MATCH_MAX_COMPANIES_PER_RUN = 4
MATCH_MAX_DOLLARS_PER_RUN = Decimal("0.18")
# Counted for one request whose real cost is unknown, such as after a timeout.
MATCH_REQUEST_DOLLARS = Decimal("0.035")
# Set aside before each layoff, for the AI evidence search and the second check. The run stops
# if this would pass the ceiling above.
MATCH_RESERVE_DOLLARS = Decimal("0.07")
# Set aside before the people-first search and its check. Without it, the entry has no statement.
STATEMENT_RESERVE_DOLLARS = Decimal("0.05")

# AI evidence. The quote may be this many days before or after the announcement.
EVIDENCE_WINDOW_DAYS = 92
# How much page text goes with one request.
EVIDENCE_MAX_TEXT = 12_000

# The discovery search for newly announced layoffs. It shares the ceiling above and goes first.
# The same rule applies to raising its cap. The searches are split evenly over two requests: one
# for sites that can support an entry, and one for leads anywhere else.
DISCOVERY_MAX_SEARCHES = 4
# Paid searches for a page that confirms a lead or replaces one that turned us away, with one
# search each, and what each may cost.
CONFIRM_MAX_SEARCHES_PER_RUN = 2
CONFIRM_RESERVE_DOLLARS = Decimal("0.02")
DISCOVERY_TIMEOUT_SECONDS = 180
# For each of the two discovery requests. Their thinking and their list of layoffs did not always
# fit in CLAUDE_MAX_TOKENS.
DISCOVERY_MAX_TOKENS = 16_000
DISCOVERY_MIN_EMPLOYEES = 100
DISCOVERY_MAX_LAYOFFS = 10
# A limit on checking all the pages it found.
DISCOVERY_CHECK_SECONDS = 240.0
# The discovery test, started by hand for a past window. It makes two requests. The API can't stop
# a request at a price, so a run that passes this limit fails after the fact.
DISCOVERY_TEST_MAX_DOLLARS = Decimal("0.06")
# As long as the pipeline's own window, both ends included.
DISCOVERY_TEST_MAX_DAYS = 4
# Sites where companies publish their own statements and filings.
PRESS_WIRES = (
    "accessnewswire.com",
    "businesswire.com",
    "globenewswire.com",
    "prnewswire.com",
)
COMPANY_STATEMENT_DOMAINS = (*PRESS_WIRES, SEC_DOMAIN)

# The project's monthly spending limit for Claude. Every cap together must stay under it.
# Raised for the 2026 backfill. Put back to 3.50 and 15.00 on 2027-02-01, and the Console limit
# to $15.
CLAUDE_MAX_DOLLARS_PER_MONTH = Decimal("20.00")

# The backfill, started by hand. Both modes share these caps, on top of the scheduled runs.
BACKFILL_MAX_DOLLARS = Decimal("12.00")
BACKFILL_MAX_DOLLARS_PER_RUN = Decimal("0.50")
# Raised for the 2026 backfill. Put back to 3.50 and 15.00 on 2027-02-01, and the Console limit
# to $15.
BACKFILL_MAX_DOLLARS_PER_MONTH = Decimal("7.00")
# Set to True to pause the weeks mode.
BACKFILL_WEEKS_PAUSED = False
# Weeks searched before this time are searched again. What they cost still counts. The run of
# December 23 used the old entry rule. The two of December 28 lost layoffs, because news outlets
# turned our client away and no other page was looked for.
BACKFILL_WEEKS_SINCE = datetime(2026, 12, 28, 18, 45, tzinfo=UTC)
BACKFILL_MAX_COMPANIES_PER_RUN = 10
BACKFILL_MAX_WEEKS_PER_RUN = 4
BACKFILL_MAX_TRIES_PER_WEEK = 2
# Kept for each lead already found before another week is searched.
BACKFILL_DOLLARS_PER_LEAD = Decimal("0.04")
# The 52 weeks that end on this day. Moving it would lose track of the weeks already searched.
BACKFILL_LAST_DAY = date(2026, 12, 23)
BACKFILL_WEEKS = 52
# How far a WARN notice's date may be from the date typed for a seed.
SEED_WARN_DAYS = 14
# Official WARN sites that don't end in .gov.
WARN_OTHER_DOMAINS = ("illinoisworknet.com",)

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
# Sites whose terms don't allow automated reading. Never searched for or fetched.
NO_FETCH_DOMAINS = ("techcrunch.com",)
# Never a lead: layoff trackers, aggregators, republishers, content farms, forums and blogs.
LEAD_BLOCKED_DOMAINS = (
    "aol.com",
    "cheapism.com",
    "cryptobriefing.com",
    "digg.com",
    "finance.yahoo.com",
    "finimize.com",
    "fourweekmba.com",
    "ibtimes.co.uk",
    "ibtimes.com",
    "intellizence.com",
    "layoffhedge.com",
    "layoffs.fyi",
    "medium.com",
    "msn.com",
    "news.ycombinator.com",
    "officechai.com",
    "quora.com",
    "routenote.com",
    "stockanalysis.com",
    "substack.com",
    "thelayoff.com",
    "trueup.io",
    "warntracker.com",
)
# The only news sites that may support an entry, besides the company's own pages. Adding one
# needs maintainer approval.
MAJOR_OUTLETS = (
    "abcnews.com",
    "abcnews.go.com",
    "apnews.com",
    "asia.nikkei.com",
    "axios.com",
    "bbc.co.uk",
    "bbc.com",
    "bloomberg.com",
    "cbc.ca",
    "cbsnews.com",
    "cnbc.com",
    "cnn.com",
    "dw.com",
    "economist.com",
    "fastcompany.com",
    "fiercebiotech.com",
    "fortune.com",
    "ft.com",
    "gamedeveloper.com",
    "geekwire.com",
    "itv.com",
    "latimes.com",
    "marketwatch.com",
    "nbcnews.com",
    "npr.org",
    "nytimes.com",
    "personneltoday.com",
    "politico.com",
    "retaildive.com",
    "reuters.com",
    "seattletimes.com",
    "siliconrepublic.com",
    "straitstimes.com",
    "theglobeandmail.com",
    "theguardian.com",
    "theverge.com",
    "usatoday.com",
    "washingtonpost.com",
    "wsj.com",
)
# These don't let Claude's search read them, as found on December 23, 2026. Its API refuses a
# whole request that names one, so they are left out of the first discovery request. They stay
# in MAJOR_OUTLETS, because a seed may still link to them.
SEARCH_BLOCKED_OUTLETS = (
    "apnews.com",
    "bbc.co.uk",
    "bbc.com",
    "dw.com",
    "economist.com",
    # Left out for another reason: it answers HTTP 403 even to robots.txt, and its results are
    # biotech layoffs with no link to AI (run of 2026-12-28).
    "fiercebiotech.com",
    "ft.com",
    "latimes.com",
    "marketwatch.com",
    "nytimes.com",
    "politico.com",
    "reuters.com",
    "straitstimes.com",
    "theglobeandmail.com",
    "theguardian.com",
    "theverge.com",
    "usatoday.com",
    "wsj.com",
)
SEARCHABLE_OUTLETS = tuple(site for site in MAJOR_OUTLETS if site not in SEARCH_BLOCKED_OUTLETS)

# Checking source pages. The whole check covers DNS, redirects and the retry.
VERIFY_USER_AGENT = SEC_USER_AGENT
VERIFY_MAX_BYTES = 3_000_000
VERIFY_TIMEOUT_SECONDS = 10.0
VERIFY_TOTAL_SECONDS = 30.0
VERIFY_MAX_REDIRECTS = 3
VERIFY_MAX_ATTEMPTS = 2
VERIFY_BACKOFF_SECONDS = 2.0
# RFC 9309 asks for at least five redirects for robots.txt.
ROBOTS_MAX_REDIRECTS = 5
# How often one run asks an outlet for its robots.txt if that fails for a temporary reason.
ROBOTS_MAX_TRIES = 3

# Airtable. The Free plan allows 1,000 calls per workspace per month, 1,000 records per base
# and 5 requests per second. Raising a limit needs an update to the budget in docs/SETUP.md.
AIRTABLE_URL = "https://api.airtable.com/v0"
AIRTABLE_TABLE = "Entries"
AIRTABLE_SEEDS_TABLE = "Seeds"
AIRTABLE_MAX_REQUESTS_PER_SECOND = 4
# Airtable's own limits for one request.
AIRTABLE_BATCH_SIZE = 10
AIRTABLE_PAGE_SIZE = 100
# Hard caps for each job. Every attempt counts, including retries.
AIRTABLE_MAX_REQUESTS_PIPELINE = 7
# 500 reviewed records, or 400 with one retry. The export runs twice a day.
AIRTABLE_MAX_REQUESTS_EXPORT = 5
AIRTABLE_MAX_REQUESTS_CLEANUP = 22
AIRTABLE_MAX_REQUESTS_BACKFILL = 7
# Also reads the Seeds table and writes its results, each with a retry.
AIRTABLE_MAX_REQUESTS_SEEDS = 11
# The most that all jobs may use. A backfill run won't start if it could pass this.
AIRTABLE_MAX_REQUESTS_PER_MONTH = 900
AIRTABLE_MAX_ATTEMPTS = 2
# How many records one lookup of Pending records may ask for. One page, so one call.
AIRTABLE_MAX_LOOKUPS = 100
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
# A layoff known only from WARN notices is searched for if the notices of all states add up to
# this many employees. The log counts the others as warn_under_250.
WARN_MIN_SEARCH_EMPLOYEES = 250
# How recently a layoff found by the discovery search must have been announced.
DISCOVERY_LOOKBACK_DAYS = 3
# Scope: a layoff counts if it reaches either of these.
MIN_EMPLOYEES = 50
MIN_WORKFORCE_FRACTION = 0.05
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
# When the layoff was announced: a notice, filing or announcement date. The gap starts here.
FIELD_LAYOFF_ANNOUNCED = "Layoff Announced"
# When it takes effect.
FIELD_LAYOFF_DATE = "Layoff Date"
FIELD_EMPLOYEES = "Employees Cut"
FIELD_WORKFORCE = "% of Workforce"
FIELD_LAYOFF_URL = "Layoff URL"
FIELD_LAYOFF_SOURCE = "Layoff Source"
FIELD_SCOPE = "Scope"
FIELD_AI_LINK = "AI Link"
FIELD_AI_QUOTE = "AI Quote"
FIELD_AI_SPEAKER = "AI Speaker"
FIELD_AI_DATE = "AI Statement Date"
FIELD_AI_URL = "AI Statement URL"
FIELD_STATUS = "Status"
FIELD_CANDIDATE_ID = "Candidate ID"
FIELD_CONFIDENCE = "Confidence"
FIELD_NOTES = "Reviewer Notes"
# A formula added by hand after setup. Never written.
FIELD_GAP = "Gap (weeks)"

# The Seeds table also has Company, Layoff URL, Layoff Announced and Employees Cut, as above.
FIELD_RESULT = "Result"

LAYOFF_SOURCES = ("SEC 8-K", "WARN notice", "Company statement", "News", "SEC 6-K")
SCOPE_US = "US"
SCOPE_WORLDWIDE = "Worldwide"
SCOPE_OUTSIDE_US = "Outside US"
SCOPES = (SCOPE_US, SCOPE_WORLDWIDE, SCOPE_OUTSIDE_US)
# The strongest first.
AI_CITED = "AI cited"
AI_IN_CONTEXT = "AI in context"
AI_LINKS = (AI_CITED, AI_IN_CONTEXT)
