"""GitHub App installation tokens for the agent in Azure (M8).

On a PC, ``gh`` and Git use aramis's own sign-in. In a Container Apps job there is no
sign-in, so the agent acts as the GitHub App ``opsagent-bot``: its private key sits in the
agent Key Vault (secret ``github-app-key``), read with the job's managed identity, and this
command mints a one-hour installation token from it. Tokens are cached until ten minutes
before they expire, so long runs (drift-nightly may take three hours) get a fresh one.

The image calls it from two places, never from the agent's tools:
- ``/opt/opsagent/bin/gh`` sets ``GH_TOKEN`` from it, then runs the real ``gh``
- Git's credential helper for github.com (``opsagent-github-token --git``)

Settings (environment): OPSAGENT_GITHUB_APP_ID, OPSAGENT_GITHUB_APP_INSTALLATION_ID,
OPSAGENT_KEYVAULT_URI, OPSAGENT_GITHUB_APP_KEY_SECRET (default github-app-key),
OPSAGENT_GITHUB_TOKEN_CACHE (default /run/opsagent/github-token.json).
"""

import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import jwt

API = "https://api.github.com"
VAULT_SCOPE = "https://vault.azure.net/.default"
REFRESH_MARGIN = 600  # seconds before expiry at which a cached token is replaced


@dataclass
class Token:
    value: str
    expires_at: float  # epoch seconds


def app_jwt(app_id: str, private_key: str, now: float) -> str:
    """The App's own JWT (RS256, at most ten minutes), backdated a minute for clock skew."""
    claims = {"iat": int(now) - 60, "exp": int(now) + 540, "iss": app_id}
    return jwt.encode(claims, private_key, algorithm="RS256")


def installation_token(
    client: httpx.Client, app_id: str, installation_id: str, private_key: str, now: float
) -> Token:
    resp = client.post(
        f"{API}/app/installations/{installation_id}/access_tokens",
        headers={
            "Authorization": f"Bearer {app_jwt(app_id, private_key, now)}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    resp.raise_for_status()
    body: dict[str, Any] = resp.json()
    expires = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
    return Token(value=body["token"], expires_at=expires.timestamp())


def read_secret(client: httpx.Client, vault_uri: str, name: str, access_token: str) -> str:
    resp = client.get(
        f"{vault_uri.rstrip('/')}/secrets/{name}",
        params={"api-version": "7.5"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    resp.raise_for_status()
    return str(resp.json()["value"])


def cached(cache: Path, mint: Callable[[], Token], now: float) -> str:
    """The cached token while it has more than REFRESH_MARGIN left, else a new one."""
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
        if float(data["expires_at"]) - now > REFRESH_MARGIN:
            return str(data["value"])
    except (OSError, ValueError, KeyError):
        pass
    token = mint()
    cache.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(cache, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"value": token.value, "expires_at": token.expires_at}, f)
    return token.value


def _mint_from_env() -> Token:
    from azure.identity import DefaultAzureCredential  # noqa: PLC0415 - only when minting

    env = os.environ
    vault = env["OPSAGENT_KEYVAULT_URI"]
    secret = env.get("OPSAGENT_GITHUB_APP_KEY_SECRET", "github-app-key")
    access = DefaultAzureCredential().get_token(VAULT_SCOPE).token
    with httpx.Client(timeout=30) as client:
        key = read_secret(client, vault, secret, access)
        return installation_token(
            client,
            env["OPSAGENT_GITHUB_APP_ID"],
            env["OPSAGENT_GITHUB_APP_INSTALLATION_ID"],
            key,
            time.time(),
        )


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    git = "--git" in args
    if git and args[-1] != "get":
        return 0  # Git's store and erase operations: nothing to do
    if git:
        sys.stdin.read()  # the request (protocol, host); the answer is the same for github.com
    if not os.environ.get("OPSAGENT_GITHUB_APP_ID"):
        print("opsagent-github-token: OPSAGENT_GITHUB_APP_ID is not set", file=sys.stderr)
        return 1
    cache = Path(os.environ.get("OPSAGENT_GITHUB_TOKEN_CACHE", "/run/opsagent/github-token.json"))
    token = cached(cache, _mint_from_env, time.time())
    if git:
        print(f"username=x-access-token\npassword={token}")
    else:
        print(token)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
