"""A stand-in for every Claude request that src/run.py makes. All companies are invented.

By default each layoff has a quote about AI and a people-first statement, and both pass.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from src import config, evidence, limits, match, second_check, verify

AI_QUOTE = "AI agents will do the work at Zanzibarium"
QUOTE = "Our people are the heart of Zanzibarium"
AI_URL = "https://www.reuters.com/ai"
STATEMENT_URL = "https://www.example.com/s"


def ai_evidence(event: match.LayoffEvent, label: str = config.AI_CITED) -> evidence.Evidence:
    day = event.layoff_announced
    said = match.Statement(event, AI_QUOTE, AI_URL, day, "Sam Example, CFO", 0.8)
    return evidence.Evidence(label, said, "")


def statement(event: match.LayoffEvent) -> match.Statement:
    day = event.layoff_announced - timedelta(days=60)
    return match.Statement(event, QUOTE, STATEMENT_URL, day, "Jo Example, CEO", 0.8)


def verified(item: match.Statement, **changes: Any) -> verify.Verification:
    values = {
        "status": verify.Status.VERIFIED,
        "reason": "",
        "final_url": item.url,
        "checked_at": datetime.now(UTC),
        "has_statement_date": True,
        "text": f"The page.\n{item.quote}",
    }
    return verify.Verification(item, **(values | changes))


class FakeClaude:
    """Each outcome is a function of the layoff. An exception that it returns is raised."""

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls
        # Companies, in the order that a quote about AI was searched for.
        self.searched: list[str] = []
        self.sizes: list[str] = []
        self.pages: list[Any] = []
        self.caps: list[dict[str, Any]] = []
        self.ai: Callable[[match.LayoffEvent], Any] = ai_evidence
        self.label: Any = second_check.Opinion("", "It fits.", config.AI_CITED)
        self.statement: Callable[[match.LayoffEvent], Any] = statement
        self.people: Any = second_check.Opinion("", "It fits too.")
        # What each page check gives, in order. Then they all pass.
        self.checks: list[Any] = []
        self.cost = Decimal("0.03")

    def give(self, name: str, value: Any) -> Any:
        self.calls.append(name)
        if isinstance(value, Exception):
            raise value
        return value

    def find_ai(self, matcher: Any, event: match.LayoffEvent, size: str, pages: Any) -> Any:
        self.searched.append(event.company)
        self.sizes.append(size)
        self.pages.append(pages)
        matcher.used.searches += 2
        matcher.used.dollars += self.cost
        matcher.spent += self.cost
        return self.give("ai", self.ai(event))

    def check(self, item: match.Statement) -> verify.Verification:
        changes = self.checks.pop(0) if self.checks else {}
        return self.give(
            "verify", changes if isinstance(changes, Exception) else verified(item, **changes)
        )

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = self

        class FakeMatcher:
            def __init__(self, max_dollars: Decimal | None = None) -> None:
                if max_dollars is None:
                    max_dollars = limits.load().match_max_dollars_per_run
                fake.caps.append({"max_dollars": max_dollars})
                self.max_dollars = max_dollars
                self.spent = Decimal(0)
                self.used = match.Usage()

            def has_room(self, reserve: Decimal) -> bool:
                return self.spent + reserve <= self.max_dollars

            def find_statement(self, event: match.LayoffEvent) -> Any:
                return fake.give("people", fake.statement(event))

        monkeypatch.setattr(match, "Matcher", FakeMatcher)
        monkeypatch.setattr(evidence, "find", self.find_ai)
        monkeypatch.setattr(verify, "verify", self.check)
        monkeypatch.setattr(
            second_check, "check_label", lambda *args: self.give("label", self.label)
        )
        monkeypatch.setattr(
            second_check, "check_statement", lambda *args: self.give("people_check", self.people)
        )
