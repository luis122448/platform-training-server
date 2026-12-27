from pathlib import Path

from app.transcode import LADDER, Probe, build_hls_command, pick_ladder


def test_ladder_never_upscales():
    assert [r.name for r in pick_ladder(Probe(60, 1920, 1080, 30, True))] == [480, 720]
    assert [r.name for r in pick_ladder(Probe(60, 1280, 544, 24, True))] == [480, 720]
    assert [r.name for r in pick_ladder(Probe(60, 854, 480, 24, True))] == [480]
    assert [r.name for r in pick_ladder(Probe(60, 320, 180, 24, False))] == [480]


def test_command_maps_audio_per_variant():
    cmd = build_hls_command(Path("/in"), Path("/out"), Probe(60, 1920, 1080, 24, True), list(LADDER))
    joined = " ".join(cmd)
    assert "v:0,a:0,name:480p v:1,a:1,name:720p" in joined
    assert "-g 144" in joined and "-hls_time 6" in joined and "master.m3u8" in joined
    silent = " ".join(build_hls_command(Path("/in"), Path("/out"), Probe(60, 1920, 1080, 24, False), list(LADDER)))
    assert "0:a:0" not in silent and "v:0,name:480p v:1,name:720p" in silent
