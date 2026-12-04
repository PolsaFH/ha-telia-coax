"""Client for Telia's coax routers (Sagemcom F@st 3890 v3, formerly Get).

The router's web UI talks to a local JSON API ("XMO") at
``POST http://<host>/cgi/json-req``. This was reverse engineered from the
UI's own gui-api.js and gui-core.js (firmware FAST3890V3_GET-SIP_sw22.76.x).

Every call is a form field ``req`` holding::

    {"request": {"id": <request counter>, "session-id": <session id>,
                 "priority": <bool>, "actions": [...],
                 "cnonce": <random uint32>, "auth-key": <see below>}}

Login (method "logIn", request id 0, session id 0):

* ``password_hash = sha512(password)``. The UI has SHA-512 switched on
  (GUI_ACTIVATE_SHA512ENCODE_OPT=1) and no password salt.
* ``ha1 = sha512(f"{user}:{nonce}:{password_hash}")``, where the nonce is ""
  before login.
* ``auth-key = sha512(f"{ha1}:{request id}:{cnonce}:JSON:/cgi/json-req")``.
* The reply carries the new session id and nonce in the action's callback
  parameters. Because the UI asks for ``"jwt-auth": "true"``, it also
  carries a JWT in ``reply.auth.token``.

After login the UI sends that JWT as the auth-key of every request. If a
firmware answers without a token, the UI keeps computing the auth-key per
request as above (now with the session nonce), and so do we.

A getValue reply wraps an object in a single key named after the node
(``{"MemoryStatus": {...}}``); leaves and lists come bare. The UI unwraps
the object case, so we do too.

This module only needs aiohttp, so it can be used outside Home Assistant
(see scripts/probe.py).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
from collections.abc import Iterable, Mapping
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

API_PATH = "/cgi/json-req"
UINT_MAX = 4_294_967_295
DEFAULT_TIMEOUT_SECONDS = 15

# Request-level result codes (reply.error.code), from gui-api.js.
XMO_REQUEST_NO_ERR = 16777216
XMO_INVALID_SESSION_ERR = 16777219
XMO_SESSION_TIMEOUT_ERR = 16777220
XMO_SESSION_LOGOUT_ERR = 16777221
XMO_AUTHENTICATION_ERR = 16777224
XMO_LOGIN_RETRY_ERR = 16777225
XMO_MAX_SESSION_COUNT_ERR = 16777226
XMO_ACCESS_RESTRICTION_ERR = 16777227
XMO_REQUEST_ACTION_ERR = 16777237
# Action-level result code for success (reply.actions[].error.code).
XMO_NO_ERR = 16777239

SESSION_ERRORS = frozenset(
    {XMO_INVALID_SESSION_ERR, XMO_SESSION_TIMEOUT_ERR, XMO_SESSION_LOGOUT_ERR}
)
AUTH_ERRORS = frozenset({XMO_AUTHENTICATION_ERR, XMO_ACCESS_RESTRICTION_ERR})
RATE_LIMIT_ERRORS = frozenset({XMO_LOGIN_RETRY_ERR, XMO_MAX_SESSION_COUNT_ERR})

# The same session options the web UI sends with logIn.
SESSION_OPTIONS: dict[str, Any] = {
    "nss": [{"name": "gtw", "uri": "http://sagemcom.com/gateway-data"}],
    "context-flags": {"get-content-name": True, "local-time": True},
    "capability-depth": 2,
    "capability-flags": {
        "name": True,
        "default-value": False,
        "restriction": True,
        "description": False,
    },
    "time-format": "ISO_8601",
    "jwt-auth": "true",
}


class TeliaCoaxApiError(Exception):
    """The router could not be reached or gave an unusable answer."""


class TeliaCoaxConnectionError(TeliaCoaxApiError):
    """The router did not answer (network error or timeout)."""


class TeliaCoaxAuthError(TeliaCoaxApiError):
    """The router rejected the username or password."""


class TeliaCoaxRateLimitError(TeliaCoaxApiError):
    """The router refuses logins for now (too many attempts or sessions)."""


class _SessionExpired(TeliaCoaxApiError):
    """The session ended on the router side; a new login fixes it."""


def sha512_hex(text: str) -> str:
    """Hex SHA-512 of a UTF-8 string, like the UI's hex_sha512()."""
    return hashlib.sha512(text.encode("utf-8")).hexdigest()


def compute_auth_key(
    username: str,
    password_hash: str,
    nonce: str,
    request_id: int,
    cnonce: int,
) -> str:
    """The per-request auth-key used for login and on firmware without JWT."""
    ha1 = sha512_hex(f"{username}:{nonce}:{password_hash}")
    return sha512_hex(f"{ha1}:{request_id}:{cnonce}:JSON:{API_PATH}")


class TeliaCoaxClient:
    """One logged-in session against the router's XMO JSON API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        username: str,
        password: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._http = session
        self._url = f"http://{host}{API_PATH}"
        self._username = username
        self._password_hash = sha512_hex(password)
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        # One request at a time: the request counter and the session are
        # shared state, and the router checks the counter.
        self._lock = asyncio.Lock()
        self._session_id = 0
        self._request_id = 0
        self._nonce = ""
        self._token = ""
        self._logged_in = False

    @property
    def logged_in(self) -> bool:
        return self._logged_in

    async def async_login(self) -> None:
        """Open a new session. Raises TeliaCoaxAuthError on a wrong login."""
        async with self._lock:
            await self._login()

    async def async_get_values(self, paths: Iterable[str]) -> dict[str, Any]:
        """Read several xpaths in one request.

        Returns {xpath: value} for every xpath the router answered. An xpath
        it does not have (or refuses) is left out, so optional data cannot
        break an update. Logs in first if needed, and once more if the
        session ended in between.
        """
        paths = list(paths)
        if not paths:
            return {}
        actions = [
            {"id": index, "method": "getValue", "xpath": path}
            for index, path in enumerate(paths)
        ]
        async with self._lock:
            if not self._logged_in:
                await self._login()
            try:
                reply = await self._request(actions)
            except _SessionExpired:
                _LOGGER.debug("Router session ended, logging in again")
                await self._login()
                try:
                    reply = await self._request(actions)
                except _SessionExpired as err:
                    raise TeliaCoaxApiError(
                        "The router ended the session right after login"
                    ) from err
        return _collect_values(paths, reply)

    async def async_close(self) -> None:
        """Log out, so the router does not keep the session around."""
        async with self._lock:
            if not self._logged_in:
                return
            try:
                await self._request([{"id": 0, "method": "logOut"}])
            except TeliaCoaxApiError as err:
                _LOGGER.debug("Logout failed (ignored): %s", err)
            finally:
                self._clear_session()

    def _clear_session(self) -> None:
        self._session_id = 0
        self._request_id = 0
        self._nonce = ""
        self._token = ""
        self._logged_in = False

    def _auth_key(self, request_id: int, cnonce: int) -> str:
        if self._token:
            return self._token
        return compute_auth_key(
            self._username, self._password_hash, self._nonce, request_id, cnonce
        )

    async def _login(self) -> None:
        self._clear_session()
        action = {
            "id": 0,
            "method": "logIn",
            "parameters": {
                "user": self._username,
                "persistent": "true",
                "session-options": SESSION_OPTIONS,
            },
        }
        try:
            reply = await self._request([action], priority=True)
        except _SessionExpired as err:
            raise TeliaCoaxApiError(f"Unexpected answer to login: {err}") from err

        result = _first_action(reply)
        code = _code(result.get("error"))
        if code in AUTH_ERRORS:
            raise TeliaCoaxAuthError("Wrong username or password")
        if code in RATE_LIMIT_ERRORS:
            raise TeliaCoaxRateLimitError(_describe(result.get("error")))
        if code != XMO_NO_ERR:
            raise TeliaCoaxApiError(
                f"Unexpected answer to login: {_describe(result.get('error'))}"
            )

        try:
            params = result["callbacks"][0]["parameters"]
            session_id = int(params["id"])
            nonce = str(params["nonce"])
        except (KeyError, IndexError, TypeError, ValueError) as err:
            raise TeliaCoaxApiError("Login reply has no session id or nonce") from err

        auth = reply.get("auth")
        token = auth.get("token") if isinstance(auth, Mapping) else None

        self._session_id = session_id
        self._nonce = nonce
        self._token = token if isinstance(token, str) else ""
        self._logged_in = True
        _LOGGER.debug(
            "Logged in to the router (%s auth)", "JWT" if self._token else "hash"
        )

    async def _request(
        self, actions: list[dict[str, Any]], *, priority: bool = False
    ) -> dict[str, Any]:
        request_id = self._request_id
        # The UI wraps its counter back to 1, never 0 (0 is the login).
        self._request_id = request_id + 1 if request_id < UINT_MAX else 1
        cnonce = secrets.randbelow(UINT_MAX)
        body = {
            "request": {
                "id": request_id,
                "session-id": self._session_id,
                "priority": priority,
                "actions": actions,
                "cnonce": cnonce,
                "auth-key": self._auth_key(request_id, cnonce),
            }
        }
        try:
            async with self._http.post(
                self._url,
                data={"req": json.dumps(body, separators=(",", ":"))},
                timeout=self._timeout,
            ) as resp:
                if resp.status != 200:
                    raise TeliaCoaxApiError(f"The router answered HTTP {resp.status}")
                raw = await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise TeliaCoaxConnectionError(
                f"Could not reach the router: {err!r}"
            ) from err

        try:
            reply = json.loads(raw.decode("utf-8", errors="replace"))["reply"]
            code = _code(reply["error"])
        except (ValueError, KeyError, TypeError) as err:
            raise TeliaCoaxApiError("The router sent a reply that is not XMO JSON") from err

        if code in SESSION_ERRORS:
            self._clear_session()
            raise _SessionExpired(_describe(reply["error"]))
        if code in AUTH_ERRORS:
            self._clear_session()
            raise TeliaCoaxAuthError("Wrong username or password")
        if code in RATE_LIMIT_ERRORS:
            self._clear_session()
            raise TeliaCoaxRateLimitError(_describe(reply["error"]))
        if code not in (XMO_REQUEST_NO_ERR, XMO_REQUEST_ACTION_ERR):
            raise TeliaCoaxApiError(f"Router error: {_describe(reply['error'])}")
        return reply


def _code(error: Any) -> int | None:
    if isinstance(error, Mapping):
        code = error.get("code")
        if isinstance(code, int):
            return code
    return None


def _describe(error: Any) -> str:
    if isinstance(error, Mapping):
        return f"{error.get('description')} ({error.get('code')})"
    return repr(error)


def _first_action(reply: Mapping[str, Any]) -> Mapping[str, Any]:
    actions = reply.get("actions")
    if isinstance(actions, list) and actions and isinstance(actions[0], Mapping):
        return actions[0]
    raise TeliaCoaxApiError("The router's reply has no action result")


def _unwrap(value: Any) -> Any:
    """Undo the single-key wrapper the router puts around object values."""
    if isinstance(value, Mapping) and len(value) == 1:
        return next(iter(value.values()))
    return value


def _collect_values(paths: list[str], reply: Mapping[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for action in reply.get("actions") or []:
        if not isinstance(action, Mapping):
            continue
        index = action.get("id")
        if not isinstance(index, int) or not 0 <= index < len(paths):
            continue
        path = paths[index]
        if _code(action.get("error")) != XMO_NO_ERR:
            _LOGGER.debug("No value for %s: %s", path, _describe(action.get("error")))
            continue
        callbacks = action.get("callbacks")
        if not isinstance(callbacks, list) or not callbacks:
            continue
        params = callbacks[0].get("parameters") if isinstance(callbacks[0], Mapping) else None
        if isinstance(params, Mapping) and "value" in params:
            values[path] = _unwrap(params["value"])
    return values
