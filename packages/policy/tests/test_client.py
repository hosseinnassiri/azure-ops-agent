import json

import httpx
import pytest

from opsagent_core import Environment, Trigger
from opsagent_policy import AuthzInput, Decision, OpaClient, OpaError, RunInfo, Target, ToolCall


def _input() -> AuthzInput:
    return AuthzInput(
        run=RunInfo(id="r-1", trigger=Trigger.CHAT, requester="someone@example.com"),
        tool=ToolCall(name="sandbox_deploy", args={"path": "main.bicep"}),
        target=Target(scope="/subscriptions/x", environment=Environment.SANDBOX),
    )


def _client(handler: httpx.MockTransport) -> OpaClient:
    return OpaClient("http://opa", client=httpx.Client(base_url="http://opa", transport=handler))


def test_sends_spec_shaped_input_and_parses_decision() -> None:
    seen: dict[str, object] = {}

    def handle(req: httpx.Request) -> httpx.Response:
        seen["path"] = req.url.path
        seen["body"] = json.loads(req.content)
        return httpx.Response(
            200, json={"result": {"allow": True, "reasons": [], "requires_approval": False}}
        )

    d = _client(httpx.MockTransport(handle)).evaluate(_input())
    assert d == Decision(allow=True)
    assert seen["path"] == "/v1/data/opsagent/authz/decision"
    body = seen["body"]
    assert isinstance(body, dict)
    assert body["input"]["target"]["environment"] == "sandbox"
    # None values are left out: OPA treats null as truthy, which broke the budget rule.
    assert body["input"]["context"] == {"approved": False, "tokens_used": 0}


def test_missing_result_raises() -> None:
    c = _client(httpx.MockTransport(lambda _r: httpx.Response(200, json={})))
    with pytest.raises(OpaError, match="no decision"):
        c.evaluate(_input())


def test_decide_fails_closed_on_http_error() -> None:
    c = _client(httpx.MockTransport(lambda _r: httpx.Response(503)))
    d = c.decide(_input())
    assert d.allow is False
    assert "unavailable" in d.reasons[0]


def test_decide_passes_through() -> None:
    c = _client(
        httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={"result": {"allow": False, "reasons": ["nope"], "requires_approval": True}},
            )
        )
    )
    d = c.decide(_input())
    assert d.reasons == ["nope"]
    assert d.requires_approval is True
    c.close()
