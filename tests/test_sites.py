"""Tests for src/sites.py."""

import pytest

from src import config, sites


@pytest.mark.parametrize(
    ("url", "company", "source", "check"),
    [
        ("https://ir.acmerockets.com/a", "Acme Rockets, Inc.", sites.COMPANY_STATEMENT, ""),
        ("https://www.acme-rockets.co.uk/a", "Acme Rockets", sites.COMPANY_STATEMENT, ""),
        ("https://www.aboutacme.com/a", "Acme", sites.COMPANY_STATEMENT, ""),
        ("https://acme.com/a", "Acme Rockets", sites.COMPANY_STATEMENT, sites.SITE_CHECK),
        ("https://www.acme-news.com/a", "Acme", sites.COMPANY_STATEMENT, sites.SITE_CHECK),
        ("https://www.arg.com/a", "Acme Rocket Group", sites.COMPANY_STATEMENT, sites.SITE_CHECK),
        ("https://www.prnewswire.com/a", "Acme", sites.COMPANY_STATEMENT, sites.RELEASE_CHECK),
        ("https://www.sec.gov/a", "Acme", sites.COMPANY_STATEMENT, sites.RELEASE_CHECK),
        ("https://www.reuters.com/a", "Acme", sites.NEWS, sites.NEWS_CHECK),
        ("https://edition.cnn.com/a", "Acme", sites.NEWS, sites.NEWS_CHECK),
    ],
)
def test_allowed_sites(url: str, company: str, source: str, check: str) -> None:
    assert sites.source_of(url, company) == (source, check)


@pytest.mark.parametrize(
    "url",
    [
        "https://acme.example.com/a",
        "https://prnewswire.com.example.org/a",
        "https://notreuters.com/a",
        "https://techcrunch.com/a",
        "https://www.businessinsider.com/a",
        "https://layoffs.example.org/acme",
    ],
)
def test_any_other_site_is_refused(url: str) -> None:
    assert sites.source_of(url, "Acme Rockets") is None
    assert sites.quote_check(url, "Acme Rockets") is None


def test_common_words_do_not_make_a_site_the_companys() -> None:
    assert sites.source_of("https://www.globalnews.example/a", "Global Technologies") is None


def test_a_quote_in_the_news_needs_its_own_check() -> None:
    assert sites.quote_check("https://www.reuters.com/a", "Acme") == sites.QUOTE_CHECK
    assert sites.quote_check("https://www.acme.com/a", "Acme") == ""


def test_no_outlet_is_also_forbidden() -> None:
    assert not set(config.MAJOR_OUTLETS) & {*config.NO_FETCH_DOMAINS, *config.MATCH_BLOCKED_DOMAINS}
    assert list(config.MAJOR_OUTLETS) == sorted(set(config.MAJOR_OUTLETS))
