"""Project constants: names, limits, model IDs and field names. Never holds secrets."""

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
