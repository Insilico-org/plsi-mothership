"""`mother hypotheses list|export`: the hypothesis bank, every item of every accepted hypothesis note (a research note
whose items are all `hypothesis_only`, mother.note.is_hypotheses), for the Insilico team's target discovery. Read
only from the accepted notes (`research.accepted`); nothing new is stored and nothing is published. The bank never
holds an address: only the contributor's own credit name, when the note gave one."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from mother import audit, research
from mother.errors import UsageError
from mother.filecheck import safe_cell
from mother.note import is_hypotheses
from mother.store import Store, write_private

COLUMNS = ["id", "accepted_at", "hypothesis", "question", "if_false", "test", "hallmarks", "tags", "sources",
           "contributor", "project"]


def _rows(store: Store) -> list[dict[str, Any]]:
    rows = []
    for rid, at, doc in research.accepted(store):
        if not is_hypotheses(doc):
            continue
        for n, item in enumerate(doc["items"]):
            rows.append({"id": f"{rid}#{n + 1}", "accepted_at": at, "hypothesis": item.get("claim", ""),
                         "question": item.get("question", ""), "if_false": item.get("falsified_by", ""),
                         "test": item.get("next_step", ""), "hallmarks": list(item.get("hallmarks") or []),
                         "tags": [t.get("label", t.get("id", "")) for t in item.get("tags") or [] if isinstance(t, dict)],
                         "sources": [f'{s["kind"]}:{s["id"]}' for s in item.get("sources") or []],
                         "contributor": (doc.get("credit") or {}).get("contributor"),
                         "project": (doc.get("project") or {}).get("title")})
    return sorted(rows, key=lambda r: r["accepted_at"], reverse=True)


def _match(row: dict[str, Any], term: str | None) -> bool:
    if not term:
        return True
    term = term.lower()
    return any(term in str(v).lower() for v in (row["hypothesis"], row["question"], *row["hallmarks"], *row["tags"]))


def listing(store: Store, term: str | None = None) -> dict[str, Any]:
    """`mother hypotheses list [--term T]`: the bank, newest first; `term` matches the hypothesis, its question, its
    hallmarks and its tags."""
    audit.record(store, "hypotheses_list", term or "all")
    rows = [r for r in _rows(store) if _match(r, term)]
    return {"hypotheses": rows, "count": len(rows)}


def _cell(value: Any) -> Any:
    """Text kept as text when the CSV opens in a spreadsheet (`filecheck.safe_cell`); numbers as they are."""
    return safe_cell(value) if isinstance(value, str) else ("" if value is None else value)


def export(store: Store, out: str, fmt: str = "csv", term: str | None = None) -> dict[str, Any]:
    """`mother hypotheses export --out F [--format csv|json] [--term T]`: the bank to F, for a target-discovery run.
    Lists in CSV cells are joined with '; ', and a cell that would open as a formula keeps a leading apostrophe."""
    if fmt not in ("csv", "json"):
        raise UsageError("--format is csv or json")
    rows = [r for r in _rows(store) if _match(r, term)]
    if fmt == "json":
        text = json.dumps(rows, ensure_ascii=False, indent=1)
    else:
        buf = io.StringIO()
        writer = csv.DictWriter(buf, COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows({k: _cell("; ".join(v) if isinstance(v, list) else v) for k, v in r.items()} for r in rows)
        text = buf.getvalue()
    path = Path(out)
    write_private(path, text)  # it holds contributor names
    audit.record(store, "hypotheses_export", str(len(rows)))
    return {"file": str(path), "count": len(rows), "format": fmt}
