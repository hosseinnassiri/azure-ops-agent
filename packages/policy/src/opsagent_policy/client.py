"""Minimal OPA REST client. Fails closed: any transport or shape error is a deny."""

import logging
from typing import Any, cast

import httpx

from opsagent_policy.models import AuthzInput, Decision

log = logging.getLogger(__name__)

DECISION_PATH = "/v1/data/opsagent/authz/decision"


class OpaError(RuntimeError):
    """Raised when OPA cannot be reached or returns an unexpected payload."""


class OpaClient:
    def __init__(self, base_url: str, *, client: httpx.Client | None = None, timeout: float = 2.0):
        self._client = client or httpx.Client(base_url=base_url, timeout=timeout)

    def evaluate(self, authz_input: AuthzInput) -> Decision:
        """Ask OPA whether a tool call is allowed. Raises ``OpaError`` on failure."""
        try:
            resp = self._client.post(
                DECISION_PATH,
                json={"input": authz_input.model_dump(mode="json", exclude_none=True)},
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise OpaError(f"OPA request failed: {exc}") from exc
        body = cast(dict[str, Any], resp.json())
        result = body.get("result")
        if not isinstance(result, dict):
            raise OpaError("OPA returned no decision (is the opsagent.authz bundle loaded?)")
        return Decision.model_validate(result)

    def decide(self, authz_input: AuthzInput) -> Decision:
        """Like ``evaluate`` but never raises: an error becomes a logged deny."""
        try:
            decision = self.evaluate(authz_input)
        except OpaError as exc:
            log.warning("authz fail-closed", extra={"run_id": authz_input.run.id})
            return Decision(allow=False, reasons=[f"policy engine unavailable: {exc}"])
        log.info(
            "authz decision",
            extra={"run_id": authz_input.run.id},
        )
        return decision

    def close(self) -> None:
        self._client.close()
