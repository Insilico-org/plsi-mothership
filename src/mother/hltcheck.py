"""An HLT steward's own checks before a decision is sent (`mother hlt read`, publish and correct): each row's evidence
sentence in its paper's open text, every cited source resolved, and what a correction changes, before and after."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote, urlencode

from mother import clock, net, papers
from mother.errors import Refused
from mother.flags import external
from mother.store import Store
from mother.vocab import PaperCheck

READS = "hlt/reads"  # `mother hlt read` results, one file per item, for the publish guard


def _rows(rows: list[tuple[Any, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Each (row id, effects row): its PMID and whether its evidence sentence is in that paper's open text."""
    texts: dict[str, dict[str, str]] = {}
    out = []
    for row, effect in rows:
        pmid = str(effect.get("pmid") or "")
        if pmid not in texts:
            texts[pmid] = papers.paper(pmid) if pmid.isdigit() else {}
        out.append({"row": row, "pmid": pmid, **papers.find(str(effect.get("evidence") or ""), texts[pmid])})
    return out


def _sent(row: dict[str, Any], by_hand: str = "") -> dict[str, Any]:
    """A row's check as the server keeps it."""
    return {"row": row["row"], "check": row["check"], **({"in": row["in"]} if row.get("in") else {}), **({"by_hand": by_hand} if by_hand else {})}


def read(store: Store, item: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """For each sampled row, is its evidence sentence in the paper's abstract or open full text; and does every source
    the entry cites resolve. Kept for the publish guard; returns the whole check and its summary."""
    sampled = net.hlt("GET", "/steward/sample?" + urlencode({"item": item}))
    entry = (net.hlt("GET", "/item/" + quote(item, safe="")).get("current") or {}).get("entry") or {}
    rows = _rows([(r.get("row"), r.get("effect") or {}) for r in sampled.get("sample") or []])
    sources = papers.resolve(papers.cited(entry))
    doc = {"item_id": item, "version": sampled.get("version"), "at": clock.stamp(), "rows": rows, "sources": sources}
    store.write(f"{READS}/{item}.json", json.dumps(doc, ensure_ascii=False))
    by = {c.value: [r["row"] for r in rows if r["check"] == c.value] for c in PaperCheck}
    return doc, {"item_id": item, "version": doc["version"], **by, "sources": len(sources),
                 "unresolved": [f"{s['kind']} {s['id']}" for s in sources if not s["resolves"]],
                 "retracted": [s["id"] for s in sources if s.get("retracted")]}


def publish(store: Store, item: str, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The paper check a publish sends: `mother hlt read` of this version, `by_hand` on each row it didn't find, and no
    unresolved or retracted source. Refused (HLT_NOT_READ) otherwise."""
    version = net.hlt("GET", "/steward/sample?" + urlencode({"item": item})).get("version")
    path = f"{READS}/{item}.json"
    doc = json.loads(store.read(path)) if store.exists(path) else {}
    if not doc or version is None or doc.get("version") != version:
        raise Refused(f"no paper check of version {version}", code="HLT_NOT_READ", hint=f"mother hlt read --item {item} --out <file>")
    hand = {x["row"]: str(x.get("by_hand") or "").strip() for x in results}
    if bare := [r["row"] for r in doc["rows"] if r["check"] != PaperCheck.FOUND.value and not hand.get(r["row"])]:
        raise Refused(f"rows {bare}: the sentence is not in the open text", code="HLT_NOT_READ",
                      hint='check them by hand and add "by_hand": "<where the sentence is>" to each, or return the item')
    _refuse_sources(doc["sources"], "return the item with each as a reason, or publish with corrections")
    return [_sent(r, hand.get(r["row"], "")) for r in doc["rows"]]


def _refuse_sources(sources: list[dict[str, Any]], hint: str) -> None:
    if bad := [f"{s['kind']} {s['id']}" for s in sources if not s["resolves"] or s.get("retracted")]:
        raise Refused(f"cited sources that don't resolve or were retracted: {', '.join(bad)}", code="HLT_NOT_READ", hint=hint)


def _key(row: dict[str, Any]) -> str:
    return f"{row.get('pmid')}|{row.get('experiment')}"


def changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Every changed field with its value before and after, and the added, removed and changed effects rows by key."""
    old = {_key(r): r for r in before.get("effects") or [] if isinstance(r, dict)}
    new = {_key(r): r for r in after.get("effects") or [] if isinstance(r, dict)}
    fields = sorted(k for k in {*before, *after} - {"effects"} if not k.startswith("_") and before.get(k) != after.get(k))
    return {"fields": [{"field": k, "before": before.get(k), "after": after.get(k)} for k in fields],
            "rows": {"added": [new[k] for k in new if k not in old], "removed": [old[k] for k in old if k not in new],
                     "changed": [{"key": k, "before": old[k], "after": new[k]} for k in new if k in old and old[k] != new[k]]}}


def correction(before: dict[str, Any], after: dict[str, Any], corrections: list[dict[str, Any]],
               strict: bool = True) -> dict[str, Any]:
    """A correction's own paper check: each added or changed row's sentence in its paper (`by_hand` on that row's
    reason, `effects[<pmid>|<experiment>]`, when not found) and its PMID resolved. Returns the paper check, the reasons
    as sent (without `by_hand`), the changes, and what is missing; strict refuses when anything is."""
    d = changes(before, after)
    rows = _rows([(_key(r), r) for r in d["rows"]["added"] + [c["after"] for c in d["rows"]["changed"]]])
    hand = {str(x.get("target")): str(x.get("by_hand") or "").strip() for x in corrections}
    bare = [r["row"] for r in rows if r["check"] != PaperCheck.FOUND.value and not hand.get(f"effects[{r['row']}]")]
    # every source the correction adds, anywhere in the entry (a dose's DOI, a trial's NCT), and each checked row's PMID
    old, new = papers.cited(before), papers.cited(after)
    added = {k: new[k] - old.get(k, set()) for k in new}
    added["pmid"] = added.get("pmid", set()) | {r["pmid"] for r in rows if r["pmid"].isdigit()}
    sources = papers.resolve(added) if any(added.values()) else []
    if strict and bare:
        raise Refused(f"changed rows whose sentence is not in the open text: {', '.join(bare)}", code="HLT_NOT_READ",
                      hint='check each by hand and add "by_hand": "<where the sentence is>" to its reason, effects[<pmid>|<experiment>]')
    if strict:
        _refuse_sources(sources, "fix the row's PMID in the corrected entry")
    return {"paper_check": [_sent(r, hand.get(f"effects[{r['row']}]", "")) for r in rows],
            "corrections": [{k: v for k, v in x.items() if k != "by_hand"} for x in corrections],
            "changes": d, "missing_by_hand": bare,
            "unresolved": [f"{s['kind']} {s['id']}" for s in sources if not s["resolves"] or s.get("retracted")]}


def preview(before: dict[str, Any], after: dict[str, Any], corrections: list[dict[str, Any]]) -> dict[str, Any]:
    """What a correction would send, for the card: each change before and after and its row checks; nothing is sent."""
    c = correction(before, after, corrections, strict=False)
    return {"changes": external(json.dumps(c["changes"], ensure_ascii=False, indent=1)), "paper_check": c["paper_check"],
            "missing_by_hand": c["missing_by_hand"], "unresolved": c["unresolved"], "sent": False}
