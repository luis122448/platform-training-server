import base64
import hashlib

from app.signing import sign_directory, signed_url

VID = "0b9c3f8e-1a2b-4c3d-8e9f-0123456789ab"


def test_matches_nginx_secure_link_md5():
    expected = base64.urlsafe_b64encode(
        hashlib.md5(f"1800000000/media/{VID}/ test-signing-secret".encode()).digest()
    ).decode().rstrip("=")
    assert sign_directory(VID, 1800000000) == expected
    assert len(expected) == 22


def test_url_shape_keeps_token_in_path():
    url = signed_url(VID, "master.m3u8", ttl=3600, now=1800000000)
    token = sign_directory(VID, 1800003600)
    assert url == f"/media/{token}/1800003600/{VID}/master.m3u8"
