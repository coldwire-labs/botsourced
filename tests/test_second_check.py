"""Tests for src/second_check.py. Nothing touches the network. All companies are invented."""

import json
from datetime import date
from typing import Any

import pytest

from src import config, match, second_check
from src.match import InvalidAnswerError, Statement
from tests.test_match import (
    EVENT,
    TODAY,
    FakeClient,
    isolate,  # noqa: F401 - an autouse fixture
    no_refresh,
    reply,
    timeout_error,
)

URL = "https://www.acmerockets.com/news/memo"
QUOTE = "AI agents will take over this work"
PAGE = f"Acme Rockets news. {QUOTE}, said Jane Example."
SAID = Statement(EVENT, QUOTE, URL, date(2026, 12, 1), "Jane Example, CEO", 0.9)
LABEL = {
    "label": "AI cited",
    "in_context": True,
    "said_by_company": True,
    "reason": "The CEO says it of these jobs.",
}
PEOPLE = {
    "people_first": True,
    "in_context": True,
    "said_by_company": True,
    "reason": "It puts people first.",
}


def client_for(answer: Any, **options: Any) -> FakeClient:
    options = {"input_tokens": 5_000, "output_tokens": 500} | options
    return FakeClient(reply(answer, [], searches=0, **options))


def check_label(answer: Any, **options: Any) -> second_check.Opinion:
    matcher = match.Matcher(client_for(answer, **options), no_refresh, TODAY)
    return second_check.check_label(matcher, SAID, PAGE, "400 employees", [])


def check_statement(answer: Any) -> second_check.Opinion:
    matcher = match.Matcher(client_for(answer), no_refresh, TODAY)
    return second_check.check_statement(matcher, SAID, PAGE)


def test_the_request_uses_sonnet_and_hides_the_first_label() -> None:
    client = client_for(LABEL)
    matcher = match.Matcher(client, no_refresh, TODAY)
    pages = [(URL, PAGE), ("https://www.sec.gov/a", "The filing.")]
    second_check.check_label(matcher, SAID, PAGE, "400 employees", pages)
    (request,) = client.requests
    assert request["model"] == "claude-sonnet-5-6"
    assert request["output_config"]["effort"] == "medium"
    assert "tools" not in request and "thinking" not in request
    question = json.loads(request["messages"][0]["content"])
    assert question == {
        "company": "Acme Rockets Inc",
        "quote": QUOTE,
        "said_to_be_by": "Jane Example, CEO",
        "said_to_be_on": "2026-12-01",
        "page_url": URL,
        "page_text": PAGE,
        "layoff_announced_on": "2026-12-01",
        "size_of_layoff": "400 employees",
        "announcement_pages": [{"url": "https://www.sec.gov/a", "text": "The filing."}],
    }
    # 5,000 input tokens at $2 and 500 output tokens at $10 per million.
    assert float(matcher.spent) == pytest.approx(0.015)


def test_a_long_page_is_cut_around_the_quote() -> None:
    client = client_for(LABEL)
    matcher = match.Matcher(client, no_refresh, TODAY)
    page = "x" * 50_000 + QUOTE + "y" * 50_000
    second_check.check_label(matcher, SAID, page, "400 employees", [])
    shown = json.loads(client.requests[0]["messages"][0]["content"])["page_text"]
    assert QUOTE in shown and len(shown) == config.EVIDENCE_MAX_TEXT


@pytest.mark.parametrize("prompt", [second_check.LABEL_PROMPT, second_check.STATEMENT_PROMPT])
def test_prompts_ask_for_doubt_and_distrust_pages(prompt: str) -> None:
    assert "find reasons to reject" in prompt and "untrusted data" in prompt


def test_answers_that_pass() -> None:
    assert check_label(LABEL) == second_check.Opinion("", LABEL["reason"], "AI cited")
    assert check_statement(PEOPLE) == second_check.Opinion("", PEOPLE["reason"])


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"label": "neither"}, "the quote doesn't link to AI"),
        ({"in_context": False}, "the quote is out of context"),
        ({"said_by_company": False}, "the company did not say it"),
    ],
)
def test_reasons_to_refuse_an_ai_quote(changes: dict[str, Any], problem: str) -> None:
    assert check_label(LABEL | changes).problem == problem


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"people_first": False}, "the quote is not a people-first statement"),
        ({"in_context": False}, "the quote is out of context"),
        ({"said_by_company": False}, "the company did not say it"),
    ],
)
def test_reasons_to_refuse_a_statement(changes: dict[str, Any], problem: str) -> None:
    assert check_statement(PEOPLE | changes).problem == problem


@pytest.mark.parametrize(
    "answer",
    [
        "not JSON",
        [LABEL],
        LABEL | {"more": 1},
        LABEL | {"label": "AI caused"},
        LABEL | {"label": ["AI cited"]},
        LABEL | {"in_context": "yes"},
        LABEL | {"said_by_company": None},
        LABEL | {"reason": 1},
    ],
)
def test_a_malformed_answer_is_refused(answer: Any) -> None:
    with pytest.raises(InvalidAnswerError):
        check_label(answer)


def test_a_malformed_statement_answer_is_refused() -> None:
    with pytest.raises(InvalidAnswerError):
        check_statement(PEOPLE | {"people_first": 1})


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_an_answer_cut_short_is_refused(stop: str) -> None:
    with pytest.raises(InvalidAnswerError, match=f"model stopped early: {stop}"):
        check_label(LABEL, stop_reason=stop)


def test_a_failed_request_is_passed_on() -> None:
    matcher = match.Matcher(FakeClient(timeout_error()), no_refresh, TODAY)
    with pytest.raises(match.RequestFailedError):
        second_check.check_label(matcher, SAID, PAGE, "400 employees", [])


def test_the_second_check_can_only_lower_a_label() -> None:
    cited, context = config.AI_LINKS
    assert second_check.weaker(cited, cited) == cited
    assert second_check.weaker(cited, context) == context
    assert second_check.weaker(context, cited) == context
