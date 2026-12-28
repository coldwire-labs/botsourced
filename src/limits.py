"""Spending and Airtable caps. They are not in this repo: each run is given them when it starts.

The workflows pass one GitHub repository secret, LIMITS, in the environment variable of the same
name. It is a JSON object on a single line, with every cap as text. A run refuses to start if a
cap is missing, is not a plain number, or doesn't fit with the others. There are no defaults, so
a mistake can never mean "no limit".

Error messages name the setting but never its value, because run logs are public.
"""

import json
import os
import re
from dataclasses import dataclass, fields
from decimal import Decimal
from functools import lru_cache
from typing import Any

VARIABLE = "LIMITS"
MAX_TEXT_LENGTH = 100_000
# ASCII digits only: no sign, currency, exponent, separator or space.
AMOUNT = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4})?")
WHOLE_NUMBER = re.compile(r"[0-9]{1,5}")

# The most scheduled runs in a month of 31 days. A test compares them with backfill.SCHEDULE.
PIPELINE_RUNS = 62
EXPORT_RUNS = 62
CLEANUP_RUNS = 5


class LimitsError(Exception):
    """A cap is missing or wrong, so nothing may run. The message is safe to log."""


@dataclass(frozen=True)
class Limits:
    """Every cap. Its name in LIMITS is the same, in capitals."""

    # Claude, in US dollars.
    claude_max_dollars_per_month: Decimal
    match_max_dollars_per_run: Decimal
    # Counted for one request whose real cost is unknown, such as after a timeout.
    match_request_dollars: Decimal
    # Set aside before each layoff, for the AI evidence search and the second check. The run
    # stops if this would pass its cap.
    match_reserve_dollars: Decimal
    # Set aside before the people-first search and its check. Without it, there is no statement.
    statement_reserve_dollars: Decimal
    # Set aside before each paid search for a page that confirms or replaces another.
    confirm_reserve_dollars: Decimal
    # The API can't stop a request at a price, so this is checked after the fact.
    discovery_test_max_dollars: Decimal
    # The backfill, on top of the scheduled runs.
    backfill_max_dollars: Decimal
    backfill_max_dollars_per_run: Decimal
    backfill_max_dollars_per_month: Decimal
    # Kept for each lead already found before another week is searched.
    backfill_dollars_per_lead: Decimal
    # Airtable requests by each job, retries included, and by all jobs in a month.
    airtable_max_requests_pipeline: int
    airtable_max_requests_export: int
    airtable_max_requests_cleanup: int
    airtable_max_requests_backfill: int
    airtable_max_requests_seeds: int
    airtable_max_requests_per_month: int


NAMES = tuple(field.name.upper() for field in fields(Limits))


def load() -> Limits:
    """Return the caps that this run was given. Raises LimitsError if any can't be used."""
    return parse(os.environ.get(VARIABLE, ""))


@lru_cache(maxsize=8)
def parse(text: str) -> Limits:
    if not text.strip():
        raise LimitsError(f"{VARIABLE} is not set")
    # GitHub hides each line of a secret by itself, so a line with only a brace would be hidden
    # everywhere in the log.
    if len(text.strip().splitlines()) > 1:
        raise LimitsError(f"{VARIABLE} is not on a single line")
    try:
        given = json.loads(text) if len(text) <= MAX_TEXT_LENGTH else None
    except (ValueError, RecursionError):
        given = None
    if not isinstance(given, dict):
        raise LimitsError(f"{VARIABLE} is not a JSON object")
    limits = Limits(**{field.name: _read(given, field) for field in fields(Limits)})
    _check_together(limits)
    return limits


def _read(given: dict[str, Any], field: Any) -> Decimal | int:
    name = field.name.upper()
    value = given.get(name)
    if value is None or value == "":
        raise LimitsError(f"{name} is missing")
    is_count = field.type is int
    pattern = WHOLE_NUMBER if is_count else AMOUNT
    # Only text is accepted. A JSON number could be NaN or lose precision.
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise LimitsError(f"{name} is not a {'whole number' if is_count else 'plain number'}")
    number = int(value) if is_count else Decimal(value)
    if number <= 0:
        raise LimitsError(f"{name} is not above zero")
    return number


def _check_together(limits: Limits) -> None:
    """Check the worst month, so that one mistyped cap can't pass the limit for all of them."""
    dollars = (
        PIPELINE_RUNS * limits.match_max_dollars_per_run + limits.backfill_max_dollars_per_month
    )
    if dollars > limits.claude_max_dollars_per_month:
        raise LimitsError("the caps add up to more than CLAUDE_MAX_DOLLARS_PER_MONTH")
    calls = (
        PIPELINE_RUNS * limits.airtable_max_requests_pipeline
        + EXPORT_RUNS * limits.airtable_max_requests_export
        + CLEANUP_RUNS * limits.airtable_max_requests_cleanup
    )
    if calls > limits.airtable_max_requests_per_month:
        raise LimitsError("the caps add up to more than AIRTABLE_MAX_REQUESTS_PER_MONTH")
