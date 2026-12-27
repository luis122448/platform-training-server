"""Streaming multipart/form-data parser.

FastAPI's UploadFile spools the whole body to a temporary file before the endpoint runs.
For multi-GB videos we instead feed request.stream() chunks to python-multipart's low-level
parser and write the "file" part straight to the PVC, keeping memory flat (~ a few MB) and
enforcing the size limit while the bytes arrive.
"""
import asyncio
import os
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import HTTPException, Request, status
from python_multipart.multipart import MultipartParser, parse_options_header

TEXT_FIELD_LIMIT = 64 * 1024
WRITE_BUFFER_BYTES = 4 * 1024 * 1024


@dataclass
class UploadResult:
    fields: dict[str, str] = field(default_factory=dict)
    filename: str | None = None
    size_bytes: int = 0


class _State:
    def __init__(self, target: Path):
        self.target = target
        self.result = UploadResult()
        self.headers: dict[str, str] = {}
        self.header_field = bytearray()
        self.header_value = bytearray()
        self.name: str | None = None
        self.is_file = False
        self.text = bytearray()
        self.buffer = bytearray()
        self.fh = None
        self.error: HTTPException | None = None
        self.file_seen = False


def _too_large(limit: int) -> HTTPException:
    return HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                         detail=f"File exceeds the {limit // 1024**2} MB limit")


async def stream_upload(request: Request, target: Path, max_bytes: int,
                        file_field: str = "file") -> UploadResult:
    content_type, params = parse_options_header(request.headers.get("content-type", ""))
    if content_type != b"multipart/form-data" or b"boundary" not in params:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                            detail="Expected multipart/form-data")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > max_bytes + 1024 * 1024:
        raise _too_large(max_bytes)

    st = _State(target)

    def on_part_begin():
        st.headers, st.name, st.is_file = {}, None, False
        st.text = bytearray()

    def on_header_field(data, start, end):
        st.header_field += data[start:end]

    def on_header_value(data, start, end):
        st.header_value += data[start:end]

    def on_header_end():
        # Keep the raw bytes: browsers and curl send UTF-8 filenames, and parse_options_header()
        # would re-encode a str as latin-1 and crash on characters such as "｜" or emoji.
        st.headers[st.header_field.decode("latin-1").lower()] = bytes(st.header_value)
        st.header_field, st.header_value = bytearray(), bytearray()

    def on_headers_finished():
        _, disp = parse_options_header(st.headers.get("content-disposition", b""))
        st.name = disp.get(b"name", b"").decode("utf-8", "replace")
        filename = disp.get(b"filename")
        if st.name == file_field and filename is not None:
            if st.file_seen:
                st.error = HTTPException(status.HTTP_400_BAD_REQUEST, detail="Only one file is allowed")
                return
            st.is_file = st.file_seen = True
            st.result.filename = os.path.basename(filename.decode("utf-8", "replace"))[:500]
            st.fh = open(st.target, "wb")  # noqa: SIM115 - closed in finally

    def on_part_data(data, start, end):
        if st.error:
            return
        chunk = data[start:end]
        if st.is_file:
            st.result.size_bytes += len(chunk)
            if st.result.size_bytes > max_bytes:
                st.error = _too_large(max_bytes)
                return
            st.buffer += chunk
        else:
            st.text += chunk
            if len(st.text) > TEXT_FIELD_LIMIT:
                st.error = HTTPException(status.HTTP_400_BAD_REQUEST, detail=f"Field {st.name} too long")

    def on_part_end():
        if not st.is_file and st.name:
            st.result.fields[st.name] = st.text.decode("utf-8", "replace")

    parser = MultipartParser(params[b"boundary"], callbacks={
        "on_part_begin": on_part_begin,
        "on_header_field": on_header_field,
        "on_header_value": on_header_value,
        "on_header_end": on_header_end,
        "on_headers_finished": on_headers_finished,
        "on_part_data": on_part_data,
        "on_part_end": on_part_end,
    })

    async def flush(force: bool = False):
        if st.fh and st.buffer and (force or len(st.buffer) >= WRITE_BUFFER_BYTES):
            data, st.buffer = bytes(st.buffer), bytearray()
            await asyncio.to_thread(st.fh.write, data)

    try:
        async for chunk in request.stream():
            parser.write(chunk)
            if st.error:
                raise st.error
            await flush()
        parser.finalize()
        if st.error:
            raise st.error
        await flush(force=True)
        if st.fh:
            await asyncio.to_thread(st.fh.flush)
            await asyncio.to_thread(os.fsync, st.fh.fileno())
    except BaseException:
        if st.fh:
            st.fh.close()
            st.fh = None
        target.unlink(missing_ok=True)
        raise
    finally:
        if st.fh:
            st.fh.close()

    if not st.file_seen or st.result.size_bytes == 0:
        target.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=f"Missing '{file_field}' part")
    return st.result
