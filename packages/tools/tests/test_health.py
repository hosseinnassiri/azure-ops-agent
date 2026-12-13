import json
from datetime import UTC, datetime
from typing import Any

from opsagent_tools import make_health_tools, read_health_state
from opsagent_tools.health import model_path

SUB = "00000000-0000-0000-0000-000000000000"
BASE = model_path(SUB, "pilot", "dev")


def entity(
    name: str, state: str, signals: list[dict[str, Any]] | None = None, **props: Any
) -> dict[str, Any]:
    p: dict[str, Any] = {"healthState": state, "displayName": name.title(), **props}
    if signals is not None:
        p["signalGroups"] = {
            "azureResource": {
                "signals": signals,
                "resourceHealth": {"enabled": "Enabled", "status": {"healthState": "Healthy"}},
            }
        }
    return {"name": name, "properties": p}


def sig(name: str, state: str, value: float | None) -> dict[str, Any]:
    return {"name": name, "displayName": name, "status": {"healthState": state, "value": value}}


ENTITIES = [
    entity("hm-pilot-dev", "Unhealthy"),
    entity(
        "api", "Unhealthy", [sig("api-5xx", "Unhealthy", 12), sig("api-restarts", "Healthy", 0)]
    ),
    entity("key-vault", "Healthy", []),
    entity("database", "Unknown", [sig("db-alive", "Unknown", None)], impact="Limited"),
]


class FakeArm:
    def __init__(self, entities: list[dict[str, Any]] | None) -> None:
        self.entities = entities
        self.posts: list[tuple[str, dict[str, Any]]] = []

    def get(self, path: str) -> dict[str, Any] | None:
        if self.entities is None:
            return None
        if "/entities?" in path:
            return {"value": self.entities}
        assert path.startswith(BASE)
        return {"name": "hm-pilot-dev"}

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self.posts.append((path, body))
        if "/getDataAnnotations" in path:
            return {
                "annotations": [
                    {
                        "createdAt": "2026-12-12T03:50:00Z",
                        "description": "Deployed stk-pilot-dev (pilot-dev) at abc1234",
                        "annotationDetails": {"event": "deploy", "commit": "abc1234"},
                    }
                ]
            }
        return {
            "history": [
                {
                    "occurredAt": "2026-12-12T04:00:00Z",
                    "previousState": "Healthy",
                    "newState": "Unhealthy",
                }
            ]
        }


def test_reports_root_state_and_unhealthy_entities() -> None:
    arm = FakeArm(ENTITIES)
    out = read_health_state(
        arm.get, arm.post, SUB, "pilot", "dev", now=datetime(2026, 12, 12, 5, tzinfo=UTC)
    )
    assert out["found"]
    assert out["state"] == "Unhealthy"
    names = [e["name"] for e in out["not_healthy"]]
    assert names == ["api", "database"]  # root and healthy entities left out
    api = out["not_healthy"][0]
    assert [s["name"] for s in api["signals"]] == ["api-5xx"]  # healthy signals and RH left out
    assert out["not_healthy"][1]["impact"] == "Limited"
    assert out["root_history"] == [
        {"at": "2026-12-12T04:00:00Z", "from": "Healthy", "to": "Unhealthy"}
    ]
    assert out["annotations"] == [
        {
            "at": "2026-12-12T03:50:00Z",
            "description": "Deployed stk-pilot-dev (pilot-dev) at abc1234",
            "details": {"event": "deploy", "commit": "abc1234"},
        }
    ]
    assert arm.posts[1][0].startswith(f"{BASE}/entities/hm-pilot-dev/getDataAnnotations")
    path, body = arm.posts[0]
    assert path.startswith(f"{BASE}/entities/hm-pilot-dev/getHistory")
    assert body["startAt"].startswith("2026-12-11T05:00")


def test_no_model_is_not_an_error() -> None:
    arm = FakeArm(None)
    out = read_health_state(arm.get, arm.post, SUB, "refdata", "dev")
    assert out == {
        "model": "hm-refdata-dev",
        "found": False,
        "note": "no health model hm-refdata-dev (the workload has none yet, or it is turned off)",
    }


def test_history_failure_keeps_the_state() -> None:
    arm = FakeArm(ENTITIES)

    def boom(path: str, body: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("403 Forbidden")

    out = read_health_state(arm.get, boom, SUB, "pilot", "dev")
    assert out["state"] == "Unhealthy"
    assert "403" in out["root_history_error"]
    assert "403" in out["annotations_error"]


def test_tool_is_read_only_json() -> None:
    arm = FakeArm(ENTITIES)
    (tool,) = make_health_tools(arm.get, arm.post, SUB)
    assert tool.name == "health_state"
    out = json.loads(tool.invoke({"workload": "pilot", "environment": "dev"}))
    assert out["model"] == "hm-pilot-dev"
