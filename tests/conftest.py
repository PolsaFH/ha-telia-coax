"""A fake Telia coax router, speaking the same XMO JSON protocol as the real one.

It answers from tests/fixtures/router.json (recorded from a real F@st 3890 v3,
anonymised) and checks every request the way the router's protocol requires:
the hashed login, then either the JWT or the per-request hash, the session
id and the request counter.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
from pathlib import Path
from typing import Any

import pytest
import pytest_socket
from aiohttp import web

FIXTURE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "router.json").read_text()
)
FIXTURE.pop("_comment", None)

USERNAME = "admin"
PASSWORD = "correct horse æøå"
ROUTER_MAC = "02:00:00:00:00:ff"

REQUEST_NO_ERR = {"code": 16777216, "description": "XMO_REQUEST_NO_ERR"}
INVALID_SESSION = {"code": 16777219, "description": "XMO_INVALID_SESSION_ERR"}
AUTH_ERR = {"code": 16777224, "description": "XMO_AUTHENTICATION_ERR"}
LOGIN_RETRY = {"code": 16777225, "description": "XMO_LOGIN_RETRY_ERR"}
REQUEST_ID_ERR = {"code": 16777234, "description": "XMO_REQUEST_ID_ERR"}
REQUEST_ACTION_ERR = {"code": 16777237, "description": "XMO_REQUEST_ACTION_ERR"}
NO_ERR = {"code": 16777239, "description": "XMO_NO_ERR"}
UNKNOWN_PATH = {"code": 16777243, "description": "XMO_UNKNOWN_PATH_ERR"}


def _sha512(text: str) -> str:
    return hashlib.sha512(text.encode("utf-8")).hexdigest()


def expected_key(
    user: str, password: str, nonce: str, request_id: int, cnonce: int
) -> str:
    """The auth-key, written out from the router's gui-api.js.

    Deliberately not imported from api.py, so a mistake there is caught.
    """
    ha1 = _sha512(f"{user}:{nonce}:{_sha512(password)}")
    return _sha512(f"{ha1}:{request_id}:{cnonce}:JSON:/cgi/json-req")


def _node_name(path: str) -> str:
    """The key the router wraps an object value in: the last node's name."""
    return re.sub(r"\[.*\]$", "", path.rsplit("/", 1)[-1])


def _reply(
    body: dict[str, Any],
    error: dict[str, Any],
    actions: list[dict[str, Any]],
    token: str = "",
) -> dict[str, Any]:
    return {
        "uid": 0,
        "id": body.get("id"),
        "error": error,
        "actions": actions,
        "events": [],
        "auth": {"token": token},
    }


def _failed(action_id: int, error: dict[str, Any]) -> dict[str, Any]:
    return {"uid": 1, "id": action_id, "error": error, "callbacks": []}


class FakeRouter:
    """Implements logIn, getValue and logOut on POST /cgi/json-req."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = copy.deepcopy(FIXTURE)
        self.users: dict[str, str] = {USERNAME: PASSWORD, "guest": ""}
        self.issue_token = True  # newer firmware: JWT after login
        self.rate_limited = False
        self.raw_reply: str | None = None  # answer with this text instead
        self.host = ""
        self.login_attempts = 0
        self.logins = 0
        self.logouts = 0
        self.requests: list[dict[str, Any]] = []
        self.sessions: dict[int, dict[str, Any]] = {}
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        app = web.Application()
        app.router.add_post("/cgi/json-req", self._handle)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.host = f"127.0.0.1:{self._runner.addresses[0][1]}"

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    def expire_sessions(self) -> None:
        self.sessions.clear()

    @property
    def read_paths(self) -> list[str]:
        """Every xpath any getValue asked for."""
        return [
            action["xpath"]
            for request in self.requests
            for action in request["actions"]
            if action.get("method") == "getValue"
        ]

    async def _handle(self, request: web.Request) -> web.Response:
        form = await request.post()
        body = json.loads(form["req"])["request"]
        self.requests.append(body)
        if self.raw_reply is not None:
            return web.Response(text=self.raw_reply, content_type="text/html")
        return web.json_response({"reply": self._answer(body)})

    def _answer(self, body: dict[str, Any]) -> dict[str, Any]:
        actions = body["actions"]
        if actions and actions[0].get("method") == "logIn":
            return self._login(body, actions[0])

        session = self.sessions.get(body["session-id"])
        if session is None:
            return _reply(body, INVALID_SESSION, [])
        if body["id"] != session["next_id"]:
            return _reply(body, REQUEST_ID_ERR, [])
        expected = session["token"] or expected_key(
            session["user"],
            self.users.get(session["user"], ""),
            session["nonce"],
            body["id"],
            body["cnonce"],
        )
        if body["auth-key"] != expected:
            return _reply(body, INVALID_SESSION, [])
        session["next_id"] += 1

        results = [self._action(body["session-id"], session, a) for a in actions]
        failed = any(r["error"] != NO_ERR for r in results)
        return _reply(body, REQUEST_ACTION_ERR if failed else REQUEST_NO_ERR, results)

    def _login(self, body: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
        self.login_attempts += 1
        assert body["id"] == 0 and body["session-id"] == 0
        if self.rate_limited:
            return _reply(body, REQUEST_ACTION_ERR, [_failed(0, LOGIN_RETRY)])
        user = action["parameters"]["user"]
        password = self.users.get(user)
        if password is None or body["auth-key"] != expected_key(
            user, password, "", 0, body["cnonce"]
        ):
            return _reply(body, REQUEST_ACTION_ERR, [_failed(0, AUTH_ERR)])

        session_id = secrets.randbelow(2**31) + 1
        nonce = str(secrets.randbelow(2**32))
        token = secrets.token_urlsafe(24) if self.issue_token else ""
        self.sessions[session_id] = {
            "user": user,
            "nonce": nonce,
            "token": token,
            "next_id": 1,
        }
        self.logins += 1
        callback = {
            "uid": 1,
            "result": NO_ERR,
            "xpath": "Device",
            "parameters": {"id": session_id, "nonce": nonce},
        }
        return _reply(
            body,
            REQUEST_NO_ERR,
            [{"uid": 1, "id": 0, "error": NO_ERR, "callbacks": [callback]}],
            token=token,
        )

    def _action(
        self, session_id: int, session: dict[str, Any], action: dict[str, Any]
    ) -> dict[str, Any]:
        if action.get("method") == "logOut":
            self.sessions.pop(session_id, None)
            self.logouts += 1
            return {"uid": 1, "id": action["id"], "error": NO_ERR, "callbacks": []}

        path = action.get("xpath")
        if (
            action.get("method") != "getValue"
            or path not in self.values
            or session["user"] == "guest"  # like the real guest account
        ):
            return _failed(action["id"], UNKNOWN_PATH)

        value = copy.deepcopy(self.values[path])
        if isinstance(value, dict):
            value = {_node_name(path): value}
        callback = {
            "uid": 1,
            "result": NO_ERR,
            "xpath": path,
            "parameters": {"value": value},
        }
        return {"uid": 1, "id": action["id"], "error": NO_ERR, "callbacks": [callback]}


@pytest.fixture(autouse=True)
def _allow_local_sockets(socket_enabled):
    """The fake router listens on 127.0.0.1."""
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.fixture
async def router(_allow_local_sockets):
    fake = FakeRouter()
    await fake.start()
    yield fake
    await fake.stop()
