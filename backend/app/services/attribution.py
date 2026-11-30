"""
Attribution: which authority each source is, and a post-check that flags
sentences whose wording attributes a statement to the wrong authority.

Pure logic (no database, network or settings), unit tested directly.

  source_kind         - legislation / hmrc_guidance / case_law / user_document
  reported_cases      - court and tribunal decisions an HMRC guidance text
                        describes (so the model knows the decision is the
                        tribunal's, not HMRC's)
  attribution_flags   - after generation: sentences to check, each with the
                        reason. Flag for review only: nothing is rewritten.

The check reads common phrasings ("the Act provides", "HMRC's guidance says",
"the tribunal held", "HMRC confirmed in tribunal proceedings"); a sentence
worded some other way, or without a citation, is not checked.
"""

import re
from typing import Dict, List, Optional, Tuple

KIND_LEGISLATION = "legislation"
KIND_GUIDANCE = "hmrc_guidance"
KIND_CASE_LAW = "case_law"
KIND_DOCUMENT = "user_document"

LEGISLATION_PUBLISHER = "legislation.gov.uk"
GUIDANCE_PUBLISHER = "gov.uk"
# Reserved for a future case-law source in the law library.
CASE_LAW_PUBLISHERS = ("caselaw.nationalarchives.gov.uk", "bailii.org")


def source_kind(source: Optional[str], publisher: Optional[str]) -> str:
    """The authority a source is: from its source ("law" / "documents") and publisher."""
    if source != "law":
        return KIND_DOCUMENT
    if publisher == LEGISLATION_PUBLISHER:
        return KIND_LEGISLATION
    if publisher in CASE_LAW_PUBLISHERS:
        return KIND_CASE_LAW
    return KIND_GUIDANCE


# --------------------------------------------------------------------------- #
# Cases described in guidance
# --------------------------------------------------------------------------- #

_NAME = r"[A-Z][\w&'’.()-]*(?:\s+(?:[A-Z][\w&'’.()-]*|of|and|&|the|de|t/a)){0,6}"
_CROWN = (
    r"(?:HMRC|HM Revenue(?: and| &) Customs|Revenue and Customs|"
    r"(?:The\s+)?Commissioners(?: of Customs and Excise| for HM Revenue and Customs)?|"
    r"Customs and Excise(?: Commissioners)?|C&E|CCE|HMCE)"
)
CASE_NAME_RE = re.compile(
    rf"\b(?:{_NAME}\s+v\.?\s+{_CROWN}|{_CROWN}\s+v\.?\s+{_NAME})"
)
NEUTRAL_CITATION_RE = re.compile(
    r"\[(?:19|20)\d{2}\]\s+(?:UKFTT|UKUT|UKSC|UKHL|UKPC|EWCA Civ|EWHC|CSIH|CSOH|NICA|"
    r"STC|SFTD|BVC|TC)\b"
)
DECISION_NUMBER_RE = re.compile(r"\b(?:TC\s?0?\d{4,5}|VTD\s?\d{3,5}|(?:LON|MAN|EDN|BEL)/\d{2}/\d+)\b")

COURT = (
    r"(?:First-tier Tribunal|Upper Tribunal|VAT Tribunal|[Tt]ribunal|FTT|"
    r"Court of Appeal|Court of Session|Court of Justice|Supreme Court|House of Lords|"
    r"High Court|CJEU|ECJ|[Cc]ourts?|[Jj]udges?|[Jj]udgment)"
)
DECISION_VERB = (
    r"(?:held|holds|found|finds|decided|decides|ruled|rules|concluded|determined|"
    r"agreed|accepted|rejected|dismissed|allowed|confirmed)"
)
COURT_DECISION_RE = re.compile(rf"\b{COURT}\b[^.;]{{0,80}}?\b{DECISION_VERB}\b")


# Sentence words caught at the front of a case name: "In Jaffa Ltd v HMRC".
_LEADING_WORDS_RE = re.compile(
    r"^(?:(?:In|See|Following|Applying|Per|And|Also|Under|The|As|Cf|Case|In the case of)\s+)+"
)


def reported_cases(text: str) -> List[str]:
    """
    Court or tribunal decisions the text describes: case names where it gives
    them, else "a court or tribunal decision". Empty if it describes none.
    """
    text = text or ""
    names: List[str] = []
    for m in CASE_NAME_RE.finditer(text):
        name = _LEADING_WORDS_RE.sub("", " ".join(m.group(0).split()))
        if name and name not in names:
            names.append(name)
    if names:
        return names[:5]
    if (
        NEUTRAL_CITATION_RE.search(text)
        or DECISION_NUMBER_RE.search(text)
        or COURT_DECISION_RE.search(text)
    ):
        return ["a court or tribunal decision"]
    return []


# --------------------------------------------------------------------------- #
# Sentences and their citations
# --------------------------------------------------------------------------- #

# Words whose trailing full stop does not end a sentence ("s. 30", "Sch. 8").
_ABBREVIATIONS = {
    "s", "ss", "sch", "schs", "para", "paras", "art", "arts", "reg", "regs",
    "no", "nos", "v", "e.g", "i.e", "eg", "ie", "ltd", "co", "mr", "mrs", "ms",
    "dr", "st", "cf", "p", "pp", "vol", "ch", "pt", "c", "approx", "inc",
}
_BOUNDARY = re.compile(
    r"([.!?])([\"'”’)]*)((?:\s*\[\s*[LD]\d+(?:\s*[,;]\s*[LD]\d+)*\s*\])*)(\s+)(?=[A-Z0-9\"“'‘(])"
)
_CITE_GROUP = re.compile(r"\[\s*([LD]\d+(?:\s*[,;]\s*[LD]\d+)*)\s*\]")


def split_sentences(text: str) -> List[Tuple[int, str]]:
    """(paragraph number, sentence) pairs; citations after a full stop stay with their sentence."""
    out: List[Tuple[int, str]] = []
    para = 0
    for line in (text or "").split("\n"):
        if not line.strip():
            para += 1
            continue
        start = 0
        for m in _BOUNDARY.finditer(line):
            before = re.search(r"([A-Za-z.]+)$", line[start : m.start()])
            if m.group(1) == "." and before and before.group(1).lower().rstrip(".") in _ABBREVIATIONS:
                continue
            sentence = line[start : m.end(3)].strip()
            if sentence:
                out.append((para, sentence))
            start = m.end()
        rest = line[start:].strip()
        if rest:
            out.append((para, rest))
        # A list item or heading is its own paragraph for context purposes.
        para += 1
    return out


def cited_ids(sentence: str) -> List[str]:
    ids: List[str] = []
    for m in _CITE_GROUP.finditer(sentence):
        for i in re.split(r"\s*[,;]\s*", m.group(1)):
            if i not in ids:
                ids.append(i)
    return ids


# --------------------------------------------------------------------------- #
# Wording patterns
# --------------------------------------------------------------------------- #

_LEG_VERB = (
    r"(?:provides?|states?|says|requires?|sets out|specif(?:y|ies)|defines?|imposes?|"
    r"prescribes?|makes? clear|excludes?|allows?|permits?|stipulates?)"
)
LEGISLATION_CLAIM_RE = re.compile(
    rf"\b[Tt]he\s+(?:Act|Regulations?|Order|legislation|statute|statutory instrument)\b[^.;]{{0,40}}?\b{_LEG_VERB}\b"
    rf"|\b[Uu]nder\s+(?:the\s+)?(?:VAT Act|Value Added Tax Act|Finance Act|VAT Regulations|"
    rf"Value Added Tax Regulations|VAT \([^)]*\) Order|Value Added Tax \([^)]*\) Order|legislation)\b"
    rf"|\b(?:VAT Act 1994|Value Added Tax Act 1994|Finance Act \d{{4}}|VAT Regulations 1995|"
    rf"Order 1992)\b[^.;]{{0,40}}?\b{_LEG_VERB}\b"
    rf"|\b(?:[Tt]he law|[Ll]egislation)\s+(?:provides|states|says|requires)\b"
)
GUIDANCE_CLAIM_RE = re.compile(
    r"\bHMRC(?:'s|’s)?\s+(?:published\s+|internal\s+)?(?:guidance|manuals?|notices?|view|position)\b"
    r"|\bHMRC\s+(?:says|states|explains|considers|accepts|takes the view|treats|regards|"
    r"advises|sets out|notes|expects)\b"
    r"|\b(?:VAT\s+)?Notice\s+\d+"
    r"|\b[A-Z][\w/&-]*\s+manual\b"
    r"|\b(?:[Tt]he|[Tt]his|[Tt]hat)\s+(?:same\s+)?(?:guidance|manual)\b"
)
_SAY = (
    r"(?:says|said|states|stated|explains|provides|confirms|sets out|treats|notes|describes|"
    r"reports|advises|indicates|considers|requires|accepts|takes the view|regards|expects)"
)
# A statement attributed to HMRC guidance ("HMRC's guidance says ..."), as
# opposed to a sentence that only mentions the guidance ("this rests on the
# HMRC guidance"). Only these are checked against the cited source.
GUIDANCE_STATEMENT_RE = re.compile(
    rf"\bHMRC(?:'s|’s)?\s+(?:\w+\s+){{0,2}}(?:guidance|manuals?|notices?)\s+{_SAY}\b"
    rf"|\b[Aa]ccording to HMRC\b"
    rf"|\bHMRC\s+{_SAY}\b"
    rf"|\b(?:VAT\s+)?Notice\s+[\d/]+[^.;]{{0,30}}?\b{_SAY}\b"
    rf"|\b[A-Z][\w/&-]*\s+manual\b[^.;]{{0,30}}?\b{_SAY}\b"
)
DOCUMENT_CLAIM_RE = re.compile(
    r"\b(?:your|the uploaded|the user's|this|the)\s+(?:\w+\s+)?(?:document|guide|policy|contract|agreement|"
    r"file|report|letter|memo|terms|lease|invoice|extract)s?\b|\.pdf\b|\.docx?\b|\buploaded\b",
    re.I,
)
# HMRC as the one who decides a case: "HMRC confirmed in tribunal
# proceedings", "HMRC held". Not "HMRC's guidance ...".
HMRC_DECIDES_RE = re.compile(
    r"\bHMRC\b(?!(?:'s|’s)\s)[^.;]{0,50}?\b(held|ruled|adjudicated|decided|determined|confirmed|found|won)\b"
)
ALWAYS_COURT_VERBS = {"held", "ruled", "adjudicated"}
COURT_WORD_RE = re.compile(rf"\b{COURT}\b|\bproceedings\b|\bappeal\b|\blitigation\b|\bcase\b")
CASE_MENTION_RE = re.compile(rf"{COURT_DECISION_RE.pattern}|{CASE_NAME_RE.pattern}")


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #

REASONS = {
    "legislation_not_cited": "Attributed to legislation, but the cited source is not legislation.",
    "guidance_not_cited": "Attributed to HMRC guidance, but the cited source is not HMRC guidance.",
    "decision_attributed_to_hmrc": "Attributes a court or tribunal decision to HMRC.",
    "case_without_source": "Describes a court or tribunal decision, but no cited source reports one.",
    "case_not_attributed_to_guidance": (
        "Describes a case reported in HMRC's guidance without saying the guidance reports it."
    ),
}


# Stored citations keep this much of the source text (CITATION_TEXT_CHARS).
STORED_TEXT_CHARS = 500
UNKNOWN = None


def _kinds(citations: List[dict]) -> Dict[str, dict]:
    """
    id -> {"kind", "reports_case"}. Older stored citations have neither: the
    kind comes from the publisher, and reports_case from the stored text. That
    text is cut at 500 characters, so when it names no case but may have been
    cut, whether the source reports a case is unknown (UNKNOWN): not checked.
    """
    out = {}
    for c in citations or []:
        cid = c.get("id")
        if not cid:
            continue
        kind = c.get("kind") or source_kind(c.get("source"), c.get("publisher"))
        cases = c.get("reports_case")
        if cases is None and kind == KIND_GUIDANCE:
            text = c.get("text") or ""
            found = reported_cases(text)
            cases = found if found or len(text) < STORED_TEXT_CHARS else UNKNOWN
        out[cid] = {"kind": kind, "reports_case": UNKNOWN if cases is UNKNOWN else bool(cases)}
    return out


def attribution_flags(answer: str, citations: List[dict]) -> List[dict]:
    """
    Sentences whose wording attributes a statement to a different authority
    than the source it cites. Each flag: {"sentence", "reason", "message",
    "cited"}. Sentences without a citation are not checked.
    """
    kinds = _kinds(citations)
    if not kinds:
        return []
    flags: List[dict] = []
    sentences = split_sentences(answer)
    for i, (para, s) in enumerate(sentences):
        ids = [x for x in cited_ids(s) if x in kinds]
        if not ids:
            continue
        cited_kinds = {kinds[x]["kind"] for x in ids}
        reports_case = any(kinds[x]["reports_case"] for x in ids)
        case_unknown = any(kinds[x]["reports_case"] is UNKNOWN for x in ids)
        # A user's upload can itself be legislation or HMRC guidance (e.g. a
        # saved copy of VAT Notice 700): what it is can't be checked, so
        # sentences citing one are not checked against legislation/guidance.
        cites_document = KIND_DOCUMENT in cited_kinds
        guidance_said = bool(GUIDANCE_CLAIM_RE.search(s))
        document_said = bool(DOCUMENT_CLAIM_RE.search(s)) and KIND_DOCUMENT in cited_kinds
        reasons: List[str] = []

        # 1. HMRC as the decider of a case. "HMRC" inside a case name
        # ("Jaffa Ltd v HMRC held") is the party, not the decider.
        masked = CASE_NAME_RE.sub(lambda m: "the case" + " " * (len(m.group(0)) - 8), s)
        for m in HMRC_DECIDES_RE.finditer(masked):
            verb = m.group(1)
            if COURT_DECISION_RE.search(masked[: m.start()]):
                continue  # "the tribunal held that HMRC had correctly decided ..."
            if verb in ALWAYS_COURT_VERBS or COURT_WORD_RE.search(masked) or CASE_NAME_RE.search(s):
                reasons.append("decision_attributed_to_hmrc")
                break

        # 2. "The Act provides ..." citing no legislation.
        if (
            LEGISLATION_CLAIM_RE.search(s)
            and KIND_LEGISLATION not in cited_kinds
            and not (guidance_said and KIND_GUIDANCE in cited_kinds)
            and not cites_document
        ):
            reasons.append("legislation_not_cited")

        # 3. "HMRC's guidance says ..." citing no guidance.
        if (
            GUIDANCE_STATEMENT_RE.search(s)
            and KIND_GUIDANCE not in cited_kinds
            and not cites_document
            and "decision_attributed_to_hmrc" not in reasons
        ):
            reasons.append("guidance_not_cited")

        # 4. A court or tribunal decision.
        if CASE_MENTION_RE.search(s) and "decision_attributed_to_hmrc" not in reasons:
            if KIND_CASE_LAW in cited_kinds or cites_document:
                pass  # case law itself, or the user's own document (not checked)
            elif case_unknown and not reports_case:
                pass  # older citation whose stored text may be cut short
            elif not reports_case:
                reasons.append("case_without_source")
            else:
                prev = sentences[i - 1][1] if i > 0 and sentences[i - 1][0] == para else ""
                if not guidance_said and not GUIDANCE_CLAIM_RE.search(prev):
                    reasons.append("case_not_attributed_to_guidance")

        for r in reasons:
            flags.append({"sentence": s, "reason": r, "message": REASONS[r], "cited": ids})
    return flags
