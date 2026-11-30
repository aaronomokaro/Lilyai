"""document archive and delete, with an audit trail

documents.archived_at / archived_by - set while a document is archived:
hidden from search and every action, content kept, can be restored.

documents.deleted_at / deleted_by - set when a document is deleted: its
vectors, chunk text and stored file are removed; this row (name, uploader,
upload date) is kept so past citations can say "document deleted".

documents.file_deleted_at - when the stored file was removed. Null on a
deleted document means removing the file is still pending (storage was
unavailable at the time); the cleanup script retries it.

documents.is_active keeps its meaning, "usable": true only when the document
is neither archived nor deleted, so every existing is_active filter already
leaves both out.

audit_logs.sequence_number had no default, so no row could be inserted
without supplying one; it now draws from its own sequence.

Adds columns, a sequence and a default only; row-level security is unchanged.

Revision ID: f3a7c9e2b1d4
Revises: e4b8d2a6c1f9
Create Date: 2026-11-30 21:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f3a7c9e2b1d4"
down_revision: Union[str, None] = "e4b8d2a6c1f9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for name in ("archived_at", "deleted_at", "file_deleted_at"):
        op.add_column("documents", sa.Column(name, sa.DateTime(), nullable=True))
    for name in ("archived_by", "deleted_by"):
        op.add_column(
            "documents",
            sa.Column(
                name,
                sa.UUID(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )

    op.execute("CREATE SEQUENCE IF NOT EXISTS audit_logs_sequence_number_seq")
    op.execute(
        "ALTER SEQUENCE audit_logs_sequence_number_seq "
        "OWNED BY audit_logs.sequence_number"
    )
    op.execute(
        "ALTER TABLE audit_logs ALTER COLUMN sequence_number "
        "SET DEFAULT nextval('audit_logs_sequence_number_seq')"
    )
    op.create_index(
        "ix_audit_logs_resource", "audit_logs", ["resource_type", "resource_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_audit_logs_resource", table_name="audit_logs")
    op.execute("ALTER TABLE audit_logs ALTER COLUMN sequence_number DROP DEFAULT")
    op.execute("DROP SEQUENCE IF EXISTS audit_logs_sequence_number_seq")
    for name in (
        "deleted_by",
        "archived_by",
        "file_deleted_at",
        "deleted_at",
        "archived_at",
    ):
        op.drop_column("documents", name)
