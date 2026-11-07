"""backfill intent and output links on existing conversation turns

Turns saved before b3f1c2d4e5a6 have no intent, citations or output_id.
- Query turns (those with a query_id) get intent 'query'; their citations
  are still read from the Query record at reload time.
- Output turns are linked to their Output only where it is unambiguous: the
  conversation has exactly one output and exactly one assistant turn without
  a query. The turn takes the output's stored citations.

Revision ID: c7a9e1f3b5d2
Revises: b3f1c2d4e5a6
Create Date: 2026-11-07 23:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c7a9e1f3b5d2'
down_revision: Union[str, None] = 'b3f1c2d4e5a6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE conversation_turns
        SET intent = 'query'
        WHERE intent IS NULL AND query_id IS NOT NULL
        """
    )

    op.execute(
        """
        WITH single_output AS (
            SELECT conversation_id, MIN(id::text)::uuid AS output_id
            FROM outputs
            WHERE conversation_id IS NOT NULL
            GROUP BY conversation_id
            HAVING COUNT(*) = 1
        ),
        candidates AS (
            SELECT conversation_id
            FROM conversation_turns
            WHERE role = 'assistant' AND query_id IS NULL AND output_id IS NULL
            GROUP BY conversation_id
            HAVING COUNT(*) = 1
        ),
        matched AS (
            SELECT so.conversation_id, so.output_id
            FROM single_output so
            JOIN candidates c ON c.conversation_id = so.conversation_id
        )
        UPDATE conversation_turns t
        SET output_id = m.output_id,
            citations = COALESCE(o.output_metadata -> 'citations', '[]'::jsonb)
        FROM matched m
        JOIN outputs o ON o.id = m.output_id
        WHERE t.conversation_id = m.conversation_id
          AND t.role = 'assistant'
          AND t.query_id IS NULL
          AND t.output_id IS NULL
        """
    )

    # Both turns of a linked output exchange are generate_output.
    op.execute(
        """
        UPDATE conversation_turns u
        SET intent = 'generate_output'
        WHERE u.intent IS NULL
          AND u.query_id IS NULL
          AND u.conversation_id IN (
              SELECT conversation_id FROM conversation_turns WHERE output_id IS NOT NULL
          )
        """
    )


def downgrade() -> None:
    # Data backfill only; the columns are dropped by b3f1c2d4e5a6's downgrade.
    pass
