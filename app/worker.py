"""media-worker: polls tbl_media_video and transcodes UPLOADED videos to HLS.

    python -m app.worker

* Claims one row at a time with SELECT ... FOR UPDATE SKIP LOCKED (safe with several replicas).
* While ffmpeg runs, a heartbeat thread refreshes heartbeat_at; a PROCESSING row whose heartbeat is
  older than WORKER_STALE_SECONDS (pod killed, node lost) is claimed again. After
  WORKER_MAX_ATTEMPTS claims the row is marked FAILED.
* Output is written to /data/media/.<id>.tmp and renamed to /data/media/<id> only when complete,
  so nginx never serves a half-written ladder.
"""
import json
import logging
import shutil
import signal
import threading
import time
from pathlib import Path
from uuid import UUID

from sqlalchemy import text

from app import transcode
from app.config import settings
from app.db import FAILED, PROCESSING, READY, UPLOADED, engine

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("worker")

HEARTBEAT_FILE = Path("/tmp/worker-heartbeat")
stop = threading.Event()


def touch_heartbeat() -> None:
    HEARTBEAT_FILE.touch()


CLAIM_SQL = text("""
    WITH next AS (
        SELECT id_video FROM tbl_media_video
        WHERE status = :uploaded
           OR (status = :processing
               AND (heartbeat_at IS NULL OR heartbeat_at < now() - make_interval(secs => :stale)))
        ORDER BY create_at
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    UPDATE tbl_media_video v
       SET status = :processing, attempts = v.attempts + 1, error = NULL,
           heartbeat_at = now(), processing_started_at = now(), processing_finished_at = NULL,
           update_at = now()
      FROM next
     WHERE v.id_video = next.id_video
    RETURNING v.id_video, v.attempts, v.title
""")


def claim():
    with engine.begin() as conn:
        return conn.execute(CLAIM_SQL, {
            "uploaded": UPLOADED, "processing": PROCESSING, "stale": settings.worker_stale_seconds,
        }).first()


NOW = object()  # sentinel: use the database clock (same TZ as create_at/update_at)


def update(video_id: UUID, **values) -> int:
    sets = ", ".join(f"{k} = now()" if v is NOW else f"{k} = :{k}" for k, v in values.items())
    params = {k: v for k, v in values.items() if v is not NOW}
    with engine.begin() as conn:
        res = conn.execute(
            text(f"UPDATE tbl_media_video SET {sets}, update_at = now() WHERE id_video = :id"),
            {"id": video_id, **params},
        )
        return res.rowcount


def heartbeat_loop(video_id: UUID, done: threading.Event) -> None:
    while not done.wait(30):
        try:
            touch_heartbeat()
            update(video_id, heartbeat_at=NOW)
        except Exception:  # noqa: BLE001 - a DB hiccup must not kill the transcode
            log.exception("heartbeat failed for %s", video_id)


def process(video_id: UUID, title: str) -> None:
    src = settings.originals_dir / str(video_id)
    final_dir = settings.media_dir / str(video_id)
    tmp_dir = settings.media_dir / f".{video_id}.tmp"
    log_file = Path("/tmp") / f"ffmpeg-{video_id}.log"
    if not src.exists():
        raise transcode.TranscodeError("Original file not found on the volume")

    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True)
    started = time.monotonic()

    info = transcode.probe(src)
    ladder = transcode.pick_ladder(info)
    for r in ladder:
        (tmp_dir / f"{r.name}p").mkdir()
    log.info("%s (%s): %dx%d %.1f fps %.0fs audio=%s -> %s", video_id, title, info.width, info.height,
             info.fps, info.duration, info.has_audio, [r.name for r in ladder])

    cmd = transcode.build_hls_command(src, tmp_dir, info, ladder,
                                      preset=settings.ffmpeg_preset, threads=settings.ffmpeg_threads)
    transcode.run_ffmpeg(cmd, info.duration, log_file, str(video_id), stop)
    transcode.make_thumbnail(src, tmp_dir / "thumbnail.jpg", info.duration)
    if not (tmp_dir / "master.m3u8").exists():
        raise transcode.TranscodeError("master.m3u8 was not produced")
    width, height = transcode.output_size(tmp_dir / f"{ladder[-1].name}p")
    log_file.unlink(missing_ok=True)

    shutil.rmtree(final_dir, ignore_errors=True)
    tmp_dir.rename(final_dir)
    elapsed = time.monotonic() - started

    rows = update(video_id, status=READY, error=None, duration_seconds=round(info.duration, 3),
                  width=width, height=height, renditions=json.dumps([r.name for r in ladder]),
                  heartbeat_at=None, processing_finished_at=NOW)
    if rows == 0:  # deleted while we were transcoding
        log.info("%s was deleted during processing; removing output", video_id)
        shutil.rmtree(final_dir, ignore_errors=True)
    log.info("%s READY in %.0fs (%.2f s per minute of video)", video_id, elapsed,
             elapsed / max(info.duration / 60, 1e-6))
    if not settings.keep_originals or rows == 0:
        src.unlink(missing_ok=True)


def handle(row) -> None:
    video_id, attempts, title = row.id_video, row.attempts, row.title
    if attempts > settings.worker_max_attempts:
        update(video_id, status=FAILED, error=f"Gave up after {attempts - 1} attempts",
               heartbeat_at=None, processing_finished_at=NOW)
        return
    done = threading.Event()
    hb = threading.Thread(target=heartbeat_loop, args=(video_id, done), daemon=True)
    hb.start()
    try:
        process(video_id, title)
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(settings.media_dir / f".{video_id}.tmp", ignore_errors=True)
        if stop.is_set():
            # Shutting down: hand the job back so the next worker starts it right away.
            log.warning("%s interrupted by shutdown, back to UPLOADED", video_id)
            update(video_id, status=UPLOADED, attempts=max(attempts - 1, 0), heartbeat_at=None)
        else:
            log.exception("%s FAILED", video_id)
            update(video_id, status=FAILED, error=str(exc)[:4000], heartbeat_at=None,
                   processing_finished_at=NOW)
    finally:
        done.set()


def main() -> None:
    def on_signal(signum, _frame):
        log.info("signal %s received, stopping", signum)
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    settings.originals_dir.mkdir(parents=True, exist_ok=True)
    log.info("media-worker started (data=%s, poll=%ss, preset=%s)", settings.data_dir,
             settings.worker_poll_seconds, settings.ffmpeg_preset)

    while not stop.is_set():
        touch_heartbeat()
        try:
            row = claim()
        except Exception:  # noqa: BLE001 - DB not reachable yet: retry
            log.exception("claim failed")
            row = None
        if row is not None:
            handle(row)
            continue
        stop.wait(settings.worker_poll_seconds)
    log.info("media-worker stopped")


if __name__ == "__main__":
    main()
