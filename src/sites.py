"""Which websites may support an entry, decided from the address and never from Claude's word.

Every entry needs the company's own page, a filing or press release, or a major news outlet from
the fixed list in config.py. Anything else is refused.
"""

import re

from src import config
from src.common import name_words, on_domain, parse_url

COMPANY_STATEMENT = "Company statement"
NEWS = "News"
NEWS_CHECK = (
    "CHECK: confirm the article credits the number to the company, a named executive or a filing."
)
QUOTE_CHECK = (
    "CHECK: confirm the article quotes the company or a named executive, in their exact words."
)
RELEASE_CHECK = "CHECK: confirm the company itself issued this release or filing."
SITE_CHECK = "CHECK: confirm that this site belongs to the company."
NOT_ALLOWED = "site is not the company's own or a listed outlet"
# Second-level labels such as co in example.co.uk, which are not a site's own name.
SHARED_LABELS = frozenset(("co", "com", "net", "org"))
# Words too common to show that a site belongs to a company.
COMMON_WORDS = frozenset(
    "american first general global group international national news systems technologies "
    "technology united world".split()
)
MIN_WORD_LENGTH = 4


def quote_check(url: str, company: str) -> str | None:
    """Return what a person must confirm about a quote's site, or None if it may not be used."""
    found = source_of(url, company)
    if found is None:
        return None
    return QUOTE_CHECK if found[0] == NEWS else found[1]


def source_of(url: str, company: str) -> tuple[str, str] | None:
    """Return a page's Layoff Source and the check it needs, or None if it may not be used.

    A site that only resembles the company's name is allowed, but a person must confirm it.
    """
    host = parse_url(url)[1]
    if on_domain(host, config.COMPANY_STATEMENT_DOMAINS):
        return COMPANY_STATEMENT, RELEASE_CHECK
    if on_domain(host, config.MAJOR_OUTLETS):
        return NEWS, NEWS_CHECK
    labels = host.split(".")[:-1]
    if len(labels) > 1 and labels[-1] in SHARED_LABELS:
        labels.pop()
    site = labels[-1].replace("-", "")
    words = [re.sub(r"[^a-z0-9]", "", word.replace("&", "and")) for word in name_words(company)]
    words = [word for word in words if word]
    if not words:
        return None
    name = "".join(words)
    if site in (name, f"about{name}"):
        return COMPANY_STATEMENT, ""
    initials = "".join(word[0] for word in words if word not in ("and", "of", "the"))
    shares_word = any(
        word in site
        for word in words
        if len(word) >= MIN_WORD_LENGTH and word not in COMMON_WORDS
    )
    if shares_word or (len(initials) > 1 and site == initials):
        return COMPANY_STATEMENT, SITE_CHECK
    return None
