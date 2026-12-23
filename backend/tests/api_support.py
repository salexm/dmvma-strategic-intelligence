"""Shared helpers for the web API tests: keys, tokens, users and clients. All invented."""

from __future__ import annotations

import base64
import json
import time
import uuid
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url
from starlette.testclient import TestClient

from dmvma_intel.api.app import create_app
from dmvma_intel.api.auth import SupabaseVerifier
from dmvma_intel.api.settings import ApiSettings
from dmvma_intel.dbsetup import ensure_login, mark_environment

ISSUER = "http://127.0.0.1:9999"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
KEY, OTHER_KEY = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
KID = "test-key"
LOGIN, LOGIN_PASSWORD = "dmvma_test_api", "only-for-throwaway-test-databases"
USERS = {role: uuid.UUID(int=n + 1) for n, role in enumerate(("viewer", "reviewer", "admin"))}
STRANGER = uuid.UUID(int=99)


def email(role: str) -> str:
    return f"{role}@example.org"


def token(sub: Any = None, *, key: Any = KEY, algorithm: str = "ES256", kid: str = KID,
          drop: str | None = None, **claims: Any) -> str:
    now = int(time.time())
    body = {"sub": str(sub or USERS["viewer"]), "iss": ISSUER, "aud": "authenticated",
            "role": "authenticated", "iat": now, "exp": now + 300} | claims
    if drop:
        del body[drop]
    return jwt.encode(body, key, algorithm=algorithm, headers={"kid": kid})


def unsigned_token() -> str:
    def part(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    claims = jwt.decode(token(), options={"verify_signature": False})
    return f"{part({'alg': 'none', 'typ': 'JWT', 'kid': KID})}.{part(claims)}."


def verifier() -> SupabaseVerifier:
    """The real verifier; only the download of the public keys is replaced."""
    public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key()))
    result = SupabaseVerifier(JWKS_URL, ISSUER, "authenticated")
    result._keys.fetch_data = lambda: {  # type: ignore[method-assign]
        "keys": [public | {"kid": KID, "alg": "ES256", "use": "sig"}]}
    return result


def login_url(owner_url: str, login: str = LOGIN, password: str = LOGIN_PASSWORD) -> str:
    return make_url(owner_url).set(username=login, password=password).render_as_string(
        hide_password=False)


def prepare_internal(owner: Engine) -> str:
    """Mark the test database, create the restricted login and one user per role."""
    with owner.begin() as conn:
        mark_environment(conn, "internal")
        ensure_login(conn, LOGIN, LOGIN_PASSWORD, member_of="dmvma_api")
        for role, user_id in USERS.items():
            conn.execute(text("INSERT INTO user_roles (user_id, email, role) "
                              "VALUES (:i, :e, :r)"), {"i": user_id, "e": email(role), "r": role})
    return login_url(owner.url.render_as_string(hide_password=False))


def internal_settings(url: str, **kw: Any) -> ApiSettings:
    return ApiSettings(_env_file=None, **({"mode": "internal", "database_url": url,
                                          "auth_issuer": ISSUER, "auth_jwks_url": JWKS_URL} | kw))


class Api:
    """A client for one app; ``as_`` picks who is calling."""

    PREFIX = "/api/v1"

    def __init__(self, app: Any, client: tuple[str, int] = ("127.0.0.1", 50000)) -> None:
        self.app = app
        self.http = TestClient(app, base_url="http://127.0.0.1", client=client,
                               raise_server_exceptions=False)

    def call(self, method: str, path: str, *, as_: str | None = "viewer",
             bearer: str | None = None, **kw: Any) -> Any:
        if bearer is None and as_ is not None:
            bearer = token(USERS[as_])
        headers = kw.pop("headers", {}) | ({"Authorization": f"Bearer {bearer}"} if bearer
                                           else {})
        return self.http.request(method, self.PREFIX + path, headers=headers, **kw)

    def get(self, path: str, **kw: Any) -> Any:
        return self.call("GET", path, **kw)

    def ok(self, path: str, **kw: Any) -> Any:
        response = self.get(path, **kw)
        assert response.status_code == 200, response.text
        return response.json()

    def post(self, path: str, body: Any, **kw: Any) -> Any:
        return self.call("POST", path, json=body, **kw)


def internal_api(owner: Engine, tmp_path: Any, **kw: Any) -> Api:
    app = create_app(internal_settings(prepare_internal(owner), **kw), root=tmp_path,
                     verifier=verifier())
    return Api(app)


def code(response: Any) -> str:
    return response.json()["error"]["code"]
