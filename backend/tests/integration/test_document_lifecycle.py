"""
Archive, restore and delete of user documents, against the local Postgres.

Each test runs inside one transaction that is rolled back at the end (the
lifecycle's own commits become savepoints), so nothing is left behind. Qdrant
and file storage are replaced by an in-memory fake. Skipped when the database
is not reachable.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.database import engine
from app.models.audit import AuditLog
from app.models.conversation import Conversation, ConversationTurn, Query
from app.models.document import Document
from app.models.organisation import User
from app.models.output import Output
from app.models.processing import Chunk
from app.services import document_lifecycle as lc


@pytest.fixture
def db():
    try:
        connection = engine.connect()
    except Exception as e:  # pragma: no cover - no local database
        pytest.skip(f"database not reachable: {e}")
    trans = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        trans.rollback()
        connection.close()


class FakeStore:
    """Qdrant vectors and stored files, in memory."""

    def __init__(self, vectors=None, files=None, fail_vectors=False, fail_files=False):
        self.vectors = dict(vectors or {})  # document_id -> count
        self.files = set(files or ())
        self.fail_vectors = fail_vectors
        self.fail_files = fail_files

    def count(self, doc_id):
        if self.fail_vectors:
            raise ConnectionError("qdrant down")
        return self.vectors.get(doc_id, 0)

    def delete(self, doc_id):
        if self.fail_vectors:
            raise ConnectionError("qdrant down")
        self.vectors.pop(doc_id, None)

    def delete_file(self, key):
        if self.fail_files:
            raise PermissionError("403 Forbidden")
        self.files.discard(key)

    def store(self):
        return lc.ContentStore(self.count, self.delete, self.delete_file)


def make_user(db):
    user = User(auth0_id=f"test|{uuid.uuid4()}")
    db.add(user)
    db.flush()
    return user


def make_document(db, user, name="contract.pdf", status="ready", chunks=2):
    doc = Document(
        user_id=user.id,
        filename=name,
        original_filename=name,
        file_type="application/pdf",
        file_size_bytes=1000,
        s3_key=f"k/{uuid.uuid4()}/{name}",
        status=status,
    )
    db.add(doc)
    db.flush()
    for i in range(chunks):
        db.add(
            Chunk(
                document_id=doc.id,
                user_id=user.id,
                content=f"secret clause {i} of {name}",
                chunk_index=i,
                page_number=1,
            )
        )
    db.flush()
    return doc


def citation(doc, page=1):
    return {
        "id": "D1",
        "source": "documents",
        "filename": doc.filename,
        "page_number": page,
        "chunk_index": 0,
        "document_id": str(doc.id),
        "text": f"secret clause 0 of {doc.filename}",
    }


def make_answer(db, user, *docs):
    """One past answer citing the given documents, stored in all three places."""
    conv = Conversation(user_id=user.id)
    db.add(conv)
    db.flush()
    cits = [citation(d) for d in docs]
    q = Query(conversation_id=conv.id, user_id=user.id, question="q?", citations=cits)
    db.add(q)
    db.flush()
    turn = ConversationTurn(
        conversation_id=conv.id,
        query_id=q.id,
        role="assistant",
        content="Answer [D1].",
        turn_index=1,
        citations=cits,
    )
    out = Output(
        user_id=user.id,
        conversation_id=conv.id,
        output_type="memo",
        format="md",
        output_metadata={"citations": cits, "output_type_label": "Memo"},
    )
    db.add_all([turn, out])
    db.flush()
    return q, turn, out


def stored_citations(db, q, turn, out):
    db.expire_all()
    return (
        db.get(Query, q.id).citations,
        db.get(ConversationTurn, turn.id).citations,
        db.get(Output, out.id).output_metadata["citations"],
    )


def audit_entries(db, doc):
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_id == doc.id)
        .order_by(AuditLog.sequence_number)
        .all()
    )


def chunk_count(db, doc):
    return db.execute(
        text("SELECT count(*) FROM chunks WHERE document_id = :d"), {"d": doc.id}
    ).scalar()


# --------------------------------------------------------------------------- #
# Delete
# --------------------------------------------------------------------------- #


def test_delete_removes_content_and_keeps_metadata_and_audit(db):
    user = make_user(db)
    doc = make_document(db, user)
    other = make_document(db, user, "other.pdf")
    q, turn, out = make_answer(db, user, doc, other)
    fake = FakeStore(vectors={str(doc.id): 5, str(other.id): 3}, files={doc.s3_key})
    actor = lc.Actor(user.id, ip_address="127.0.0.1", user_agent="pytest")

    result = lc.delete_document(db, doc, actor, fake.store())

    # content gone: vectors, chunk text, stored file
    assert str(doc.id) not in fake.vectors and fake.vectors[str(other.id)] == 3
    assert chunk_count(db, doc) == 0 and chunk_count(db, other) == 2
    assert doc.s3_key not in fake.files
    assert (result.vectors_removed, result.chunk_rows_removed) == (5, 2)
    assert result.citation_rows_marked == 3 and result.file_removed

    # metadata row kept, marked deleted
    db.expire_all()
    kept = db.get(Document, doc.id)
    assert kept.filename == "contract.pdf" and kept.user_id == user.id
    assert kept.state == "deleted" and not kept.is_active
    assert kept.deleted_by == user.id and kept.file_deleted_at is not None

    # past answers: label kept, excerpt gone, marked deleted; other doc untouched
    for cits in stored_citations(db, q, turn, out):
        deleted, untouched = cits
        assert deleted["filename"] == "contract.pdf" and deleted["page_number"] == 1
        assert deleted["document_deleted"] is True and "text" not in deleted
        assert untouched == citation(other)
    assert db.get(ConversationTurn, turn.id).content == "Answer [D1]."

    # audit: who, when, what
    (entry,) = audit_entries(db, doc)
    assert entry.action == "document.deleted" and entry.user_id == user.id
    assert entry.resource_type == "document" and entry.occurred_at is not None
    assert str(entry.ip_address) == "127.0.0.1" and entry.user_agent == "pytest"
    meta = entry.log_metadata
    assert meta["filename"] == "contract.pdf" and meta["vectors_removed"] == 5
    assert meta["file_removed"] is True and meta["previous_state"] == "active"


def test_delete_when_storage_is_unavailable_leaves_file_pending(db):
    user = make_user(db)
    doc = make_document(db, user)
    fake = FakeStore(vectors={str(doc.id): 2}, files={doc.s3_key}, fail_files=True)

    result = lc.delete_document(db, doc, lc.Actor(user.id), fake.store())

    assert not result.file_removed and "403" in result.file_error
    assert doc.state == "deleted" and doc.file_deleted_at is None
    assert str(doc.id) not in fake.vectors and chunk_count(db, doc) == 0
    assert audit_entries(db, doc)[0].log_metadata["file_removed"] is False

    # storage back: the retry removes the file and records it
    fake.fail_files = False
    retry = lc.retry_file_removal(db, doc, lc.Actor(None), fake.store())
    assert retry.file_removed and doc.file_deleted_at is not None
    assert doc.s3_key not in fake.files
    assert [e.action for e in audit_entries(db, doc)] == [
        "document.deleted",
        "document.file_removed",
    ]


def test_delete_changes_nothing_when_vectors_cannot_be_removed(db):
    user = make_user(db)
    doc = make_document(db, user)
    q, turn, out = make_answer(db, user, doc)
    fake = FakeStore(vectors={str(doc.id): 2}, fail_vectors=True)

    with pytest.raises(lc.LifecycleError) as e:
        lc.delete_document(db, doc, lc.Actor(user.id), fake.store())

    assert e.value.status_code == 503
    db.flush()  # anything it changed would be written now
    db.expire_all()
    assert db.get(Document, doc.id).state == "active"
    assert chunk_count(db, doc) == 2
    assert all("text" in c[0] for c in stored_citations(db, q, turn, out))
    assert audit_entries(db, doc) == []


def test_deleting_twice_is_not_found(db):
    user = make_user(db)
    doc = make_document(db, user)
    lc.delete_document(db, doc, lc.Actor(user.id), FakeStore().store())
    with pytest.raises(lc.LifecycleError) as e:
        lc.delete_document(db, doc, lc.Actor(user.id), FakeStore().store())
    assert e.value.status_code == 404


# --------------------------------------------------------------------------- #
# Archive and restore
# --------------------------------------------------------------------------- #


def test_archive_keeps_content_and_restore_brings_it_back(db):
    user = make_user(db)
    doc = make_document(db, user)
    q, turn, out = make_answer(db, user, doc)

    lc.archive_document(db, doc, lc.Actor(user.id))
    assert doc.state == "archived" and not doc.is_active
    assert doc.archived_by == user.id
    assert chunk_count(db, doc) == 2  # content kept
    assert all("text" in c[0] for c in stored_citations(db, q, turn, out))
    assert lc.unusable_document_ids(db, user.id) == [str(doc.id)]

    lc.restore_document(db, doc, lc.Actor(user.id))
    assert doc.state == "active" and doc.is_active and doc.archived_at is None
    assert lc.unusable_document_ids(db, user.id) == []
    assert [e.action for e in audit_entries(db, doc)] == [
        "document.archived",
        "document.restored",
    ]


@pytest.mark.parametrize("status", ["pending", "processing"])
def test_cannot_archive_while_processing(db, status):
    user = make_user(db)
    doc = make_document(db, user, status=status)
    with pytest.raises(lc.LifecycleError) as e:
        lc.archive_document(db, doc, lc.Actor(user.id))
    assert e.value.status_code == 409 and doc.state == "active"


def test_archive_and_restore_reject_wrong_state(db):
    user = make_user(db)
    doc = make_document(db, user)
    with pytest.raises(lc.LifecycleError):
        lc.restore_document(db, doc, lc.Actor(user.id))  # not archived
    lc.archive_document(db, doc, lc.Actor(user.id))
    with pytest.raises(lc.LifecycleError):
        lc.archive_document(db, doc, lc.Actor(user.id))  # already archived


def test_archived_document_can_be_deleted(db):
    user = make_user(db)
    doc = make_document(db, user)
    lc.archive_document(db, doc, lc.Actor(user.id))
    fake = FakeStore(vectors={str(doc.id): 4})

    result = lc.delete_document(db, doc, lc.Actor(user.id), fake.store())

    assert result.previous_state == "archived" and result.vectors_removed == 4
    assert doc.state == "deleted" and fake.vectors == {}
    assert with_actions(db, doc) == ["document.archived", "document.deleted"]
    with pytest.raises(lc.LifecycleError):
        lc.restore_document(db, doc, lc.Actor(user.id))  # deleted is final


def with_actions(db, doc):
    return [e.action for e in audit_entries(db, doc)]


# --------------------------------------------------------------------------- #
# Excluded everywhere
# --------------------------------------------------------------------------- #


def test_old_style_deleted_document_counts_as_deleted(db):
    user = make_user(db)
    doc = make_document(db, user)
    doc.is_active = False  # what the old delete did
    db.flush()
    assert doc.state == "deleted"
    assert lc.unusable_document_ids(db, user.id) == [str(doc.id)]


def test_split_usable_keeps_only_active_documents_of_the_user(db):
    user, stranger = make_user(db), make_user(db)
    active = make_document(db, user, "a.pdf")
    archived = make_document(db, user, "b.pdf")
    deleted = make_document(db, user, "c.pdf")
    theirs = make_document(db, stranger, "d.pdf")
    lc.archive_document(db, archived, lc.Actor(user.id))
    lc.delete_document(db, deleted, lc.Actor(user.id), FakeStore().store())

    usable, unusable = lc.split_usable(
        db,
        user.id,
        [str(active.id), str(archived.id), str(deleted.id), str(theirs.id), "junk"],
    )
    assert usable == [str(active.id)]
    assert sorted(d.filename for d in unusable) == ["b.pdf", "c.pdf"]


def test_annotate_citations_labels_archived_and_deleted(db):
    user = make_user(db)
    active = make_document(db, user, "a.pdf")
    archived = make_document(db, user, "b.pdf")
    deleted = make_document(db, user, "c.pdf")
    lc.archive_document(db, archived, lc.Actor(user.id))
    lc.delete_document(db, deleted, lc.Actor(user.id), FakeStore().store())
    law = {"id": "L1", "source": "law", "reference": "VAT Act 1994, s.30"}
    cits = [citation(active), citation(archived), citation(deleted), law]

    lc.annotate_citations(db, [cits])

    assert "document_status" not in cits[0] and "text" in cits[0]
    assert cits[1]["document_status"] == "archived" and "text" in cits[1]
    assert cits[2]["document_status"] == "deleted" and "text" not in cits[2]
    assert cits[2]["filename"] == "c.pdf"
    assert cits[3] == law


def test_search_excludes_archived_and_deleted_documents(monkeypatch):
    """search_chunks always adds a must_not on the unusable document ids."""
    from app.services import qdrant_service

    seen = {}

    class FakeClient:
        async def search(self, **kwargs):
            seen.update(kwargs)
            return []

        async def close(self):
            pass

    monkeypatch.setattr(qdrant_service, "get_async_qdrant_client", FakeClient)
    monkeypatch.setattr(
        lc, "lookup_unusable_document_ids", lambda user_id, org_id=None: ["x", "y"]
    )
    asyncio.run(qdrant_service.search_chunks([0.1], "user-1", document_ids=["x", "z"]))

    (cond,) = seen["query_filter"].must_not
    assert cond.key == "document_id" and cond.match.any == ["x", "y"]
    assert [c.key for c in seen["query_filter"].must] == ["user_id", "document_id"]


# --------------------------------------------------------------------------- #
# Cleanup of documents deleted before content removal existed
# --------------------------------------------------------------------------- #


def test_cleanup_finds_old_deletions_and_dry_run_changes_nothing(db):
    from scripts import cleanup_deleted_documents as cleanup

    user = make_user(db)
    old = make_document(db, user, "old.pdf")
    old.is_active = False
    archived = make_document(db, user, "kept.pdf")
    lc.archive_document(db, archived, lc.Actor(user.id))
    make_answer(db, user, old)
    db.flush()
    fake = FakeStore(vectors={str(old.id): 7, str(archived.id): 2})

    items = [p for p in cleanup.find_pending(db) if p.user_id == str(user.id)]
    cleanup.measure(db, items, fake.store())

    (p,) = items  # the archived document is not a deletion
    assert (p.filename, p.kind) == ("old.pdf", "content")
    assert (p.vectors, p.chunk_rows, p.citation_rows) == (7, 2, 3)
    # measuring is read-only
    assert fake.vectors[str(old.id)] == 7 and chunk_count(db, old) == 2
    assert old.deleted_at is None and audit_entries(db, old) == []


def test_cleanup_apply_runs_the_real_delete_as_system(db):
    user = make_user(db)
    old = make_document(db, user, "old.pdf")
    old.is_active = False
    db.flush()
    fake = FakeStore(vectors={str(old.id): 7})

    lc.delete_document(
        db,
        old,
        lc.Actor(None),
        fake.store(),
        cleanup=True,
        removed_from_library_at="2026-11-07 21:36",
    )

    assert old.state == "deleted" and old.deleted_by is None
    (entry,) = audit_entries(db, old)
    assert entry.user_id is None and entry.log_metadata["cleanup"] is True
    assert entry.log_metadata["previous_state"] == "deleted"
    assert entry.log_metadata["removed_from_library_at"] == "2026-11-07 21:36"
