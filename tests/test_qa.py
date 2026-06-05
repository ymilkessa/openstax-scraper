"""Tests for the --get-qa path: solution/question extraction, LLM-backed
discovery (with a fake model), pairing, and the CLI end-to-end emit — all offline.
"""

import json
from pathlib import Path

from openstax_scraper.adapters.openstax import OpenStaxAdapter
from openstax_scraper.fetcher import FetchResult
from openstax_scraper.qa import QACollector

FIXTURES = Path(__file__).parent / "fixtures"
A = OpenStaxAdapter()

BOOK = "calculus-volume-1"


def U(slug: str) -> str:
    return f"https://openstax.org/books/{BOOK}/pages/{slug}"


SEED = U("preface")
SOLUTIONS_URL = U("chapter-1")

# URL -> fixture file the fake fetcher serves.
SERVED = {
    SEED: "calc1_1-1-review-of-functions.html",   # any page carries the full TOC
    SOLUTIONS_URL: "qa_solutions_chapter-1.html",
    U("1-exercises"): "qa_question_1-exercises.html",
    U("6-4-graphs-of-logarithmic-functions"): "qa_question_6-4-graphs.html",
}


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeLLM:
    """Returns a canned reply; records the prompt it was handed."""

    def __init__(self, reply: str):
        self.reply = reply
        self.last_user = None

    def complete(self, *, system: str, user: str) -> str:
        self.last_user = user
        return self.reply


class FakeFetcher:
    """Serves committed fixtures by URL; 404s anything else. Counts fetches."""

    def __init__(self, cfg=None):
        self.bodies = {url: load(name) for url, name in SERVED.items()}
        self.calls: list[str] = []

    def fetch(self, url: str) -> FetchResult:
        self.calls.append(url)
        if url in self.bodies:
            return FetchResult(url, status=200, html=self.bodies[url])
        return FetchResult(url, status=404, error="HTTP 404")


# ---- adapter: solution extraction ------------------------------------------
def test_extract_solution_blocks_keys_on_go_to_anchors():
    blocks = A.extract_solution_blocks(SOLUTIONS_URL, load("qa_solutions_chapter-1.html"))
    # Three "Go to" solutions; the plain book link is ignored.
    assert len(blocks) == 3

    first = blocks[0]
    assert first.question_slug == "1-exercises"
    assert first.fragment == "fs-id1"
    assert first.label == "5"
    # The solution body (incl. its MathML, converted to LaTeX) is captured.
    assert "42" in first.answer_md and "$" in first.answer_md

    second = blocks[1]
    assert (second.question_slug, second.fragment, second.label) == (
        "6-4-graphs-of-logarithmic-functions", "ti_1", "4")


def test_extract_solution_blocks_falls_back_to_href():
    """When data-page-* attrs are absent, the slug#fragment href is parsed."""
    html = (
        '<div data-type="solution">'
        '<a class="os-number" aria-label="Go to 3" '
        'href="2-exercises#fs-xyz">3</a><p>body</p></div>'
    )
    [block] = A.extract_solution_blocks(U("chapter-2"), html)
    assert (block.question_slug, block.fragment, block.label) == ("2-exercises", "fs-xyz", "3")


# ---- adapter: question extraction ------------------------------------------
def test_extract_question_block_by_fragment_id():
    html = load("qa_question_1-exercises.html")
    q = A.extract_question_block(U("1-exercises"), html, "fs-id1")
    assert q is not None
    assert "limit" in q
    assert "$" in q  # the 6×7 MathML became LaTeX, not dropped
    # An unrelated problem on the same page is NOT returned.
    assert "unrelated problem" not in q.lower()


def test_extract_question_block_missing_id_returns_none():
    html = load("qa_question_1-exercises.html")
    assert A.extract_question_block(U("1-exercises"), html, "no-such-id") is None


# ---- adapter: LLM-backed discovery -----------------------------------------
def test_discover_solutions_pages_filters_hallucinated_slugs():
    seed_html = load("calc1_1-1-review-of-functions.html")
    llm = FakeLLM('["chapter-1", "totally-bogus-slug"]')
    urls = A.discover_solutions_pages(SEED, seed_html, llm=llm)
    # chapter-1 is a real TOC leaf; the bogus slug is dropped.
    assert urls == [SOLUTIONS_URL]
    # The model was actually handed the rendered TOC.
    assert "slug=chapter-1" in llm.last_user


def test_discover_solutions_pages_empty_when_no_manual():
    seed_html = load("calc1_1-1-review-of-functions.html")
    assert A.discover_solutions_pages(SEED, seed_html, llm=FakeLLM("[]")) == []


# ---- collector: pairing ----------------------------------------------------
def test_qa_collector_pairs_questions_with_answers():
    fetcher = FakeFetcher()
    result = QACollector(A, fetcher, FakeLLM('["chapter-1"]')).run(
        SEED, load("calc1_1-1-review-of-functions.html"))

    assert result.stats.solution_pages == 1
    assert result.stats.pairs == 2
    assert result.stats.unresolved == 1   # the dangling "#gone" reference

    by_label = {qa.label: qa for qa in result.pairs}
    assert set(by_label) == {"5", "4"}

    qa5 = by_label["5"]
    assert qa5.question_url == U("1-exercises")
    assert qa5.answer_url == SOLUTIONS_URL
    assert qa5.question_fragment == "fs-id1"
    assert "limit" in qa5.question
    assert "42" in qa5.answer
    assert qa5.source.book == BOOK
    assert qa5.source.chapter == "1"
    assert qa5.id and qa5.content_hash

    # The mid-chapter "Try It" pairs to the content page, with section parsed.
    qa4 = by_label["4"]
    assert qa4.source.chapter == "6"
    assert qa4.source.section == "6.4"
    assert "inverse" in qa4.question.lower()


def test_qa_collector_fetches_each_question_page_once():
    """Shared question pages are cached, not re-fetched per solution."""
    fetcher = FakeFetcher()
    QACollector(A, fetcher, FakeLLM('["chapter-1"]')).run(
        SEED, load("calc1_1-1-review-of-functions.html"))
    # 1-exercises is referenced by two solutions (fs-id1 and the orphan) but
    # must be fetched only once.
    assert fetcher.calls.count(U("1-exercises")) == 1


def test_qa_collector_empty_without_solutions():
    result = QACollector(A, FakeFetcher(), FakeLLM("[]")).run(
        SEED, load("calc1_1-1-review-of-functions.html"))
    assert result.pairs == []
    assert result.stats.solution_pages == 0


# ---- CLI end-to-end --------------------------------------------------------
def test_cli_get_qa_writes_validated_jsonl_and_is_idempotent(tmp_path, monkeypatch):
    import openstax_scraper.cli as cli

    monkeypatch.setattr(cli, "AnthropicLLM", lambda *a, **k: FakeLLM('["chapter-1"]'))
    monkeypatch.setattr(cli, "Fetcher", FakeFetcher)

    argv = ["--book-url", SEED, "--get-qa", "--output-dir", str(tmp_path), "--validate"]
    assert cli.main(argv) == 0

    out = tmp_path / BOOK / "questions_and_answers.jsonl"
    assert out.exists()
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2

    rec = json.loads(lines[0])
    assert rec["question"] and rec["answer"] and rec["id"]
    assert rec["source"]["book"] == BOOK
    assert (tmp_path / BOOK / "manifest.json").exists()
    # The default page output is NOT produced in QA mode.
    assert not (tmp_path / BOOK / "page_contents.jsonl").exists()

    # Re-run is a byte-stable no-op.
    before = out.read_text(encoding="utf-8")
    assert cli.main(argv) == 0
    assert out.read_text(encoding="utf-8") == before


def test_cli_get_qa_from_file_is_fatal(tmp_path):
    from openstax_scraper.cli import main
    argv = ["--from-file", str(FIXTURES / "qa_question_1-exercises.html"),
            "--get-qa", "--output-dir", str(tmp_path)]
    assert main(argv) == 2
