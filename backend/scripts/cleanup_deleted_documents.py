"""
Finish deleting documents that were deleted before content removal existed.

Until now, deleting a document only set documents.is_active = false: its
vectors stayed in Qdrant, its chunk text in Postgres, its file in storage and
its excerpts in past citations. This script finds those documents (inactive,
not archived, no deleted_at) and runs the real delete on each, recording it in
the audit log as a cleanup of an earlier deletion. It also retries removing
stored files that could not be removed when a document was deleted
(deleted_at set, file_deleted_at null).

    python scripts/cleanup_deleted_documents.py            # dry run: report only
    python scripts/cleanup_deleted_documents.py --apply    # delete

The dry run changes nothing.
"""

import argparse
import os
import sys
from dataclasses import dataclass
from typing import List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.core.database import SessionLocal, get_db_with_user  # noqa: E402
from app.models.document import Document  # noqa: E402
from app.services import document_lifecycle as lifecycle  # noqa: E402


@dataclass
class Pending:
    document_id: str
    user_id: str
    organisation_id: str
    filename: str
    uploaded: str
    removed_from_library: str  # when it was deleted (best estimate for old ones)
    kind: str  # "content" (full delete still to do) or "file" (file only)
    vectors: int = 0
    chunk_rows: int = 0
    citation_rows: int = 0


def find_pending(db) -> List[Pending]:
    """Documents whose deletion is incomplete. Read only."""
    legacy = (
        db.query(Document)
        .filter(
            Document.is_active == False,  # noqa: E712
            Document.archived_at.is_(None),
            Document.deleted_at.is_(None),
        )
        .order_by(Document.updated_at)
        .all()
    )
    file_only = (
        db.query(Document)
        .filter(Document.deleted_at.isnot(None), Document.file_deleted_at.is_(None))
        .order_by(Document.deleted_at)
        .all()
    )
    out = []
    for kind, docs in (("content", legacy), ("file", file_only)):
        for d in docs:
            when = d.deleted_at if kind == "file" else d.updated_at
            out.append(
                Pending(
                    document_id=str(d.id),
                    user_id=str(d.user_id),
                    organisation_id=(
                        str(d.organisation_id) if d.organisation_id else None
                    ),
                    filename=d.filename,
                    uploaded=d.created_at.strftime("%Y-%m-%d %H:%M"),
                    removed_from_library=when.strftime("%Y-%m-%d %H:%M"),
                    kind=kind,
                )
            )
    return out


def count_citation_rows(db, document_id: str) -> int:
    total = 0
    cites = "jsonb_build_array(jsonb_build_object('document_id', CAST(:d AS text)))"
    for table, column, key in lifecycle.CITATION_STORES:
        target = f"{column}" if key is None else f"{column}->'{key}'"
        total += db.execute(
            text(f"SELECT count(*) FROM {table} WHERE {target} @> {cites}"),
            {"d": document_id},
        ).scalar()
    return total


def measure(db, items: List[Pending], store: lifecycle.ContentStore) -> None:
    for p in items:
        if p.kind != "content":
            continue
        p.vectors = store.count_vectors(p.document_id)
        p.chunk_rows = db.execute(
            text("SELECT count(*) FROM chunks WHERE document_id = CAST(:d AS uuid)"),
            {"d": p.document_id},
        ).scalar()
        p.citation_rows = count_citation_rows(db, p.document_id)


def report(items: List[Pending]) -> None:
    content = [p for p in items if p.kind == "content"]
    files = [p for p in items if p.kind == "file"]
    print(f"Documents deleted before content removal existed: {len(content)}")
    for p in content:
        print(
            f"  {p.document_id[:8]}  {p.filename}\n"
            f"      owner {p.user_id[:8]} · uploaded {p.uploaded} · "
            f"removed from library {p.removed_from_library}\n"
            f"      would remove: {p.vectors} vectors, {p.chunk_rows} chunk rows; "
            f"mark citations in {p.citation_rows} past answers; remove stored file"
        )
    print(
        f"  Total: {sum(p.vectors for p in content)} vectors, "
        f"{sum(p.chunk_rows for p in content)} chunk rows, "
        f"{sum(p.citation_rows for p in content)} answers with citations to mark"
    )
    print(f"Deleted documents whose stored file is still to be removed: {len(files)}")
    for p in files:
        print(f"  {p.document_id[:8]}  {p.filename} (deleted {p.removed_from_library})")


def apply(items: List[Pending], store: lifecycle.ContentStore) -> None:
    system = lifecycle.Actor(user_id=None)
    for p in items:
        # Each document in a session with its owner's row-level security context.
        gen = get_db_with_user(user_id=p.user_id, organisation_id=p.organisation_id)
        db = next(gen)
        try:
            doc = db.query(Document).filter(Document.id == p.document_id).one()
            if p.kind == "content":
                r = lifecycle.delete_document(
                    db,
                    doc,
                    system,
                    store,
                    cleanup=True,
                    removed_from_library_at=p.removed_from_library,
                )
                print(
                    f"deleted {p.document_id[:8]} {p.filename}: "
                    f"{r.vectors_removed} vectors, {r.chunk_rows_removed} chunk rows, "
                    f"{r.citation_rows_marked} answers marked, "
                    f"file {'removed' if r.file_removed else 'pending: ' + str(r.file_error)}"
                )
            else:
                r = lifecycle.retry_file_removal(db, doc, system, store)
                print(
                    f"file for {p.document_id[:8]} {p.filename}: "
                    f"{'removed' if r.file_removed else 'still pending: ' + str(r.file_error)}"
                )
        finally:
            gen.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--apply", action="store_true", help="delete (default: dry run)"
    )
    args = parser.parse_args()

    store = lifecycle.ContentStore.default()
    db = SessionLocal()
    try:
        items = find_pending(db)
        measure(db, items, store)
    finally:
        db.close()

    report(items)
    if not args.apply:
        print("\nDry run: nothing was changed. Run with --apply to delete.")
        return
    print()
    apply(items, store)


if __name__ == "__main__":
    main()
