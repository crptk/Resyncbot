from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

from backend.media.audio_sync import (
    build_audio_filter_chain,
    extract_percussive_beats,
    find_percussive_beat_offset,
)


def _write_click_track(path: Path, bpm: float, duration_sec: float, offset_sec: float = 0.0) -> None:
    sr = 22050
    n_samples = int(sr * duration_sec)
    y = np.zeros(n_samples, dtype=np.float32)
    step = 60.0 / bpm
    t = offset_sec
    click_len = int(sr * 0.015)
    click = np.hanning(click_len) * 0.9
    while t < duration_sec - 0.02:
        idx = int(t * sr)
        if idx >= 0 and idx + click_len <= n_samples:
            y[idx : idx + click_len] += click
        t += step
    sf.write(str(path), y, sr)


def test_build_audio_filter_chain() -> None:
    chain = build_audio_filter_chain(normalize=True, fade_in=0.5, fade_out=1.0, duration=15.0)
    assert "afade=t=in:st=0:d=0.500" in chain
    assert "afade=t=out:st=14.000:d=1.000" in chain
    assert "loudnorm=I=-14.0:TP=-1.5:LRA=11.0" in chain
    assert chain.endswith("asetpts=PTS-STARTPTS")


def test_hpss_percussive_beats_and_offset(tmp_path: Path) -> None:
    vid_wav = tmp_path / "video.wav"
    mus_wav = tmp_path / "music.wav"

    # 120 BPM click track (0.5s beat interval)
    _write_click_track(vid_wav, bpm=120.0, duration_sec=4.0, offset_sec=0.0)
    # Same 120 BPM click track shifted by 1.0s inside a 6.0s track
    _write_click_track(mus_wav, bpm=120.0, duration_sec=6.0, offset_sec=1.0)

    analysis = extract_percussive_beats(vid_wav)
    assert 110.0 <= analysis.bpm <= 130.0
    assert len(analysis.beat_times) >= 4

    offset = find_percussive_beat_offset(vid_wav, mus_wav)
    assert offset >= 0.0
