"""Project constants: names, limits, model IDs and field names. Never holds secrets."""

PROJECT_NAME = "Botsourced"

# SEC EDGAR. The SEC allows 10 requests per second; we stay at half of that.
SEC_ARCHIVES_URL = "https://www.sec.gov/Archives/"
SEC_USER_AGENT = f"{PROJECT_NAME} corrections@coldwirelabs.com"
SEC_MAX_REQUESTS_PER_SECOND = 5
SEC_TIMEOUT_SECONDS = 30
SEC_MAX_ATTEMPTS = 3
SEC_BACKOFF_SECONDS = 2.0
