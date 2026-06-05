"""Idempotent JSONL writers.

Output is **upsert-by-id**: each record carries a deterministic ``id`` (see
:func:`openstax_scraper.models.stable_id`), and writing merges new records into
whatever is already on disk rather than blindly appending. The guarantees:

* a **new** id is added,
* an **unchanged** id keeps its existing line untouched (so its original
  ``fetched_at`` provenance is preserved and the file is byte-stable),
* a **changed** id has its line replaced in place.

Running the scraper twice on an unchanged site is therefore a no-op — no
duplicate lines, no churn. Writes are atomic (``tmp`` file + ``os.replace``) so
an interrupted run never leaves a half-written file.

"Changed" is judged on the record's content, ignoring volatile provenance
fields (``fetched_at``): a page whose body is identical across runs is treated
as unchanged even though the new run stamped a fresh timestamp.
"""

from __future__ import annotations

import json
import logging
import os
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

log = logging.getLogger(__name__)

# Provenance fields that change every run and must not count as a content change.
_VOLATILE_FIELDS = ("fetched_at",)


@dataclass
class WriteStats:
    added: int = 0
    updated: int = 0
    unchanged: int = 0

    @property
    def total(self) -> int:
        return self.added + self.updated + self.unchanged


def _content_view(record: dict) -> dict:
    """Record minus volatile provenance, for change detection."""
    return {k: v for k, v in record.items() if k not in _VOLATILE_FIELDS}


def _load_existing(path: Path, id_key: str) -> "OrderedDict[str, dict]":
    """Load an existing JSONL file into an ordered id -> record map."""
    existing: "OrderedDict[str, dict]" = OrderedDict()
    if not path.exists():
        return existing
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            log.warning("skipping malformed line in %s", path)
            continue
        rid = record.get(id_key)
        if rid is not None:
            existing[rid] = record
    return existing


def upsert_jsonl(
    path: Path, records: Iterable[dict], *, id_key: str = "id"
) -> WriteStats:
    """Merge ``records`` into the JSONL file at ``path`` by ``id_key``.

    Existing records not present in ``records`` are preserved (so a partial
    re-crawl never drops earlier results). Returns counts of added / updated /
    unchanged records from this batch.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    merged = _load_existing(path, id_key)
    stats = WriteStats()

    for record in records:
        rid = record[id_key]
        if rid not in merged:
            merged[rid] = record
            stats.added += 1
        elif _content_view(merged[rid]) == _content_view(record):
            # Unchanged: keep the existing line (preserves original fetched_at).
            stats.unchanged += 1
        else:
            merged[rid] = record
            stats.updated += 1

    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for record in merged.values():
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    os.replace(tmp, path)  # atomic on POSIX/Windows for same-filesystem moves
    return stats


def write_manifest(out_dir: Path, manifest: dict) -> Path:
    """Write a small ``manifest.json`` (run metadata) for observability."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "manifest.json"
    path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path
