"""Read-only tool for a workload's Azure Monitor health model (M7).

Each workload environment has one model, ``hm-<workload>-<env>`` in ``rg-<workload>-<env>``,
whose root entity has the model's name (``infra/modules/health-model.bicep``). The tool reads
the entities (``properties.healthState`` and each signal's ``status``) and the root's state
transitions (``getHistory``) through ARM, as the agent's identity (Reader is enough).

The ARM calls are plain callables, so tests need no Azure.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
from langchain_core.tools import BaseTool, StructuredTool

API_VERSION = "2026-11-01"
HEALTHY = "Healthy"
NOT_FOUND = 404

ArmGet = Callable[[str], dict[str, Any] | None]
"""GET a path under https://management.azure.com (with api-version); None on 404."""
ArmPost = Callable[[str, dict[str, Any]], dict[str, Any]]


def model_path(subscription_id: str, workload: str, environment: str) -> str:
    rg = f"rg-{workload}-{environment}"
    return (
        f"/subscriptions/{subscription_id}/resourceGroups/{rg}"
        f"/providers/Microsoft.CloudHealth/healthmodels/hm-{workload}-{environment}"
    )


def _obj(x: object) -> dict[str, Any]:
    return cast(dict[str, Any], x) if isinstance(x, dict) else {}


def _objs(x: object) -> list[dict[str, Any]]:
    return [_obj(i) for i in cast(list[object], x)] if isinstance(x, list) else []


def _props(entity: dict[str, Any]) -> dict[str, Any]:
    return _obj(entity.get("properties"))


def _signals(entity: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for kind, raw in _obj(_props(entity).get("signalGroups")).items():
        group = _obj(raw)
        for s in _objs(group.get("signals")):
            status = _obj(s.get("status"))
            out.append(
                {
                    "entity_group": kind,
                    "name": s.get("name"),
                    "display_name": s.get("displayName"),
                    "state": status.get("healthState", "Unknown"),
                    "value": status.get("value"),
                }
            )
        rh_status = _obj(_obj(group.get("resourceHealth")).get("status"))
        if rh_status:
            out.append(
                {
                    "entity_group": kind,
                    "name": "resource-health",
                    "display_name": "Azure Resource Health",
                    "state": rh_status.get("healthState", "Unknown"),
                    "value": None,
                }
            )
    return out


def read_health_state(
    get: ArmGet,
    post: ArmPost | None,
    subscription_id: str,
    workload: str,
    environment: str,
    *,
    hours: int = 24,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The model's root state, every entity that is not Healthy with the signals that are
    not Healthy, and the root's transitions over the last ``hours``."""
    base = model_path(subscription_id, workload, environment)
    name = base.rsplit("/", 1)[1]
    if get(f"{base}?api-version={API_VERSION}") is None:
        return {
            "model": name,
            "found": False,
            "note": f"no health model {name} (the workload has none yet, or it is turned off)",
        }
    listing = get(f"{base}/entities?api-version={API_VERSION}") or {}
    entities = _objs(listing.get("value"))
    root = next((e for e in entities if e.get("name") == name), None)

    def state(e: dict[str, Any]) -> str:
        return str(_props(e).get("healthState") or "Unknown")

    not_healthy = [
        {
            "name": e.get("name"),
            "display_name": _props(e).get("displayName"),
            "state": state(e),
            "impact": _props(e).get("impact", "Standard"),
            "signals": [s for s in _signals(e) if s["state"] != HEALTHY],
        }
        for e in entities
        if e is not root and state(e) != HEALTHY
    ]
    out: dict[str, Any] = {
        "model": name,
        "found": True,
        "state": state(root) if root else "Unknown",
        "entities": len(entities),
        "not_healthy": not_healthy,
    }
    if post is not None and root is not None:
        end = now or datetime.now(UTC)
        start = end - timedelta(hours=max(1, min(hours, 720)))
        try:
            hist = post(
                f"{base}/entities/{name}/getHistory?api-version={API_VERSION}",
                {"startAt": start.isoformat(), "endAt": end.isoformat()},
            )
            out["root_history"] = [
                {
                    "at": h.get("occurredAt"),
                    "from": h.get("previousState"),
                    "to": h.get("newState"),
                }
                for h in _objs(hist.get("history"))
            ][-50:]
        except Exception as exc:  # history is extra context; the state still answers
            out["root_history_error"] = str(exc)[:300]
        # Deploys annotate the root (deploy-rg-stack), so a state change can be read
        # against the deploy that preceded it.
        try:
            notes = post(
                f"{base}/entities/{name}/getDataAnnotations?api-version={API_VERSION}",
                {"startAt": start.isoformat(), "endAt": end.isoformat()},
            )
            out["annotations"] = [
                {
                    "at": a.get("createdAt"),
                    "description": a.get("description"),
                    "details": a.get("annotationDetails") or {},
                }
                for a in _objs(notes.get("annotations"))
            ][-20:]
        except Exception as exc:
            out["annotations_error"] = str(exc)[:300]
    return out


def make_health_tools(get: ArmGet, post: ArmPost | None, subscription_id: str) -> list[BaseTool]:
    def health_state(workload: str, environment: str, hours: int = 24) -> str:
        """Current health of a workload environment from its Azure Monitor health model
        hm-<workload>-<environment>: the root state (Healthy, Degraded, Unhealthy or
        Unknown), every entity that is not Healthy with the signals that make it so (Resource
        Health, metrics), and the root's state changes and deploy annotations (commit, run)
        over the last ``hours`` (1 to 720). Signals use 5-minute windows: a fixed fault
        shows for 5 to 10 more minutes.
        Start alert triage and post-deploy checks here; Unknown right after a deploy is
        normal for about 15 minutes. Read-only."""
        return json.dumps(
            read_health_state(
                get, post, subscription_id, workload.strip(), environment.strip(), hours=hours
            ),
            default=str,
        )

    return [StructuredTool.from_function(health_state)]


ARM = "https://management.azure.com"


def arm_client(token: Callable[[], str], timeout: float = 30.0) -> tuple[ArmGet, ArmPost]:
    """GET and POST callables against ARM with a bearer token from ``token()`` (for example
    ``lambda: credential.get_token("https://management.azure.com/.default").token``)."""

    def headers() -> dict[str, str]:
        return {"Authorization": f"Bearer {token()}", "Content-Type": "application/json"}

    def get(path: str) -> dict[str, Any] | None:
        r = httpx.get(ARM + path, headers=headers(), timeout=timeout)
        if r.status_code == NOT_FOUND:
            return None
        r.raise_for_status()
        out: dict[str, Any] = r.json()
        # Follow nextLink for lists (entities of a large model).
        items = list(out.get("value") or [])
        nxt = out.get("nextLink")
        while nxt:
            r = httpx.get(nxt, headers=headers(), timeout=timeout)
            r.raise_for_status()
            page = r.json()
            items.extend(page.get("value") or [])
            nxt = page.get("nextLink")
        if "value" in out:
            out["value"] = items
        return out

    def post(path: str, body: dict[str, Any]) -> dict[str, Any]:
        r = httpx.post(ARM + path, headers=headers(), json=body, timeout=timeout)
        r.raise_for_status()
        return r.json() if r.content else {}

    return get, post
