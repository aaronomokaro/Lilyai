"""
Parsing for the official UK law library (the `law_library` Qdrant collection).

Turns source documents into citable "pieces": one per section / subsection of the
VAT Act 1994, one per Schedule item or Note, and one per numbered paragraph of an
HMRC notice. Each piece carries a formal reference and a direct URL.

This module is deliberately pure: no settings, network, Qdrant or Voyage imports,
so it can be unit-tested on saved sample files without any secrets.
"""

import hashlib
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, List, Optional

from lxml import etree
from lxml import html as lxml_html

# Same ceiling as the user-document chunker, so pieces are a similar size.
MAX_PIECE_CHARS = 2000

# Fixed namespace for deterministic point IDs. Never change this value: doing so
# would give every piece a new ID and duplicate the whole library on re-ingest.
LAW_LIBRARY_NAMESPACE = uuid.UUID("6f1c2b8e-4a1d-5e2f-9b3c-7d8e9f0a1b2c")

SOURCE_LEGISLATION = "legislation.gov.uk"
SOURCE_GOVUK = "gov.uk"

CLML_NS = "http://www.legislation.gov.uk/namespaces/legislation"
DC_NS = "http://purl.org/dc/elements/1.1/"
L = "{%s}" % CLML_NS


@dataclass
class LawPiece:
    source: str
    doc_key: str
    title: str  # document title, e.g. "Value Added Tax Act 1994"
    reference: str  # formal citation, e.g. "VAT Act 1994, s.30(2)"
    url: str
    last_updated: Optional[str]
    text: str
    heading: str = ""  # provision heading, e.g. "Zero-rating"
    part: int = 0  # 0, 1, 2... when one reference is split for length
    extent: Optional[str] = field(default=None, repr=False)
    # Set by the link check at ingestion time: "ok" | "broken" | "redirected",
    # and the ISO date the link was checked.
    link_status: Optional[str] = None
    link_checked: Optional[str] = None

    @property
    def point_id(self) -> str:
        return make_point_id(self.doc_key, self.reference, self.part)

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.embedding_text.encode("utf-8")).hexdigest()

    @property
    def embedding_text(self) -> str:
        # The reference and heading go in front of the text so that a subsection
        # that never names its topic is still found by topic searches.
        label = f"{self.reference} — {self.heading}" if self.heading else self.reference
        return f"{label}\n{self.text}"

    def payload(self) -> dict:
        return {
            "source": self.source,
            "title": self.title,
            "reference": self.reference,
            "url": self.url,
            "last_updated": self.last_updated,
            "text": self.text,
            "heading": self.heading,
            "doc_key": self.doc_key,
            "part": self.part,
            "content_hash": self.content_hash,
            "link_status": self.link_status,
            "link_checked": self.link_checked,
        }


# Payload fields that describe the link check rather than the law itself.
LINK_FIELDS = ("link_status", "link_checked")


def citation_link(payload: dict) -> Optional[str]:
    """
    The URL to show with a citation, or None.

    Only links verified as "ok" are ever shown. A piece whose link is broken,
    redirected somewhere unexpected, or never checked is cited by reference
    alone: a citation must never point at a broken page.
    """
    if payload.get("link_status") == "ok" and payload.get("url"):
        return payload["url"]
    return None


def format_citation(payload: dict) -> str:
    """Markdown citation: "[reference](url)" if the link is verified, else "reference"."""
    url = citation_link(payload)
    return f"[{payload['reference']}]({url})" if url else payload["reference"]


def make_point_id(doc_key: str, reference: str, part: int) -> str:
    return str(uuid.uuid5(LAW_LIBRARY_NAMESPACE, f"{doc_key}|{reference}|{part}"))


# --------------------------------------------------------------------------- #
# Shared text helpers
# --------------------------------------------------------------------------- #

_WS = re.compile(r"\s+")


def normalise(text: str) -> str:
    return _WS.sub(" ", text.replace("\xa0", " ")).strip()


# A line that is only a label and repeal dots, e.g. "(b) . . . . . . ."
_REPEALED_LINE = re.compile(r"^((?:\([^)\s]{1,6}\)\s*)*)[\s.…]+$")


def mark_repealed_lines(text: str) -> str:
    """Show "(b) . . . ." as "(b) [repealed]" and drop lines of bare dots."""
    out = []
    for line in text.split("\n"):
        m = _REPEALED_LINE.match(line)
        if m and ("." in line or "…" in line):
            label = m.group(1).strip()
            if label:
                out.append(f"{label} [repealed]")
            continue
        out.append(line)
    return "\n".join(out)


def is_repealed_text(text: str) -> bool:
    """True when nothing but numbering and repeal markers is left."""
    t = re.sub(r"\[repealed\]|\([^)\s]{1,6}\)|[\s.…]", "", text)
    t = re.sub(r"^\d+[A-Z]*", "", t)
    return t == ""


def split_for_length(text: str, max_chars: int = MAX_PIECE_CHARS) -> List[str]:
    """Split on line boundaries, then sentences, keeping each part <= max_chars."""
    if len(text) <= max_chars:
        return [text]

    units: List[str] = []
    for line in text.split("\n"):
        if len(line) <= max_chars:
            units.append(line)
            continue
        sentences = re.split(r"(?<=[.;:])\s+", line)
        buf = ""
        for s in sentences:
            while len(s) > max_chars:  # pathological: no sentence breaks
                units.append(s[:max_chars])
                s = s[max_chars:]
            if buf and len(buf) + 1 + len(s) > max_chars:
                units.append(buf)
                buf = s
            else:
                buf = f"{buf} {s}" if buf else s
        if buf:
            units.append(buf)

    parts: List[str] = []
    buf = ""
    for u in units:
        if buf and len(buf) + 1 + len(u) > max_chars:
            parts.append(buf)
            buf = u
        else:
            buf = f"{buf}\n{u}" if buf else u
    if buf:
        parts.append(buf)
    return parts


def _expand_parts(base: LawPiece) -> List[LawPiece]:
    texts = split_for_length(base.text)
    if len(texts) == 1:
        return [base]
    out = []
    for i, t in enumerate(texts):
        out.append(
            LawPiece(
                source=base.source,
                doc_key=base.doc_key,
                title=base.title,
                reference=base.reference,
                url=base.url,
                last_updated=base.last_updated,
                text=t,
                heading=base.heading,
                part=i,
                extent=base.extent,
            )
        )
    return out


def _dedupe_references(pieces: List[LawPiece]) -> List[LawPiece]:
    """
    Legislation sometimes holds two current versions of one provision with
    different territorial extents (e.g. Great Britain vs Northern Ireland). They
    share a citation, so append the extent to keep references (and IDs) unique.
    Where the duplicates share one extent (e.g. two sub-paragraphs (10)
    inserted by different Acts), the extent tells them apart from nothing, so
    only "[version 2]" etc. is added.
    """
    counts: dict = {}
    extents: dict = {}
    for p in pieces:
        counts[(p.reference, p.part)] = counts.get((p.reference, p.part), 0) + 1
        extents.setdefault(p.reference, set()).add(p.extent)

    seen: dict = {}
    for p in pieces:
        if counts[(p.reference, p.part)] > 1:
            distinct_extents = len(extents[p.reference]) > 1
            suffix = f" [{p.extent}]" if p.extent and distinct_extents else ""
            key = (p.reference + suffix, p.part)
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 1:
                suffix += f" [version {seen[key]}]"
            p.reference = p.reference + suffix
    return pieces


# --------------------------------------------------------------------------- #
# legislation.gov.uk (CLML XML)
# --------------------------------------------------------------------------- #

VAT_ACT_DOC_KEY = "vat-act-1994"
VAT_ACT_CITE = "VAT Act 1994"
GROUP_SCHEDULES = {"7A", "8", "9"}  # reduced rate, zero rate, exemption

VAT_REGS_DOC_KEY = "vat-regulations-1995"
VAT_REGS_CITE = "VAT Regulations 1995"

# Elements whose text is never part of the provision wording.
_SKIP = {
    "Pnumber",
    "Title",
    "CommentaryRef",
    "Commentary",
    "Commentaries",
    "FootnoteRef",
    "Footnote",
    "Footnotes",
    "Number",
    "Reference",
    "TitleBlock",
}
_NUMBERED = {"P1", "P2", "P3", "P4", "P5", "P6"}
_LINE_BLOCKS = {"Text", "Para", "ListItem"}


def _local(e) -> str:
    return etree.QName(e).localname if isinstance(e.tag, str) else ""


def _pnumber(e) -> str:
    """The provision's number, without brackets: "(2G)" -> "2G"."""
    pn = e.find(L + "Pnumber")
    if pn is None:
        return ""
    num = normalise("".join(pn.itertext()))
    return re.sub(r"^\((.*)\)$", r"\1", num)


_DASH_ONLY = re.compile(r"^\s*[—–\-]+\s*$")


def render_clml(root_el) -> str:
    """
    Render a provision to plain text, one line per paragraph, with nested
    numbering shown as "(a)", "(i)" etc. The root element's own number is left
    out because it is already in the reference.
    """
    lines: List[str] = []
    pending: List[str] = []

    def walk(e):
        name = _local(e)
        if not name or name in _SKIP:
            return
        if not _is_current(e):
            return
        if name in _NUMBERED and e is not root_el:
            num = _pnumber(e)
            if num:
                pending.append(num if name == "P1" else f"({num})")
            for c in e:
                walk(c)
            return
        if name in _LINE_BLOCKS:
            # Text can contain nested block children in a few places
            # (e.g. BlockAmendment); render its inline part, then recurse.
            inline = _inline_text_shallow(e)
            if inline:
                lines.append(" ".join(pending + [inline]))
                pending.clear()
            for c in e:
                if (
                    _local(c) in _NUMBERED
                    or _local(c) in _LINE_BLOCKS
                    or _local(c)
                    in {"BlockAmendment", "Tabular", "OrderedList", "UnorderedList"}
                ):
                    walk(c)
            return
        if name == "tr":
            cells = [
                normalise("".join(td.itertext()))
                for td in e
                if _local(td) in ("td", "th")
            ]
            row = " | ".join(c for c in cells if c)
            if row:
                lines.append(row)
            return
        for c in e:
            walk(c)

    walk(root_el)
    if pending:  # a number with no text after it
        lines.append(" ".join(pending))
    # Drop lines that are only a dash: legislation.gov.uk leaves a lone "—"
    # in front of some provisions after the text following it was substituted.
    kept = [line for line in lines if line.strip() and not _DASH_ONLY.match(line)]
    return mark_repealed_lines("\n".join(kept))


_BLOCK_CHILDREN = (
    _NUMBERED
    | _LINE_BLOCKS
    | {
        "BlockAmendment",
        "Tabular",
        "OrderedList",
        "UnorderedList",
        "P1group",
        "P2group",
        "P",
    }
)


def _inline_text_shallow(e) -> str:
    """Inline text of e, excluding nested block-level children."""
    parts = []

    def walk(x, top=False):
        if not isinstance(x.tag, str):
            return
        name = _local(x)
        if not top and (name in _SKIP or name in _BLOCK_CHILDREN):
            if x.tail:
                parts.append(x.tail)
            return
        if x.text:
            parts.append(x.text)
        for c in x:
            walk(c)
        if not top and x.tail:
            parts.append(x.tail)

    walk(e, top=True)
    return normalise("".join(parts))


def _today() -> str:
    return date.today().isoformat()


def _is_current(e, today: Optional[str] = None) -> bool:
    """
    Whether this element is the version in force today. legislation.gov.uk keeps
    superseded and not-yet-in-force versions alongside the current text, marked
    with Match="false", RestrictEndDate / RestrictStartDate, or Status.
    """
    today = today or _today()
    if e.get("Match") == "false":
        return False
    if e.get("Status") in ("Repealed", "Prospective"):
        return False
    end = e.get("RestrictEndDate")
    if end and end <= today:
        return False
    start = e.get("RestrictStartDate")
    if start and start > today:
        return False
    return True


def _is_current_with_ancestors(e) -> bool:
    if not _is_current(e):
        return False
    return all(_is_current(a) for a in e.iterancestors() if isinstance(a.tag, str))


def _inside(e, names: Iterable[str], stop=None) -> bool:
    names = set(names)
    for a in e.iterancestors():
        if a is stop:
            return False
        if _local(a) in names:
            return True
    return False


def _extent(e) -> Optional[str]:
    for x in [e, *e.iterancestors()]:
        if isinstance(x.tag, str) and x.get("RestrictExtent"):
            return x.get("RestrictExtent")
    return None


def _heading_for(e) -> str:
    """Nearest enclosing P1group / Pblock title, e.g. "Zero-rating"."""
    for a in [e, *e.iterancestors()]:
        if _local(a) in ("P1group", "Pblock", "P2group"):
            t = a.find(L + "Title")
            if t is not None:
                title = normalise("".join(t.itertext())).rstrip(".")
                if title and not title.lower().startswith(("item no", "note")):
                    return title
    # No sub-heading: fall back to the Schedule's own title, so that e.g.
    # "Sch. 1A, para 3" still carries what the Schedule is about.
    for a in e.iterancestors():
        if _local(a) == "Schedule":
            tb = a.find(L + "TitleBlock")
            t = tb.find(L + "Title") if tb is not None else None
            if t is not None:
                title = normalise("".join(t.itertext())).rstrip(".")
                if title:
                    return title
            # Untitled Schedule (e.g. VAT Regulations Sch. 1A): use the note of
            # the provision it belongs to, e.g. "Regulation 145F".
            ref = a.find(L + "Reference")
            if ref is not None:
                return normalise("".join(ref.itertext())).rstrip(".")
            break
    return ""


def _uri(e) -> str:
    for x in [e, *e.iterancestors()]:
        if isinstance(x.tag, str) and x.get("DocumentURI"):
            return x.get("DocumentURI").replace("http://", "https://", 1)
    return ""


def _anchor_url(page_el, target_el) -> str:
    """Link to target_el as an anchor on page_el's page: "<page URI>#<element id>"."""
    page = _uri(page_el)
    anchor = target_el.get("id")
    return f"{page}#{anchor}" if anchor else _uri(target_el)


def _sub_provision_url(parent_el, child_el) -> str:
    """
    URL for a sub-provision (subsection / sub-paragraph).

    Normally its own DocumentURI, e.g. .../section/30/2, which legislation.gov.uk
    redirects to .../section/30#section-30-2. But in a few places the XML gives
    a sub-provision a URI that is not under its parent's URI and does not exist:
    Sch. 13 para 1 lives at .../schedule/13/part/chapter/1/paragraph/1, yet its
    sub-paragraphs say .../schedule/13/paragraph/1/1 (HTTP 404). In that case
    link to the anchor on the parent's page instead.
    """
    child_uri, parent_uri = _uri(child_el), _uri(parent_el)
    if child_uri.startswith(parent_uri.rstrip("/") + "/"):
        return child_uri
    return _anchor_url(parent_el, child_el)


def _top_level_p1s(container) -> List:
    """P1s directly in this container: not nested in another P1 or an amendment quote."""
    out = []
    for p in container.iter(L + "P1"):
        if _inside(p, ("P1", "BlockAmendment"), stop=container):
            continue
        out.append(p)
    return out


def _split_provision(
    p1,
    ref_base: str,
    sub_fmt,
    common: dict,
    heading: str,
    sub_provision_links: bool = True,
) -> List[LawPiece]:
    """
    One piece for the whole provision if it fits, otherwise one per numbered
    sub-provision (P2), with any un-numbered text kept under the base reference.
    """
    whole = render_clml(p1)
    if not whole or is_repealed_text(whole):
        return []

    base = dict(common, heading=heading, extent=_extent(p1))
    if len(whole) <= MAX_PIECE_CHARS:
        return _expand_parts(
            LawPiece(reference=ref_base, url=_uri(p1), text=whole, **base)
        )

    pieces: List[LawPiece] = []
    loose: List[str] = []

    def flush_loose():
        if loose:
            text = "\n".join(loose)
            if not is_repealed_text(text):
                pieces.extend(
                    _expand_parts(
                        LawPiece(reference=ref_base, url=_uri(p1), text=text, **base)
                    )
                )
            loose.clear()

    p1para_children = [c for pp in p1 if _local(pp) == "P1para" for c in pp]
    if not any(_local(c) == "P2" for c in p1para_children):
        return _expand_parts(
            LawPiece(reference=ref_base, url=_uri(p1), text=whole, **base)
        )

    for child in p1para_children:
        if not _is_current(child):
            continue
        if _local(child) == "P2":
            flush_loose()
            text = render_clml(child)
            if not text or is_repealed_text(text):
                continue
            num = _pnumber(child)
            pieces.extend(
                _expand_parts(
                    LawPiece(
                        reference=sub_fmt(num),
                        url=(
                            _sub_provision_url(p1, child)
                            if sub_provision_links
                            else _uri(p1)
                        ),
                        text=text,
                        **dict(base, extent=_extent(child)),
                    )
                )
            )
        else:
            t = render_clml(child)
            if t:
                loose.append(t)
    flush_loose()
    return pieces


def _doc_meta(root, default_title: str):
    title = root.findtext(".//{%s}title" % DC_NS) or default_title
    modified = root.findtext(".//{%s}modified" % DC_NS)
    return normalise(title), modified


_GROUP_RE = re.compile(r"^\s*group\s*(\d+[A-Z]*)\s*[—–\-:.]*\s*(.*)$", re.I)


def _crossheading_item_label(crossheading: str, num: str) -> str:
    ch = crossheading.lower().strip().rstrip(":")
    if not ch or ch.startswith("item no") or ch == "general items":
        return f"item {num}"
    if ch == "excepted items":
        return f"excepted item {num}"
    if ch == "items overriding the exceptions":
        return f"overriding item {num}"
    return f"{crossheading}, item {num}"


def _title_text(e) -> str:
    t = e.find(L + "Title")
    return normalise("".join(t.itertext())) if t is not None else ""


def _is_item_no_heading(title: str) -> bool:
    t = title.lower().strip(" .:")
    return t in ("", "item no", "item") or set(t) <= set(". ")


def _num_key(num: str):
    """
    Sort key for provision numbers in legislation order: 6 < 6ZA < 6ZB < 6A < 6B < 7.
    ("Z" inserts are placed before "A" inserts.)
    """
    m = re.match(r"^(\d+)([A-Z]*)$", num.strip())
    if not m:
        return (10**6, (2, num))
    n, suffix = int(m.group(1)), m.group(2)
    if not suffix:
        return (n, (-1, ""))
    if suffix.startswith("Z") and len(suffix) > 1:
        return (n, (0, suffix[1:]))
    return (n, (1, suffix))


def _parse_group(chapter, sch_num: str, common: dict, cite: str) -> List[LawPiece]:
    """
    Split one Group of Schedule 7A / 8 / 9 into a preamble, items and Notes.

    The XML marks the switch from items to Notes inconsistently, so we walk the
    Group in document order and switch to Notes at the first of:
      - a block titled "Notes:" (Schedules 8 and 9, Notes numbered inside it);
      - a loose "NOTES" line (Schedule 7A);
      - an item under a descriptive heading such as "Meaning of ..." (Schedule 7A);
      - item numbering going backwards within the same crossheading.
    """
    number_el = chapter.find(L + "Number")
    m = _GROUP_RE.match(normalise("".join(number_el.itertext())))
    group_num = m.group(1)
    group_title = (m.group(2) or "").strip() or _title_text(chapter)
    group_title = group_title.rstrip(".").strip()
    # Many Group titles are in capitals in the XML; present them in sentence case.
    if group_title.isupper():
        group_title = group_title.capitalize()

    group_ref = f"{cite}, Sch. {sch_num}, Group {group_num}"
    notes_heading = f"{group_title} (Notes)" if group_title else "Notes"
    pieces: List[LawPiece] = []
    preamble: List[str] = []
    loose_notes: List[str] = []
    in_notes = False
    last_item: dict = {}  # crossheading -> last item number key
    handled = set()  # elements whose subtree has been consumed

    def add(reference, el, text, heading, url=None):
        if text and not is_repealed_text(text):
            pieces.extend(
                _expand_parts(
                    LawPiece(
                        reference=reference,
                        url=url or _uri(el),
                        text=text,
                        heading=heading,
                        extent=_extent(el),
                        **common,
                    )
                )
            )

    def consumed(e) -> bool:
        return any(a in handled for a in e.iterancestors())

    for e in chapter.iter():
        name = _local(e)
        if name not in ("P1group", "P", "P1") or consumed(e) or e in handled:
            continue
        if not _is_current_with_ancestors(e):
            handled.add(e)
            continue
        if _inside(e, ("P1", "BlockAmendment"), stop=chapter):
            continue

        if name == "P1group":
            title = _title_text(e)
            if title.lower().startswith("note"):
                in_notes = True
                handled.add(e)
                notes = [
                    n
                    for n in e.iter(L + "P2")
                    if not _inside(n, ("P2", "BlockAmendment"), stop=e)
                    and _is_current_with_ancestors(n)
                ]
                if notes:
                    for n in notes:
                        # Link to the Note's anchor on the Group's page. The
                        # Note's own ".../paragraph/wrapperN/M" URI redirects to
                        # a page that only shows Note 1, so for every other Note
                        # the anchor is missing there.
                        add(
                            f"{group_ref}, Note {_pnumber(n)}",
                            n,
                            render_clml(n),
                            notes_heading,
                            url=_anchor_url(chapter, n),
                        )
                else:
                    add(f"{group_ref}, Note", e, render_clml(e), notes_heading)
            elif not _is_item_no_heading(title):
                in_notes = True  # descriptive heading: Notes from here on
            continue

        if name == "P":
            handled.add(e)
            text = render_clml(e)
            if not text:
                continue
            marker = re.match(r"^notes?\b[:.]?\s*", text, re.I)
            if marker:
                in_notes = True
                text = text[marker.end() :].strip()
            if _is_item_no_heading(text):
                continue
            (loose_notes if in_notes else preamble).append(text)
            continue

        # name == "P1": an item or a numbered Note
        handled.add(e)
        num = _pnumber(e)
        crossheading = ""
        for a in e.iterancestors():
            if a is chapter:
                break
            if _local(a) == "Pblock" and _title_text(a):
                crossheading = _title_text(a)
                break
        key = _num_key(num)
        if (
            not in_notes
            and crossheading in last_item
            and key <= last_item[crossheading]
        ):
            in_notes = True  # numbering restarted
        text = render_clml(e)
        if in_notes:
            heading = _heading_for(e)
            add(
                f"{group_ref}, Note {num}",
                e,
                text,
                f"{notes_heading} — {heading}" if heading else notes_heading,
            )
        else:
            last_item[crossheading] = key
            add(
                f"{group_ref}, {_crossheading_item_label(crossheading, num)}",
                e,
                text,
                group_title,
            )

    if preamble:
        add(group_ref, chapter, "\n".join(preamble), group_title)
    if loose_notes:
        add(f"{group_ref}, Notes", chapter, "\n".join(loose_notes), notes_heading)
    return pieces


def parse_vat_act(xml_bytes: bytes) -> List[LawPiece]:
    """VAT Act 1994: "VAT Act 1994, s.30(2)", Schedules 7A/8/9 by Group."""
    return parse_legislation(
        xml_bytes,
        cite=VAT_ACT_CITE,
        doc_key=VAT_ACT_DOC_KEY,
        provision_prefix="s.",
        group_schedules=GROUP_SCHEDULES,
        default_title="Value Added Tax Act 1994",
    )


def parse_vat_regulations(xml_bytes: bytes) -> List[LawPiece]:
    """VAT Regulations 1995 (SI 1995/2518): "VAT Regulations 1995, reg. 13(2)"."""
    return parse_legislation(
        xml_bytes,
        cite=VAT_REGS_CITE,
        doc_key=VAT_REGS_DOC_KEY,
        provision_prefix="reg. ",
        group_schedules=frozenset(),
        default_title="The Value Added Tax Regulations 1995",
        # legislation.gov.uk's pages for statutory instruments carry no anchor
        # for a paragraph such as reg. 13(1) (only for deeper items like
        # 13(1)(a)), so .../regulation/13/1 lands on reg. 13 with a dead
        # #regulation-13-1. Link paragraph pieces to the regulation's page.
        sub_provision_links=False,
    )


# Further legislation: only the listed Schedules of the Finance Acts are
# ingested (fetched as schedule-only documents), and the Input Tax Order.
FA2008_SCH41_DOC_KEY = "finance-act-2008-sch-41"
FA2009_SCH53_DOC_KEY = "finance-act-2009-sch-53"
FA2009_SCH54_DOC_KEY = "finance-act-2009-sch-54"
INPUT_TAX_ORDER_DOC_KEY = "vat-input-tax-order-1992"
INPUT_TAX_ORDER_CITE = "VAT (Input Tax) Order 1992"


def parse_finance_act_2008_sch41(xml_bytes: bytes) -> List[LawPiece]:
    """FA 2008 Sch. 41 (failure to notify): "Finance Act 2008, Sch. 41, para 6"."""
    return parse_legislation(
        xml_bytes,
        cite="Finance Act 2008",
        doc_key=FA2008_SCH41_DOC_KEY,
        provision_prefix="s.",
        group_schedules=frozenset(),
        default_title="Finance Act 2008",
    )


def parse_finance_act_2009_sch53(xml_bytes: bytes) -> List[LawPiece]:
    """FA 2009 Sch. 53 (late payment interest): "Finance Act 2009, Sch. 53, para 1"."""
    return parse_legislation(
        xml_bytes,
        cite="Finance Act 2009",
        doc_key=FA2009_SCH53_DOC_KEY,
        provision_prefix="s.",
        group_schedules=frozenset(),
        default_title="Finance Act 2009",
    )


def parse_finance_act_2009_sch54(xml_bytes: bytes) -> List[LawPiece]:
    """FA 2009 Sch. 54 (repayment interest): "Finance Act 2009, Sch. 54, para 1"."""
    return parse_legislation(
        xml_bytes,
        cite="Finance Act 2009",
        doc_key=FA2009_SCH54_DOC_KEY,
        provision_prefix="s.",
        group_schedules=frozenset(),
        default_title="Finance Act 2009",
    )


def parse_vat_input_tax_order(xml_bytes: bytes) -> List[LawPiece]:
    """SI 1992/3222: "VAT (Input Tax) Order 1992, art. 5"."""
    return parse_legislation(
        xml_bytes,
        cite=INPUT_TAX_ORDER_CITE,
        doc_key=INPUT_TAX_ORDER_DOC_KEY,
        provision_prefix="art. ",
        group_schedules=frozenset(),
        default_title="The Value Added Tax (Input Tax) Order 1992",
        # As for the VAT Regulations: SI pages have no paragraph anchors, so
        # paragraph pieces link to the article's page.
        sub_provision_links=False,
    )


def parse_legislation(
    xml_bytes: bytes,
    *,
    cite: str,
    doc_key: str,
    provision_prefix: str,
    group_schedules: Iterable[str],
    default_title: str,
    sub_provision_links: bool = True,
) -> List[LawPiece]:
    """
    Split one legislation.gov.uk CLML document into citable pieces.

    Body provisions (sections of an Act, regulations of an SI) are cited as
    "<cite>, <provision_prefix><n>" and, when long, split into sub-provisions
    "<cite>, <provision_prefix><n>(<m>)". Schedules are cited by paragraph,
    except those in group_schedules, which are split by Group item and Note.
    """
    root = etree.fromstring(
        xml_bytes,
        parser=etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True),
    )
    group_schedules = set(group_schedules)
    title, modified = _doc_meta(root, default_title)
    common = dict(
        source=SOURCE_LEGISLATION,
        doc_key=doc_key,
        title=title,
        last_updated=modified,
    )
    pieces: List[LawPiece] = []

    # Provisions in the body (sections / regulations)
    body = root.find(f".//{L}Body")
    if body is not None:
        for p1 in _top_level_p1s(body):
            if not _is_current_with_ancestors(p1):
                continue
            num = _pnumber(p1)
            if not num:
                continue
            ref = f"{cite}, {provision_prefix}{num}"
            pieces.extend(
                _split_provision(
                    p1,
                    ref,
                    lambda sub, ref=ref: f"{ref}({sub})",
                    common,
                    _heading_for(p1),
                    sub_provision_links,
                )
            )

    # Schedules
    for sch in root.iter(L + "Schedule"):
        if not _is_current_with_ancestors(sch) or _inside(sch, ("BlockAmendment",)):
            continue
        m = re.match(r"schedule-(\w+)$", sch.get("id") or "")
        if not m:
            continue
        sch_num = m.group(1)

        # In the VAT Act, Schedules 7A, 8 and 9 are Groups of items and Notes.
        # (Other schedules are plain paragraphs, even where the XML happens to
        # wrap them in a "Group" chapter, as in Schedule 13.)
        all_group_chapters = [
            ch
            for ch in sch.iter(L + "Chapter")
            if sch_num in group_schedules
            and not _inside(ch, ("BlockAmendment",), stop=sch)
            and ch.find(L + "Number") is not None
            and _GROUP_RE.match(normalise("".join(ch.find(L + "Number").itertext())))
        ]
        for ch in all_group_chapters:
            if _is_current_with_ancestors(ch):
                pieces.extend(_parse_group(ch, sch_num, common, cite))

        # Ordinary schedule paragraphs (everything not inside a Group)
        for p1 in _top_level_p1s(sch):
            if any(g in p1.iterancestors() for g in all_group_chapters):
                continue
            if not _is_current_with_ancestors(p1):
                continue
            num = _pnumber(p1)
            if not num:
                continue
            ref = f"{cite}, Sch. {sch_num}, para {num}"
            pieces.extend(
                _split_provision(
                    p1,
                    ref,
                    lambda sub, ref=ref: f"{ref}({sub})",
                    common,
                    _heading_for(p1),
                    sub_provision_links,
                )
            )

    return _dedupe_references(pieces)


# --------------------------------------------------------------------------- #
# GOV.UK Content API (HMRC notices)
# --------------------------------------------------------------------------- #

GOVUK_BASE = "https://www.gov.uk"
_PARA_RE = re.compile(r"^(\d+(?:\.\d+)+)\.?\s+(.*)$")
_SECTION_RE = re.compile(r"^(\d+)\.?\s+(.*)$")
_HEADINGS = {"h2", "h3", "h4", "h5", "h6"}


def _html_list_lines(list_el, depth: int) -> List[str]:
    """
    "- item" lines for a list, with nested lists indented under their item.
    (Each item's own text excludes its nested lists, so nothing is repeated.)
    """
    lines: List[str] = []
    for li in list_el:
        if not isinstance(li.tag, str) or li.tag != "li":
            continue
        own = [li.text or ""]
        nested = []
        for child in li:
            if child.tag in ("ul", "ol"):
                nested.append(child)
            else:
                own.append(child.text_content())
            own.append(child.tail or "")
        text = normalise("".join(own))
        if text:
            lines.append(f"{'  ' * depth}- {text}")
        for sub in nested:
            lines.extend(_html_list_lines(sub, depth + 1))
    return lines


def _html_block_text(el) -> List[str]:
    """Plain-text lines for one block-level HTML element."""
    tag = el.tag if isinstance(el.tag, str) else ""
    if tag in ("ul", "ol"):
        return _html_list_lines(el, depth=0)
    if tag == "table":
        rows = []
        for tr in el.iter("tr"):
            cells = [normalise(c.text_content()) for c in tr if c.tag in ("td", "th")]
            row = " | ".join(c for c in cells if c)
            if row:
                rows.append(row)
        return rows
    if tag == "div":
        out = []
        for c in el:
            out.extend(_html_block_text(c))
        if not out:
            t = normalise(el.text_content())
            if t:
                out.append(t)
        return out
    if tag in _HEADINGS:
        t = normalise(el.text_content())
        return [t] if t else []
    t = normalise(el.text_content())
    return [t] if t else []


def notice_doc_key(notice_number: str) -> str:
    """ "700/1" -> "vat-notice-700-1"; "700/1 supplement" -> "vat-notice-700-1-supplement" """
    return "vat-notice-" + re.sub(r"[/\s]+", "-", notice_number.strip().lower())


def parse_govuk_notice(content: dict, notice_number: str) -> List[LawPiece]:
    """
    Split a GOV.UK Content API item into numbered paragraphs.

    - "2.1 Heading" (any heading level) starts a new piece: "VAT Notice 700, para 2.1".
    - "2. Section" headings start a section; text directly under one, before its
      first numbered paragraph, becomes "VAT Notice 700, section 2".
    - Un-numbered h3-h6 headings ("Example 1") stay inside the current paragraph.
    - Un-numbered h2 headings ("Your rights and obligations", "Putting things
      right") are standard HMRC boilerplate shared by every notice, and are left out.
    """
    body = content.get("details", {}).get("body") or ""
    base_path = content["base_path"]
    title = normalise(content.get("title", ""))
    last_updated = content.get("public_updated_at")
    cite = f"VAT Notice {notice_number}"
    doc_key = notice_doc_key(notice_number)

    if not body.strip():
        return []

    tree = lxml_html.fragment_fromstring(body, create_parent="div")
    container = tree
    # GOV.UK wraps the body in <div class="govspeak">
    if (
        len(tree) == 1
        and tree[0].tag == "div"
        and "govspeak" in (tree[0].get("class") or "")
    ):
        container = tree[0]

    pieces: List[LawPiece] = []
    current: Optional[dict] = None
    section_title = ""
    # Titles of numbered paragraphs seen so far, so "4.6.1 Introduction" can be
    # headed "... — Place of supply — Introduction" (its parent 4.6 often has
    # no text of its own and so no piece).
    para_titles: dict = {}

    def flush():
        nonlocal current
        if current and current["lines"]:
            heading = current["heading"]
            pieces.extend(
                _expand_parts(
                    LawPiece(
                        source=SOURCE_GOVUK,
                        doc_key=doc_key,
                        title=title,
                        reference=current["reference"],
                        url=(
                            f"{GOVUK_BASE}{base_path}#{current['anchor']}"
                            if current["anchor"]
                            else f"{GOVUK_BASE}{base_path}"
                        ),
                        last_updated=last_updated,
                        text="\n".join(current["lines"]),
                        heading=heading,
                    )
                )
            )
        current = None

    for el in container:
        tag = el.tag if isinstance(el.tag, str) else ""
        if tag in _HEADINGS:
            text = normalise(el.text_content())
            anchor = el.get("id") or ""
            para = _PARA_RE.match(text)
            section = _SECTION_RE.match(text) if not para else None
            if para:
                flush()
                num, heading = para.group(1), para.group(2).strip()
                para_titles[num] = heading
                chain = [section_title] if section_title else []
                parts = num.split(".")
                for depth in range(2, len(parts)):  # ancestors below section level
                    ancestor = para_titles.get(".".join(parts[:depth]))
                    if ancestor:
                        chain.append(ancestor)
                current = {
                    "reference": f"{cite}, para {num}",
                    "anchor": anchor,
                    "heading": " — ".join(chain + [heading]),
                    "lines": [],
                }
            elif section and tag == "h2":
                flush()
                num, heading = section.group(1), section.group(2).strip()
                section_title = heading
                current = {
                    "reference": f"{cite}, section {num}",
                    "anchor": anchor,
                    "heading": heading,
                    "lines": [],
                }
            elif tag == "h2":
                flush()
                section_title = ""
                current = None  # boilerplate or preamble: dropped
            elif current is not None:
                current["lines"].append(text)
            continue
        if current is not None:
            current["lines"].extend(_html_block_text(el))

    flush()
    return _dedupe_references(pieces)


# --------------------------------------------------------------------------- #
# GOV.UK Content API (HMRC internal manuals)
# --------------------------------------------------------------------------- #

_WITHHELD_RE = re.compile(
    r"^\(?\s*this content has been withheld because of exemptions in the "
    r"freedom of information act 2000\s*\)?\.?$",
    re.I,
)
WITHHELD_NOTE = (
    "[Some content withheld by HMRC under the Freedom of Information Act 2000]"
)
# Stub left when HMRC archives a page ("This page has been archived.",
# "Page archived. Guidance replaced with VIT45410"). Only short pages that
# open this way are skipped; longer pages that merely mention archiving stay.
_ARCHIVED_STUB_RE = re.compile(r"^(this )?page (has been )?archived\b", re.I)
_ARCHIVED_STUB_MAX_CHARS = 400
# HMRC's standard GDPR page at the top of every manual: identical boilerplate.
_SKIPPED_MANUAL_PAGE_TITLES = {"data protection"}
# Older manual pages put a "Top of page" link after every section.
_TOP_OF_PAGE_RE = re.compile(r"^(back to )?top( of page)?\.?$", re.I)


def manual_doc_key(manual_code: str) -> str:
    """ "VIT" -> "hmrc-manual-vit" """
    return "hmrc-manual-" + manual_code.lower()


def _collapse_withheld(lines: List[str]) -> List[str]:
    out: List[str] = []
    for line in lines:
        # Withheld markers also appear as list items ("- (This content ...)").
        if _WITHHELD_RE.match(line.strip().lstrip("-").strip()):
            if not out or out[-1] != WITHHELD_NOTE:
                out.append(WITHHELD_NOTE)
        else:
            out.append(line)
    return out


def parse_manual_page(
    content: dict, manual_cite: str, manual_code: str, manual_title: str
) -> List[LawPiece]:
    """
    One HMRC internal manual page (Content API "hmrc_manual_section") -> pieces.

    Cited as "<manual_cite>, <section id>", e.g. "HMRC VAT Input Tax manual,
    VIT13200", linked to the page itself. Long pages are split into parts with
    the same reference. Contents pages with no text of their own, the standard
    "Data Protection" page, archived-page stubs and fully withheld pages
    produce no piece.
    """
    details = content.get("details", {})
    section_id = (details.get("section_id") or "").strip()
    body = details.get("body") or ""
    page_title = normalise(content.get("title", ""))
    if not section_id or not body.strip():
        return []
    if page_title.lower() in _SKIPPED_MANUAL_PAGE_TITLES:
        return []

    tree = lxml_html.fragment_fromstring(body, create_parent="div")
    # Drop "Top of page" back-links (keeping the text that follows them).
    for a in list(tree.iter("a")):
        if (a.get("href") or "").lower() in ("#top", "#top-of-page"):
            a.drop_tree()
    container = tree
    if (
        len(tree) == 1
        and tree[0].tag == "div"
        and "govspeak" in (tree[0].get("class") or "")
    ):
        container = tree[0]
    lines: List[str] = []
    if container.text and container.text.strip():
        lines.append(normalise(container.text))
    for el in container:
        lines.extend(_html_block_text(el))
        if el.tail and el.tail.strip():
            lines.append(normalise(el.tail))
    lines = _collapse_withheld(
        [
            line
            for line in lines
            if line.strip() and not _TOP_OF_PAGE_RE.match(line.strip())
        ]
    )
    if not lines or all(line == WITHHELD_NOTE for line in lines):
        return []
    text = "\n".join(lines)
    if len(text) <= _ARCHIVED_STUB_MAX_CHARS and _ARCHIVED_STUB_RE.match(text):
        return []

    return _dedupe_references(
        _expand_parts(
            LawPiece(
                source=SOURCE_GOVUK,
                doc_key=manual_doc_key(manual_code),
                title=manual_title,
                reference=f"{manual_cite}, {section_id.upper()}",
                url=f"{GOVUK_BASE}{content['base_path']}",
                last_updated=content.get("public_updated_at"),
                text="\n".join(lines),
                heading=page_title,
            )
        )
    )
