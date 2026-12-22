"""Store user ids as strings.

A Keycloak user id is not always a UUID: users that come from a user storage
federation provider have ids of the form `f:<component-id>:<username>`.

Existing ids are kept, in their lowercase UUID spelling. This rewrites both
tables under an exclusive lock, so on a large database run it in a
maintenance window. Engine instances that predate this revision cannot read
or write the converted columns: upgrade them together with the schema.

Revision ID: e4b7a2c9d0f1
Revises: c3d91e7a4b20
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mssql import NVARCHAR


# revision identifiers, used by Alembic.
revision: str = "e4b7a2c9d0f1"
down_revision: Union[str, None] = "c3d91e7a4b20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MSSQL_CS_UTF8 = "Latin1_General_100_CS_AS_SC_UTF8"

# "f:" + a 36-character component id + ":" + a username fits with room to
# spare. On SQL Server the widest index key that includes this column is
# realm_id (510 bytes) + user_id (510) + final_status (32) + finished_at (10)
# plus the clustered key, well under the 1700-byte limit.
USER_ID_LENGTH = 255

# (table, nullable)
_COLUMNS = (("auth_process", False), ("auth_event", True))


def _create_user_indexes() -> None:
    """The two indexes keyed on user_id, exactly as the initial revision made them."""
    op.create_index(
        "ix_auth_process_realm_user_final_finished",
        "auth_process",
        ["realm_id", "user_id", "final_status", sa.text("finished_at DESC")],
    )
    op.create_index(
        "ix_auth_user_event_time_desc",
        "auth_event",
        ["user_id", sa.text("event_time DESC")],
    )


def _drop_user_indexes() -> None:
    op.drop_index("ix_auth_user_event_time_desc", table_name="auth_event")
    op.drop_index(
        "ix_auth_process_realm_user_final_finished", table_name="auth_process"
    )


def upgrade() -> None:
    dialect = op.get_bind().dialect.name

    if dialect == "mssql":
        # SQL Server refuses to alter a column an index depends on.
        _drop_user_indexes()
        for table, nullable in _COLUMNS:
            op.alter_column(
                table,
                "user_id",
                existing_type=sa.Uuid(),
                type_=NVARCHAR(USER_ID_LENGTH, collation=MSSQL_CS_UTF8),
                existing_nullable=nullable,
            )
            # A uniqueidentifier converts to text in upper case. The column is
            # case-sensitive and the engine writes UUIDs in lower case, so
            # without this every existing user would lose their history.
            op.execute(
                f"UPDATE {table} SET user_id = LOWER(user_id) WHERE user_id IS NOT NULL"
            )
        _create_user_indexes()
        return

    # PostgreSQL rebuilds the dependent indexes itself, and uuid::text is
    # already lower case.
    for table, nullable in _COLUMNS:
        op.alter_column(
            table,
            "user_id",
            existing_type=sa.Uuid(),
            type_=sa.Unicode(USER_ID_LENGTH),
            existing_nullable=nullable,
            postgresql_using="user_id::text",
        )


def downgrade() -> None:
    """Back to UUID columns.

    Fails, changing nothing, once any stored user id is not a UUID: such a
    row has no UUID spelling, and dropping it is an operator decision.
    """
    dialect = op.get_bind().dialect.name

    if dialect == "mssql":
        _drop_user_indexes()
        for table, nullable in _COLUMNS:
            op.alter_column(
                table,
                "user_id",
                existing_type=NVARCHAR(USER_ID_LENGTH, collation=MSSQL_CS_UTF8),
                type_=sa.Uuid(),
                existing_nullable=nullable,
            )
        _create_user_indexes()
        return

    for table, nullable in _COLUMNS:
        op.alter_column(
            table,
            "user_id",
            existing_type=sa.Unicode(USER_ID_LENGTH),
            type_=sa.Uuid(),
            existing_nullable=nullable,
            postgresql_using="user_id::uuid",
        )
