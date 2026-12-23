"""Who is calling. A verifier turns a bearer token into a user id and nothing else: the role
always comes from the database, so changing or removing access takes effect immediately."""

from __future__ import annotations

import time
import uuid
from typing import Any, Protocol

import jwt
from cryptography.hazmat.primitives.asymmetric import ec

from dmvma_intel.api.errors import ApiError

ALGORITHM = "ES256"  # fixed: the token's own header never chooses the algorithm
ROLE_RANK = {"viewer": 1, "reviewer": 2, "admin": 3}


class TokenVerifier(Protocol):
    def user_id(self, token: str) -> uuid.UUID: ...


def _unauthorized() -> ApiError:
    return ApiError(401, "invalid_token", "Sign in again")


def _decode(token: str, key: Any, issuer: str, audience: str) -> uuid.UUID:
    claims = jwt.decode(token, key, algorithms=[ALGORITHM], issuer=issuer, audience=audience,
                        options={"require": ["exp", "iat", "sub", "iss", "aud"]})
    # Service tokens and anonymous sessions are not people and may not act as one.
    if claims.get("role") != "authenticated" or claims.get("is_anonymous"):
        raise jwt.InvalidTokenError("not a user token")
    return uuid.UUID(claims["sub"])


class SupabaseVerifier:
    """Tokens signed by Supabase Auth, checked against its public keys (JWKS)."""

    def __init__(self, jwks_url: str, issuer: str, audience: str) -> None:
        self._keys = jwt.PyJWKClient(jwks_url, cache_keys=True, timeout=5)
        self._issuer, self._audience = issuer, audience

    def user_id(self, token: str) -> uuid.UUID:
        try:
            key = self._keys.get_signing_key_from_jwt(token).key
            return _decode(token, key, self._issuer, self._audience)
        except jwt.PyJWKClientConnectionError as exc:
            raise ApiError(503, "auth_unavailable", "The sign-in service is not available") from exc
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            raise _unauthorized() from exc


class DemoSessions:
    """Demo-only sign-in for two fixed synthetic people. There is no admin identity to ask for.

    The key exists only in this process's memory, so there is no secret to configure or leak,
    and a demo token is useless against the internal environment."""

    ISSUER, AUDIENCE, LIFETIME = "dmvma-demo", "dmvma-demo", 3600
    USERS = {"viewer": uuid.UUID("00000000-0000-4000-8000-0000000000a1"),
             "reviewer": uuid.UUID("00000000-0000-4000-8000-0000000000a2")}

    def __init__(self) -> None:
        self._key = ec.generate_private_key(ec.SECP256R1())

    def issue(self, role: str) -> str:
        now = int(time.time())
        return jwt.encode({"sub": str(self.USERS[role]), "role": "authenticated",
                           "iss": self.ISSUER, "aud": self.AUDIENCE, "iat": now,
                           "exp": now + self.LIFETIME}, self._key, algorithm=ALGORITHM)

    def user_id(self, token: str) -> uuid.UUID:
        try:
            found = _decode(token, self._key.public_key(), self.ISSUER, self.AUDIENCE)
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            raise _unauthorized() from exc
        if found not in self.USERS.values():
            raise _unauthorized()
        return found
