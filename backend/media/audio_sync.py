"""CPU-optimized audio sync & mastering helpers for Hetzner VPS (no GPU required).

- Harmonic-Percussive Source Separation (HPSS) via librosa to isolate drums/transients
  before BPM detection and cross-correlation beat alignment.
- Single-pass FFmpeg -14 LUFS loudnorm + afade + asetpts=PTS-STARTPTS filter chain.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import librosa
import numpy as np


@dataclass(frozen=True)
class BeatAnalysis:
    bpm: float
    beat_times: list[float]
    onset_env: np.ndarray
    sample_rate: int
    hop_length: int


def extract_percussive_beats(
    audio_path: str | Path,
    sr: int = 22050,
    hop_length: int = 512,
    hpss_margin: float = 2.0,
) -> BeatAnalysis:
    """Isolate percussive transients via HPSS and extract BPM + beat timestamps on CPU."""
    y, loaded_sr = librosa.load(str(audio_path), sr=sr, mono=True)
    _, y_percussive = librosa.effects.hpss(y, margin=hpss_margin)
    onset_env = librosa.onset.onset_strength(y=y_percussive, sr=loaded_sr, hop_length=hop_length)
    tempo, beat_frames = librosa.beat.beat_track(
        onset_envelope=onset_env,
        sr=loaded_sr,
        hop_length=hop_length,
    )
    bpm = float(np.atleast_1d(tempo)[0])
    beat_times = librosa.frames_to_time(beat_frames, sr=loaded_sr, hop_length=hop_length).tolist()
    return BeatAnalysis(
        bpm=round(bpm, 2),
        beat_times=beat_times,
        onset_env=onset_env,
        sample_rate=loaded_sr,
        hop_length=hop_length,
    )


def find_percussive_beat_offset(
    video_audio_path: str | Path,
    music_audio_path: str | Path,
    sr: int = 22050,
    hop_length: int = 512,
) -> float:
    """Return the best start offset (seconds) in music_audio_path that aligns its
    percussive transients with video_audio_path."""
    vid = extract_percussive_beats(video_audio_path, sr=sr, hop_length=hop_length)
    mus = extract_percussive_beats(music_audio_path, sr=sr, hop_length=hop_length)

    v_env = vid.onset_env
    m_env = mus.onset_env
    if len(v_env) == 0 or len(m_env) == 0 or len(m_env) < len(v_env):
        return 0.0

    # Zero-mean normalized cross-correlation over valid lags
    v_norm = v_env - np.mean(v_env)
    m_norm = m_env - np.mean(m_env)
    corr = np.correlate(m_norm, v_norm, mode="valid")
    best_lag_frames = int(np.argmax(corr))
    offset_sec = float(
        librosa.frames_to_time(best_lag_frames, sr=sr, hop_length=hop_length)
    )
    return round(max(0.0, offset_sec), 3)


def build_audio_filter_chain(
    *,
    normalize: bool = True,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    duration: float | None = None,
    target_lufs: float = -14.0,
    true_peak: float = -1.5,
    lra: float = 11.0,
) -> str:
    """Build an FFmpeg audio filter chain with afade -> loudnorm -> asetpts=PTS-STARTPTS."""
    filters: list[str] = []

    if fade_in > 0:
        filters.append(f"afade=t=in:st=0:d={fade_in:.3f}")

    if fade_out > 0 and duration is not None and duration > fade_out:
        fade_out_start = max(0.0, duration - fade_out)
        filters.append(f"afade=t=out:st={fade_out_start:.3f}:d={fade_out:.3f}")

    if normalize:
        filters.append(f"loudnorm=I={target_lufs}:TP={true_peak}:LRA={lra}")

    filters.append("asetpts=PTS-STARTPTS")
    return ",".join(filters)


def normalize_audio_ffmpeg(
    input_path: str | Path,
    output_path: str | Path,
    *,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    duration: float | None = None,
    bitrate: str = "192k",
    timeout: int = 120,
) -> Path:
    """Apply single-pass -14 LUFS loudness normalization and optional fades via FFmpeg."""
    af_chain = build_audio_filter_chain(
        normalize=True,
        fade_in=fade_in,
        fade_out=fade_out,
        duration=duration,
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_path),
        "-af",
        af_chain,
        "-c:a",
        "aac",
        "-b:a",
        bitrate,
        str(output_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=timeout)
    return Path(output_path)


def build_stream_copy_remux_cmd(
    video_path: str | Path,
    audio_path: str | Path,
    output_path: str | Path,
    *,
    audio_offset: float = 0.0,
    normalize: bool = True,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    duration: float | None = None,
    audio_bitrate: str = "192k",
) -> list[str]:
    """Build an FFmpeg command that stream-copies video (-c:v copy) and applies audio sync/loudnorm."""
    af_chain = build_audio_filter_chain(
        normalize=normalize,
        fade_in=fade_in,
        fade_out=fade_out,
        duration=duration,
    )
    cmd = ["ffmpeg", "-y", "-i", str(video_path)]
    if audio_offset > 0:
        cmd.extend(["-ss", f"{audio_offset:.3f}"])
    cmd.extend(
        [
            "-i",
            str(audio_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-af",
            af_chain,
            "-c:a",
            "aac",
            "-b:a",
            audio_bitrate,
            "-shortest",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    return cmd


def remux_audio_stream_copy(
    video_path: str | Path,
    audio_path: str | Path,
    output_path: str | Path,
    *,
    audio_offset: float = 0.0,
    normalize: bool = True,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    duration: float | None = None,
    timeout: int = 120,
) -> Path:
    """Fast CPU remux: copies video stream untouched and encodes normalized audio."""
    cmd = build_stream_copy_remux_cmd(
        video_path,
        audio_path,
        output_path,
        audio_offset=audio_offset,
        normalize=normalize,
        fade_in=fade_in,
        fade_out=fade_out,
        duration=duration,
    )
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=timeout)
    return Path(output_path)
