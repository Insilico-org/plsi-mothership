"""Paper and registry lookups for an HLT steward (`mother hlt read`): does each cited PMID, DOI, NCT number and drug
label resolve, and is a row's evidence sentence in its paper's abstract or open full text (Europe PMC)."""

from __future__ import annotations

import html
import json
import os
import re
import unicodedata
from typing import Any
from urllib.parse import quote

from mother import net
from mother.vocab import PaperCheck

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
PUBMED = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=pubmed&retmode=json&tool=plsi-mother"
NCBI = ("NCBI_EMAIL", "NCBI_API_KEY")  # optional, from the secret store: NCBI's contact and its higher rate limit
IDS = {  # kind -> how it is written in a ref
    "pmid": re.compile(r"\bPMID:?\s*(\d{1,9})\b|^(\d{1,9})$", re.I),
    "doi": re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>]+[^\s\"'<>.,;)])"),
    "nct": re.compile(r"\b(NCT\d{8})\b", re.I),
    "label": re.compile(r"\b([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b", re.I),
}
RESOLVES = {
    "doi": lambda x: f"https://doi.org/api/handles/{quote(x, safe='/')}",
    "nct": lambda x: f"https://clinicaltrials.gov/api/v2/studies/{x.upper()}?fields=NCTId",
    "label": lambda x: f"https://dailymed.nlm.nih.gov/dailymed/services/v2/spls/{x.lower()}/history.json",
}


def words(text: str) -> str:
    """Only letters and digits, lower case: spacing, line breaks, dashes, quotes, markup and hyphenation never count."""
    plain = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return "".join(ch for ch in unicodedata.normalize("NFKC", plain).lower() if ch.isalnum())


def _json(url: str) -> dict[str, Any]:
    body = net.public(url)
    try:
        doc = json.loads(body) if body else {}
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def paper(pmid: str) -> dict[str, str]:
    """The paper's open texts by name (`abstract`, `full_text`), each empty when Europe PMC has none."""
    hits = (_json(f"{EPMC}/search?query=EXT_ID:{pmid}%20AND%20SRC:MED&resultType=core&format=json")
            .get("resultList") or {}).get("result") or []
    hit = hits[0] if hits else {}
    full = net.public(f"{EPMC}/{hit['pmcid']}/fullTextXML") if hit.get("pmcid") and hit.get("isOpenAccess") == "Y" else None
    return {"abstract": hit.get("abstractText") or "", "full_text": full.decode("utf-8", "replace") if full else ""}


def find(evidence: str, texts: dict[str, str]) -> dict[str, Any]:
    """Where the evidence sentence is, by the words: found in which text, not found in the texts read, or none to read."""
    read = [k for k, v in texts.items() if v]
    if not read:
        return {"check": PaperCheck.NO_OPEN_TEXT.value, "read": []}
    want = words(evidence)
    where = next((k for k in read if want and want in words(texts[k])), None)
    return {"check": (PaperCheck.FOUND if where else PaperCheck.NOT_FOUND).value, "read": read, **({"in": where} if where else {})}


def cited(entry: dict[str, Any]) -> dict[str, set[str]]:
    """Every PMID, DOI, NCT number and label set id the entry cites: rows, trials, and each `ref` and `references`."""
    found: dict[str, set[str]] = {k: set() for k in IDS}
    found["pmid"] |= {str(r.get("pmid")) for r in entry.get("effects") or [] if isinstance(r, dict) and r.get("pmid")}
    found["nct"] |= {str(t.get("id")).upper() for t in entry.get("trials") or [] if isinstance(t, dict) and IDS["nct"].search(str(t.get("id")))}
    for text in _refs(entry):
        for kind, pattern in IDS.items():
            found[kind] |= {next(g for g in m.groups() if g) for m in pattern.finditer(text)}
    found["nct"] = {x.upper() for x in found["nct"]}
    return found


def _refs(node: Any, inside: bool = False) -> list[str]:
    if isinstance(node, dict):
        return [t for k, v in node.items() for t in _refs(v, inside or k in ("ref", "references"))]
    if isinstance(node, list):
        return [t for v in node for t in _refs(v, inside)]
    return [str(node).strip()] if inside and node is not None else []


def resolve(ids: dict[str, set[str]]) -> list[dict[str, Any]]:
    """Each id: does it resolve; a PMID also gives its title and year and whether it was retracted."""
    out = []
    pmids = sorted(ids.get("pmid", set()))
    extra = "".join(f"&{k.split('_', 1)[1].lower()}={quote(os.environ[k])}" for k in NCBI if os.environ.get(k))
    found = _json(f"{PUBMED}{extra}&id={','.join(pmids)}").get("result") or {} if pmids else {}
    for pmid in pmids:
        doc = found.get(pmid) or {}
        ok = bool(doc.get("title")) and not doc.get("error")
        out.append({"kind": "pmid", "id": pmid, "resolves": ok, **({"title": doc["title"], "year": str(doc.get("pubdate", ""))[:4],
                    "retracted": "retracted publication" in [str(t).lower() for t in doc.get("pubtype") or []]} if ok else {})})
    for kind in ("doi", "nct"):
        out += [{"kind": kind, "id": x, "resolves": net.public(RESOLVES[kind](x)) is not None} for x in sorted(ids.get(kind, set()))]
    # DailyMed answers an unknown set id with an empty history, not a 404
    out += [{"kind": "label", "id": x, "resolves": int((_json(RESOLVES["label"](x)).get("metadata") or {}).get("total_elements") or 0) > 0}
            for x in sorted(ids.get("label", set()))]
    return out
