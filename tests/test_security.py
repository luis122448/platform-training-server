import hashlib
import time

import jwt
import pytest
from fastapi import HTTPException

from app.security import decode_token, signing_key


def make_token(secret: str, **overrides) -> str:
    claims = {
        "sub": "ADMIN", "username": "ADMIN", "company": "0000000001", "idCompany": 0, "idUser": 0,
        "tokenType": "access", "authorities": [{"role": "ROLE_ADMIN"}, {"role": "ROLE_TEST"}],
        "iss": "http://www.galaxy.edu.pe/", "iat": int(time.time()), "exp": int(time.time()) + 600,
    }
    claims.update(overrides)
    return jwt.encode(claims, signing_key(secret), algorithm="HS512")


def test_short_secret_is_stretched_with_sha512_like_spring():
    assert signing_key("abc") == hashlib.sha512(b"abc").digest()
    long_secret = "x" * 64
    assert signing_key(long_secret) == long_secret.encode()


def test_admin_token_is_accepted():
    user = decode_token(make_token("short-test-secret"))
    assert user.username == "ADMIN" and user.is_admin and user.company == "0000000001"


def test_non_admin_roles():
    user = decode_token(make_token("short-test-secret", authorities=[{"role": "ROLE_USER"}]))
    assert not user.is_admin


@pytest.mark.parametrize("token", [
    make_token("other-secret"),
    make_token("short-test-secret", exp=int(time.time()) - 10),
    make_token("short-test-secret", tokenType="refresh"),
    "garbage",
])
def test_invalid_tokens_are_401(token):
    with pytest.raises(HTTPException) as exc:
        decode_token(token)
    assert exc.value.status_code == 401
