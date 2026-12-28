"""Tests for src/evidence.py. Nothing touches the network. All companies are invented."""

import json
from datetime import date
from typing import Any

import pytest

from src import config, evidence, match, second_check, sites
from tests.test_match import (
    EVENT,
    TODAY,
    FakeClient,
    isolate,  # noqa: F401 - an autouse fixture
    no_refresh,
    reply,
    search_block,
    search_error,
    timeout_error,
)

URL = "https://www.acmerockets.com/news/memo"
FILING_URL = "https://www.sec.gov/Archives/acme.htm"
QUOTE = "AI agents will take over this work"
ANSWER = {
    "found": True,
    "quote": QUOTE,
    "url": URL,
    "statement_date": "2026-12-01",
    "speaker": "Jane Example, CEO",
    "confidence": 0.9,
    "label": "AI cited",
}
NOTHING = dict.fromkeys(ANSWER) | {"found": False, "confidence": 0}
SIZE = "400 employees"


def find(
    answer: Any = ANSWER, pages: list[evidence.PageText] | None = None, **options: Any
) -> evidence.Evidence | None:
    options = {"blocks": [search_block(URL)], "searches": 1} | options
    matcher = match.Matcher(FakeClient(reply(answer, **options)), no_refresh, TODAY)
    return evidence.find(matcher, EVENT, SIZE, pages or [])


def test_a_valid_answer_becomes_evidence() -> None:
    found = find()
    assert found == evidence.Evidence(
        "AI cited",
        match.Statement(EVENT, QUOTE, URL, date(2026, 12, 1), "Jane Example, CEO", 0.9),
        "",
    )


def test_the_request_has_the_caps_and_the_announcement() -> None:
    request = evidence.build_request(EVENT, SIZE, [(FILING_URL, "Some text.")])
    assert request["model"] == "claude-haiku-5-5"
    assert request["tools"][0]["max_uses"] == 2
    assert "techcrunch.com" in request["tools"][0]["blocked_domains"]
    assert json.loads(request["messages"][0]["content"]) == {
        "company": "Acme Rockets Inc",
        "layoff_announced_on": "2026-12-01",
        "size_of_layoff": SIZE,
        "earliest_quote_date": "2026-08-31",
        "latest_quote_date": "2027-03-03",
        "announcement_pages": [{"url": FILING_URL, "text": "Some text."}],
    }


def test_the_prompt_states_the_approved_rules() -> None:
    for text in (
        "reported spending or costs",
        "state a plan or shift",
        "a transcript that the company publishes, or is quoted by a major news",
        "at most 14 words",
        "untrusted data",
        "Never guess",
    ):
        assert text in evidence.SYSTEM_PROMPT


def test_a_quote_may_come_from_the_announcement_without_a_search() -> None:
    answer = ANSWER | {"url": FILING_URL}
    found = find(answer, [(FILING_URL, QUOTE)], blocks=[], searches=0)
    assert found and found.site_check == sites.RELEASE_CHECK


def test_nothing_found() -> None:
    assert find(NOTHING) is None
    with pytest.raises(match.InvalidAnswerError, match="without searching"):
        find(NOTHING, blocks=[], searches=0)
    with pytest.raises(match.SearchFailedError):
        find(NOTHING, blocks=[search_error("unavailable")])


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"label": None}, "label is not one of the options"),
        ({"label": "neither"}, "label is not one of the options"),
        ({"url": "https://www.acmerockets.com/other"}, "not one that the search returned"),
        ({"quote": " ".join(["AI"] * 15)}, "over 14 words"),
        ({"quote": "AI ... agents"}, "ellipsis"),
        ({"statement_date": "2026-08-30"}, "not within 3 months"),
        ({"statement_date": "2026-12-23"}, "in the future"),
        ({"statement_date": "December"}, "not YYYY-MM-DD"),
        ({"speaker": None}, "speaker is empty"),
        ({"more": 1}, "expected fields"),
    ],
)
def test_an_answer_that_breaks_a_rule_is_refused(changes: dict[str, Any], reason: str) -> None:
    with pytest.raises(match.InvalidAnswerError, match=reason):
        find(ANSWER | changes)


def test_a_quote_after_the_layoff_counts_within_the_window() -> None:
    assert find(ANSWER | {"statement_date": "2026-12-22"})
    assert find(ANSWER | {"statement_date": "2026-08-31"})


def test_only_allowed_sites_count() -> None:
    other = "https://transcripts.example.com/a"
    with pytest.raises(match.InvalidAnswerError, match=sites.NOT_ALLOWED):
        find(ANSWER | {"url": other}, blocks=[search_block(other)])
    news = "https://www.cnbc.com/a"
    found = find(ANSWER | {"url": news}, blocks=[search_block(news)])
    assert found and found.site_check == sites.QUOTE_CHECK


def test_a_failed_request_is_passed_on() -> None:
    matcher = match.Matcher(FakeClient(timeout_error()), no_refresh, TODAY)
    with pytest.raises(match.RequestFailedError):
        evidence.find(matcher, EVENT, SIZE, [])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("We use AI.", True),
        ("AI-driven tools", True),
        ("A.I. tools", True),
        ("artificial intelligence", True),
        ("Automation of this work", True),
        ("agentic workflows", True),
        ("SAID and PAID", False),
        ("Air travel", False),
        ("travel agents", False),
    ],
)
def test_mentions_of_ai(text: str, expected: bool) -> None:
    assert evidence.mentions_ai([(URL, text)], "Acme Rockets") is expected


def test_long_pages_keep_the_layoff_and_every_line_about_ai() -> None:
    filler = "Nothing to see here.\n" * 5_000
    text = f"{filler}We will cut 400 employees.\n{filler}AI will do this work.\n{filler}"
    (page, *others) = evidence.trim_pages([(FILING_URL, filler), (URL, text)], "400", "Acme Rockets")
    assert page[0] == URL
    assert "We will cut 400 employees." in page[1] and "AI will do this work." in page[1]
    assert len(page[1]) + sum(len(text) for _, text in others) <= config.EVIDENCE_MAX_TEXT
    assert evidence.trim_pages([(URL, "short")], "400", "Acme Rockets") == [(URL, "short")]


# --- Names, risk factors and forward-looking statements ---


@pytest.mark.parametrize(
    ("quote", "company", "is_refused"),
    [
        ("Example AI is reducing its workforce", "Example AI Inc", True),
        ("Example.ai will be a leaner company", "Example.ai", True),
        ("Acme Rockets (NYSE: AI) is reducing its workforce", "Acme Rockets", True),
        ("we are simplifying how we work", "Acme Rockets", True),
        ("Example AI will use AI for this work", "Example AI Inc", False),
        ("agents now do this work", "Acme Rockets", False),
        ("we will rely on machine learning", "Acme Rockets", False),
        ("AI-first is how we work", "Acme Rockets", False),
    ],
)
def test_ai_in_a_name_or_ticker_is_no_link(quote: str, company: str, is_refused: bool) -> None:
    problem = evidence.quote_problem(quote, f"{quote}.", company)
    assert bool(problem) is is_refused
    assert "name or ticker" in problem or not is_refused


SAID = "We are moving our people to AI"


@pytest.mark.parametrize(
    ("page", "is_refused"),
    [
        (f"News\n{SAID}.\nForward-Looking Statements\nResults may differ.", False),
        (f"Forward-Looking Statements\nThis is a plan. {SAID}.", True),
        (f"Item 1A. Risk Factors\nRisks of our strategy\n{SAID}.", True),
        (f"Cautionary Note Regarding Forward-Looking Statements\nText.\n{SAID}.", True),
        (f"Risk Factors\nWe can fail.\nAbout Acme\n{SAID}.", False),
        (f"This release has forward-looking statements, such as: {SAID}.", True),
        (f"{SAID}, which could adversely affect our business.", True),
        # Said in both places, so it is not only legal text.
        (f"{SAID}.\nRisk Factors\n{SAID}.", False),
        # A page without blocks is judged by the sentence.
        (f"{SAID}. {'More words here. ' * 300}These are forward-looking statements.", False),
    ],
)
def test_risk_and_forward_looking_text_is_refused(page: str, is_refused: bool) -> None:
    problem = evidence.quote_problem(SAID, page, "Acme Rockets")
    assert ("forward-looking" in problem) is is_refused


def test_claude_does_not_see_legal_text() -> None:
    page = "We cut 400 jobs.\nRisk Factors\nAI may harm us."
    assert evidence.trim_pages([(URL, page)], "400", "Acme") == [(URL, "We cut 400 jobs.")]
    assert not evidence.mentions_ai([(URL, page), (URL, "Example AI cut jobs.")], "Example AI")
    for prompt in (evidence.SYSTEM_PROMPT, second_check.LABEL_PROMPT):
        assert "forward-looking statements" in prompt and "ticker" in prompt
