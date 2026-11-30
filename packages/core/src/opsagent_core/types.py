"""Small enums and value types shared across packages."""

from enum import StrEnum


class Environment(StrEnum):
    """Target environments. Only ``sandbox`` is writable by the agent identity."""

    SANDBOX = "sandbox"
    DEV = "dev"
    TEST = "test"
    PROD = "prod"


class Trigger(StrEnum):
    """What started a run."""

    CHAT = "chat"
    SCHEDULE = "schedule"
    ALERT = "alert"
    ISSUE = "issue"
