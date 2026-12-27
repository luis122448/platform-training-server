"""Multipart uploads with non-latin-1 filenames (regression: UnicodeEncodeError → 500)."""
import asyncio

from app.uploads import stream_upload


class FakeRequest:
    def __init__(self, body: bytes, boundary: str):
        self.headers = {"content-type": f"multipart/form-data; boundary={boundary}",
                        "content-length": str(len(body))}
        self._body = body

    async def stream(self):
        for i in range(0, len(self._body), 7):
            yield self._body[i:i + 7]


def test_utf8_filename(tmp_path):
    b = "XyZ"
    name = "Cuentas contables ｜ clases 18 y 19 ｜ Parte 1 👤.mp4"
    body = (f"--{b}\r\nContent-Disposition: form-data; name=\"title\"\r\n\r\nPrueba ñ\r\n"
            f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
            f"Content-Type: video/mp4\r\n\r\n").encode() + b"\x00\x01data" + f"\r\n--{b}--\r\n".encode()
    target = tmp_path / "out.bin"
    res = asyncio.run(stream_upload(FakeRequest(body, b), target, 10_000))
    assert res.filename == name
    assert res.fields["title"] == "Prueba ñ"
    assert target.read_bytes() == b"\x00\x01data"
