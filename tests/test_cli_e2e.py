"""End-to-end CLI path (offline): parse -> enrich -> validate -> idempotent write.

Drives ``cli.main`` over the ``--from-file`` path so the whole emit pipeline is
covered without touching the network, including the upsert idempotency on a
second run.
"""

import json
from pathlib import Path

import pytest

from openstax_scraper.cli import build_parser, main

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://openstax.org/books/calculus-volume-1/pages/1-1-review-of-functions"


def _argv(out_dir):
    return [
        "--from-file", str(FIXTURES / "calc1_1-1-review-of-functions.html"),
        "--url", URL,
        "--output-dir", str(out_dir),
        "--validate",
    ]


def test_cli_writes_validated_jsonl_and_is_idempotent(tmp_path):
    book_dir = tmp_path / "calculus-volume-1"
    pages = book_dir / "page_contents.jsonl"

    assert main(_argv(tmp_path)) == 0
    assert pages.exists()
    # Practice problems are no longer split into their own file.
    assert not (book_dir / "practice_problems.jsonl").exists()

    page = json.loads(pages.read_text(encoding="utf-8").splitlines()[0])
    assert page["title"] == "1.1 Review of Functions"
    assert page["language"] == "en"            # enrichment ran
    assert page["reading_time_min"] > 0
    assert page["keywords"]                     # heuristic keywords present
    assert "n_problems" not in page             # the split-out signal is gone

    # Manifest written.
    assert (book_dir / "manifest.json").exists()

    # Re-run is a no-op: identical file, no duplicate lines.
    before_pages = pages.read_text(encoding="utf-8")
    assert main(_argv(tmp_path)) == 0
    assert pages.read_text(encoding="utf-8") == before_pages


def test_cli_dry_run_writes_nothing(tmp_path):
    assert main(_argv(tmp_path) + ["--dry-run"]) == 0
    assert not (tmp_path / "calculus-volume-1").exists()


def test_cli_missing_from_file_is_fatal_exit(tmp_path):
    """A bad --from-file path is a fatal config error: clean exit 2, no output."""
    argv = [
        "--from-file", str(tmp_path / "does-not-exist.html"),
        "--url", URL,
        "--output-dir", str(tmp_path),
    ]
    assert main(argv) == 2
    # Nothing was written on the fatal path.
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "value, expected",
    [
        ("1", (1,)),
        ("1,2,3", (1, 2, 3)),
        ("11", (11,)),
        ("3,1,2", (3, 1, 2)),       # order preserved, not sorted
        ("2,2,3", (2, 3)),          # duplicates collapsed
    ],
)
def test_chapters_arg_parses_csv(value, expected):
    args = build_parser().parse_args(["--book-url", URL, "--chapters", value])
    assert args.chapters == expected


def test_chapters_defaults_to_empty_whole_book():
    args = build_parser().parse_args(["--book-url", URL])
    assert args.chapters == ()


def test_chapters_rejects_non_numeric(capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--book-url", URL, "--chapters", "1,foo"])
    assert "comma-separated whole numbers" in capsys.readouterr().err


def test_cli_unreachable_seed_is_fatal_exit(tmp_path, monkeypatch):
    """If the seed can't be fetched, the frontier is empty -> fatal exit 2."""
    import openstax_scraper.cli as cli
    from openstax_scraper.fetcher import FetchResult

    class DeadFetcher:
        def __init__(self, _cfg):
            pass

        def fetch(self, url):
            return FetchResult(url, error="boom")

    monkeypatch.setattr(cli, "Fetcher", DeadFetcher)
    argv = ["--book-url", URL, "--output-dir", str(tmp_path)]
    assert main(argv) == 2
    assert list(tmp_path.iterdir()) == []
