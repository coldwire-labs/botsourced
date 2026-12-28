"""Caps for every test. They are invented: the real ones are never in this repo."""

import json

import pytest

from src import limits

CAPS = {
    "CLAUDE_MAX_DOLLARS_PER_MONTH": "30.00",
    "MATCH_MAX_DOLLARS_PER_RUN": "0.32",
    "MATCH_REQUEST_DOLLARS": "0.04",
    "MATCH_RESERVE_DOLLARS": "0.10",
    "STATEMENT_RESERVE_DOLLARS": "0.06",
    "CONFIRM_RESERVE_DOLLARS": "0.03",
    "DISCOVERY_TEST_MAX_DOLLARS": "0.08",
    "BACKFILL_MAX_DOLLARS": "20.00",
    "BACKFILL_MAX_DOLLARS_PER_RUN": "0.80",
    "BACKFILL_MAX_DOLLARS_PER_MONTH": "9.00",
    "BACKFILL_DOLLARS_PER_LEAD": "0.06",
    "AIRTABLE_MAX_REQUESTS_PIPELINE": "8",
    "AIRTABLE_MAX_REQUESTS_EXPORT": "6",
    "AIRTABLE_MAX_REQUESTS_CLEANUP": "24",
    "AIRTABLE_MAX_REQUESTS_BACKFILL": "8",
    "AIRTABLE_MAX_REQUESTS_SEEDS": "12",
    "AIRTABLE_MAX_REQUESTS_PER_MONTH": "995",
}


@pytest.fixture(autouse=True)
def caps(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setenv(limits.VARIABLE, json.dumps(CAPS))
    return dict(CAPS)
