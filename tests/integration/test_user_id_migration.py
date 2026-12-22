"""Migration e4b7a2c9d0f1 (user ids as strings) on a real server, on both dialects.

The other tests here run on the migrated schema, so they cannot tell whether
the migration keeps the data of a database that already has logins. That is
where it can lose a user's history: SQL Server converts a uniqueidentifier to
upper-case text, and the engine looks users up by the lower-case id Keycloak
sends. These tests take the schema back to the revision before, store UUID
ids as that schema did, and run the migration over them.
"""

import uuid
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import DBAPIError

from src.core.config.environment import DATABASE_URL
from src.core.database import DB
from src.data.model import DecisionParamsConfig, Device, LocationNetwork
from src.data.repository import AuthProcessRepository

pytestmark = pytest.mark.asyncio(loop_scope="session")

BEFORE = "c3d91e7a4b20"
REVISION = "e4b7a2c9d0f1"

REALM = "migrated-realm"
HASH = "a" * 64
DEVICE_HASH = "d" * 64
NETWORK_HASH = "e" * 64
CONFIG_ID = uuid.UUID("0c0f1900-0000-4000-8000-000000000001")
FEDERATED_ID = "f:11111111-2222-4333-8444-555555555555:testuser"

USER_INDEXES = {
    "auth_process": "ix_auth_process_realm_user_final_finished",
    "auth_event": "ix_auth_user_event_time_desc",
}

# The two tables as the revision before had them: user_id is a UUID.
_process = sa.table(
    "auth_process",
    sa.column("id", sa.Uuid()),
    sa.column("user_id", sa.Uuid()),
    sa.column("realm_id", sa.Unicode()),
    sa.column("auth_context_hash", sa.String()),
    sa.column("device_info_hash", sa.String()),
    sa.column("network_location_hash", sa.String()),
    sa.column("auth_context_json", sa.JSON()),
    sa.column("pre_auth_risk_decision", sa.Integer()),
    sa.column("parameters_config_id", sa.Uuid()),
    sa.column("final_status", sa.String()),
)
_event = sa.table(
    "auth_event",
    sa.column("id", sa.Uuid()),
    sa.column("auth_process", sa.Uuid()),
    sa.column("user_id", sa.Uuid()),
    sa.column("realm_id", sa.Unicode()),
    sa.column("event_type", sa.String()),
)


def _alembic() -> Config:
    # Built without alembic.ini: with it, migrations/env.py reconfigures
    # logging and switches off the loggers of every test that runs afterwards.
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[2] / "migrations")
    )
    return config


@pytest_asyncio.fixture(loop_scope="session")
async def old_schema(clean_tables):
    """The database at the revision before, with the rows a login refers to.

    Yields a synchronous engine for reading and writing it. Afterwards the
    schema is back at head, whatever the test did.
    """
    async with DB.get_session()() as session:
        session.add_all(
            [
                DecisionParamsConfig(
                    id=CONFIG_ID,
                    realm_id=REALM,
                    group_id="default",
                    is_active=True,
                    parameters={},
                    parameters_hash=HASH,
                ),
                Device(
                    hash=DEVICE_HASH,
                    system_language="en",
                    screen_resolution="1x1",
                    device="desktop",
                ),
                LocationNetwork(hash=NETWORK_HASH, ip_address="192.0.2.1"),
            ]
        )
        await session.commit()

    # The engine's pooled connections hold statements prepared for the columns
    # that are about to change type.
    await DB.engine.dispose()
    command.downgrade(_alembic(), BEFORE)
    engine = sa.create_engine(DATABASE_URL)
    try:
        yield engine
    finally:
        with engine.begin() as connection:
            connection.execute(sa.text("DELETE FROM auth_event"))
            connection.execute(sa.text("DELETE FROM auth_process"))
        engine.dispose()
        command.upgrade(_alembic(), "head")
        await DB.engine.dispose()


def _store_logins(engine, users) -> list[uuid.UUID]:
    """One finished login per user, and one event that has no user."""
    process_ids = []
    with engine.begin() as connection:
        for user in users:
            process_id = uuid.uuid4()
            process_ids.append(process_id)
            connection.execute(
                sa.insert(_process).values(
                    id=process_id,
                    user_id=user,
                    realm_id=REALM,
                    auth_context_hash=HASH,
                    device_info_hash=DEVICE_HASH,
                    network_location_hash=NETWORK_HASH,
                    auth_context_json={},
                    pre_auth_risk_decision=1,
                    parameters_config_id=CONFIG_ID,
                    final_status="LOGIN",
                )
            )
            connection.execute(
                sa.insert(_event).values(
                    id=uuid.uuid4(),
                    auth_process=process_id,
                    user_id=user,
                    realm_id=REALM,
                    event_type="LOGIN",
                )
            )
        connection.execute(
            sa.insert(_event).values(
                id=uuid.uuid4(), user_id=None, realm_id=REALM, event_type="LOGIN_ERROR"
            )
        )
    return process_ids


def _user_ids(engine, table: str) -> list:
    with engine.connect() as connection:
        return list(
            connection.execute(sa.text(f"SELECT user_id FROM {table}")).scalars()
        )


def _user_indexes(engine) -> dict:
    """The two indexes keyed on user_id, as the server describes them."""
    inspector = sa.inspect(engine)
    found = {}
    for table, name in USER_INDEXES.items():
        for index in inspector.get_indexes(table):
            if index["name"] == name:
                found[name] = index
    return found


def _user_id_columns(engine) -> dict:
    inspector = sa.inspect(engine)
    return {
        table: next(c for c in inspector.get_columns(table) if c["name"] == "user_id")
        for table in USER_INDEXES
    }


def _revision(engine) -> str:
    with engine.connect() as connection:
        return connection.execute(
            sa.text("SELECT version_num FROM alembic_version")
        ).scalar_one()


async def test_the_upgrade_keeps_every_id_and_the_user_still_has_their_history(
    old_schema,
):
    # Hex letters, so an id that comes out in upper case is caught.
    users = [
        uuid.UUID("abcdef12-3456-4abc-8def-0000000000a1"),
        uuid.UUID("fedcba98-7654-4fed-8cba-0000000000b2"),
    ]
    process_ids = _store_logins(old_schema, users)
    indexes_before = _user_indexes(old_schema)
    assert set(indexes_before) == set(USER_INDEXES.values())

    command.upgrade(_alembic(), REVISION)

    # Each id is the text Keycloak sends for that user: a lower-case UUID.
    expected = sorted(str(user) for user in users)
    assert sorted(_user_ids(old_schema, "auth_process")) == expected
    event_users = _user_ids(old_schema, "auth_event")
    assert sorted(u for u in event_users if u is not None) == expected
    assert event_users.count(None) == 1

    columns = _user_id_columns(old_schema)
    assert columns["auth_process"]["type"].length == 255
    assert columns["auth_process"]["nullable"] is False
    assert columns["auth_event"]["type"].length == 255
    assert columns["auth_event"]["nullable"] is True
    assert _user_indexes(old_schema) == indexes_before

    # What matters in the end: the engine finds each user's earlier logins
    # under the id Keycloak sends with the next one.
    for user, process_id in zip(users, process_ids):
        history = await AuthProcessRepository.get_complete_records_for_user(
            user_id=str(user), realm_id=REALM, final_status="LOGIN"
        )
        assert [str(p.id) for p in history] == [str(process_id)]


async def test_the_downgrade_restores_uuid_columns_while_every_id_is_a_uuid(
    old_schema,
):
    users = [uuid.UUID("abcdef12-3456-4abc-8def-0000000000a1")]
    _store_logins(old_schema, users)
    indexes_before = _user_indexes(old_schema)
    command.upgrade(_alembic(), REVISION)

    command.downgrade(_alembic(), BEFORE)

    assert _revision(old_schema) == BEFORE
    assert [str(u).lower() for u in _user_ids(old_schema, "auth_process")] == [
        str(users[0])
    ]
    columns = _user_id_columns(old_schema)
    assert getattr(columns["auth_process"]["type"], "length", None) != 255
    assert _user_indexes(old_schema) == indexes_before


async def test_the_downgrade_changes_nothing_once_an_id_is_not_a_uuid(old_schema):
    _store_logins(old_schema, [uuid.UUID("abcdef12-3456-4abc-8def-0000000000a1")])
    command.upgrade(_alembic(), REVISION)
    with old_schema.begin() as connection:
        connection.execute(
            sa.text("UPDATE auth_event SET user_id = :id WHERE user_id IS NOT NULL"),
            {"id": FEDERATED_ID},
        )
    indexes = _user_indexes(old_schema)
    assert set(indexes) == set(USER_INDEXES.values())

    # The federated id has no UUID spelling. Dropping its row is the
    # operator's decision, so the downgrade must stop without doing part of
    # its work: on SQL Server it has dropped two indexes by then.
    with pytest.raises(DBAPIError):
        command.downgrade(_alembic(), BEFORE)

    assert _revision(old_schema) == REVISION
    assert FEDERATED_ID in _user_ids(old_schema, "auth_event")
    columns = _user_id_columns(old_schema)
    assert columns["auth_process"]["type"].length == 255
    assert columns["auth_event"]["type"].length == 255
    assert _user_indexes(old_schema) == indexes
