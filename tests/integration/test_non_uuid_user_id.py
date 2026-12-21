"""A Keycloak user id is an opaque string, not always a UUID.

Users that come from a user storage federation provider have ids of the form
`f:<component-id>:<username>`. They must be scored, recorded and reported
exactly like users with a UUID id. Runs on a real server, on both dialects,
with a real Redis.
"""

import time
import uuid

import pytest
import pytest_asyncio

from src.core.redis import get_redis
from src.data.factory import DecisionParamsFactory
from src.data.repository import AuthProcessRepository
from src.data.repository.monitoring import MonitoringRepository
from src.data.schema import DecisionRequest, WebhookPayload
from src.data.schema.monitoring import MonitoringEventRow, MonitoringRiskyUser
from src.service.auth_event import AuthEventService
from src.service.decision import DecisionService
from src.utils.auth.dependency import tenant_scoped_id

pytestmark = pytest.mark.asyncio(loop_scope="session")

REALM = "federated-realm"
FEDERATED_ID = "f:11111111-2222-4333-8444-555555555555:testuser"
# The component id is not always a UUID either.
FEDERATED_SHORT_ID = "f:AbCd-ef01_GhIjKlMnOpQr:test.user@example.org"
UUID_ID = "5d2ed022-0000-4000-8000-000000000001"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)


def _decision_request(user_id: str, event_id: str) -> DecisionRequest:
    return DecisionRequest(
        event_id=event_id,
        group_id="default",
        realm_id=REALM,
        user_id=user_id,
        client="account-console",
        ip_address="192.0.2.10",
        user_agent=USER_AGENT,
        system_language="en",
        screen_resolution="1920x1080",
    )


def _webhook(user_id: str, event_id: str, event_type: str = "LOGIN") -> WebhookPayload:
    now_ms = int(time.time() * 1000)
    return WebhookPayload.model_validate(
        {
            "type": event_type,
            "id": event_id,
            "timestamp": now_ms,
            "data": {
                "user_id": user_id,
                "event_timestamp": now_ms,
                "auth_context_hash": "a" * 64,
            },
            "authContextModel": {
                "client": "account-console",
                "ip_address": "192.0.2.10",
                "user_agent": USER_AGENT,
                "system_language": "en",
                "screen_resolution": "1920x1080",
            },
        }
    )


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def fresh_redis_and_default_params(clean_tables):
    """The tables are emptied before every test, so the Redis state that
    mirrors them (device and network caches, open decisions, counters) has to
    go too. Like the database, this Redis is disposable. Scoring then needs
    the default parameter set back."""
    await get_redis().flushdb()
    await DecisionParamsFactory.ensure_default_params_exist()
    yield
    await get_redis().flushdb()


async def _login(user_id: str) -> tuple[str, int]:
    """One scored login: the decision, then the LOGIN event that closes it."""
    event_id = str(uuid.uuid4())
    response = await DecisionService(_decision_request(user_id, event_id))()
    await AuthEventService(_webhook(user_id, event_id), realm=REALM)()
    return event_id, response.riskLevel


@pytest.mark.parametrize("user_id", [FEDERATED_ID, FEDERATED_SHORT_ID, UUID_ID])
async def test_a_login_is_scored_recorded_and_reported(user_id):
    event_id, risk_level = await _login(user_id)
    assert risk_level in (1, 2, 3, 4)

    # The decision was stored under the id Keycloak sent, and the LOGIN
    # event closed it.
    process = await AuthProcessRepository.get_auth_process_by_id(
        event_id, realm_id=REALM
    )
    assert process is not None
    assert process.user_id == user_id
    assert process.final_status == "LOGIN"

    history = await AuthProcessRepository.get_complete_records_for_user(
        user_id=user_id, realm_id=REALM, final_status="LOGIN"
    )
    assert [str(p.id) for p in history] == [event_id]

    # The event is visible to monitoring readers, with the id unchanged.
    items, total, _ = await MonitoringRepository.list_events(REALM)
    assert total == 1
    row = MonitoringEventRow.model_validate(items[0])
    assert row.user_id == user_id
    assert row.event_type == "LOGIN"
    assert row.risk_level == risk_level

    risky = await MonitoringRepository.get_risky_users(REALM, min_risk=1)
    assert [MonitoringRiskyUser.model_validate(r).user_id for r in risky] == [user_id]


@pytest.mark.parametrize("user_id", [FEDERATED_ID, UUID_ID])
async def test_history_builds_up_and_is_used_for_scoring(user_id):
    """Past the history gate, scoring reads the user's own earlier logins."""
    from src.service import decision as decision_module

    rounds = decision_module.MIN_AUTH_EVENTS + 1
    for _ in range(rounds):
        _, risk_level = await _login(user_id)
        assert risk_level in (1, 2, 3, 4)

    history = await AuthProcessRepository.get_complete_records_for_user(
        user_id=user_id, realm_id=REALM, final_status="LOGIN"
    )
    assert len(history) == rounds
    assert {p.user_id for p in history} == {user_id}


@pytest.mark.parametrize(
    "other",
    [
        # Ids that differ only by a suffix after a colon, in either direction.
        "f:11111111-2222-4333-8444-555555555555:alice:2",
        "f:11111111-2222-4333-8444-555555555555",
        # Characters a Redis pattern treats as wildcards are plain text here.
        "f:11111111-2222-4333-8444-555555555555:*",
        "f:11111111-2222-4333-8444-555555555555:alic?",
        "f:11111111-2222-4333-8444-555555555555:[a]lice",
    ],
)
async def test_one_users_events_do_not_count_for_another(other):
    """A user id can contain colons and pattern characters, and the Redis keys
    are built from it. Neither history nor failure counts may leak between
    two ids, whichever one is scored."""
    alice = "f:11111111-2222-4333-8444-555555555555:alice"

    async def failed_logins(user_id: str) -> int:
        service = DecisionService(_decision_request(user_id, str(uuid.uuid4())))
        return await service._DecisionService__count_failed_attempts_in_last_24h()

    async def account_actions(user_id: str) -> int:
        service = DecisionService(_decision_request(user_id, str(uuid.uuid4())))
        return await service._DecisionService__count_recent_account_actions()

    for user_id, errors in ((alice, 2), (other, 3)):
        await _login(user_id)
        for _ in range(errors):
            await AuthEventService(
                _webhook(user_id, str(uuid.uuid4()), "LOGIN_ERROR"), realm=REALM
            )()
        await AuthEventService(
            _webhook(user_id, str(uuid.uuid4()), "UPDATE_PASSWORD"), realm=REALM
        )()

    assert await failed_logins(alice) == 2
    assert await failed_logins(other) == 3
    assert await account_actions(alice) == 1
    assert await account_actions(other) == 1

    for user_id in (alice, other):
        history = await AuthProcessRepository.get_complete_records_for_user(
            user_id=user_id, realm_id=REALM
        )
        assert [p.user_id for p in history] == [user_id]
