"""Re-encode and "Fix uneven audio" must never replace a file with one whose audio is still uneven."""
import io
from types import SimpleNamespace

import pytest

from src.core import audio_timestamps, ffmpeg_encoder as enc, media_probe


@pytest.mark.parametrize("mode, before, after, replaced", [
    ("copy", 0.128, 0.120, False),   # re-encode, rebuild didn't take
    ("copy", 0.128, None, False),    # re-encode, result couldn't be checked
    ("copy", 0.128, 0.010, True),    # re-encode, rebuild worked
    ("fix", 0.128, 0.120, False),    # audio-only fix, rebuild didn't take
    ("fix", 0.128, 0.010, True),
    ("copy", 0.010, 0.120, True),    # audio was fine and copied: nothing to check
])
def test_after_check(tmp_path, monkeypatch, mode, before, after, replaced):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"original")
    swapped = []

    def fake_popen(cmd, **_):
        with open(cmd[-1], "wb") as f:
            f.write(b"x" * 2000)
        return SimpleNamespace(stdout=io.StringIO(""), stderr=io.StringIO(""), returncode=0, wait=lambda: 0)

    monkeypatch.setattr(enc, "get_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(enc, "detect_available_encoders", lambda: {"libx264": True})
    monkeypatch.setattr(enc.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(enc, "perform_atomic_replace", lambda s, t: (swapped.append(s) or True, s))
    monkeypatch.setattr(media_probe, "probe_media_file", lambda *a, **k: SimpleNamespace(
        duration_seconds=10.0, frame_rate=30.0, avg_frame_rate=30.0, is_interlaced=False,
        height=1080, has_audio=True, audio_codec="aac"))
    monkeypatch.setattr(audio_timestamps, "drift_seconds",
                        lambda path: after if "click_transcode" in path else before)

    worker = enc.TranscodeWorker(str(src), enc.TranscodeConfig(encoder="libx264", audio_mode=mode))
    worker.run()

    assert bool(swapped) is replaced
    assert src.read_bytes() == b"original"
    if not replaced:
        assert not (tmp_path / "clip.click_transcode.mp4").exists()


def test_long_file_with_perfect_timestamps_is_not_reported_uneven():
    """160k packets of exactly 1024 samples at 48 kHz: rounding the times to microseconds must not read as drift."""
    from src.core.audio_timestamps import is_uneven, max_drift_ticks
    ticks = [i * 1024 for i in range(160_000)]
    assert not is_uneven(max_drift_ticks(ticks, 48000))
    holey = ticks[:80_000] + [t + 4800 for t in ticks[80_000:]]       # a 0.1 s hole halfway
    assert is_uneven(max_drift_ticks(holey, 48000))
