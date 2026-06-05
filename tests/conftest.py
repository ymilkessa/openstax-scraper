"""Shared test helpers: load committed HTML fixtures and their canonical URLs."""

from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

# Fixture file -> the canonical URL it was downloaded from.
FIXTURE_URLS = {
    "calc1_1-1-review-of-functions.html":
        "https://openstax.org/books/calculus-volume-1/pages/1-1-review-of-functions",
    "calc1_1-introduction.html":
        "https://openstax.org/books/calculus-volume-1/pages/1-introduction",
    "calc1_1-review-exercises.html":
        "https://openstax.org/books/calculus-volume-1/pages/1-review-exercises",
    "algtrig_1-introduction.html":
        "https://openstax.org/books/algebra-and-trigonometry-2e/pages/1-introduction-to-prerequisites",
}


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def fixtures():
    return {name: (load(name), url) for name, url in FIXTURE_URLS.items()}
