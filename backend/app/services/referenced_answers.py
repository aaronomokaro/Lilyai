"""
Referenced answers: turning retrieved results into numbered sources for the
model, and checking the model's citations against them afterwards.

Pure logic (no database, network or settings), so it is unit tested directly.

  merge_law_parts   - split parts of one law paragraph become one result
  assign_ids        - every result gets an ID the model cites: L1, L2 ... for
                      law, D1, D2 ... for the user's documents
  build_sources_xml - the sources as the model sees them
  check_citations   - after generation: keep citations to IDs the model was
                      given, remove and report any others, and build the
                      citation list shown to the user
"""

import html
import re
from typing import Dict, List, Tuple

from app.services.answer_sources import SOURCE_DOCUMENTS, SOURCE_LAW
from app.services.attribution import KIND_GUIDANCE, reported_cases, source_kind
from app.services.law_parsing import citation_link, format_citation

CITATION_TEXT_CHARS = 500  # source text kept with each citation for display


# --------------------------------------------------------------------------- #
# Merging split law pieces
# --------------------------------------------------------------------------- #


def merge_law_parts(results: List[dict]) -> List[dict]:
    """
    Long law paragraphs are stored in parts that share one reference (e.g. two
    parts of "HMRC VAT Food manual, VFOOD4240"). Merge retrieved parts of the
    same reference into one result, at the rank of its best part, with the
    texts joined in part order. Document results pass through unchanged.
    """
    merged: List[dict] = []
    by_ref: Dict[str, dict] = {}
    for r in results:
        if r.get("source") != SOURCE_LAW:
            merged.append(r)
            continue
        ref = r["payload"]["reference"]
        if ref not in by_ref:
            first = dict(r, parts=[r])
            by_ref[ref] = first
            merged.append(first)
        else:
            by_ref[ref]["parts"].append(r)

    for r in merged:
        parts = r.pop("parts", None)
        if not parts or len(parts) == 1:
            continue
        # Same part retrieved twice (e.g. in two retrieval rounds) counts once.
        unique = {p["payload"].get("part", 0): p for p in parts}
        ordered = [unique[k] for k in sorted(unique)]
        r["content"] = "\n".join(p["content"] for p in ordered)
        r["chunk_ids"] = [p["chunk_id"] for p in ordered]
    return merged


def dedupe_documents(results: List[dict]) -> List[dict]:
    """
    Drop document results whose text repeats an earlier result from the same
    document (an upload can contain the same passage more than once). The
    model would otherwise get identical sources under different ids.
    """
    seen = set()
    out = []
    for r in results:
        if r.get("source") == SOURCE_DOCUMENTS:
            key = (r.get("document_id"), " ".join((r.get("content") or "").split()))
            if key in seen:
                continue
            seen.add(key)
        out.append(r)
    return out


# --------------------------------------------------------------------------- #
# IDs and the sources block
# --------------------------------------------------------------------------- #


def assign_ids(results: List[dict]) -> List[dict]:
    """Give each result a citation ID, numbered per source in rank order."""
    counters = {SOURCE_LAW: 0, SOURCE_DOCUMENTS: 0}
    prefix = {SOURCE_LAW: "L", SOURCE_DOCUMENTS: "D"}
    out = []
    for r in results:
        src = r.get("source", SOURCE_DOCUMENTS)
        counters[src] += 1
        out.append(dict(r, cite_id=f"{prefix[src]}{counters[src]}"))
    return out


def _x(value) -> str:
    return html.escape(str(value), quote=False)


def build_sources_xml(results: List[dict]) -> str:
    """
    The retrieved sources as the model sees them: each with its ID and, for
    law, the formal reference and its link (only when the link is checked ok).
    """
    blocks = []
    for r in results:
        if r.get("source") == SOURCE_LAW:
            p = r["payload"]
            kind = source_kind(SOURCE_LAW, p.get("source"))
            lines = [
                f'<source id="{r["cite_id"]}" type="law" kind="{kind}">',
                f"<reference>{_x(p['reference'])}</reference>",
                f"<publisher>{_x(p.get('source', ''))}</publisher>",
                f"<document>{_x(p.get('title', ''))}</document>",
            ]
            if p.get("heading"):
                lines.append(f"<heading>{_x(p['heading'])}</heading>")
            link = citation_link(p)
            if link:
                lines.append(f"<url>{_x(link)}</url>")
            if p.get("last_updated"):
                lines.append(f"<last_updated>{_x(p['last_updated'])}</last_updated>")
            # Guidance describing a case: the decision is the court's or
            # tribunal's, not HMRC's.
            cases = reported_cases(r["content"]) if kind == KIND_GUIDANCE else []
            if cases:
                lines.append(f"<reports_case>{_x('; '.join(cases))}</reports_case>")
        else:
            lines = [
                f'<source id="{r["cite_id"]}" type="user_document" kind="user_document">',
                f"<filename>{_x(r.get('filename', 'Unknown'))}</filename>",
                f"<page>{_x(r.get('page_number', 'Unknown'))}</page>",
            ]
            if r.get("uploaded"):
                lines.append(f"<uploaded>{_x(r['uploaded'])}</uploaded>")
        lines.append(f"<text>\n{_x(r['content'])}\n</text>")
        lines.append("</source>")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


# --------------------------------------------------------------------------- #
# Checking citations after generation
# --------------------------------------------------------------------------- #

# "[L1]", and groups such as "[L1, D2]" or "[L1][L2]"
_ID = r"[LD]\d+"
CITE_GROUP_RE = re.compile(rf"\[\s*({_ID}(?:\s*[,;]\s*{_ID})*)\s*\]")
# Old-style document marks the model must not use any more; removed if seen.
LEGACY_DOC_MARK_RE = re.compile(r"\[Document:[^\]]*\]")
# Bracketed IDs that look like citations but use an unknown prefix, e.g. "[S3]".
STRAY_ID_RE = re.compile(r"\[\s*[A-Z]{1,2}\d+\s*\]")


def _citation_for(r: dict) -> dict:
    text = (r.get("content") or "")[:CITATION_TEXT_CHARS]
    if r.get("source") == SOURCE_LAW:
        p = r["payload"]
        kind = source_kind(SOURCE_LAW, p.get("source"))
        return {
            "id": r["cite_id"],
            "source": SOURCE_LAW,
            # The authority, and any case it reports, for the attribution check
            # (from the full text, not the shortened display text).
            "kind": kind,
            "reports_case": reported_cases(r.get("content") or "") if kind == KIND_GUIDANCE else [],
            "reference": p["reference"],
            # None unless the link was checked "ok": a broken link is never shown.
            "url": citation_link(p),
            "display": format_citation(p),
            "publisher": p.get("source"),
            "title": p.get("title"),
            "heading": p.get("heading") or None,
            "link_status": p.get("link_status"),
            "text": text,
        }
    return {
        "id": r["cite_id"],
        "source": SOURCE_DOCUMENTS,
        "kind": "user_document",
        "filename": r.get("filename", "Unknown"),
        "page_number": r.get("page_number"),
        "chunk_index": r.get("chunk_index"),
        "document_id": r.get("document_id"),
        "text": text,
    }


def check_citations(
    answer: str, results: List[dict]
) -> Tuple[str, List[dict], List[str]]:
    """
    Check every citation in the answer against the sources the model was given.

    Returns (answer, citations, invalid):
      answer    - the answer with every citation to an unknown ID removed;
                  groups are rewritten as separate marks, "[L1][D2]"
      citations - one entry per cited source, in order of first citation
      invalid   - the citations that were removed, for logging and review
    """
    by_id = {r["cite_id"]: r for r in results}
    order: List[str] = []
    invalid: List[str] = []

    def replace_group(m: re.Match) -> str:
        kept = []
        for cid in re.split(r"\s*[,;]\s*", m.group(1).strip()):
            if cid in by_id:
                if cid not in kept:
                    kept.append(cid)
                if cid not in order:
                    order.append(cid)
            else:
                invalid.append(f"[{cid}]")
        return "".join(f"[{cid}]" for cid in kept)

    cleaned = CITE_GROUP_RE.sub(replace_group, answer)

    def drop(m: re.Match) -> str:
        invalid.append(m.group(0))
        return ""

    cleaned = LEGACY_DOC_MARK_RE.sub(drop, cleaned)
    cleaned = STRAY_ID_RE.sub(
        lambda m: m.group(0) if m.group(0)[1:-1].strip() in by_id else drop(m),
        cleaned,
    )
    # Tidy spaces left where a mark was removed ("text [X9]." -> "text.").
    cleaned = re.sub(r"[ \t]+([.,;:])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)

    citations = [_citation_for(by_id[cid]) for cid in order]
    return cleaned, citations, invalid


def strip_citation_marks(text: str) -> str:
    """
    Remove [L1]/[D2] marks from an earlier answer before it is replayed as
    conversation history: IDs are only valid for the sources of the turn that
    produced them, and must not be mistaken for the current turn's sources.
    """
    text = CITE_GROUP_RE.sub("", text)
    return re.sub(r"[ \t]+([.,;:])", r"\1", text)
