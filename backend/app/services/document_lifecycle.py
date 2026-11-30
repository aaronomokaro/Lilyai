"""
Document lifecycle: archive, restore and delete, each recorded in the audit log.

  active   - usable everywhere.
  archived - hidden from search and every action; content (vectors, chunk text,
             stored file) kept, so it can be restored.
  deleted  - content removed: the vectors in Qdrant, the chunk text in
             Postgres, the stored file, and the source excerpts kept with past
             citations. The documents row (name, uploader, upload date) stays,
             so past answers keep their citation label and can show
             "document deleted".

documents.is_active means "usable" and is false for both archived and deleted
documents, so every existing is_active filter already leaves them out. Search
also excludes them at the Qdrant query itself (search_chunks), so no document
action can reach their content even if a caller passes their ids.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable, List, Optional, Set

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.audit import AuditLog
from app.models.document import Document

logger = logging.getLogger(__name__)

STATE_ACTIVE = "active"
STATE_ARCHIVED = "archived"
STATE_DELETED = "deleted"

ACTION_ARCHIVED = "document.archived"
ACTION_RESTORED = "document.restored"
ACTION_DELETED = "document.deleted"
ACTION_FILE_REMOVED = "document.file_removed"

# Still being read and indexed: archiving now would race the worker.
_PROCESSING = ("pending", "processing")

# Where past citations of user documents are stored: (table, JSONB column,
# path of the citations list inside it).
CITATION_STORES = (
    ("conversation_turns", "citations", None),
    ("queries", "citations", None),
    ("outputs", "output_metadata", "citations"),
)

# A stored citation of the document: the excerpt is dropped, the label kept.
_MARKED_LIST = """
    SELECT jsonb_agg(
        CASE WHEN e.c->>'document_id' = :doc_id
             THEN (e.c - 'text') || '{{"document_deleted": true}}'::jsonb
             ELSE e.c END
        ORDER BY e.ord)
    FROM jsonb_array_elements({list}) WITH ORDINALITY AS e(c, ord)
"""


class LifecycleError(Exception):
    """A request that the document's current state does not allow."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _now() -> datetime:
    # Stored like the other timestamps: naive UTC.
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --------------------------------------------------------------------------- #
# Audit
# --------------------------------------------------------------------------- #


@dataclass
class Actor:
    """Who did it, and from where. user_id None = the system (cleanup)."""

    user_id: Optional[uuid.UUID]
    organisation_id: Optional[uuid.UUID] = None
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None

    @classmethod
    def from_request(cls, user, request=None) -> "Actor":
        ip = ua = None
        if request is not None:
            ip = request.client.host if request.client else None
            ua = request.headers.get("user-agent")
        return cls(user.id, user.organisation_id, ip, ua)


def record_audit(
    db: Session, actor: Actor, action: str, document: Document, **metadata
) -> AuditLog:
    entry = AuditLog(
        organisation_id=actor.organisation_id or document.organisation_id,
        user_id=actor.user_id,
        action=action,
        resource_type="document",
        resource_id=document.id,
        ip_address=actor.ip_address,
        user_agent=actor.user_agent,
        log_metadata={"filename": document.filename, **metadata},
    )
    db.add(entry)
    return entry


# --------------------------------------------------------------------------- #
# Archive and restore
# --------------------------------------------------------------------------- #


def archive_document(db: Session, document: Document, actor: Actor) -> None:
    if document.state != STATE_ACTIVE:
        raise LifecycleError(409, f"This document is already {document.state}.")
    if document.status in _PROCESSING:
        raise LifecycleError(
            409, "This document is still being processed. Try again when it's ready."
        )
    document.archived_at = _now()
    document.archived_by = actor.user_id
    document.is_active = False
    record_audit(db, actor, ACTION_ARCHIVED, document)
    db.commit()


def restore_document(db: Session, document: Document, actor: Actor) -> None:
    if document.state != STATE_ARCHIVED:
        raise LifecycleError(409, "Only archived documents can be restored.")
    archived_at = document.archived_at
    document.archived_at = None
    document.archived_by = None
    document.is_active = True
    record_audit(
        db,
        actor,
        ACTION_RESTORED,
        document,
        archived_at=archived_at.isoformat() if archived_at else None,
    )
    db.commit()


# --------------------------------------------------------------------------- #
# Delete
# --------------------------------------------------------------------------- #


@dataclass
class DeleteResult:
    vectors_removed: int = 0
    chunk_rows_removed: int = 0
    citation_rows_marked: int = 0
    file_removed: bool = False
    file_error: Optional[str] = None
    previous_state: str = STATE_ACTIVE


@dataclass
class ContentStore:
    """
    Where a document's content lives outside Postgres. Swappable in tests.

    count_vectors / delete_vectors: Qdrant document_chunks, by document_id.
    delete_file: the stored upload (S3); raises if storage is unavailable.
    """

    count_vectors: Callable[[str], int]
    delete_vectors: Callable[[str], None]
    delete_file: Callable[[str], None]

    @classmethod
    def default(cls) -> "ContentStore":
        from app.services import qdrant_service, s3_service

        def delete_file(s3_key: str) -> None:
            s3_service.get_s3_client().delete_object(
                Bucket=s3_service.settings.AWS_S3_BUCKET, Key=s3_key
            )

        return cls(
            count_vectors=qdrant_service.count_document_vectors,
            delete_vectors=qdrant_service.delete_document_chunks,
            delete_file=delete_file,
        )


def mark_citations_deleted(db: Session, document_id: uuid.UUID) -> int:
    """
    In past answers, mark citations of this document as deleted and drop the
    source excerpt kept with them. The answer text and the citation label
    (filename, page) stay. Returns the number of answer rows changed.
    """
    changed = 0
    cites_doc = (
        "jsonb_build_array(jsonb_build_object('document_id', CAST(:doc_id AS text)))"
    )
    for table, column, key in CITATION_STORES:
        if key is None:
            sql = (
                f"UPDATE {table} t SET {column} = ("
                + _MARKED_LIST.format(list=f"t.{column}")
                + f") WHERE t.{column} @> {cites_doc}"
            )
        else:
            sql = (
                f"UPDATE {table} t SET {column} = jsonb_set(t.{column}, '{{{key}}}', ("
                + _MARKED_LIST.format(list=f"t.{column}->'{key}'")
                + f")) WHERE jsonb_typeof(t.{column}->'{key}') = 'array'"
                + f" AND t.{column}->'{key}' @> {cites_doc}"
            )
        result = db.execute(text(sql), {"doc_id": str(document_id)})
        changed += result.rowcount or 0
    return changed


def delete_document(
    db: Session,
    document: Document,
    actor: Actor,
    store: Optional[ContentStore] = None,
    **audit_metadata,
) -> DeleteResult:
    """
    Delete a document's content and keep its metadata row and an audit entry.

    Order matters: the vectors go first, and if Qdrant fails nothing else is
    changed, so the document is never marked deleted while still searchable.
    The stored file goes last and is allowed to fail (storage unavailable):
    file_deleted_at stays null and the cleanup script retries it.
    """
    store = store or ContentStore.default()
    previous = document.state
    if document.deleted_at is not None:
        raise LifecycleError(404, "Document not found.")

    doc_id = str(document.id)
    result = DeleteResult(previous_state=previous)

    # 1. Vectors: if this fails, raise with nothing changed.
    try:
        result.vectors_removed = store.count_vectors(doc_id)
        store.delete_vectors(doc_id)
    except Exception as e:
        logger.exception("Removing vectors for document %s failed", doc_id)
        raise LifecycleError(
            503, "The document could not be deleted right now. Please try again."
        ) from e

    # 2. Chunk text and citation excerpts in Postgres.
    result.chunk_rows_removed = (
        db.execute(
            text("DELETE FROM chunks WHERE document_id = :d"), {"d": document.id}
        ).rowcount
        or 0
    )
    result.citation_rows_marked = mark_citations_deleted(db, document.id)

    # 3. Metadata row: kept, marked deleted.
    document.deleted_at = _now()
    document.deleted_by = actor.user_id
    document.is_active = False

    # 4. Stored file: best effort.
    _remove_file(document, store, result)

    record_audit(
        db,
        actor,
        ACTION_DELETED,
        document,
        previous_state=previous,
        vectors_removed=result.vectors_removed,
        chunk_rows_removed=result.chunk_rows_removed,
        citation_rows_marked=result.citation_rows_marked,
        file_removed=result.file_removed,
        file_error=result.file_error,
        **audit_metadata,
    )
    db.commit()
    return result


def _remove_file(document: Document, store: ContentStore, result: DeleteResult):
    try:
        store.delete_file(document.s3_key)
        document.file_deleted_at = _now()
        result.file_removed = True
    except Exception as e:  # storage unavailable: retried by the cleanup script
        result.file_error = f"{type(e).__name__}: {e}"[:300]
        logger.warning("Stored file for document %s not removed: %s", document.id, e)


def retry_file_removal(
    db: Session, document: Document, actor: Actor, store: Optional[ContentStore] = None
) -> DeleteResult:
    """For a deleted document whose stored file could not be removed earlier."""
    store = store or ContentStore.default()
    result = DeleteResult(previous_state=STATE_DELETED)
    _remove_file(document, store, result)
    if result.file_removed:
        record_audit(db, actor, ACTION_FILE_REMOVED, document)
    db.commit()
    return result


# --------------------------------------------------------------------------- #
# Which documents may be used
# --------------------------------------------------------------------------- #


def unusable_document_ids(db: Session, user_id) -> List[str]:
    """Ids of the user's archived or deleted documents (excluded from search)."""
    rows = (
        db.query(Document.id)
        .filter(Document.user_id == user_id, Document.is_active == False)  # noqa: E712
        .all()
    )
    return [str(r[0]) for r in rows]


def lookup_unusable_document_ids(
    user_id: str, organisation_id: str = None
) -> List[str]:
    """
    unusable_document_ids in its own short session with the user's row-level
    security context, for code that has no request session (search).
    """
    from app.core.database import get_db_with_user

    gen = get_db_with_user(user_id=user_id, organisation_id=organisation_id)
    db = next(gen)
    try:
        return unusable_document_ids(db, uuid.UUID(str(user_id)))
    finally:
        gen.close()


def split_usable(
    db: Session, user_id, document_ids: Iterable[str]
) -> "tuple[List[str], List[Document]]":
    """
    Split requested document ids into the usable ones and the documents that
    are archived or deleted. Ids that don't exist or aren't the user's are
    dropped (they could never be searched anyway).
    """
    ids = []
    for d in document_ids or []:
        try:
            ids.append(uuid.UUID(str(d)))
        except ValueError:
            continue
    if not ids:
        return [], []
    docs = (
        db.query(Document)
        .filter(Document.id.in_(ids), Document.user_id == user_id)
        .all()
    )
    usable = [str(d.id) for d in docs if d.state == STATE_ACTIVE]
    unusable = [d for d in docs if d.state != STATE_ACTIVE]
    return usable, unusable


def document_states(db: Session, document_ids: Iterable[str]) -> dict:
    """{document_id: state} for the given ids that exist."""
    ids: Set[uuid.UUID] = set()
    for d in document_ids:
        try:
            ids.add(uuid.UUID(str(d)))
        except (TypeError, ValueError):
            continue
    if not ids:
        return {}
    docs = db.query(Document).filter(Document.id.in_(ids)).all()
    return {str(d.id): d.state for d in docs}


def annotate_citations(db: Session, citation_lists: List[List[dict]]) -> None:
    """
    Add document_status ("archived" / "deleted") to document citations whose
    document is no longer usable, in place, so the frontend shows the label
    without opening anything. Citations of active documents are untouched.
    """
    ids = {
        c.get("document_id")
        for cits in citation_lists
        for c in (cits or [])
        if isinstance(c, dict) and c.get("document_id")
    }
    states = document_states(db, ids)
    for cits in citation_lists:
        for c in cits or []:
            if not isinstance(c, dict):
                continue
            state = states.get(str(c.get("document_id")))
            if c.get("document_deleted"):
                state = STATE_DELETED
            if state in (STATE_ARCHIVED, STATE_DELETED):
                c["document_status"] = state
                if state == STATE_DELETED:
                    c.pop("text", None)
