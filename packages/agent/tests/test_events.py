import json
from datetime import UTC, datetime, timedelta

from opsagent_agent.events import Debouncer, parse_message
from opsagent_agent.feedback import ScanTarget, parse_target

SUB = "/subscriptions/00000000-0000-0000-0000-000000000000"
APP = f"{SUB}/resourceGroups/rg-pilot-dev/providers/Microsoft.App/containerApps/ca-pilot-dev"


def change(subject: str = APP, op: str = "Microsoft.App/containerApps/write", **claims: str):
    return {
        "id": "1",
        "eventType": "Microsoft.Resources.ResourceWriteSuccess",
        "subject": subject,
        "eventTime": "2026-12-07T14:00:00Z",
        "data": {"operationName": op, "status": "Succeeded", "claims": claims},
    }


def alert(condition: str = "Fired", target: str = APP):
    return {
        "trigger": "alert",
        "payload": {
            "schemaId": "azureMonitorCommonAlertSchema",
            "data": {
                "essentials": {
                    "alertRule": "alert-pilot-dev-api-5xx",
                    "monitorCondition": condition,
                    "alertTargetIDs": [target.lower()],
                }
            },
        },
    }


def test_portal_change_on_a_workload_is_a_change() -> None:
    ev = parse_message(json.dumps(change(name="aramis@example.com")))
    assert ev.kind == "change"
    assert ev.target == ScanTarget("pilot", "dev")
    assert "aramis@example.com" in ev.detail


def test_pipeline_and_bookkeeping_writes_are_ignored() -> None:
    mirid = f"{SUB}/resourcegroups/rg-opsagent-identity/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-deploy-pilot-dev"
    assert parse_message(change(xms_mirid=mirid)).kind == "ignored"
    vend = mirid.replace("id-deploy-pilot-dev", "id-vend")
    assert parse_message(change(xms_mirid=vend)).kind == "ignored"
    dep = f"{SUB}/resourceGroups/rg-pilot-dev/providers/Microsoft.Resources/deployments/x"
    assert parse_message(change(dep, "Microsoft.Resources/deployments/write")).kind == "ignored"
    # another managed identity (not the pipeline) is a change
    other = mirid.replace("id-deploy-pilot-dev", "id-pilot-dev")
    assert parse_message(change(xms_mirid=other)).kind == "change"


def test_non_workload_groups_are_ignored() -> None:
    for rg in ("rg-sandbox", "rg-opsagent", "rg-pilot-qa"):
        subject = APP.replace("rg-pilot-dev", rg)
        assert parse_message(change(subject)).kind == "ignored"
    # the resource group itself (no trailing path) counts
    assert parse_message(change(f"{SUB}/resourceGroups/rg-pilot-prd")).target == ScanTarget(
        "pilot", "prd"
    )


def test_alerts() -> None:
    ev = parse_message(json.dumps(alert()))
    assert ev.kind == "alert"
    assert ev.target == ScanTarget("pilot", "dev")
    assert parse_message(alert("Resolved")).kind == "ignored"
    assert parse_message(alert(target=APP.replace("rg-pilot-dev", "rg-sandbox"))).kind == "ignored"


def test_garbage_is_ignored_not_raised() -> None:
    for body in ("nope", "[]", "42", json.dumps({"eventType": "x"}), b"\xff"):
        assert parse_message(body).kind == "ignored"
    assert parse_message(json.dumps([change()])).kind == "change"  # batched


def test_debouncer_waits_for_quiet_or_max_wait() -> None:
    d = Debouncer(quiet=timedelta(minutes=3), max_wait=timedelta(minutes=15))
    t0 = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)
    dev, test = ScanTarget("pilot", "dev"), ScanTarget("pilot", "test")
    d.add(dev, t0)
    d.add(dev, t0 + timedelta(minutes=2))
    d.add(test, t0 + timedelta(minutes=1))
    assert d.ready(t0 + timedelta(minutes=4)) == [test]
    assert d.ready(t0 + timedelta(minutes=5)) == [dev]
    # a steady stream still runs after max_wait
    for m in range(0, 16, 2):
        d.add(dev, t0 + timedelta(minutes=20 + m))
    assert d.ready(t0 + timedelta(minutes=35)) == [dev]
    d.add(test, t0)
    assert d.ready(t0, flush=True) == [test]


def test_parse_target() -> None:
    assert parse_target("pilot/dev") == ScanTarget("pilot", "dev")
    assert parse_target("my-app-prd") == ScanTarget("my-app", "prd")
    for bad in ("pilot", "pilot/qa", "/dev", "Pilot Dev"):
        try:
            parse_target(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
