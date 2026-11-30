import glob
import requests
import os
import logging
import subprocess
import discord
import aiohttp
import yt_dlp
from yt_dlp import YoutubeDL
import urllib.parse
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
import asyncio
import io
from PIL import Image
from urllib.parse import urlparse
from typing import Optional
import time
import subprocess
from backend.command_logger import safe_log_command
from config import Config
from backend.error_handler import ProcessingError, format_user_error
import librosa
import tempfile
from backend.error_handler import ValidationError
import traceback
from pathlib import Path
import numpy as np
import sys
import random
from backend.premium_utils import premium_manager
from scipy import signal
import re

"""
VIDEO UTILITIES - Core Media Processing Functions

This module contains all the utility functions for downloading, processing, and manipulating
video and audio files. These are the building blocks used by the API endpoints.

MAIN CATEGORIES:
================

1. MEDIA DOWNLOAD:
   - download_audio() - Download audio from URLs (YouTube, SoundCloud, Spotify)
   - download_video_with_retry() - Download video with fallback attempts
   - download_tiktok_with_fallbacks() - TikTok-specific download logic
   - download_instagram_fallback() - Instagram fallback when yt-dlp fails

2. MEDIA PROCESSING:
   - combine_with_ffmpeg() - Combine video + audio (with optional watermark)
   - trim_video_ffmpeg() - Cut video to specific time range
   - trim_audio_ffmpeg() - Cut audio to specific time range
   - extract_audio_from_video() - Extract MP3 from video file

3. AUDIO ANALYSIS:
   - get_video_bpm() - Detect BPM/tempo of audio
   - find_best_audio_match() - Auto-sync using waveform correlation
   - find_best_beat_match() - Auto-sync using beat patterns

4. DATABASE OPERATIONS:
   - find_matching_tracks() - Find tracks in DB by BPM
   - download_audio_from_database() - Download specific track from DB

5. HELPERS:
   - parse_timestamp() - Convert "1:23" to seconds
   - get_duration() - Get media file duration
   - is_valid_video_file() - Validate video files
   - safe_cleanup() - Delete temporary files

IMPORTANT NOTES:
================
- All functions use FFmpeg for video/audio processing
- Temporary files are stored in /tmp/ and must be cleaned up
- yt-dlp is used for downloading from YouTube, SoundCloud, etc.
- Cookies (cookies.txt) are required for age-restricted content
- All paths should be absolute to avoid issues in production

DEPENDENCIES:
=============
- FFmpeg (system binary)
- yt-dlp (YouTube downloader)
- librosa (audio analysis, BPM detection)
- scipy (signal processing for sync detection)
- PIL/Pillow (image processing)
- PostgreSQL (for track database queries)
"""

BACKEND_DIR = Path(__file__).parent.absolute()
PROJECT_ROOT = BACKEND_DIR.parent
BACKEND_PATH = PROJECT_ROOT / "backend"

_last_progress_update = 0

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger("ResyncBot")

if not hasattr(Image, 'ANTIALIAS'):
    Image.ANTIALIAS = Image.Resampling.LANCZOS



def get_video_resolution(path: str) -> tuple[int, int]:
    """Returns (width, height) of the video using ffprobe."""
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-of", "csv=s=x:p=0",
                path
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )
        width, height = result.stdout.decode().strip().split("x")
        return int(width), int(height)
    except Exception as e:
        logger.warning(f"[⚠️] Failed to get video resolution: {e}")
        return (0, 0)


def parse_timestamp(ts: str) -> float:
    """Parses a timestamp string (e.g. '1:23' or '00:01:23') into total seconds as float."""
    try:
        parts = ts.strip().split(":")
        parts = [float(p) for p in parts]
        if len(parts) == 1:
            return parts[0]
        elif len(parts) == 2:
            return parts[0] * 60 + parts[1]
        elif len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
        else:
            raise ValueError("Too many colon separators.")
    except Exception:
        raise ValueError("Invalid timestamp format.")


def parse_offset_string(offset_input: str) -> float:
    """
    Supports either a single timestamp ('0:30') or a subtractive format ('2:12-1:32').
    Returns: float: Calculated offset in seconds.
    """
    try:
        if "-" in offset_input:
            video_ts, audio_ts = offset_input.split("-")
            return abs(parse_timestamp(video_ts) - parse_timestamp(audio_ts))
        return parse_timestamp(offset_input)
    except Exception:
        raise ValueError("Invalid offset format. Use 'mm:ss' or 'mm:ss-mm:ss'.")


def combine_with_ffmpeg(video_path, audio_path, output_path, sfx_path=None, user_id=None):
    """
    Combines video, audio, and optional SFX in one FFmpeg pass with watermark for non-premium users
    
    WATERMARK LOGIC (Currently disabled):
    - Premium users: No watermark (clean video)
    - Free users: "ResyncBot" watermark in bottom-right corner
    - If watermark fails: Automatically retries without watermark (better to give clean video than fail)
    
    SFX MIXING:
    - SFX is mixed at 60% volume, main audio at 80%
    - Both are combined using FFmpeg's amix filter
    
    VIDEO PROCESSING:
    - Premium/no watermark: Video stream is copied (fast, no quality loss)
    - With watermark: Video is re-encoded with libx264 (slower but needed for overlay)
    """
    
    # Determine if watermark should be added
    add_watermark = Config.PREMIUM_ENABLED
    if user_id and premium_manager.is_premium_user(user_id):
        add_watermark = False
        logger.info(f"🏆 Premium user {user_id} - no watermark")
    else:
        logger.info(f"🔖 Adding watermark for user {user_id}")
    
    # Validate all input files exist
    if not os.path.exists(video_path):
        logger.error(f"❌ Video file missing: {video_path}")
        raise ProcessingError("Video file missing", "❌ Video file disappeared during processing")
    
    if not os.path.exists(audio_path):
        logger.error(f"❌ Audio file missing: {audio_path}")
        raise ProcessingError("Audio file missing", "❌ Audio file disappeared during processing")
    
    if sfx_path and not os.path.exists(sfx_path):
        logger.warning(f"⚠️ SFX file specified but missing: {sfx_path}")
        sfx_path = None  # Disable SFX if file doesn't exist
    
    # Ensure output directory exists and is writable
    output_dir = os.path.dirname(output_path)
    if output_dir and not os.path.exists(output_dir):
        try:
            os.makedirs(output_dir, exist_ok=True)
            logger.info(f"📁 Created output directory: {output_dir}")
        except Exception as e:
            logger.error(f"❌ Cannot create output directory: {e}")
            raise ProcessingError(f"Cannot create output directory: {e}", "❌ File system error")
    
    # Log input file details
    video_size = os.path.getsize(video_path)
    audio_size = os.path.getsize(audio_path)
    logger.info(f"🔧 Video: {video_path} ({video_size} bytes)")
    logger.info(f"🔧 Audio: {audio_path} ({audio_size} bytes)")
    logger.info(f"🔧 Output: {output_path}")
    if sfx_path:
        sfx_size = os.path.getsize(sfx_path)
        logger.info(f"🔧 SFX: {sfx_path} ({sfx_size} bytes)")
    
    # Build FFmpeg command based on inputs and watermark settings
    command = ["ffmpeg", "-y"]
    
    command.extend(["-i", video_path])
    command.extend(["-i", audio_path])
    if sfx_path:
        command.extend(["-i", sfx_path])
    
    # Build filter complex and mapping
    if sfx_path:
        # Three inputs: video + audio + sfx
        if add_watermark:
            # Mix audio + add watermark
            filter_complex = (
                "[1:a][2:a]amix=inputs=2:duration=first:weights=0.8 0.6,aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[mixed];"
                "[0:v]drawtext=text='ResyncBot':fontcolor=white@0.7:fontsize=h/25:x=w-tw-20:y=h-th-20[watermarked]"
            )
            command.extend(["-filter_complex", filter_complex])
            command.extend(["-map", "[watermarked]", "-map", "[mixed]"])
            command.extend(["-c:v", "libx264", "-preset", "veryfast"])
        else:
            # Mix audio only, copy video
            filter_complex = "[1:a][2:a]amix=inputs=2:duration=first:weights=0.8 0.6,aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[mixed]"
            command.extend(["-filter_complex", filter_complex])
            command.extend(["-map", "0:v:0", "-map", "[mixed]"])
            command.extend(["-c:v", "copy"])
    else:
        # Two inputs: video + audio
        if add_watermark:
            # Add watermark to video
            filter_complex = "[0:v]drawtext=text='ResyncBot':fontcolor=white@0.7:fontsize=h/25:x=w-tw-20:y=h-th-20[watermarked]"
            command.extend(["-filter_complex", filter_complex])
            command.extend(["-map", "[watermarked]", "-map", "1:a:0"])
            command.extend(["-c:v", "libx264", "-preset", "veryfast"])
        else:
            # Simple copy
            command.extend(["-map", "0:v:0", "-map", "1:a:0"])
            command.extend(["-c:v", "copy", "-c:a", "aac"])
    
    # Add common audio and output settings
    command.extend([
        "-c:a", "aac",
        "-b:a", "192k",
        "-ar", "44100",
        "-ac", "2",
        "-shortest",
        "-movflags", "+faststart",
        "-threads", "0"
    ])
    
    # Add output path
    command.append(output_path)
    
    # Log the full command for debugging
    logger.info(f"🔧 FFmpeg command: {' '.join(command)}")
    
    # Execute FFmpeg
    try:
        logger.info(f"▶️ Running ffmpeg combine: {' '.join(command)}")
        result = subprocess.run(
            command, 
            stdout=subprocess.PIPE, 
            stderr=subprocess.PIPE,
            timeout=300  # 5 minute timeout
        )
        logger.info("✅ Combined video + audio")
    except subprocess.CalledProcessError as e:
        logger.error(f"❌ ffmpeg combine failed: {e.stderr.decode(errors='ignore')}")
        raise RuntimeError("ffmpeg combine failed") from e
    except subprocess.TimeoutExpired:
        logger.error("❌ FFmpeg process timed out")
        raise ProcessingError("FFmpeg timeout", "❌ Video processing took too long")
    except Exception as e:
        logger.error(f"❌ FFmpeg execution failed: {e}")
        raise ProcessingError(f"FFmpeg execution error: {e}", "❌ Failed to run video processor")
    
    # Check FFmpeg result
    stderr_output = result.stderr.decode() if result.stderr else ""
    
    if result.returncode != 0:
        stderr_output = result.stderr.decode() if result.stderr else ""
        
        # WATERMARK FALLBACK: If watermark fails (missing fonts, etc), retry without it
        # Better to give users a clean video than to fail completely
        # This can happen on some server configurations where fonts aren't installed
        if add_watermark and ("drawtext" in stderr_output or "fontfile" in stderr_output or "Invalid argument" in stderr_output):
            logger.warning("⚠️ Watermark failed, retrying without watermark...")
            
            # Retry without watermark - build simpler command
            retry_command = ["ffmpeg", "-y"]
            retry_command.extend(["-i", video_path, "-i", audio_path])
            
            if sfx_path:
                retry_command.extend(["-i", sfx_path])
                retry_command.extend([
                    "-filter_complex", "[1:a][2:a]amix=inputs=2:duration=first:weights=0.8 0.6,aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[mixed]",
                    "-map", "0:v:0", "-map", "[mixed]", "-c:v", "copy"
                ])
            else:
                retry_command.extend(["-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy"])
            
            retry_command.extend([
                "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                "-shortest", "-movflags", "+faststart", "-threads", "0", output_path
            ])
            
            # Try again without watermark
            retry_result = subprocess.run(retry_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
            
            if retry_result.returncode == 0 and os.path.exists(output_path):
                # Success! Set a flag so we can modify the embed later
                global watermark_failed_flag
                watermark_failed_flag = True
                logger.info("✅ FFmpeg combination successful without watermark (fallback)")
                return
            else:
                logger.error("❌ Even fallback without watermark failed")
    
    # Verify output file was created and is valid
    if not os.path.exists(output_path):
        logger.error(f"❌ Output file was not created: {output_path}")
        # List directory contents for debugging
        try:
            dir_contents = os.listdir(os.path.dirname(output_path))
            logger.error(f"❌ Directory contents: {dir_contents}")
        except:
            logger.error(f"❌ Could not list directory contents")
        raise ProcessingError("Output file not created", "❌ Failed to create output video file")
    
    # Check file size
    try:
        file_size = os.path.getsize(output_path)
        if file_size == 0:
            logger.error(f"❌ Output file is empty: {output_path}")
            safe_cleanup(output_path)  # Remove empty file
            raise ProcessingError("Empty output file created", "❌ Created video file is empty")
        
        if file_size < 1024:  # Less than 1KB is suspicious
            logger.warning(f"⚠️ Output file is very small: {file_size} bytes")
        
        logger.info(f"✅ FFmpeg success - output: {output_path} ({file_size:,} bytes)")
        
    except Exception as e:
        logger.error(f"❌ Could not verify output file: {e}")
        raise ProcessingError(f"Could not verify output: {e}", "❌ Failed to verify created video")
    
    # Final validation - try to get duration of output file
    try:
        output_duration = get_duration(output_path)
        if output_duration <= 0:
            logger.error(f"❌ Output video has invalid duration: {output_duration}")
            safe_cleanup(output_path)
            raise ProcessingError("Invalid output video", "❌ Created video file is corrupted")
        
        logger.info(f"✅ Output video validated - duration: {output_duration:.2f}s")
        
    except Exception as e:
        logger.warning(f"⚠️ Could not validate output duration: {e}")
        # Don't fail here - the file might still be valid
    
    watermark_status = "with watermark" if add_watermark else "without watermark"
    logger.info(f"✅ FFmpeg combination successful {watermark_status}")


def safe_cleanup(*paths):
    """Safely remove multiple file paths"""
    for path in paths:
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except Exception:
            pass


def trim_audio_ffmpeg(audio_path, offset, max_duration=None) -> str:
    if max_duration is None:
        max_duration = Config.MAX_DURATION

    output_path = audio_path.replace(".mp3", "_trimmed.mp3")

    # FFmpeg command breakdown:
    # -y: Overwrite output file if exists
    # -i: Input file
    # -c copy: Copy streams without re-encoding (fast, no quality loss)
    # -preset veryfast: Encoding speed (when re-encoding is needed)
    # -movflags +faststart: Put metadata at start of file (better for web playback)
    # -threads 0: Use all available CPU threads
    cmd = [
        "ffmpeg", "-y",
        "-ss", str(offset),            # start point
        "-i", audio_path,
        "-t", str(max_duration),           # trim to match video
        "-c", "copy",                  # no re-encode
        output_path
    ]

    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise ProcessingError(
            f"FFmpeg audio trim failed: {result.stderr.decode()}",
            "❌ Failed to trim audio file"
        )
    return output_path


def trim_video_ffmpeg(input_path, start_time, end_time=None) -> str:
    """
    Trims a video from start_time to end_time.
    If end_time is None, it defaults to Config.MAX_DURATION.
    """
    output_path = input_path.replace(".mp4", "_trimmed.mp4")

    duration = Config.MAX_DURATION  # default fallback duration
    if end_time is not None and end_time > start_time:
        duration = max(0.1, end_time - start_time)
    
    cmd = [
        "ffmpeg", "-y",
        "-ss", str(start_time),
        "-i", input_path,
        "-t", str(duration),
        "-vf", "scale='min(1280,iw)':-2",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "28",
        "-tune", "fastdecode",      # Optimize for fast decoding
        "-x264-params", "ref=1:me=hex:subme=1",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        "-threads", "0",
        output_path
    ]

    '''
    subprocess.run is what's used to execute the ffmpeg command.
    All the specifications for what is executed on the video are in the cmd list.
    '''
    try:
        logger.info(f"▶️ Running ffmpeg trim: {' '.join(cmd)}")
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode != 0:
            raise ProcessingError(
                f"FFmpeg video trim failed: {result.stderr.decode()}",
                "❌ Failed to trim video file"
            )
        logger.info("✅ Trimmed video successfully")
    except subprocess.CalledProcessError as e:
        logger.error(f"❌ ffmpeg trim failed: {e.stderr.decode(errors='ignore')}")
        raise RuntimeError("ffmpeg trim failed") from e    
    return output_path


def cleanup_tmp_files():
    """Deletes leftover temporary media files in /tmp/ directory."""
    patterns = [
        "/tmp/*_output.mp4", "/tmp/*_trimmed.mp3", "/tmp/*_fixed.mp4",
        "/tmp/*.mp4", "/tmp/*.mp3"
    ]
    for pattern in patterns:
        for f in glob.glob(pattern):
            try:
                os.remove(f)
            except Exception:
                pass


def is_valid_video_file(path: str, logger=None) -> bool:
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        
        output = result.stdout.strip()
        if not output:
            if logger:
                logger.warning(f"[Video Validation] ffprobe returned empty output for {path}")
            return False
            
        duration = float(output)
        return duration > 0
    except ValueError as e:
        if logger:
            logger.warning(f"[Video Validation] Could not parse duration: {e}")
        return False
    except Exception as e:
        if logger:
            logger.warning(f"[Video Validation] Invalid video file: {e}")
        return False


def get_duration(path: str) -> float:
    """Returns duration of a media file in seconds using ffprobe."""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        
        output = result.stdout.strip()
        if not output:
            # Check if it's a very small file (likely corrupted)
            if os.path.exists(path) and os.path.getsize(path) < 1024:
                return -1.0
            # ffprobe returned empty - file might be corrupted
            logger.warning(f"ffprobe returned empty output for {path}")
            return -1.0
            
        return float(output)
    except ValueError as e:
        logger.warning(f"Could not parse duration from ffprobe output: {e}")
        return -1.0
    except Exception as e:
        logger.warning(f"Error getting duration: {e}")
        return -1.0


def extract_audio_from_video(video_path: str, output_mp3_path: str) -> bool:
    """
    Extracts audio from a video file using ffmpeg and saves it as an MP3.
    Returns True if successful, False otherwise.
    """
    try:
        cmd = [
            "ffmpeg", "-y",
            "-i", video_path,
            "-vn",                     # no video
            "-acodec", "libmp3lame",
            "-b:a", "192k",
            output_mp3_path
        ]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode != 0:
            logger.warning(f"❌ ffmpeg audio extraction failed: {result.stderr.decode()}")
            return False
        return os.path.exists(output_mp3_path)
    except Exception as e:
        logger.error(f"❌ Exception extracting audio: {e}")
        return False


def loop_audio_ffmpeg(input_path: str, start_time: float, end_time: float, loop_count: int, output_path: str):
    """
    Create a looped audio file using FFmpeg - simpler approach
    """
    try:
        # Calculate the segment duration
        segment_duration = end_time - start_time
        
        # Use FFmpeg to extract and loop in one command
        cmd = [
            "ffmpeg", "-y",
            "-i", input_path,
            "-filter_complex", 
            f"[0:a]atrim=start={start_time}:duration={segment_duration},aloop=loop={loop_count-1}:size={int(44100 * segment_duration)}[looped]",
            "-map", "[looped]",
            "-c:a", "libmp3lame",
            "-b:a", "192k",
            output_path
        ]

        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode != 0:
            logger.error(f"FFmpeg loop failed: {result.stderr.decode()}")
            raise ProcessingError(
                f"FFmpeg loop failed: {result.stderr.decode()}", 
                "❌ Failed to create looped audio"
            )
        
        logger.info(f"✅ Created {loop_count}x loop from {start_time}s to {end_time}s (duration: {segment_duration}s each)")
        
    except Exception as e:
        logger.error(f"Error in loop_audio_ffmpeg: {e}")
        raise ProcessingError(f"Audio looping failed: {e}", "❌ Failed to loop audio")


async def process_audio_loop_direct(bot, interaction, msg, audio_file, start_time, end_time, loop_count):
    """
    Process audio looping directly without using the job queue system.
    Much faster and more efficient for simple audio operations.
    """
    import uuid
    import os
    
    audio_path = None
    output_path = None
    raw_audio_path = None
    
    try:
        # Parse timestamps
        start_seconds = parse_timestamp(start_time)
        end_seconds = parse_timestamp(end_time)
        
        # Validate time logic
        if start_seconds >= end_seconds:
            raise ValidationError(
                "Invalid time range", 
                f"⏰ Start time ({start_seconds:.1f}s) must be before end time ({end_seconds:.1f}s)"
            )

        segment_duration = end_seconds - start_seconds
        if segment_duration > 30:  # Max 30 second segments
            raise ValidationError(
                "Segment too long",
                f"⏰ Audio segment too long ({segment_duration:.1f}s). Maximum 30 seconds per loop."
            )
        
        # Set up paths
        base_uuid = uuid.uuid4()
        audio_path = f"/tmp/{base_uuid}.mp3"
        output_path = f"/tmp/{base_uuid}_looped.mp3"
        raw_audio_path = f"/tmp/{base_uuid}_raw"
        
        # Quick progress update
        await msg.edit(content="📥 Processing audio file... (30%)")
        
        # Save and process audio file
        audio_bytes = await audio_file.read()
        with open(raw_audio_path, "wb") as f:
            f.write(audio_bytes)
        
        # Handle video extraction if needed
        if is_valid_video_file(raw_audio_path, logger):
            logger.info("🎥 Extracting audio from video file...")
            if not extract_audio_from_video(raw_audio_path, audio_path):
                raise ProcessingError("Audio extraction failed", "❌ Failed to extract audio")
        else:
            # Copy raw audio to final path
            with open(audio_path, "wb") as f:
                f.write(audio_bytes)
        
        safe_cleanup(raw_audio_path)
        
        # Validate audio duration
        audio_duration = get_duration(audio_path)
        if audio_duration <= 0:
            raise ProcessingError("Invalid audio", "❌ Invalid audio file")
        
        # Validate time ranges against actual audio duration
        if start_seconds >= audio_duration:
            raise ValidationError(
                f"Start time exceeds duration",
                f"📏 Start time ({start_seconds:.1f}s) exceeds audio length ({audio_duration:.1f}s)"
            )
        
        if end_seconds > audio_duration:
            end_seconds = audio_duration
            logger.info(f"Adjusted end time to audio duration: {end_seconds:.1f}s")
        
        await msg.edit(content=f"🔄 Creating {loop_count}x loop... (70%)")
        
        # Create the loop
        loop_audio_ffmpeg(audio_path, start_seconds, end_seconds, loop_count, output_path)
        safe_cleanup(audio_path)
        
        await msg.edit(content="📤 Finalizing... (90%)")
        
        # Create embed with loop info
        loop_info = {
            "loop_count": loop_count,
            "segment_duration": end_seconds - start_seconds
        }
        
        embed = create_loop_embed(
            user_id=interaction.user.id,
            command_name="loopaudio",
            audio_source=audio_file.filename,
            loop_info=loop_info
        )
        
        # Send the result
        with open(output_path, "rb") as f:
            file = discord.File(f, filename="looped_audio.mp3")
        
        await msg.edit(
            content=f"<@{interaction.user.id}> ✅ Audio loop complete!",
            embed=embed,
            attachments=[file]
        )
        
        # Log the command
        safe_log_command(
            bot, interaction, "loopaudio",
            {
                "audio_source": audio_file.filename, 
                "loop_count": loop_count,
                "segment_duration": segment_duration
            },
            status="success"
        )
        
    except (ValidationError, ProcessingError):
        # Re-raise these to be handled by the caller
        raise
    except Exception as e:
        logger.exception("Audio loop processing failed")
        
        # Log the failure
        safe_log_command(
            bot, interaction, "loopaudio",
            {"audio_source": audio_file.filename},
            status="fail",
            error=str(e)
        )
        
        raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
        
    finally:
        # CRITICAL: Always cleanup temp files to prevent disk space issues
        # The /tmp/ directory can fill up fast with video files
        # Even if an error occurred, we must clean up
        safe_cleanup(audio_path, output_path, raw_audio_path)


def handle_sfx_upload(sfx_file, base_path, video_start_seconds, video_end_seconds=None):
    """
    Handle SFX file upload, validation, and trimming to match video segment.
    
    Args:
        sfx_file: Flask file upload object
        base_path: Base path for temp files (e.g., "/tmp/uuid")
        video_start_seconds: When the video segment starts
        video_end_seconds: When the video segment ends (optional)
    
    Returns:
        str|None: Path to processed SFX file, or None if invalid/failed
    """
    if not sfx_file:
        return None
    
    sfx_path = base_path + "_sfx.mp3"
    
    try:
        # Save the SFX file
        sfx_data = sfx_file.read()
        with open(sfx_path, "wb") as f:
            f.write(sfx_data)
        
        logger.info(f"🎵 SFX uploaded: {sfx_file.filename}, size: {len(sfx_data)} bytes")
        
        # Validate SFX file
        sfx_duration = get_duration(sfx_path)
        if sfx_duration <= 0:
            logger.warning(f"⚠️ Invalid SFX file, removing: {sfx_path}")
            safe_cleanup(sfx_path)
            return None
        
        logger.info(f"🎵 SFX duration: {sfx_duration:.2f}s")
        
        # Calculate video segment duration for trimming
        video_segment_duration = None
        if video_end_seconds and video_end_seconds > video_start_seconds:
            video_segment_duration = video_end_seconds - video_start_seconds
        
        # Only trim SFX if we're trimming the video OR if SFX is longer than video segment
        should_trim_sfx = (
            video_start_seconds > 0 or 
            (video_segment_duration and sfx_duration > video_segment_duration)
        )
        
        if should_trim_sfx:
            logger.info(f"🎵 Trimming SFX from {video_start_seconds}s, duration: {video_segment_duration or 'auto'}s")
            
            # Create trimmed SFX with better error handling
            trimmed_sfx_path = sfx_path.replace(".mp3", "_trimmed.mp3")
            
            trim_cmd = [
                "ffmpeg", "-y",
                "-ss", str(video_start_seconds),
                "-i", sfx_path,
            ]
            
            if video_segment_duration:
                trim_cmd.extend(["-t", str(video_segment_duration)])
            
            trim_cmd.extend([
                "-c:a", "libmp3lame",
                "-b:a", "192k",
                "-ar", "44100",
                "-ac", "2",
                trimmed_sfx_path
            ])
            
            result = subprocess.run(trim_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if result.returncode == 0 and os.path.exists(trimmed_sfx_path):
                safe_cleanup(sfx_path)  # Clean up original
                sfx_path = trimmed_sfx_path  # Use trimmed version
                logger.info(f"✅ SFX trimmed successfully to {get_duration(sfx_path):.2f}s")
            else:
                logger.warning(f"⚠️ SFX trimming failed: {result.stderr.decode()}")
                # Keep original SFX if trimming fails
        else:
            logger.info(f"🎵 No SFX trimming needed")
        
        return sfx_path
        
    except Exception as e:
        logger.error(f"❌ SFX processing failed: {e}")
        safe_cleanup(sfx_path)
        return None


def trim_video_high_quality(input_path, start_time, end_time) -> str:
    """
    Trims a video with minimal quality loss for download purposes
    """
    output_path = input_path.replace(".mp4", "_trimmed.mp4")
    
    duration = end_time - start_time if end_time > start_time else None
    
    cmd = [
        "ffmpeg", "-y",
        "-ss", str(start_time),
        "-i", input_path,
        "-c", "copy",
        "-movflags", "+faststart",
    ]
    
    # Add duration parameter properly
    if duration:
        cmd.extend(["-t", str(duration)])
    else:
        cmd.extend(["-t", str(Config.MAX_DOWNLOAD_VIDEO_DURATION)])  # Max 1 hour if no end time
    
    cmd.append(output_path)

    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise ProcessingError(
            f"FFmpeg video trim failed: {result.stderr.decode()}",
            "Failed to trim video file"
        )

    return output_path


