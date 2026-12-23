"""Tests for src/headcount.py. All text is invented."""

import pytest

from src.headcount import Headcount, find_us_numbers, read_headcount


@pytest.mark.parametrize(
    ("text", "employees", "fraction"),
    [
        ("The plan will affect approximately 1,200 employees.", 1200, None),
        ("The Company will reduce its workforce by approximately 10%.", None, 0.1),
        ("We will eliminate about 150 full-time positions.", 150, None),
        ("The layoffs affect 200 of its 5,000 employees.", 200, None),
        ("A reduction in force of 300 employees, or 12.5% of its workforce.", 300, 0.125),
        (
            "The reduction affects approximately 10% of the Company\u2019s total workforce, or "
            "approximately 200 employees.",
            200,
            0.1,
        ),
        ("It provided notice of termination to 150 affected employees.", 150, None),
        ("The plan reduces 8 percent of our global workforce.", None, 0.08),
        # The same number twice is still one number.
        ("It will lay off 90 employees.\nThe 90 job cuts affect 90 workers.", 90, None),
        # A total is not a layoff, and doesn't hide the real number.
        ("Layoffs affect 90 workers. The reduction leaves the staff of 400 employees.", 90, None),
        # A clear percentage is kept when the counts disagree.
        ("It will cut 90 employees, including 40 workers in Ohio, or 6% of its staff.", None, 0.06),
    ],
)
def test_one_clear_size(text: str, employees: int | None, fraction: float | None) -> None:
    found = read_headcount(text)
    assert found
    assert (found.employees, found.workforce_fraction) == (employees, fraction)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "The Company will close a plant and record exit costs.",
        "The Company employs 5,000 employees.",
        "The cuts follow a review of the Company's 5,000 employees.",
        "The plan reduces staff from 1,000 to 800 employees.",
        "The plan will affect between 100 and 120 employees.",
        "The plan will affect 100 to 120 employees.",
        "The plan will affect 100-120 employees.",
        "The plan will affect up to 500 employees.",
        "It will eliminate 200 employees in May and lay off 300 workers in June.",
        "It will reduce its workforce by 10% to 12%.",
        "It will eliminate 80 open positions.",
        "Severance costs are $50 million for employees.",
        "Severance is paid for 60 days to employees.",
        "The layoffs will end in 2026 employees were told.",
        "The plan affects 10% of its sales workforce.",
        "The layoffs affect 0 employees.",
        "The layoffs affect 999,999,999 employees.",
    ],
)
def test_nothing_clear(text: str) -> None:
    assert read_headcount(text) is None


def test_keeps_the_sentences_it_used_and_cuts_long_ones() -> None:
    first = "The layoffs affect 90 employees."
    second = "They reduce its workforce by 6%."
    assert read_headcount(f"Item 2.05\nIntro. {first} {second}") == Headcount(
        90, 0.06, (first, second)
    )
    found = read_headcount("The layoffs affect 90 employees " + "and more " * 200)
    assert found and len(found.sentences[0]) == 400


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("Acme will lay off 300 employees in the United States.", [300]),
        ("Acme will lay off 300 U.S. employees.", [300]),
        ("The cuts affect 300 US-based workers.", [300]),
        ("Acme is cutting 1,500 jobs worldwide, including 300 in the U.S.", [300]),
        ("Acme will cut 1,500 jobs, 300 of them in the US.", [300]),
        ("In the U.S., Acme will cut 300 jobs.", [300]),
        ("Acme will lay off 120 workers at its Dayton, Ohio, plant.", [120]),
        ("On March 3, 2026, Acme cut 120 jobs in New Jersey.", [120]),
        ("Acme will cut 90 jobs in Texas and 60 jobs in Ohio.", [90, 60]),
        # Only a worldwide number, or no place at all.
        ("Acme is cutting 1,500 jobs worldwide.", []),
        ("Acme is cutting 1,500 jobs.", []),
        ("Acme is cutting 1,500 jobs globally, some in the United States.", []),
        ("Acme will cut 1,500 jobs, including workers in California.", []),
        ("In the U.S. and Canada, Acme will cut 1,500 jobs.", []),
        ("Acme will cut 1,500 jobs in the United States and Canada.", []),
        ("Acme, based in California, will cut 1,500 jobs.", []),
        ("The U.S. company will cut 1,500 jobs.", []),
        ("Acme told us it will cut 1,500 jobs.", []),
        ("In the U.S., Acme announced 1,500 job cuts and 1,500 jobs worldwide will go.", []),
        # Not a number of job cuts.
        ("Acme has 5,000 employees in the United States and will cut costs.", []),
        ("Acme employs 5,000 workers in Ohio.", []),
        ("Acme will cut 10% of its jobs in the U.S.", []),
        ("Acme will cut $300 million in the U.S.", []),
    ],
)
def test_us_numbers(text: str, numbers: list[int]) -> None:
    assert list(find_us_numbers(text)) == numbers


def test_a_person_must_still_confirm_the_us_number() -> None:
    """A known limit: this number is the staff, not the cuts. The sentence goes in the notes."""
    text = "The layoffs follow growth to 5,000 employees in the U.S."
    assert list(find_us_numbers(text)) == [5000]


def test_an_upper_limit_in_the_us_is_not_exact() -> None:
    text = "Acme will cut up to 300 jobs in the U.S."
    assert find_us_numbers(text) == {300: (text, False)}
