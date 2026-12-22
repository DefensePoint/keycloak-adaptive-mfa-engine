"""A Keycloak user id is an opaque string, kept exactly as Keycloak sends it."""

import uuid
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from src.data.factory import AuthEventFactory
from src.data.model import AuthEvent, AuthProcess
from src.data.schema import DecisionRequest
from src.data.schema.auth_event_details import AuthEventDetails
from src.data.schema.monitoring import MonitoringEventRow, MonitoringRiskyUser
from src.utils.validation.user_id import USER_ID_MAX_LENGTH, validate_user_id

FEDERATED_ID = "f:11111111-2222-4333-8444-555555555555:testuser"
UUID_ID = "5d2ed022-0000-4000-8000-00000000abcd"


@pytest.mark.parametrize("model", [AuthProcess, AuthEvent])
@pytest.mark.parametrize(
    "user_id",
    [
        FEDERATED_ID,
        "f:AbCd-ef01_GhIjKlMnOpQr:Test.User@example.org",
        "f:11111111-2222-4333-8444-555555555555:name:with:colons",
        "service-account-id",
        UUID_ID,
        UUID_ID.upper(),
        UUID_ID.replace("-", ""),
    ],
)
def test_models_store_the_id_exactly_as_given(model, user_id):
    assert model(user_id=user_id).user_id == user_id


@pytest.mark.parametrize("model", [AuthProcess, AuthEvent])
def test_models_store_a_uuid_object_as_its_text(model):
    assert model(user_id=uuid.UUID(UUID_ID)).user_id == UUID_ID


def test_an_event_without_a_user_keeps_none():
    assert AuthEvent(user_id=None).user_id is None


def test_a_process_id_must_still_be_a_uuid():
    with pytest.raises(ValueError):
        AuthProcess(id=FEDERATED_ID)


def test_a_serialized_event_round_trips_a_non_uuid_user_id():
    event = AuthEvent(
        id=uuid.uuid4(),
        auth_process=uuid.uuid4(),
        user_id=FEDERATED_ID,
        event_type="LOGIN",
        details="{}",
        event_time=datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc),
    )
    restored = AuthEventFactory.deserialize(AuthEventFactory.serialize(event))
    assert restored.user_id == FEDERATED_ID
    assert restored.id == event.id


def _decision_kwargs(user_id: str) -> dict:
    return {
        "event_id": "e",
        "group_id": "g",
        "realm_id": "r",
        "user_id": user_id,
        "client": "c",
        "ip_address": "192.0.2.1",
        "user_agent": "ua",
        "system_language": "en",
    }


@pytest.mark.parametrize(
    "user_id", [FEDERATED_ID, UUID_ID, "f:" + "x" * (USER_ID_MAX_LENGTH - 2)]
)
def test_the_request_schemas_accept_any_id_that_fits_the_column(user_id):
    assert DecisionRequest(**_decision_kwargs(user_id)).user_id == user_id
    details = AuthEventDetails(
        user_id=user_id, event_timestamp=1, auth_context_hash="h"
    )
    assert details.user_id == user_id


def test_the_request_schemas_refuse_an_id_longer_than_the_column():
    too_long = "f:" + "x" * (USER_ID_MAX_LENGTH - 1)
    with pytest.raises(ValidationError):
        DecisionRequest(**_decision_kwargs(too_long))
    with pytest.raises(ValidationError):
        AuthEventDetails(user_id=too_long, event_timestamp=1, auth_context_hash="h")


def test_a_decision_request_needs_a_user_id():
    with pytest.raises(ValidationError):
        DecisionRequest(**_decision_kwargs(""))


@pytest.mark.parametrize(
    "user_id",
    [
        "f:c:al\x00ice",  # PostgreSQL cannot store a NUL
        "f:c:al\nice",  # would split a log line
        "f:c:alice\x7f",
        "f:c:alice\x85",
        "f:c:al\ud800ice",  # unpaired surrogate: not encodable as UTF-8
        " ",
        "f:c:alice ",  # SQL Server would match it to f:c:alice
        " f:c:alice",
        "f:c:alice\u00a0",
        "\tf:c:alice",
    ],
)
def test_the_request_schemas_refuse_an_id_the_stores_would_not_match_exactly(user_id):
    with pytest.raises(ValidationError):
        DecisionRequest(**_decision_kwargs(user_id))
    with pytest.raises(ValidationError):
        AuthEventDetails(user_id=user_id, event_timestamp=1, auth_context_hash="h")


@pytest.mark.parametrize(
    "user_id",
    [
        "f:c:first last",  # whitespace inside the id is part of it
        "f:c:CORP\\jdoe",
        "f:c:Zo\u00eb@example.org",
        "f:c:*?[a]",
        "f:c:" + "\U0001F600" * 125,  # 254 UTF-16 code units
    ],
)
def test_the_request_schemas_keep_unusual_but_storable_ids(user_id):
    assert DecisionRequest(**_decision_kwargs(user_id)).user_id == user_id
    details = AuthEventDetails(
        user_id=user_id, event_timestamp=1, auth_context_hash="h"
    )
    assert details.user_id == user_id


def test_the_length_limit_counts_what_sql_server_counts():
    # 128 emoji are 128 characters but 256 UTF-16 code units, one more than an
    # NVARCHAR(255) column holds.
    too_long = "\U0001F600" * 128
    assert len(too_long) < USER_ID_MAX_LENGTH
    with pytest.raises(ValidationError):
        DecisionRequest(**_decision_kwargs(too_long))
    with pytest.raises(ValidationError):
        AuthEventDetails(user_id=too_long, event_timestamp=1, auth_context_hash="h")


def test_an_event_without_a_user_is_still_accepted():
    details = AuthEventDetails(user_id=None, event_timestamp=1, auth_context_hash="h")
    assert details.user_id is None
    assert validate_user_id(None) is None


def test_monitoring_rows_report_the_id_unchanged():
    row = MonitoringEventRow(
        event_id=uuid.uuid4(),
        event_time="2026-01-15T12:00:00Z",
        event_type="LOGIN",
        user_id=FEDERATED_ID,
    )
    assert row.user_id == FEDERATED_ID
    assert MonitoringRiskyUser(user_id=FEDERATED_ID, count=1).user_id == FEDERATED_ID
