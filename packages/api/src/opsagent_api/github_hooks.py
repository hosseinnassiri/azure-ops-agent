"""GitHub App webhook receiver (M10 slice 3).

It only checks who is calling and forwards: verify the HMAC signature, turn a ``/command``
comment from a person into one queue message, answer. It makes no policy decision and calls
no model, so it can stay small and answer inside GitHub's 10 seconds. Whether that login may
give that command is decided later, by OPA, in the ``command`` job (opsagent_agent.commands).
"""

import hashlib
import hmac
import json
import re
from collections.abc import Callable, Mapping
from typing import Any, cast

COMMANDS = ("fix", "explain", "approve", "reject", "stop", "pause", "resume")
"""The same list as opsagent_agent.commands.COMMANDS (the API image does not carry the agent)."""

_COMMAND_LINE = re.compile(r"^/([a-z][a-z-]*)(?:[ \t]+(.*))?$")

Send = Callable[[str], None]


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """``X-Hub-Signature-256``: ``sha256=`` and the HMAC of the raw body. Constant time."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def _command_in(comment: str) -> tuple[str, str] | None:
    fenced = False
    for line in comment.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            fenced = not fenced
        elif not fenced:
            match = _COMMAND_LINE.match(stripped)
            if match and match.group(1) in COMMANDS:
                return match.group(1), (match.group(2) or "").strip()
    return None


def command_message(event: str, payload: Mapping[str, Any], delivery: str) -> str | None:
    """The queue message for a new comment that holds a ``/command`` from a person, else None.
    Bots (including the agent's own App) are ignored so the agent cannot command itself."""
    if event != "issue_comment" or payload.get("action") != "created":
        return None
    comment = cast(Mapping[str, Any], payload.get("comment") or {})
    issue = cast(Mapping[str, Any], payload.get("issue") or {})
    sender = cast(Mapping[str, Any], payload.get("sender") or {})
    found = _command_in(str(comment.get("body") or ""))
    number = issue.get("number")
    login = str(sender.get("login") or "")
    if (
        found is None
        or sender.get("type") != "User"
        or not login
        or not isinstance(number, int)
        or isinstance(number, bool)
    ):
        return None
    return json.dumps(
        {
            "trigger": "command",
            "command": found[0],
            "args": found[1][:200],
            "actor": login,
            "number": number,
            "kind": "pr" if issue.get("pull_request") else "issue",
            "delivery": delivery,
        }
    )


def queue_sender(namespace: str, queue: str, credential: Any) -> Send:
    """Puts a message on the ``agent-triggers`` queue (Service Bus Data Sender)."""
    host = namespace if "." in namespace else f"{namespace}.servicebus.windows.net"

    def send(body: str) -> None:
        from azure.servicebus import ServiceBusClient, ServiceBusMessage  # noqa: PLC0415

        with (
            ServiceBusClient(host, credential) as client,
            client.get_queue_sender(queue_name=queue) as sender,
        ):
            sender.send_messages(ServiceBusMessage(body))

    return send
