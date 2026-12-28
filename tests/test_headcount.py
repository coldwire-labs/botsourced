"""Tests for src/headcount.py. All text is invented."""

from datetime import date

import pytest

from src.headcount import (
    Headcount,
    Mention,
    choose_scope,
    find_layoff_sentences,
    find_number,
    find_us_numbers,
    read_headcount,
)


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


# --- A filing that gives a count and a share: "by approximately N employees, or approximately N%" ---

ZORVOX = (
    "On December 3, 2026, Zorvox Technology S.A. (the \u201cCompany\u201d) announced organizational "
    "changes intended to better align operations with its strategic priorities, including a "
    "reduction of its workforce by approximately 700 employees, or approximately 8%."
)
ZORVOX_NEXT = (
    " The Company estimates that it will incur approximately \u20ac60-\u20ac65 million in charges in "
    "the fourth quarter of 2026, primarily consisting of severance-related payments, partially "
    "offset by forfeitures of equity awards by departing employees. The Company also intends to "
    "propose further organizational changes in certain jurisdictions, which are subject to "
    "consultation with works councils and could affect up to approximately 350 additional roles "
    "in 2027."
)


@pytest.mark.parametrize("text", [ZORVOX, ZORVOX + ZORVOX_NEXT])
def test_a_filing_with_a_count_and_a_share_is_read(text: str) -> None:
    size = read_headcount(text)
    assert size and (size.employees, size.workforce_fraction) == (700, 0.08)
    assert size.sentences == (ZORVOX,)


def test_its_numbers_are_found_on_a_page() -> None:
    assert find_number(ZORVOX, 700, False) == Mention(ZORVOX, True)
    assert find_number(ZORVOX, 8, True) == Mention(ZORVOX, True)


@pytest.mark.parametrize(
    "text",
    ["It cut some of its workforce of 400 employees.", "Layoffs hit some of its 400 employees."],
)
def test_total_staff_is_still_not_a_cut(text: str) -> None:
    assert read_headcount(text) is None and find_number(text, 400, False) is None


@pytest.mark.parametrize(
    ("text", "fraction"),
    [
        ("The Company initiated a reduction in force of approximately 66%, which is new.", 0.66),
        ("The Company will reduce its organizational headcount by approximately 60%.", 0.6),
        ("It will cut 400 jobs (about 5%) this month.", 0.05),
        ("It will cut 400 jobs, or 30% of its sales team.", None),
    ],
)
def test_other_ways_to_give_a_share(text: str, fraction: float | None) -> None:
    size = read_headcount(text)
    assert (size.workforce_fraction if size else None) == fraction


@pytest.mark.parametrize(
    ("text", "fraction"),
    [
        ("The Company will eliminate approximately 15% of positions.", 0.15),
        ("The plan will reduce approximately 15% of its positions.", 0.15),
        ("We are cutting about 12.5% of roles.", 0.125),
        ("The plan is a reduction of 8% of total headcount.", 0.08),
        ("The Company laid off 10 percent of employees.", 0.1),
        ("About 9% of staff will be laid off.", 0.09),
        ("It will eliminate 15% of positions across the company.", 0.15),
        ("It will cut 10% of its jobs.", 0.1),
        (
            "This plan involves the elimination of approximately 15% of positions across the "
            "Company.",
            0.15,
        ),
    ],
)
def test_a_share_of_positions_is_read(text: str, fraction: float) -> None:
    size = read_headcount(text)
    assert size and (size.employees, size.workforce_fraction) == (None, fraction)


@pytest.mark.parametrize(
    "text",
    [
        # No reduction verb, or only in another sentence.
        "The restructuring will affect approximately 15% of positions.",
        "The Company will cut costs. The restructuring will affect 15% of positions.",
        # A share of one team, place or kind of position.
        "The Company will eliminate 15% of positions in its sales division.",
        "It will cut 10% of its jobs in Ohio.",
        "The Company will eliminate 15% of sales positions.",
        "The Company will eliminate 15% of open positions.",
        # Not one clear number.
        "The Company will eliminate 10% to 15% of positions.",
        "It will eliminate 15% of positions and reduce its workforce by 12%.",
    ],
)
def test_other_shares_of_positions_are_refused(text: str) -> None:
    assert read_headcount(text) is None


# --- New layoffs in filings of any kind ---

FILED = date(2026, 12, 9)


@pytest.mark.parametrize(
    "text",
    [
        ZORVOX,
        "The Company will lay off approximately 1,200 employees.",
        "We are eliminating 300 positions worldwide.",
        "The reduction in force affects 20% of our workforce.",
    ],
)
def test_a_new_layoff_is_found(text: str) -> None:
    assert find_layoff_sentences(f"Results were strong.\n{text}\nThank you.", FILED) == [text]


@pytest.mark.parametrize(
    "text",
    [
        # No layoff words, or no clear number.
        "The Company has 1,200 employees.",
        "The storm affected 300 employees.",
        "Charges relate to workforce reductions.",
        "The Company may lay off 300 to 400 employees.",
        "The Tax Cuts and Jobs Act affected 300 employees.",
        # Old layoffs that a later report mentions.
        "On December 1, 2025, the Company issued layoff notices to 1,005 employees.",
        "In 2025, the Company laid off 300 employees.",
        "The previously announced layoffs affect 300 employees.",
        "Costs fell compared to last year, when we laid off 300 employees.",
        "We laid off 300 employees in the three months ended September 30, 2026.",
    ],
)
def test_other_sentences_are_not_new_layoffs(text: str) -> None:
    assert find_layoff_sentences(text, FILED) == []


def test_last_quarter_is_not_old_in_january() -> None:
    text = "We laid off 300 employees in the fourth quarter of 2026."
    assert find_layoff_sentences(text, date(2027, 1, 20)) == [text]
    assert find_layoff_sentences(text, date(2027, 5, 20)) == []


# --- Scope ---


@pytest.mark.parametrize(
    ("text", "employees", "proposed", "scope"),
    [
        ("It will cut 300 jobs in Ohio.", 300, "Worldwide", "US"),
        ("It will cut 1,500 jobs worldwide, including 300 in the U.S.", 1500, "US", "Worldwide"),
        ("It will cut 1,500 jobs worldwide, including 300 in the U.S.", 300, None, "US"),
        ("It will cut 300 jobs in Germany.", 300, "Outside US", "Outside US"),
        # A number without a place is the whole company's.
        (ZORVOX, 700, None, "Worldwide"),
    ],
)
def test_scope_comes_from_the_text_first(
    text: str, employees: int, proposed: str | None, scope: str
) -> None:
    assert choose_scope(text, [text], employees, proposed) == scope


# --- Upper limits ---


@pytest.mark.parametrize(
    ("text", "size", "limits"),
    [
        ("We will eliminate fewer than 4,000 jobs.", (4000, None), ("less than", "")),
        ("We will eliminate up to approximately 500 jobs.", (500, None), ("up to", "")),
        ("We will cut our workforce by less than 15%.", (None, 0.15), ("", "less than")),
        ("The cuts affect less than 15% of our workforce.", (None, 0.15), ("", "less than")),
        ("We will cut no more than 90 jobs.", (90, None), ("up to", "")),
        (
            "We will cut 300 employees, or less than 5% of our workforce.",
            (300, 0.05),
            ("", "less than"),
        ),
        # The limit is kept if another sentence leaves it out.
        ("We will cut up to 90 jobs. The 90 jobs will be cut in May.", (90, None), ("up to", "")),
        # More than a number is not an upper limit.
        ("We will cut more than 90 jobs.", (90, None), ("", "")),
    ],
)
def test_an_upper_limit_is_kept_with_its_number(
    text: str, size: tuple[int | None, float | None], limits: tuple[str, str]
) -> None:
    found = read_headcount(text)
    assert found
    assert (found.employees, found.workforce_fraction) == size
    assert (found.employees_limit, found.workforce_limit) == limits


def test_a_limited_number_is_preferred_to_a_headline() -> None:
    text = "Acme cuts 4,000 jobs.\nAcme will cut fewer than 4,000 jobs."
    found = find_number(text, 4000, False)
    assert found and (found.limit, found.is_exact) == ("less than", True)
    found = find_number("Acme will cut 300 to 400 jobs.", 400, False)
    assert found and (found.limit, found.is_exact) == ("", False)
