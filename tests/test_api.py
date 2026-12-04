"""Tests for the XMO API client against the fake router."""
from __future__ import annotations

import aiohttp
import pytest

from custom_components.telia_coax.api import (
    TeliaCoaxApiError,
    TeliaCoaxAuthError,
    TeliaCoaxClient,
    TeliaCoaxConnectionError,
    TeliaCoaxRateLimitError,
    compute_auth_key,
    sha512_hex,
)

from .conftest import PASSWORD, USERNAME, expected_key

UPTIME = "Device/DeviceInfo/UpTime"


@pytest.fixture
async def http():
    async with aiohttp.ClientSession() as session:
        yield session


def _client(http, router, user=USERNAME, password=PASSWORD) -> TeliaCoaxClient:
    return TeliaCoaxClient(http, router.host, user, password)


def test_auth_key_matches_the_web_ui_formula():
    key = compute_auth_key(USERNAME, sha512_hex(PASSWORD), "3556034849", 7, 4242)
    assert key == expected_key(USERNAME, PASSWORD, "3556034849", 7, 4242)
    # Before login the nonce is empty and the request id is 0.
    assert compute_auth_key("guest", sha512_hex(""), "", 0, 1) == expected_key(
        "guest", "", "", 0, 1
    )


async def test_login_then_reads_with_the_jwt(http, router):
    client = _client(http, router)
    await client.async_login()
    assert client.logged_in

    assert await client.async_get_values([UPTIME]) == {UPTIME: 1958216}

    login, read = router.requests
    assert (login["id"], login["session-id"], login["priority"]) == (0, 0, True)
    (session_id, session), = router.sessions.items()
    assert read["session-id"] == session_id
    assert read["id"] == 1
    assert read["auth-key"] == session["token"]


async def test_hash_auth_when_the_router_sends_no_token(http, router):
    """Older firmware: every request carries a hash with the session nonce."""
    router.issue_token = False
    client = _client(http, router)
    for _ in range(3):
        assert UPTIME in await client.async_get_values([UPTIME])
    # The fake router checked each key; the counter went up by one each time.
    assert [r["id"] for r in router.requests] == [0, 1, 2, 3]
    assert router.logins == 1


async def test_get_values_logs_in_on_its_own(http, router):
    values = await _client(http, router).async_get_values([UPTIME])
    assert values == {UPTIME: 1958216}
    assert router.logins == 1


@pytest.mark.parametrize(
    ("user", "password"), [(USERNAME, "wrong"), ("nobody", PASSWORD)]
)
async def test_wrong_login_is_an_auth_error(http, router, user, password):
    client = _client(http, router, user, password)
    with pytest.raises(TeliaCoaxAuthError):
        await client.async_login()
    assert not client.logged_in
    assert not router.sessions


async def test_rate_limit_is_not_an_auth_error(http, router):
    router.rate_limited = True
    with pytest.raises(TeliaCoaxRateLimitError):
        await _client(http, router).async_login()


async def test_expired_session_logs_in_again_once(http, router):
    client = _client(http, router)
    await client.async_get_values([UPTIME])
    router.expire_sessions()
    assert await client.async_get_values([UPTIME]) == {UPTIME: 1958216}
    assert router.logins == 2


async def test_password_changed_while_logged_in(http, router):
    client = _client(http, router)
    await client.async_get_values([UPTIME])
    router.users[USERNAME] = "changed"
    router.expire_sessions()
    with pytest.raises(TeliaCoaxAuthError):
        await client.async_get_values([UPTIME])


async def test_objects_are_unwrapped_and_missing_paths_left_out(http, router):
    values = await _client(http, router).async_get_values(
        [
            "Device/DeviceInfo/MemoryStatus",
            "Device/Hosts/Hosts",
            "Device/Does/Not/Exist",
            "Device/IP/Interfaces/Interface[Alias='IP_DATA']",
        ]
    )
    assert values["Device/DeviceInfo/MemoryStatus"]["Total"] == 296828
    assert isinstance(values["Device/Hosts/Hosts"], list)
    assert values["Device/IP/Interfaces/Interface[Alias='IP_DATA']"]["Alias"] == "IP_DATA"
    assert "Device/Does/Not/Exist" not in values


async def test_unreachable_router(http, router):
    await router.stop()
    with pytest.raises(TeliaCoaxConnectionError):
        await _client(http, router).async_login()


async def test_reply_that_is_not_xmo_json(http, router):
    router.raw_reply = "<html>busy</html>"
    with pytest.raises(TeliaCoaxApiError) as excinfo:
        await _client(http, router).async_login()
    assert type(excinfo.value) is TeliaCoaxApiError


async def test_close_logs_out_once(http, router):
    client = _client(http, router)
    await client.async_login()
    await client.async_close()
    assert router.logouts == 1
    assert not router.sessions
    assert not client.logged_in

    await client.async_close()  # nothing to log out of
    assert router.logouts == 1
