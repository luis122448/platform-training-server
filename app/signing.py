"""Signed, time-limited URLs validated by nginx ngx_http_secure_link_module.

The token is part of the PATH, not the query string:

    /media/<md5>/<expires>/<video-id>/master.m3u8

HLS players resolve variant playlists and segments relative to the playlist URL
("720p/index.m3u8", "seg_0001.ts"), so every derived request keeps the
"/media/<md5>/<expires>/<video-id>/" prefix and validates without rewriting the
playlists. The signature covers the expiry and the video directory:

    md5 = base64url(md5("<expires>/media/<video-id>/ <secret>"))   (no padding)

which matches the nginx side:

    secure_link     $st,$exp;
    secure_link_md5 "$exp/media/$vid/ $secret";
"""
import base64
import hashlib
import time
from uuid import UUID

from app.config import settings


def sign_directory(video_id: UUID | str, expires: int, secret: str | None = None,
                   media_prefix: str | None = None) -> str:
    secret = settings.media_signing_secret if secret is None else secret
    prefix = settings.media_prefix if media_prefix is None else media_prefix
    payload = f"{expires}{prefix}/{video_id}/ {secret}".encode("utf-8")
    digest = hashlib.md5(payload).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def signed_url(video_id: UUID | str, filename: str, ttl: int | None = None,
               now: int | None = None) -> str:
    ttl = settings.signed_url_ttl_seconds if ttl is None else ttl
    expires = int(now if now is not None else time.time()) + ttl
    token = sign_directory(video_id, expires)
    return f"{settings.media_prefix}/{token}/{expires}/{video_id}/{filename}"
