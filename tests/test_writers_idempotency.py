"""Idempotent upsert writers: re-runs don't duplicate or churn."""

import json

from openstax_scraper.writers import upsert_jsonl, write_manifest


def _read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _rec(rid, body, *, fetched_at="2026-06-01T00:00:00Z"):
    return {"id": rid, "body_text": body, "content_hash": body,
            "fetched_at": fetched_at, "scraper_version": "0.1.0"}


def test_first_write_appends_all(tmp_path):
    path = tmp_path / "page_contents.jsonl"
    stats = upsert_jsonl(path, [_rec("a", "x"), _rec("b", "y")])
    assert (stats.added, stats.updated, stats.unchanged) == (2, 0, 0)
    assert len(_read(path)) == 2


def test_rerun_unchanged_is_noop(tmp_path):
    path = tmp_path / "page_contents.jsonl"
    upsert_jsonl(path, [_rec("a", "x"), _rec("b", "y")])
    before = path.read_text(encoding="utf-8")

    # Same content, but a *newer* fetched_at — must not count as a change, and
    # the file must stay byte-identical (original provenance preserved).
    stats = upsert_jsonl(path, [
        _rec("a", "x", fetched_at="2026-07-01T00:00:00Z"),
        _rec("b", "y", fetched_at="2026-07-01T00:00:00Z"),
    ])
    assert (stats.added, stats.updated, stats.unchanged) == (0, 0, 2)
    assert path.read_text(encoding="utf-8") == before
    assert len(_read(path)) == 2  # no duplicates


def test_changed_body_updates_in_place(tmp_path):
    path = tmp_path / "page_contents.jsonl"
    upsert_jsonl(path, [_rec("a", "x"), _rec("b", "y")])
    stats = upsert_jsonl(path, [_rec("a", "x-CHANGED")])
    assert (stats.added, stats.updated, stats.unchanged) == (0, 1, 0)

    rows = {r["id"]: r for r in _read(path)}
    assert rows["a"]["body_text"] == "x-CHANGED"  # replaced in place
    assert rows["b"]["body_text"] == "y"          # untouched record preserved
    assert len(_read(path)) == 2                   # still no duplicates


def test_new_id_is_added_to_existing_file(tmp_path):
    path = tmp_path / "page_contents.jsonl"
    upsert_jsonl(path, [_rec("a", "x")])
    stats = upsert_jsonl(path, [_rec("c", "z")])
    assert (stats.added, stats.updated, stats.unchanged) == (1, 0, 0)
    assert {r["id"] for r in _read(path)} == {"a", "c"}


def test_write_manifest(tmp_path):
    path = write_manifest(tmp_path, {"book": "calculus-volume-1", "pages": 3})
    assert path.name == "manifest.json"
    assert json.loads(path.read_text(encoding="utf-8"))["book"] == "calculus-volume-1"
