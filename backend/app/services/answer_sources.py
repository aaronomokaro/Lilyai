"""
Which sources a question is answered from: the official UK law library, the
user's own uploaded documents, or both.

Pure logic (no database or network), so it can be unit tested directly.

How the choice is made, in order:
  1. the choice sent with the question, if any;
  2. otherwise the choice saved on the conversation, so follow-ups keep it;
  3. otherwise "both" if the user has documents ready, "law" if not.
A user with no documents is never sent to an empty document search: any
choice that includes documents falls back to "law", with a note saying why.
"""

from dataclasses import dataclass
from typing import List, Optional

SOURCE_LAW = "law"
SOURCE_DOCUMENTS = "documents"
SOURCE_BOTH = "both"
VALID_SOURCES = (SOURCE_LAW, SOURCE_DOCUMENTS, SOURCE_BOTH)

# The names the selector shows, used in messages to the user.
SOURCE_LABELS = {
    SOURCE_LAW: "UK tax law",
    SOURCE_DOCUMENTS: "My documents",
    SOURCE_BOTH: "Both",
}

NO_DOCUMENTS_HINT = "Upload documents to search them too."
NO_DOCUMENTS_NOTE = (
    "You don't have any uploaded documents yet, so this was answered from "
    f"UK tax law only. {NO_DOCUMENTS_HINT}"
)

# The sentence the model is told to use when the sources don't answer the
# question (see claude_service.REFERENCED_SYSTEM_PROMPT). Kept here so the
# backend can recognise a decline and add the "try another source" hint.
DECLINE_SENTENCE = "I could not find an answer to this in the selected sources."
# Opens any passage where the sources give different figures or rules on the
# same point; fixed wording so the backend can detect it (has_conflict).
CONFLICT_SENTENCE = "The sources differ on this point."


@dataclass(frozen=True)
class SourceChoice:
    sources: str
    # Set when the choice was changed for the user (e.g. no documents yet).
    note: Optional[str] = None


def resolve_sources(
    requested: Optional[str], saved: Optional[str], has_documents: bool
) -> SourceChoice:
    choice = requested or saved or (SOURCE_BOTH if has_documents else SOURCE_LAW)
    if choice not in VALID_SOURCES:
        raise ValueError(
            f"Unknown source {choice!r}; expected one of {', '.join(VALID_SOURCES)}."
        )
    if choice != SOURCE_LAW and not has_documents:
        return SourceChoice(SOURCE_LAW, NO_DOCUMENTS_NOTE)
    return SourceChoice(choice)


def searches_law(sources: str) -> bool:
    return sources in (SOURCE_LAW, SOURCE_BOTH)


def searches_documents(sources: str) -> bool:
    return sources in (SOURCE_DOCUMENTS, SOURCE_BOTH)


def other_options(sources: str, has_documents: bool) -> List[str]:
    """The other selector options worth trying, as labels."""
    if not has_documents:
        return []
    return [SOURCE_LABELS[s] for s in VALID_SOURCES if s != sources]


def decline_hint(sources: str, has_documents: bool) -> str:
    """What to suggest when nothing relevant was found in the chosen sources."""
    options = other_options(sources, has_documents)
    if options:
        quoted = " or ".join(f"'{o}'" for o in options)
        return f"You could try asking again with {quoted} selected."
    if sources == SOURCE_LAW and not has_documents:
        return NO_DOCUMENTS_HINT
    return ""


def decline_message(sources: str, has_documents: bool) -> str:
    """The full answer when retrieval found nothing at all."""
    hint = decline_hint(sources, has_documents)
    return f"{DECLINE_SENTENCE} {hint}".strip()


def is_decline(answer: str) -> bool:
    return answer.strip().startswith(DECLINE_SENTENCE)


def has_conflict(answer: str) -> bool:
    """True if the answer reports that its sources disagree."""
    return CONFLICT_SENTENCE.lower() in " ".join((answer or "").split()).lower()
