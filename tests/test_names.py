"""Tests for src/names.py. The companies in the filings are real, public SEC filers."""

from datetime import date

import pytest

from src import airtable, names


@pytest.mark.parametrize(
    ("filer", "text", "name"),
    [
        ("HUBSPOT INC", "HUBSPOT, INC.\nHubSpot, Inc. today said. HubSpot will.", "HubSpot"),
        ("INTUIT INC.", "Intuit Inc. (Nasdaq: INTU)", "Intuit"),
        # In capitals even in a normal sentence, as the ending shows.
        ("NVIDIA CORP", "NVIDIA Corporation today said", "NVIDIA"),
        # The ordinary word is far more common.
        ("TARGET CORP", "our target, the target. Target Corporation said", "Target"),
        ("BANK OF AMERICA CORP /DE/", "", "Bank of America"),
        ("CVS HEALTH CORP", "", "CVS Health"),
        ("AT&T INC.", "AT&T Inc. said", "AT&T"),
        # Already as the company writes it.
        ("Dow Inc.", "Dow Inc. said", "Dow Inc."),
    ],
)
def test_filer_names_become_normal_and_keep_their_id(filer: str, text: str, name: str) -> None:
    shown, notes = names.plain_name(filer, [text])
    assert shown == name
    assert bool(notes) is (shown != filer)
    assert all(filer in note for note in notes)
    assert ("CHECK" in "".join(notes)) is (bool(notes) and not text)
    day = date(2026, 12, 1)
    assert airtable.candidate_id(shown, day) == airtable.candidate_id(filer, day)


def test_a_name_without_words_is_left_alone() -> None:
    assert names.plain_name("", []) == ("", [])
