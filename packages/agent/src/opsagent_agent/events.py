"""Event triggers (M5): messages on the ``agent-triggers`` Service Bus queue start jobs.

Two sources write to the queue (``infra/governance``, module ``events``):

- **Resource changes.** An Event Grid subscription on the subscription forwards
  ``ResourceWriteSuccess`` and ``ResourceDeleteSuccess`` events (Event Grid schema) for
  workload resource groups. A change made outside the pipeline is drift, so it starts a
  ``drift-check`` of that one workload environment. Changes made by the deploy identities
  (``id-deploy-*``, ``id-vend``) are the pipeline's own and are dropped here.
- **Alerts.** An alert processing rule adds the agent's action group to every fired alert;
  the action group calls a Logic App that puts ``{"trigger": "alert", "payload": <common
  alert schema>}`` on the queue. A fired alert on a workload resource group starts
  ``alert-triage`` at once (it still finds the alert itself in Resource Graph, so a lost
  message only delays triage until the hourly fallback run).

A portal edit writes several events in a few seconds, so changes are debounced per target:
one ``drift-check`` once a target has been quiet for a few minutes.

- **Commands.** A person's ``/fix``, ``/pause`` or ``/resume`` in an issue or PR comment
  reaches the queue through the GitHub webhook receiver (opsagent_api.github_hooks) as
  ``{"trigger": "command", ...}``. The ``command`` job asks OPA whether that login may.
- **Wakeups.** ``schedule_wakeup`` (opsagent_agent.wakeups) puts ``{"trigger": "wakeup",
  "wake_id": ...}`` on the queue as a scheduled message. It starts the ``wakeup`` job, a
  read-only run on the conversation that asked. The message carries only the id: what the
  agent wrote stays in the wakeup document.

Nothing here trusts the message beyond routing: the job that runs reads Azure itself.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal, cast

from opsagent_agent.commands import Command, from_message
from opsagent_agent.feedback import ScanTarget

WORKLOAD_RG = re.compile(
    r"/resourcegroups/rg-([a-z][a-z0-9-]*)-(dev|test|prd)(?:/|$)", re.IGNORECASE
)
CHANGE_EVENTS = (
    "Microsoft.Resources.ResourceWriteSuccess",
    "Microsoft.Resources.ResourceDeleteSuccess",
)
WAKE_ID = re.compile(r"[0-9a-f]{12}")
PIPELINE_IDENTITY = re.compile(r"/userassignedidentities/(id-deploy-[a-z0-9-]+|id-vend)$", re.I)
# Writes that are not changes to a workload's resources: deployments and stacks (the
# pipeline's bookkeeping), and alert state the agent itself or Azure Monitor changes.
IGNORED_OPERATIONS = (
    "microsoft.resources/deployments/",
    "microsoft.resources/deploymentstacks/",
    "microsoft.alertsmanagement/",
    "microsoft.insights/activitylogalerts/",
)

Kind = Literal["change", "alert", "wakeup", "command", "ignored"]


@dataclass(frozen=True)
class TriggerEvent:
    kind: Kind
    target: ScanTarget | None = None
    detail: str = ""
    wake_id: str = ""
    command: Command | None = None


def _target(resource_id: str) -> ScanTarget | None:
    m = WORKLOAD_RG.search(resource_id)
    return ScanTarget(m.group(1).lower(), m.group(2).lower()) if m else None


def _change(event: Mapping[str, Any]) -> TriggerEvent:
    subject = str(event.get("subject") or "")
    data = cast(Mapping[str, Any], event.get("data") or {})
    op = str(data.get("operationName") or "")
    target = _target(subject)
    if target is None:
        return TriggerEvent("ignored", detail=f"not a workload resource group: {subject}")
    if op.lower().startswith(IGNORED_OPERATIONS):
        return TriggerEvent("ignored", target, f"operation {op}")
    claims = cast(Mapping[str, Any], data.get("claims") or {})
    caller = str(claims.get("xms_mirid") or "")
    if PIPELINE_IDENTITY.search(caller):
        return TriggerEvent("ignored", target, f"pipeline change by {caller.rsplit('/', 1)[-1]}")
    who = claims.get("name") or claims.get("appid") or "unknown caller"
    return TriggerEvent("change", target, f"{op or event.get('eventType')} by {who}")


def _alert(payload: Mapping[str, Any]) -> TriggerEvent:
    data = cast(Mapping[str, Any], payload.get("data") or {})
    ess = cast(Mapping[str, Any], data.get("essentials") or {})
    rule = str(ess.get("alertRule") or "alert")
    if str(ess.get("monitorCondition") or "Fired") != "Fired":
        return TriggerEvent("ignored", detail=f"{rule} resolved")
    for rid in cast(list[str], ess.get("alertTargetIDs") or []):
        target = _target(str(rid))
        if target is not None:
            return TriggerEvent("alert", target, f"{rule} fired")
    return TriggerEvent("ignored", detail=f"{rule}: not on a workload resource group")


def parse_message(  # noqa: PLR0911
    body: str | bytes | Mapping[str, Any],
) -> TriggerEvent:
    """Route one queue message. Anything unknown or malformed is ignored, never raised."""
    try:
        raw: Any = json.loads(body) if isinstance(body, str | bytes) else body
    except ValueError:
        return TriggerEvent("ignored", detail="not JSON")
    if isinstance(raw, list) and raw:  # Event Grid may batch; we route on the first
        raw = cast(list[Any], raw)[0]
    if not isinstance(raw, Mapping):
        return TriggerEvent("ignored", detail="not an object")
    msg = cast(Mapping[str, Any], raw)
    if msg.get("trigger") == "wakeup":
        wake_id = str(msg.get("wake_id") or "")
        if WAKE_ID.fullmatch(wake_id):
            return TriggerEvent("wakeup", detail=f"wakeup {wake_id}", wake_id=wake_id)
        return TriggerEvent("ignored", detail="wakeup without a valid id")
    if msg.get("trigger") == "command":
        cmd = from_message(msg)
        if cmd is None:
            return TriggerEvent("ignored", detail="command that is not well formed")
        return TriggerEvent("command", detail=f"/{cmd.command} by {cmd.actor}", command=cmd)
    if msg.get("trigger") == "alert" and isinstance(msg.get("payload"), Mapping):
        return _alert(cast(Mapping[str, Any], msg["payload"]))
    if msg.get("eventType") in CHANGE_EVENTS:
        return _change(msg)
    return TriggerEvent("ignored", detail=f"unknown message {str(msg.get('eventType', ''))!r}")


@dataclass
class Debouncer:
    """Collects change events per target; a target is ready once it has been quiet for
    ``quiet`` or has waited ``max_wait`` since its first event."""

    quiet: timedelta = timedelta(minutes=3)
    max_wait: timedelta = timedelta(minutes=15)
    pending: dict[ScanTarget, tuple[datetime, datetime]] = field(
        default_factory=dict[ScanTarget, tuple[datetime, datetime]]
    )

    def add(self, target: ScanTarget, now: datetime) -> None:
        first, _ = self.pending.get(target, (now, now))
        self.pending[target] = (first, now)

    def ready(self, now: datetime, *, flush: bool = False) -> list[ScanTarget]:
        out = [
            t
            for t, (first, last) in self.pending.items()
            if flush or now - last >= self.quiet or now - first >= self.max_wait
        ]
        for t in out:
            del self.pending[t]
        return sorted(out, key=lambda t: (t.workload, t.environment))


class QueueSource:
    """Receives messages from the agent-triggers queue as the agent's identity (Azure
    Service Bus Data Receiver on rg-opsagent, from infra/bootstrap). A message is completed
    once it is read: losing one only delays the work to the next scheduled run."""

    def __init__(self, namespace: str, queue: str, credential: Any) -> None:
        from azure.servicebus import ServiceBusClient  # noqa: PLC0415 - optional at import

        host = namespace if "." in namespace else f"{namespace}.servicebus.windows.net"
        self._client = ServiceBusClient(host, credential)
        self._receiver = self._client.get_queue_receiver(queue_name=queue)

    def receive(self, max_wait: float) -> list[str]:
        out: list[str] = []
        msgs = self._receiver.receive_messages(max_message_count=50, max_wait_time=max_wait)
        for m in msgs:
            out.append(str(m))
            self._receiver.complete_message(m)
        return out

    def close(self) -> None:
        self._receiver.close()
        self._client.close()
