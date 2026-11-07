"""add intent, citations and output_id to conversation_turns

Every assistant turn now carries what's needed to reopen it in conversation
history, whichever path produced it (query, output, risk analysis,
extraction, comparison, aggregation, references): the intent that produced
it, its citations, and the generated Output it corresponds to, if any.

Revision ID: b3f1c2d4e5a6
Revises: 12cbf8e72324
Create Date: 2026-11-07 22:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'b3f1c2d4e5a6'
down_revision: Union[str, None] = '12cbf8e72324'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'conversation_turns',
        sa.Column('intent', sa.String(length=50), nullable=True),
    )
    op.add_column(
        'conversation_turns',
        sa.Column(
            'citations',
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        'conversation_turns',
        sa.Column('output_id', sa.UUID(), nullable=True),
    )
    op.create_foreign_key(
        'fk_conversation_turns_output_id_outputs',
        'conversation_turns',
        'outputs',
        ['output_id'],
        ['id'],
        ondelete='SET NULL',
    )
    op.create_index(
        op.f('ix_conversation_turns_output_id'),
        'conversation_turns',
        ['output_id'],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f('ix_conversation_turns_output_id'), table_name='conversation_turns')
    op.drop_constraint(
        'fk_conversation_turns_output_id_outputs', 'conversation_turns', type_='foreignkey'
    )
    op.drop_column('conversation_turns', 'output_id')
    op.drop_column('conversation_turns', 'citations')
    op.drop_column('conversation_turns', 'intent')
