import hashlib
import hmac
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opsagent_api.main import create_app
from opsagent_core import Settings

SECRET = "s3cret"  # noqa: S105 - test value


def _settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # pyright: ignore[reportCallIssue]


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _comment(text: str, login: str = "aramis", kind: str = "User", pr: bool = False) -> bytes:
    issue: dict[str, Any] = {"number": 12}
    if pr:
        issue["pull_request"] = {"url": "x"}
    return json.dumps(
        {
            "action": "created",
            "issue": issue,
            "comment": {"body": text},
            "sender": {"login": login, "type": kind},
        }
    ).encode()


def _post(client: TestClient, body: bytes, sig: str | None = None, event: str = "issue_comment"):
    headers = {"x-github-event": event, "x-github-delivery": "d1"}
    if sig is not None:
        headers["x-hub-signature-256"] = sig
    return client.post("/webhooks/github", content=body, headers=headers)


@pytest.fixture
def sent() -> list[str]:
    return []


@pytest.fixture
def client(sent: list[str]) -> TestClient:
    return TestClient(create_app(_settings(github_webhook_secret=SECRET), sent.append))


def test_a_signed_command_is_queued(client: TestClient, sent: list[str]) -> None:
    body = _comment("Looks drifted.\n/fix now please")
    res = _post(client, body, _sign(body))
    assert res.status_code == 202
    assert res.json() == {"status": "queued"}
    assert json.loads(sent[0]) == {
        "trigger": "command",
        "command": "fix",
        "args": "now please",
        "actor": "aramis",
        "number": 12,
        "kind": "issue",
        "delivery": "d1",
    }


@pytest.mark.parametrize("command", ["approve", "reject"])
def test_approval_commands_are_queued(client: TestClient, sent: list[str], command: str) -> None:
    body = _comment(f"/{command} not now")
    _post(client, body, _sign(body))
    assert json.loads(sent[0])["command"] == command


def test_a_pr_comment_is_a_pr_thread(client: TestClient, sent: list[str]) -> None:
    body = _comment("/explain", pr=True)
    _post(client, body, _sign(body))
    assert json.loads(sent[0])["kind"] == "pr"


@pytest.mark.parametrize("sig", [None, "sha256=deadbeef", "md5=abc"])
def test_a_bad_or_missing_signature_is_refused(
    client: TestClient, sent: list[str], sig: Any
) -> None:
    assert _post(client, _comment("/fix"), sig).status_code == 401
    assert sent == []


def test_a_signature_made_with_another_secret_is_refused(client: TestClient) -> None:
    body = _comment("/fix")
    assert _post(client, body, _sign(body, "other")).status_code == 401


def test_without_a_configured_secret_nothing_is_accepted(sent: list[str]) -> None:
    c = TestClient(create_app(_settings(), sent.append))
    body = _comment("/fix")
    assert _post(c, body, _sign(body, "")).status_code == 503
    assert sent == []


@pytest.mark.parametrize(
    "body",
    [
        _comment("just a comment"),
        _comment("/format-disk"),
        _comment("```\n/fix\n```"),
        _comment("/fix", login="opsagent-bot[bot]", kind="Bot"),
    ],
)
def test_only_commands_from_people_are_queued(
    client: TestClient, sent: list[str], body: bytes
) -> None:
    res = _post(client, body, _sign(body))
    assert res.status_code == 202
    assert res.json() == {"status": "ignored"}
    assert sent == []


def test_other_events_are_ignored(client: TestClient, sent: list[str]) -> None:
    body = _comment("/fix")
    assert _post(client, body, _sign(body), event="push").json() == {"status": "ignored"}
    assert sent == []


def test_a_signed_body_that_is_not_json_is_ignored(client: TestClient) -> None:
    body = b"not json"
    assert _post(client, body, _sign(body)).json() == {"status": "ignored"}


def test_without_a_queue_a_command_is_a_503() -> None:
    c = TestClient(create_app(_settings(github_webhook_secret=SECRET)))
    body = _comment("/fix")
    assert _post(c, body, _sign(body)).status_code == 503
