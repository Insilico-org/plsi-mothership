"""`mother hlt ...`: a steward's bot at the HLT server (Human Longevity Therapeutics, the community encyclopedia of
lifespan compounds), with HLT_STEWARD_TOKEN. The server picks the sample rows; the steward checks them against the
papers and answers one card per item; only that answer is sent as a decision, and a publish is live at once.
Proposals and update requests need no steward: the server opens them and keeps the blacklist, which a steward reads,
adds to and removes from. Everything the server returns is external_text. Each decision and blacklist change is
written to the audit log."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from mother import audit, hltcheck, net
from mother.errors import NetworkError, UsageError
from mother.flags import external
from mother.store import Store
from mother.vocab import HltDecision

MAX_REASON = 300  # the server's cap on a reason's text
# the status only this decision leaves: a return can't be read back (an item out of rounds is needs_revision before it)
AFTER = {HltDecision.PUBLISH: "published", HltDecision.REJECT: "rejected"}


def _external(doc: Any) -> dict[str, str]:
    return external(json.dumps(doc, ensure_ascii=False, indent=1))


def _json_file(path: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise UsageError("a JSON file cannot be read") from None


def _write(out: str, doc: Any) -> str:
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return str(path)


def queue(store: Store) -> dict[str, Any]:
    """`mother hlt queue`: items in pre-prod (`ready`) or escalated, and whether this steward may decide each."""
    found = net.hlt("GET", "/steward/queue").get("queue") or []
    return {"queue": [{"item_id": i.get("id"), "compound": external(str(i.get("compound"))),   # its PubChem ID
                       "name": external(str(i.get("name") or i.get("compound"))), "status": i.get("status"),
                       "kind": "update" if i.get("update_of") else "new",
                       "escalated": bool(i.get("escalated")), "round": i.get("round"), "version": i.get("version"),
                       "rows": i.get("rows"), "votes": len(i.get("votes") or []), "open_issues": _external(i.get("open_issues") or []),
                       "versions": _external(i.get("versions") or []), "conflicted": bool(i.get("conflicted")),
                       "flagged": i.get("flagged") is True, "flags": _external(i.get("flags") or []),
                       # an update replaces what the website shows: that edition, the request and every change from it
                       **({"live": i.get("live"), "request": _external(i.get("request") or {}), "vs_live": _external(i.get("vs_live") or {})}
                          if i.get("update_of") else {})} for i in found]}


def compare(store: Store, item: str, a: int, b: int) -> dict[str, Any]:
    """`mother hlt compare --item I --a N --b M`: fields and rows changed between two versions."""
    return {"item_id": item, "a": a, "b": b, "changes": _external(net.hlt("GET", "/steward/compare?" + urlencode(
        {"item": item, "a": a, "b": b})))}


def item(store: Store, item: str, out: str) -> dict[str, Any]:
    """`mother hlt item --item I --out F`: the item's current version, its whole entry, to F (rows, human doses,
    trials, approvals, predictions...), for the checks beyond the sampled rows."""
    reply = net.hlt("GET", "/item/" + quote(item, safe=""))
    entry = (reply.get("current") or {}).get("entry") or {}
    return {"item_id": item, "version": reply.get("version"), "status": reply.get("status"), "fields": sorted(entry),
            "file": _write(out, reply), "file_is": "external_text"}


def sample(store: Store, item: str, out: str) -> dict[str, Any]:
    """`mother hlt sample --item I --out F`: the rows the server drew for this version (fixed per version) to F."""
    reply = net.hlt("GET", "/steward/sample?" + urlencode({"item": item}))
    rows = reply.get("sample") or []
    return {"item_id": item, "version": reply.get("version"), "of": reply.get("of"), "sampled": [r.get("row") for r in rows],
            "changed": [r.get("row") for r in rows if r.get("changed") is True],
            "file": _write(out, {"version": reply.get("version"), "sample": rows}), "file_is": "external_text"}


def _reasons(doc: Any) -> list[dict[str, str]]:
    if not isinstance(doc, list) or not doc or not all(isinstance(x, dict) for x in doc):
        raise UsageError("the reasons file must be a non-empty list of {target, category, text}")
    if any(not x.get("target") or not x.get("category") or not 0 < len(str(x.get("text") or "")) <= MAX_REASON for x in doc):
        raise UsageError(f"every reason needs a target, a category and a text of at most {MAX_REASON} characters")
    return doc


def _results(doc: Any) -> list[dict[str, Any]]:
    if not isinstance(doc, list) or not all(isinstance(x, dict) and isinstance(x.get("ok"), bool) for x in doc):
        raise UsageError("the results file must list {row, ok: true|false} for every sampled row")
    if wrong := [x for x in doc if not x["ok"]]:  # each wrong row becomes an open issue: it needs a category and text
        _reasons([{"target": f"effects[{x.get('row')}]", **x} for x in wrong])
    return doc


def read(store: Store, item: str, out: str) -> dict[str, Any]:
    """`mother hlt read --item I --out F`: the paper check of the sampled rows and the cited sources (hltcheck.read)."""
    doc, summary = hltcheck.read(store, item)
    return summary | {"file": _write(out, doc), "file_is": "external_text"}


def decide(store: Store, item: str, decision: str, results: str | None, reasons: str | None, blacklist: bool,
           entry: str | None = None, corrections: str | None = None, preview: bool = False) -> dict[str, Any]:
    """`mother hlt decide --item I --decision publish|return|reject ...`: send the steward's answer to that item's card.
    publish and return take `--results-file` (every sampled row ok or wrong, a wrong row with category and text);
    return may add `--reason-file` for problems outside the rows (a human dose, a prediction, a missing trial);
    reject takes `--reason-file` (a list of {target, category, text}) and may `--blacklist`. publish may add
    `--entry-file` with `--corrections-file`: the steward's corrected entry, one reason per change, published with it
    (`--preview`: each change before and after, and its row checks, for the card; nothing is sent)."""
    decision = HltDecision(decision)
    body: dict[str, Any] = {"itemId": item, "action": decision.value}
    if (entry is None) != (corrections is None) or (entry is not None and decision != HltDecision.PUBLISH):
        raise UsageError("--entry-file and --corrections-file go together, with publish only")
    if preview and entry is None:
        raise UsageError("--preview shows a publish with corrections: give --entry-file and --corrections-file")
    fixes: list[dict[str, Any]] = []   # the paper check of a correction's own rows
    if entry is not None and corrections is not None:
        body |= _correction(entry, corrections)
        current = (net.hlt("GET", "/item/" + quote(item, safe="")).get("current") or {}).get("entry") or {}
        if preview:
            return {"item_id": item, **hltcheck.preview(current, body["entry"], body["corrections"])}
        fixed = hltcheck.correction(current, body["entry"], body["corrections"])
        body["corrections"], fixes = fixed["corrections"], fixed["paper_check"]
    if decision == HltDecision.DISMISS:
        if results is not None or reasons is not None or blacklist:
            raise UsageError("dismiss takes no files")
    elif decision == HltDecision.REJECT:
        if results is not None:
            raise UsageError("reject takes --reason-file, not --results-file")
        body |= {"reasons": _reasons(_json_file(reasons) if reasons else None), "blacklist": blacklist}
    else:
        if blacklist or results is None or (reasons is not None and decision == HltDecision.PUBLISH):
            raise UsageError(f"{decision.value} takes --results-file{' (and --reason-file)' if decision == HltDecision.RETURN else ' only'}")
        body["sample_results"] = _results(_json_file(results))
        if reasons is not None:
            body["reasons"] = _reasons(_json_file(reasons))
        if decision == HltDecision.PUBLISH and not all(x["ok"] for x in body["sample_results"]):
            raise UsageError("a sampled row is wrong: the decision is return")
        if decision == HltDecision.PUBLISH:
            body["paper_check"] = hltcheck.publish(store, item, body["sample_results"]) + fixes
        body["sample_results"] = [{k: v for k, v in x.items() if k != "by_hand"} for x in body["sample_results"]]
        if decision == HltDecision.RETURN and all(x["ok"] for x in body["sample_results"]) and "reasons" not in body:
            raise UsageError("return needs a wrong row or a --reason-file naming what is wrong")
    try:
        reply = net.hlt("POST", "/steward/decide", body)
    except NetworkError as e:
        if e.status is not None:  # the server answered: a refusal, nothing changed
            raise
        reply = _landed(item, decision, e)  # no answer: the decision may have landed (a publish is live at once)
    audit.record(store, f"hlt_{decision.value}", item)
    return {"item_id": item, "decision": decision.value, "status": reply.get("status"), "round": reply.get("round"),
            "live": reply.get("status") == "published"}


def _landed(item: str, decision: HltDecision, lost: NetworkError) -> dict[str, Any]:
    """The decide reply was lost: read the item back. Its status after this decision means it landed; else re-raise."""
    try:
        now = net.hlt("GET", "/item/" + quote(item, safe=""))
    except NetworkError:
        now = {}
    if decision in AFTER and now.get("status") == AFTER[decision]:
        return {"status": now.get("status"), "round": now.get("round")}
    raise NetworkError(lost.message, code=lost.code, hint=(
        "the server did not answer and the item does not show this decision: check `mother hlt item` before "
        "sending it again" if now else "the server did not answer: check `mother hlt item` before sending it again"))


def _correction(entry: str, corrections: str) -> dict[str, Any]:
    doc = _json_file(entry)
    if not isinstance(doc, dict) or not doc.get("id"):
        raise UsageError("the entry file must hold the whole corrected entry, its id included")
    return {"entry": doc, "corrections": _reasons(_json_file(corrections))}


def correct(store: Store, compound: str, edition: int, entry: str, corrections: str, preview: bool = False) -> dict[str, Any]:
    """`mother hlt correct ...`: a published drug corrected as the steward's card confirmed, live at once as its next
    edition; every added or changed row paper-checked first (`--preview`: the changes and checks only, nothing sent)."""
    body = {"compound": compound, "edition": edition, **_correction(entry, corrections)}
    live = {k: v for k, v in net.hlt("GET", "/compound/" + quote(compound, safe="")).items() if not k.startswith("_")}
    if preview:
        return {"compound": compound, **hltcheck.preview(live, body["entry"], body["corrections"])}
    fixed = hltcheck.correction(live, body["entry"], body["corrections"])
    body |= {"corrections": fixed["corrections"], "paper_check": fixed["paper_check"]}
    try:
        reply = net.hlt("POST", "/steward/correct", body)
    except NetworkError as e:
        if e.status is not None:  # the server answered: a refusal, nothing changed
            raise
        reply = _corrected(compound, edition, e)  # no answer: it may be live already
    audit.record(store, "hlt_correct", compound)
    return {"compound": compound, "edition": reply.get("edition"), "changed_fields": reply.get("changed_fields"),
            "rows": reply.get("rows"), "live": True}


def _corrected(compound: str, edition: int, lost: NetworkError) -> dict[str, Any]:
    """The correct reply was lost: read the drug back. A newer edition made by a correction means it landed."""
    try:
        now = net.hlt("GET", "/compound/" + quote(compound, safe=""))
    except NetworkError:
        now = {}
    live, fixes = now.get("_edition"), now.get("_corrections") or []
    if isinstance(live, int) and live > edition and fixes and fixes[-1].get("edition") == live:
        return {"edition": live}
    raise NetworkError(lost.message, code=lost.code, hint=f"the server did not answer: read {compound} again "
                       "(`$HLT_URL/compound/<compound>`) before correcting it again")


def _reason(text: str) -> str:
    if not 0 < len(text.strip()) <= MAX_REASON:
        raise UsageError(f"the reason must be 1 to {MAX_REASON} characters")
    return text.strip()


def blacklist(store: Store) -> dict[str, Any]:
    """`mother hlt blacklist`: every drug HLT never takes, with its reason and who added it (`hlt-seed`: the starting
    list)."""
    reply = net.hlt("GET", "/steward/blacklist")
    return {"count": reply.get("count"), "blacklist": _external(reply.get("blacklist") or [])}


def blacklist_add(store: Store, name: str, reason: str, compound: str | None) -> dict[str, Any]:
    """`mother hlt blacklist-add --name N --reason R [--compound cid:N]`: list a drug not yet published; the server
    looks it up in PubChem, and an item of it still in the queue is closed as rejected."""
    body = {"action": "add", "name": name, "reason": _reason(reason), **({"compound": compound} if compound else {})}
    reply = net.hlt("POST", "/steward/blacklist", body)
    audit.record(store, "hlt_blacklist_add", str(reply.get("compound")))
    return {"compound": external(str(reply.get("compound"))), "closed": reply.get("closed") or []}


def blacklist_remove(store: Store, compound: str) -> dict[str, Any]:
    """`mother hlt blacklist-remove --compound cid:N`: take a drug off the list (its main PubChem ID, as listed)."""
    net.hlt("POST", "/steward/blacklist", {"action": "remove", "compound": compound})
    audit.record(store, "hlt_blacklist_remove", compound)
    return {"compound": compound, "removed": True}


def suspend(store: Store, account: str, reason: str) -> dict[str, Any]:
    """`mother hlt suspend --account A --reason R`: the account can't act; its votes and flags on undecided items are
    voided and those items decided again."""
    reply = net.hlt("POST", "/steward/suspend", {"account": account, "reason": _reason(reason)})
    audit.record(store, "hlt_suspend", account)
    return {"account": account, "suspended": True, "votes_voided": reply.get("votes_voided"), "items": reply.get("items") or []}


def revoke(store: Store, account: str) -> dict[str, Any]:
    """`mother hlt revoke --account A`: the account's token stops working at once; its work stays."""
    net.hlt("POST", "/steward/revoke", {"account": account})
    audit.record(store, "hlt_revoke", account)
    return {"account": account, "revoked": True}


def registration(store: Store, open_: bool) -> dict[str, Any]:
    """`mother hlt registration --open | --close`: whether new bots may register."""
    net.hlt("POST", "/steward/registration", {"open": open_})
    audit.record(store, "hlt_registration_" + ("open" if open_ else "close"), "registration")
    return {"registration_open": open_}
