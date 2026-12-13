"""GitHub App token minting (M8): JWT, installation token, Key Vault read and the cache."""

import json
import sys
import time
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from opsagent_cli import github_app
from opsagent_cli.github_app import Token, app_jwt, cached, installation_token, read_secret


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _pem(key: rsa.RSAPrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()


def test_app_jwt_is_short_and_backdated(key: rsa.RSAPrivateKey) -> None:
    token = app_jwt("123", _pem(key), 1_000_000)
    claims = jwt.decode(
        token, key.public_key(), algorithms=["RS256"], options={"verify_exp": False}
    )
    assert claims == {"iat": 999_940, "exp": 1_000_540, "iss": "123"}


def test_installation_token_and_secret(key: rsa.RSAPrivateKey) -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.host == "api.github.com":
            return httpx.Response(
                201, json={"token": "ghs_abc", "expires_at": "2026-12-14T01:00:00Z"}
            )
        return httpx.Response(200, json={"value": "PEM"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        tok = installation_token(client, "123", "456", _pem(key), time.time())
        assert read_secret(client, "https://kv.vault.azure.net/", "github-app-key", "at") == "PEM"
    assert tok.value == "ghs_abc"
    assert tok.expires_at == 1_797_210_000  # 2026-12-14T01:00:00Z
    assert seen[0].url.path == "/app/installations/456/access_tokens"
    assert seen[0].headers["Authorization"].startswith("Bearer ey")
    assert str(seen[1].url).startswith("https://kv.vault.azure.net/secrets/github-app-key?")
    assert seen[1].headers["Authorization"] == "Bearer at"


def test_cache_reuses_until_ten_minutes_before_expiry(tmp_path: Path) -> None:
    cache = tmp_path / "run" / "token.json"
    minted: list[int] = []

    def mint() -> Token:
        minted.append(1)
        return Token(value=f"t{len(minted)}", expires_at=10_000)

    assert cached(cache, mint, 5_000) == "t1"
    assert cached(cache, mint, 9_000) == "t1"
    assert cached(cache, mint, 9_500) == "t2"  # under 600 s left
    if sys.platform != "win32":  # Windows has no POSIX file modes
        assert oct(cache.stat().st_mode & 0o777) == "0o600"
    assert json.loads(cache.read_text())["value"] == "t2"


def test_main_git_helper_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("OPSAGENT_GITHUB_APP_ID", raising=False)
    assert github_app.main([]) == 1
    assert github_app.main(["--git", "store"]) == 0
    monkeypatch.setenv("OPSAGENT_GITHUB_APP_ID", "123")
    monkeypatch.setenv("OPSAGENT_GITHUB_TOKEN_CACHE", str(tmp_path / "t.json"))
    monkeypatch.setattr(github_app, "_mint_from_env", lambda: Token("ghs_x", time.time() + 3600))
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("protocol=https\nhost=github.com\n"))
    capsys.readouterr()
    assert github_app.main(["--git", "get"]) == 0
    assert capsys.readouterr().out == "username=x-access-token\npassword=ghs_x\n"
    assert github_app.main([]) == 0
    assert capsys.readouterr().out == "ghs_x\n"
