"""ffprobe / ffmpeg helpers: source probing, HLS VOD ladder and thumbnail."""
import json
import logging
import subprocess
import threading
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

log = logging.getLogger("transcode")

SEGMENT_SECONDS = 6


@dataclass(frozen=True)
class Rendition:
    name: int  # ladder label (480, 720): fits inside width x height, never upscaled
    width: int
    height: int
    bitrate: str
    maxrate: str
    bufsize: str


LADDER = (
    Rendition(480, 854, 480, "1000k", "1070k", "1500k"),
    Rendition(720, 1280, 720, "2500k", "2675k", "3750k"),
)


@dataclass
class Probe:
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool


class TranscodeError(RuntimeError):
    pass


def probe(path: Path) -> Probe:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, timeout=120,
    )
    if out.returncode != 0:
        raise TranscodeError(f"ffprobe failed: {out.stderr.strip()[-500:] or 'unreadable file'}")
    data = json.loads(out.stdout or "{}")
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise TranscodeError("No video stream found")
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    if duration <= 0:
        raise TranscodeError("Could not determine the duration")
    try:
        fps = float(Fraction(video.get("avg_frame_rate") or video.get("r_frame_rate") or "25/1"))
    except (ValueError, ZeroDivisionError):
        fps = 25.0
    if not 1 <= fps <= 120:
        fps = 25.0
    return Probe(
        duration=duration,
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        fps=fps,
        has_audio=any(s.get("codec_type") == "audio" for s in streams),
    )


def pick_ladder(src: Probe) -> list[Rendition]:
    chosen = [r for r in LADDER if src.width >= r.width or src.height >= r.height]
    return chosen or [LADDER[0]]


def build_hls_command(src_path: Path, out_dir: Path, src: Probe, ladder: list[Rendition],
                      preset: str = "veryfast", threads: int = 0) -> list[str]:
    n = len(ladder)
    gop = max(1, round(src.fps * SEGMENT_SECONDS))
    split = f"[0:v:0]split={n}" + "".join(f"[s{i}]" for i in range(n))
    scales = [
        f"[s{i}]scale=w='min({r.width},iw)':h='min({r.height},ih)'"
        f":force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1,format=yuv420p[v{i}]"
        for i, r in enumerate(ladder)
    ]
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-nostats",
           "-progress", "pipe:1", "-i", str(src_path),
           "-filter_complex", ";".join([split, *scales])]
    for i in range(n):
        cmd += ["-map", f"[v{i}]"]
    if src.has_audio:
        for _ in range(n):
            cmd += ["-map", "0:a:0"]
    cmd += ["-c:v", "libx264", "-preset", preset, "-profile:v", "main",
            "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
            "-force_key_frames", f"expr:gte(t,n_forced*{SEGMENT_SECONDS})"]
    if threads:
        cmd += ["-threads", str(threads)]
    for i, r in enumerate(ladder):
        cmd += [f"-b:v:{i}", r.bitrate, f"-maxrate:v:{i}", r.maxrate, f"-bufsize:v:{i}", r.bufsize]
    if src.has_audio:
        cmd += ["-c:a", "aac", "-b:a", "128k", "-ac", "2", "-ar", "48000"]
        stream_map = " ".join(f"v:{i},a:{i},name:{r.name}p" for i, r in enumerate(ladder))
    else:
        stream_map = " ".join(f"v:{i},name:{r.name}p" for i, r in enumerate(ladder))
    cmd += ["-f", "hls", "-hls_time", str(SEGMENT_SECONDS), "-hls_playlist_type", "vod",
            "-hls_flags", "independent_segments", "-hls_segment_type", "mpegts",
            "-hls_segment_filename", str(out_dir / "%v" / "seg_%04d.ts"),
            "-master_pl_name", "master.m3u8",
            "-var_stream_map", stream_map,
            str(out_dir / "%v" / "index.m3u8")]
    return cmd


def run_ffmpeg(cmd: list[str], duration: float, log_path: Path, label: str,
               stop: threading.Event | None = None) -> None:
    """Runs ffmpeg, logging progress every ~30 s; raises TranscodeError with the stderr tail."""
    with open(log_path, "wb") as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True)
        last_log = 0.0
        try:
            for line in proc.stdout:  # -progress key=value lines
                if stop is not None and stop.is_set():
                    proc.kill()
                    break
                if line.startswith("out_time_us=") and time.monotonic() - last_log > 30:
                    try:
                        done = int(line.split("=", 1)[1]) / 1e6
                    except ValueError:
                        continue
                    last_log = time.monotonic()
                    log.info("%s: %.0f%% (%.0fs / %.0fs)", label, min(100, 100 * done / duration), done, duration)
        finally:
            proc.wait()
    if stop is not None and stop.is_set():
        raise TranscodeError("Interrupted (worker shutting down)")
    if proc.returncode != 0:
        tail = log_path.read_text(errors="replace").strip()[-1500:]
        raise TranscodeError(f"ffmpeg exited with {proc.returncode}: {tail}")


def make_thumbnail(src_path: Path, out_file: Path, duration: float) -> None:
    at = min(max(duration * 0.1, 0), max(duration - 1, 0))
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
         "-ss", f"{at:.2f}", "-i", str(src_path), "-frames:v", "1",
         "-vf", "scale=w='min(1280,iw)':h=-2,setsar=1", "-q:v", "3", str(out_file)],
        capture_output=True, text=True, timeout=300,
    )
    if out.returncode != 0 or not out_file.exists():
        raise TranscodeError(f"thumbnail failed: {out.stderr.strip()[-500:]}")


def output_size(playlist_dir: Path) -> tuple[int, int]:
    """Width/height of the first segment of a variant (what the player actually receives)."""
    seg = next(iter(sorted(playlist_dir.glob("seg_*.ts"))), None)
    if seg is None:
        return 0, 0
    p = probe(seg)
    return p.width, p.height
