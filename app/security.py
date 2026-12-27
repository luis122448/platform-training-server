"""Validation of the access tokens issued by platform-training-springboot.

Mirrors JWTUtils.java:
  * HS512, key = UTF-8 bytes of JWT_SECRET; when shorter than 64 bytes the key is SHA-512(secret).
  * claims: sub/username, company, idCompany, idUser, tokenType ("access" | "refresh"),
    authorities = [{"role": "ROLE_ADMIN"}, {"role": "ROLE_TEST"}] (Gson-serialized SimpleGrantedAuthority).
  * refresh tokens are rejected as access tokens.
"""
import hashlib
from dataclasses import dataclass, field

import jwt
from fastapi import Depends, HTTPException, Request, status

from app.config import settings

HS512_MIN_KEY_BYTES = 64
ADMIN_ROLE = "ROLE_ADMIN"


def signing_key(secret: str) -> bytes:
    raw = secret.encode("utf-8")
    if len(raw) < HS512_MIN_KEY_BYTES:
        raw = hashlib.sha512(raw).digest()
    return raw


_KEY = signing_key(settings.jwt_secret) if settings.jwt_secret else None


@dataclass
class CurrentUser:
    username: str
    company: str | None
    id_company: int | None
    id_user: int | None
    roles: set[str] = field(default_factory=set)

    @property
    def is_admin(self) -> bool:
        return ADMIN_ROLE in self.roles


def _roles(authorities) -> set[str]:
    roles: set[str] = set()
    for item in authorities or []:
        if isinstance(item, str):
            roles.add(item)
        elif isinstance(item, dict):
            value = item.get("role") or item.get("authority")
            if value:
                roles.add(str(value))
    return roles


def _unauthorized(message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=message,
        headers={"WWW-Authenticate": "Bearer"},
    )


def decode_token(token: str, key: bytes | None = None) -> CurrentUser:
    key = key or _KEY
    if key is None:
        raise _unauthorized("JWT_SECRET is not configured")
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["HS512"],
            options={"require": ["exp", "sub"]},
        )
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Tu sesión ha expirado, vuelve a iniciar sesión")
    except jwt.InvalidTokenError:
        raise _unauthorized("Token inválido")
    if claims.get("tokenType") == "refresh":
        raise _unauthorized("Refresh token used as access token")
    return CurrentUser(
        username=str(claims.get("username") or claims.get("sub")),
        company=claims.get("company"),
        id_company=claims.get("idCompany"),
        id_user=claims.get("idUser"),
        roles=_roles(claims.get("authorities")),
    )


def current_user(request: Request) -> CurrentUser:
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer ") or not header[7:].strip():
        raise _unauthorized("Debes iniciar sesión para continuar")
    return decode_token(header[7:].strip())


def admin_user(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    if not user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin role required")
    return user
