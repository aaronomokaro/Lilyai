"""answer sources, prompt-cache token counts and invalid citations

conversations.sources - the sources a conversation answers from ("law",
"documents" or "both"), so follow-ups keep the user's choice.

queries.sources, tokens_cache_read, tokens_cache_write, invalid_citations -
which sources a query used, the prompt-cache input tokens read and written,
and any citations to sources the model was not given (removed from the
answer and kept for review).

Adds columns only; row-level security policies are table-level and unchanged.

Revision ID: e4b8d2a6c1f9
Revises: c7a9e1f3b5d2
Create Date: 2026-11-30 10:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e4b8d2a6c1f9"
down_revision: Union[str, None] = "c7a9e1f3b5d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "conversations", sa.Column("sources", sa.String(length=20), nullable=True)
    )
    op.add_column("queries", sa.Column("sources", sa.String(length=20), nullable=True))
    op.add_column(
        "queries",
        sa.Column(
            "tokens_cache_read", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "queries",
        sa.Column(
            "tokens_cache_write", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "queries",
        sa.Column(
            "invalid_citations",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("queries", "invalid_citations")
    op.drop_column("queries", "tokens_cache_write")
    op.drop_column("queries", "tokens_cache_read")
    op.drop_column("queries", "sources")
    op.drop_column("conversations", "sources")
