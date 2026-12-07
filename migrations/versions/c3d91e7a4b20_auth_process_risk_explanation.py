"""auth_process risk explanation

The engine worked out why a login got its risk level and only wrote it to the
[RISK WHY] debug log, so a monitoring consumer could show the level but not the
reason. The reasons are stored with the decision from now on.

Existing rows keep NULL: the reasons of a past decision cannot be rebuilt
without re-scoring it against the history the account had at the time.

Revision ID: c3d91e7a4b20
Revises: 94c441a0b691
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c3d91e7a4b20"
down_revision: Union[str, None] = "94c441a0b691"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "auth_process", sa.Column("risk_explanation", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("auth_process", "risk_explanation")
