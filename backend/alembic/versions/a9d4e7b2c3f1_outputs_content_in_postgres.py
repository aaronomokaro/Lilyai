"""outputs: store generated text in Postgres instead of S3

outputs.content - the generated text (briefings, reports, tables). Outputs
are short text, so they live in the database with the rest of the answer;
S3 is kept for uploaded documents only. New outputs have no s3_key.

Existing outputs: the text is copied from the conversation turn that
delivered it (the turn's content is the same text) where one exists. Older
outputs without such a turn keep their s3_key and are read from S3 until
they expire.

Revision ID: a9d4e7b2c3f1
Revises: f3a7c9e2b1d4
Create Date: 2026-11-30 22:30:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a9d4e7b2c3f1"
down_revision: Union[str, None] = "f3a7c9e2b1d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("outputs", sa.Column("content", sa.Text(), nullable=True))
    op.execute(
        """
        UPDATE outputs o
        SET content = t.content
        FROM conversation_turns t
        WHERE t.output_id = o.id
          AND t.role = 'assistant'
          AND o.content IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("outputs", "content")
